#include "accel.h"

#include <algorithm>
#include <cmath>
#include <limits>
#if !defined(__EMSCRIPTEN__)
#include <mutex>
#endif

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

// Exact bit-for-bit implementation of forza2dsf.wheels.wheel_sky ray-marching + voxelization
// over deduplicated (pts, nrm).
// pts: (V, 3) float64, nrm: (V, 3) float64 (unit), tri: (T, 3, 3) float64
// hemi: (R, 3) float64
// Keep individual escapes for the body sweep. The original mean-only export
// remains available for ABI 7 callers.
static int32_t march_wheel(
    const double* pts, const double* nrm, int64_t n_pts,
    const double* tri, int64_t n_tri, const double* hemi, int32_t n_rays,
    double h, int32_t skip_voxels, int32_t block_steps, double sky_side,
    double* vis_out, bool per_ray
) {
    if (n_pts <= 0) return 0;
    if (!(std::isfinite(h) && h > 0.0) || n_rays <= 0 || skip_voxels < 0 || block_steps < 0) return -2;

    for (int64_t i = 0; i < n_pts * 3; ++i) {
        if (!std::isfinite(pts[i])) return -2;
    }
    for (int64_t i = 0; i < n_tri * 9; ++i) {
        if (!std::isfinite(tri[i])) return -2;
    }
    for (int32_t i = 0; i < n_rays * 3; ++i) {
        if (!std::isfinite(hemi[i])) return -2;
    }

    double lo[3] = {pts[0], pts[1], pts[2]};
    double hi[3] = {pts[0], pts[1], pts[2]};
    for (int64_t i = 1; i < n_pts; ++i) {
        for (int a = 0; a < 3; ++a) {
            const double v = pts[i * 3 + a];
            if (v < lo[a]) lo[a] = v;
            if (v > hi[a]) hi[a] = v;
        }
    }
    for (int64_t i = 0; i < n_tri * 3; ++i) {
        for (int a = 0; a < 3; ++a) {
            const double v = tri[i * 3 + a];
            if (v < lo[a]) lo[a] = v;
            if (v > hi[a]) hi[a] = v;
        }
    }

    int32_t dims[3];
    for (int a = 0; a < 3; ++a) {
        const double lo_a = lo[a] - 2.0 * h;
        const double hi_a = hi[a] + 2.0 * h;
        const double span = (hi_a - lo_a) / h;
        if (!std::isfinite(span) || span < 0.0 || span > 4094.0) return -2;
        lo[a] = lo_a;
        dims[a] = static_cast<int32_t>(std::ceil(span)) + 1;
        if (dims[a] <= 0) return -2;
    }
    const int64_t d0 = dims[0], d1 = dims[1], d2 = dims[2];
    constexpr int64_t MAX_GRID_CELLS = 64LL * 1024LL * 1024LL;
    if (d0 > MAX_GRID_CELLS / d1 || d0 * d1 > MAX_GRID_CELLS / d2) return -2;
    const int64_t grid_n = d0 * d1 * d2;
    uint8_t* solid = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(grid_n), 1));
    if (!solid) return -1;

    // Sample triangles at half-voxel spacing into `solid`, matching wheels.py exactly.
    const double d0_d = static_cast<double>(d0);
    const double d1_d = static_cast<double>(d1);
    const double d2_d = static_cast<double>(d2);
    for (int64_t t = 0; t < n_tri; ++t) {
        const double* a = tri + t * 9;
        const double* b = a + 3;
        const double* c = a + 6;
        const double ba[3] = {b[0] - a[0], b[1] - a[1], b[2] - a[2]};
        const double cb[3] = {c[0] - b[0], c[1] - b[1], c[2] - b[2]};
        const double ca[3] = {c[0] - a[0], c[1] - a[1], c[2] - a[2]};
        const double l_ba = std::sqrt(ba[0] * ba[0] + ba[1] * ba[1] + ba[2] * ba[2]);
        const double l_cb = std::sqrt(cb[0] * cb[0] + cb[1] * cb[1] + cb[2] * cb[2]);
        const double l_ca = std::sqrt(ca[0] * ca[0] + ca[1] * ca[1] + ca[2] * ca[2]);
        const double longest = std::max(std::max(l_ba, l_cb), l_ca);
        const double raw_steps = longest / (0.5 * h);
        if (!std::isfinite(raw_steps) || raw_steps > 16384.0) {
            std::free(solid);
            return -2;
        }
        const int32_t steps = std::max<int32_t>(1, static_cast<int32_t>(std::ceil(raw_steps)));
        const double steps_d = static_cast<double>(steps);
        for (int32_t ii = 0; ii <= steps; ++ii) {
            const double fu = static_cast<double>(ii) / steps_d;
            const double bx0 = fu * ba[0] + a[0];
            const double by0 = fu * ba[1] + a[1];
            const double bz0 = fu * ba[2] + a[2];
            for (int32_t jj = 0; jj <= steps - ii; ++jj) {
                const double fv = static_cast<double>(jj) / steps_d;
                const double u0 = (bx0 + fv * ca[0] - lo[0]) / h;
                const double u1 = (by0 + fv * ca[1] - lo[1]) / h;
                const double u2 = (bz0 + fv * ca[2] - lo[2]) / h;
                const int64_t k0 = (u0 >= 0.0 && u0 < d0_d) ? static_cast<int64_t>(u0) : static_cast<int64_t>(std::floor(u0));
                const int64_t k1 = (u1 >= 0.0 && u1 < d1_d) ? static_cast<int64_t>(u1) : static_cast<int64_t>(std::floor(u1));
                const int64_t k2 = (u2 >= 0.0 && u2 < d2_d) ? static_cast<int64_t>(u2) : static_cast<int64_t>(std::floor(u2));
                const int64_t cell = (k0 * d1 + k1) * d2 + k2;
                if (cell >= 0 && cell < grid_n) {
                    solid[cell] = 1;
                }
            }
        }
    }

    // Build tick mask matching `while travelled < length: ticks.append(travelled >= skip * h); travelled += h`.
    const double dx_len = d0_d * h;
    const double dy_len = d1_d * h;
    const double dz_len = d2_d * h;
    const double length = std::sqrt(dx_len * dx_len + dy_len * dy_len + dz_len * dz_len);
    const double skip_dist = static_cast<double>(skip_voxels) * h;
    int32_t n_ticks = 0;
    int32_t skip_end = -1;
    double travelled = 0.0;
    while (travelled < length) {
        if (skip_end < 0 && travelled >= skip_dist) skip_end = n_ticks;
        ++n_ticks;
        travelled += h;
    }
    if (skip_end < 0) skip_end = n_ticks;
    const double inv_h = 1.0 / h;
    const int64_t s0_stride = d1 * d2;
    const double lo0 = lo[0], lo1 = lo[1], lo2 = lo[2];

    for (int64_t v = 0; v < n_pts; ++v) {
        const double px0 = pts[v * 3 + 0];
        const double py0 = pts[v * 3 + 1];
        const double pz0 = pts[v * 3 + 2];
        const double nx = nrm[v * 3 + 0];
        const double ny = nrm[v * 3 + 1];
        const double nz = nrm[v * 3 + 2];

        const double hx = std::fabs(nx) < 0.9 ? 1.0 : 0.0;
        const double hy = std::fabs(nx) < 0.9 ? 0.0 : 1.0;
        const double hz = 0.0;
        double tx = ny * hz - nz * hy;
        double ty = nz * hx - nx * hz;
        double tz = nx * hy - ny * hx;
        const double t_len = std::sqrt(tx * tx + ty * ty + tz * tz);
        tx /= t_len;
        ty /= t_len;
        tz /= t_len;
        const double btx = ny * tz - nz * ty;
        const double bty = nz * tx - nx * tz;
        const double btz = nx * ty - ny * tx;

        const double base_x = px0 + nx * h;
        const double base_y = py0 + ny * h;
        const double base_z = pz0 + nz * h;

        double light_sum = 0.0;
        for (int32_t r = 0; r < n_rays; ++r) {
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dir_x = (hu * tx + hv * btx) + hw * nx;
            const int64_t index = v * n_rays + r;
            if (per_ray) vis_out[index] = 0.0;
            if (!(dir_x >= 0.0)) continue;
            const double dir_y = (hu * ty + hv * bty) + hw * ny;
            const double dir_z = (hu * tz + hv * btz) + hw * nz;

            const double step_x = dir_x * h;
            const double step_y = dir_y * h;
            const double step_z = dir_z * h;

            double cur_x = base_x;
            double cur_y = base_y;
            double cur_z = base_z;
            double ray_light = 0.0;

            int32_t s = 0;
            for (; s < skip_end; ++s) {
                const double ux = (cur_x - lo0) * inv_h;
                const double uy = (cur_y - lo1) * inv_h;
                const double uz = (cur_z - lo2) * inv_h;
                if (ux < 0.0 || ux >= d0_d || uy < 0.0 || uy >= d1_d || uz < 0.0 || uz >= d2_d) {
                    ray_light = (ux >= d0_d) ? 1.0 : sky_side;
                    s = n_ticks;
                    break;
                }
                cur_x += step_x;
                cur_y += step_y;
                cur_z += step_z;
            }
            for (; s < n_ticks; ++s) {
                const double ux = (cur_x - lo0) * inv_h;
                const double uy = (cur_y - lo1) * inv_h;
                const double uz = (cur_z - lo2) * inv_h;
                if (ux < 0.0 || ux >= d0_d || uy < 0.0 || uy >= d1_d || uz < 0.0 || uz >= d2_d) {
                    ray_light = (ux >= d0_d) ? 1.0 : sky_side;
                    break;
                }
                const int64_t ix = static_cast<int64_t>(ux);
                const int64_t iy = static_cast<int64_t>(uy);
                const int64_t iz = static_cast<int64_t>(uz);
                if (solid[ix * s0_stride + iy * d2 + iz]) {
                    break;
                }
                cur_x += step_x;
                cur_y += step_y;
                cur_z += step_z;
            }
            if (per_ray) vis_out[index] = ray_light;
            light_sum += ray_light;
        }
        if (!per_ray) vis_out[v] = light_sum / static_cast<double>(n_rays);
    }

    std::free(solid);
    return 0;
}

DSFF_API int32_t dsff_wheel_sky(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tri,
    int64_t n_tri,
    const double* hemi,
    int32_t n_rays,
    double h,
    int32_t skip_voxels,
    int32_t block_steps,
    double sky_side,
    double* vis_out
) {
    return march_wheel(pts, nrm, n_pts, tri, n_tri, hemi, n_rays, h, skip_voxels,
                       block_steps, sky_side, vis_out, false);
}

DSFF_API int32_t dsff_wheel_rays(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tri,
    int64_t n_tri,
    const double* hemi,
    int32_t n_rays,
    double h,
    int32_t skip_voxels,
    int32_t block_steps,
    double sky_side,
    double* vis_out
) {
    return march_wheel(pts, nrm, n_pts, tri, n_tri, hemi, n_rays, h, skip_voxels,
                       block_steps, sky_side, vis_out, true);
}

namespace {
// The four signed volumes in wheels._turn_intervals after substituting
// t = tan(angle/2). The omitted denominator 1+t*t is always positive.
struct Quadratic {
    double a, b, c;
    double eval(double t) const { return (a * t + b) * t + c; }

    // Returns true if f(t) has constant strict sign on [-1, 1] (no real root in (-1, 1)),
    // skipping sqrt/division whenever disc < 0 OR f is monotonic/concave with same sign at +-1.
    bool split_or_const(double* cuts, int& count) const {
        const double disc = b * b - 4.0 * a * c;
        if (disc < 0.0) return true;
        const double abs_b = std::fabs(b);
        const double sum_ac = a + c;
        const double guard = abs_b * (1.0 + 1e-12) + 1e-12;
        if (c > 0.0 && sum_ac > guard && (a <= 0.0 || abs_b >= 2.0 * a * (1.0 + 1e-12))) {
            return true;
        }
        if (c < 0.0 && sum_ac < -guard && (a >= 0.0 || abs_b >= -2.0 * a * (1.0 + 1e-12))) {
            return true;
        }
        const double q = -0.5 * (b + std::copysign(std::sqrt(disc), b));
        if (std::abs(q) < std::abs(a)) cuts[count++] = q / a;
        if (std::abs(c) < std::abs(q)) cuts[count++] = c / q;
        return false;
    }
};

struct Interval { double lo, hi; };

inline bool triangle_turn(
    double x,
    double y,
    double z,
    double dx,
    double dy,
    double zdx,
    double zdy,
    double moment,
    const double* tri,
    PodBuf<Interval>& hits,
    bool& full_cover
) {
    Quadratic tests[4];
    double cuts[10] = {-1.0, 1.0};
    int count = 2;
    bool can_pos = true;
    bool can_neg = true;

    // Test plane (k=3) first: cheapest and rejects ~50% of triangles early.
    {
        const double* e = tri + 18;
        const double* c = e + 3;
        const double base = (c[0] - x) * e[0] + c[1] * e[1] + c[2] * e[2];
        const double cosine = -y * e[1] - z * e[2];
        const double sine = z * e[1] - y * e[2];
        const double qa = base - cosine;
        const double qb = 2.0 * sine;
        const double qc = base + cosine;
        tests[3] = {qa, qb, qc};
        const int prev = count;
        if (tests[3].split_or_const(cuts, count)) {
            if (qc > 0.0) can_neg = false;
            else if (qc < 0.0) can_pos = false;
        } else if (count == prev) {
            const double abs_b = std::fabs(qb);
            if (qc > 0.0 && qa + qc > abs_b) can_neg = false;
            else if (qc < 0.0 && qa + qc < -abs_b) can_pos = false;
        }
    }

    for (int k = 0; k < 3; ++k) {
        const double* e = tri + 6 * k;
        const double* c = e + 3;
        const double base = dx * c[0] - zdy * e[0];
        const double cosine = dy * c[1] + zdx * e[1] + moment * e[2];
        const double sine = dy * c[2] - moment * e[1] + zdx * e[2];
        const double qa = base - cosine;
        const double qb = 2.0 * sine;
        const double qc = base + cosine;
        tests[k] = {qa, qb, qc};
        const int prev = count;
        if (tests[k].split_or_const(cuts, count)) {
            if (qc > 0.0) {
                can_neg = false;
                if (!can_pos) return true;
            } else if (qc < 0.0) {
                can_pos = false;
                if (!can_neg) return true;
            }
        } else if (count == prev) {
            const double abs_b = std::fabs(qb);
            if (qc > 0.0 && qa + qc > abs_b) {
                can_neg = false;
                if (!can_pos) return true;
            } else if (qc < 0.0 && qa + qc < -abs_b) {
                can_pos = false;
                if (!can_neg) return true;
            }
        }
    }
    if (count == 2) {
        const double a = tests[0].c, b = tests[1].c, c = tests[2].c, d = tests[3].c;
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0) {
            full_cover = true;
            if (!hits.push({-1.0, 1.0})) return false;
        }
        return true;
    }
    for (int i = 2; i < count; ++i) {
        const double key = cuts[i];
        int j = i - 1;
        while (j >= 0 && cuts[j] > key) {
            cuts[j + 1] = cuts[j];
            --j;
        }
        cuts[j + 1] = key;
    }
    for (int k = 1; k < count; ++k) {
        if (cuts[k] == cuts[k - 1]) continue;
        const double t = (cuts[k - 1] + cuts[k]) * 0.5;
        const double a = tests[0].eval(t), b = tests[1].eval(t);
        const double c = tests[2].eval(t), d = tests[3].eval(t);
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0 &&
            !hits.push({cuts[k - 1], cuts[k]})) {
            return false;
        }
    }
    return true;
}

bool visit_turn(
    const double* ray,
    const double* bounds,
    const double* tri,
    int64_t n,
    PodBuf<Interval>& hits,
    bool& full_cover
) {
    const double x = ray[0], y = ray[1], z = ray[2], dx = ray[3], dy = ray[4];
    const double ydx = y * dx;
    const double z2 = z * z;
    const double dx2 = dx * dx;
    const double zdx = z * dx;
    const double zdy = z * dy;
    const bool dx_nz = (dx != 0.0);
    const double moment = x * dy - ydx;

    int64_t stack[64];
    int sp = 0;
    stack[sp++] = 1;
    while (sp > 0) {
        const int64_t node = stack[--sp];
        const double* box = bounds + node * 4;
        if (x > box[1]) continue;
        const double d0 = box[0] - x;
        const double a = ydx + dy * (d0 > 0.0 ? d0 : 0.0);
        const double b = ydx + dy * (box[1] - x);
        const double ab_max = a > -b ? a : -b;
        const double near_r = ab_max > 0.0 ? ab_max : 0.0;
        if (near_r * near_r > (box[3] - z2) * dx2) continue;
        if (dx_nz) {
            const double far_r = -a > b ? -a : b;
            if (far_r * far_r < (box[2] - z2) * dx2) continue;
        }
        if (node >= n) {
            if (!triangle_turn(x, y, z, dx, dy, zdx, zdy, moment, tri + (node - n) * 24, hits, full_cover)) {
                return false;
            }
            if (full_cover) return true;
        } else {
            stack[sp++] = 2 * node + 1;
            stack[sp++] = 2 * node;
        }
    }
    return true;
}

// Live uncovered t = tan(theta/2) gap list over [-1, 1] for early full-cover termination
// and dynamic rotated-arc pruning without trig calls:
//   cos(2*atan(t)) = (1 - t^2) / (1 + t^2),  sin(2*atan(t)) = 2*t / (1 + t^2).
// If > MAX_GAPS disjoint slits arise on an adversarial mesh, overflow falls back to exact visit_turn.
struct GapList {
    static constexpr int MAX_GAPS = 64;
    Interval gaps[MAX_GAPS];
    int n_gaps = 1;
    bool overflow = false;
    double rem_lo = -1.0;
    double rem_hi = 1.0;
    float c_min = 0.0f;
    float c_max = 1.0f;
    float s_min = -1.0f;
    float s_max = 1.0f;

    void reset() {
        gaps[0] = {-1.0, 1.0};
        n_gaps = 1;
        overflow = false;
        rem_lo = -1.0;
        rem_hi = 1.0;
        c_min = 0.0f;
        c_max = 1.0f;
        s_min = -1.0f;
        s_max = 1.0f;
    }

    bool full() const { return !overflow && n_gaps == 0; }

    void update_trig() {
        if (n_gaps <= 0) return;
        const double tl = gaps[0].lo;
        const double th = gaps[n_gaps - 1].hi;
        rem_lo = tl;
        rem_hi = th;
        const double dl = 1.0 + tl * tl;
        const double dh = 1.0 + th * th;
        const double cl = (1.0 - tl * tl) / dl;
        const double ch = (1.0 - th * th) / dh;
        const double sl = (2.0 * tl) / dl;
        const double sh = (2.0 * th) / dh;
        c_min = static_cast<float>(std::max(0.0, std::min(cl, ch) - 1e-5));
        c_max = static_cast<float>((tl <= 0.0 && th >= 0.0) ? 1.0 : std::min(1.0, std::max(cl, ch) + 1e-5));
        s_min = static_cast<float>(std::max(-1.0, sl - 1e-5));
        s_max = static_cast<float>(std::min(1.0, sh + 1e-5));
    }

    void subtract(double a, double b) {
        if (overflow || n_gaps == 0 || b <= rem_lo || a >= rem_hi) return;
        const double old_lo = rem_lo;
        const double old_hi = rem_hi;
        Interval next[MAX_GAPS];
        int nn = 0;
        for (int i = 0; i < n_gaps; ++i) {
            const double gl = gaps[i].lo;
            const double gh = gaps[i].hi;
            if (b <= gl || a >= gh) {
                if (nn >= MAX_GAPS) { overflow = true; return; }
                next[nn++] = {gl, gh};
            } else {
                if (a > gl) {
                    if (nn >= MAX_GAPS) { overflow = true; return; }
                    next[nn++] = {gl, a};
                }
                if (b < gh) {
                    if (nn >= MAX_GAPS) { overflow = true; return; }
                    next[nn++] = {b, gh};
                }
            }
        }
        n_gaps = nn;
        for (int i = 0; i < nn; ++i) gaps[i] = next[i];
        if (nn > 0 && (gaps[0].lo != old_lo || gaps[nn - 1].hi != old_hi)) {
            update_trig();
        }
    }

    // Sums covered complement intervals in exact ascending order, bit-identical to sorted-hit merge.
    double blocked_angle(double full_angle) const {
        if (n_gaps == 0) return full_angle;
        double acc = 0.0;
        if (gaps[0].lo > -1.0) {
            acc += 2.0 * (std::atan(gaps[0].lo) - std::atan(-1.0));
        }
        for (int i = 0; i + 1 < n_gaps; ++i) {
            acc += 2.0 * (std::atan(gaps[i + 1].lo) - std::atan(gaps[i].hi));
        }
        if (gaps[n_gaps - 1].hi < 1.0) {
            acc += 2.0 * (std::atan(1.0) - std::atan(gaps[n_gaps - 1].hi));
        }
        return acc;
    }
};

inline bool quadratic_split_range(const Quadratic& qf, double lo, double hi, double* cuts, int& count) {
    const double disc = qf.b * qf.b - 4.0 * qf.a * qf.c;
    if (disc < 0.0) return true;
    const double flo = qf.eval(lo);
    const double fhi = qf.eval(hi);
    if (flo > 0.0 && fhi > 0.0) {
        if (qf.a <= 0.0) return true;
        const double two_a = 2.0 * qf.a;
        if (-qf.b <= two_a * lo * (1.0 - 1e-12) - 1e-12 || -qf.b >= two_a * hi * (1.0 + 1e-12) + 1e-12) {
            return true;
        }
    } else if (flo < 0.0 && fhi < 0.0) {
        if (qf.a >= 0.0) return true;
        const double two_a = 2.0 * qf.a;
        if (-qf.b >= two_a * lo * (1.0 - 1e-12) + 1e-12 || -qf.b <= two_a * hi * (1.0 + 1e-12) - 1e-12) {
            return true;
        }
    }
    const double q = -0.5 * (qf.b + std::copysign(std::sqrt(disc), qf.b));
    const int prev = count;
    if (qf.a != 0.0) {
        const double r1 = q / qf.a;
        if (r1 > lo && r1 < hi) cuts[count++] = r1;
    }
    if (q != 0.0) {
        const double r2 = qf.c / q;
        if (r2 > lo && r2 < hi) cuts[count++] = r2;
    }
    return (count == prev) && ((flo > 0.0 && fhi > 0.0) || (flo < 0.0 && fhi < 0.0));
}

inline void triangle_turn_gaps(
    double x,
    double y,
    double z,
    double dx,
    double dy,
    double zdx,
    double zdy,
    double moment,
    const double* tri,
    GapList& gaps
) {
    const double rlo = gaps.rem_lo;
    const double rhi = gaps.rem_hi;
    Quadratic tests[4];
    double cuts[10] = {rlo, rhi};
    int count = 2;
    bool can_pos = true;
    bool can_neg = true;

    // Plane (k = 3) first: cheapest and rejects ~50% of triangles early.
    {
        const double* e = tri + 18;
        const double* c = e + 3;
        const double base = (c[0] - x) * e[0] + c[1] * e[1] + c[2] * e[2];
        const double cosine = -y * e[1] - z * e[2];
        const double sine = z * e[1] - y * e[2];
        tests[3] = {base - cosine, 2.0 * sine, base + cosine};
        if (quadratic_split_range(tests[3], rlo, rhi, cuts, count)) {
            const double mv = tests[3].eval(0.5 * (rlo + rhi));
            if (mv > 0.0) can_neg = false;
            else if (mv < 0.0) can_pos = false;
        }
    }

    for (int k = 0; k < 3; ++k) {
        const double* e = tri + 6 * k;
        const double* c = e + 3;
        const double base = dx * c[0] - zdy * e[0];
        const double cosine = dy * c[1] + zdx * e[1] + moment * e[2];
        const double sine = dy * c[2] - moment * e[1] + zdx * e[2];
        tests[k] = {base - cosine, 2.0 * sine, base + cosine};
        if (quadratic_split_range(tests[k], rlo, rhi, cuts, count)) {
            const double mv = tests[k].eval(0.5 * (rlo + rhi));
            if (mv > 0.0) {
                can_neg = false;
                if (!can_pos) return;
            } else if (mv < 0.0) {
                can_pos = false;
                if (!can_neg) return;
            }
        }
    }

    if (count == 2) {
        const double t = 0.5 * (rlo + rhi);
        const double a = tests[0].eval(t), b = tests[1].eval(t);
        const double c = tests[2].eval(t), d = tests[3].eval(t);
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0) {
            gaps.subtract(rlo, rhi);
        }
        return;
    }
    for (int i = 2; i < count; ++i) {
        const double key = cuts[i];
        int j = i - 1;
        while (j >= 0 && cuts[j] > key) {
            cuts[j + 1] = cuts[j];
            --j;
        }
        cuts[j + 1] = key;
    }
    for (int k = 1; k < count; ++k) {
        if (cuts[k] == cuts[k - 1]) continue;
        const double t = (cuts[k - 1] + cuts[k]) * 0.5;
        const double a = tests[0].eval(t), b = tests[1].eval(t);
        const double c = tests[2].eval(t), d = tests[3].eval(t);
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0) {
            gaps.subtract(cuts[k - 1], cuts[k]);
            if (gaps.full() || gaps.overflow) return;
        }
    }
}

struct TurnBuildNode {
    double box[8];  // lo_x, hi_x, rmin2, rmax2, lo_y, hi_y, lo_z, hi_z
    int32_t left;
    int32_t start;
    int32_t count;
};

struct alignas(16) TurnQNode {
    float lo_x[4], hi_x[4], rmin2[4], rmax2[4];
    float lo_y[4], hi_y[4], lo_z[4], hi_z[4];
    int32_t child[4];  // >= 0: internal TurnQNode; < 0 (and != INT32_MIN): leaf (~child)
    int32_t valid_mask;
};

struct alignas(16) TurnLeaf {
    float lo_x[4], hi_x[4], rmin2[4], rmax2[4];
    float lo_y[4], hi_y[4], lo_z[4], hi_z[4];
    int32_t start;
    int32_t count;
    int32_t valid_mask;
    int32_t pad;
};

constexpr int32_t TURN_CHILD_EMPTY = INT32_MIN;

inline float turn_f32_lo(double v) {
    float f = static_cast<float>(v);
    if (static_cast<double>(f) > v) f = std::nextafter(f, -std::numeric_limits<float>::infinity());
    return std::nextafter(f, -std::numeric_limits<float>::infinity());
}

inline float turn_f32_hi(double v) {
    float f = static_cast<float>(v);
    if (static_cast<double>(f) < v) f = std::nextafter(f, std::numeric_limits<float>::infinity());
    return std::nextafter(f, std::numeric_limits<float>::infinity());
}

// Recover conservative [lo_y, hi_y, lo_z, hi_z] bounds of a triangle from _arch_tree's 24-double encoding:
//   e0=B-A, c0=AxB, e1=C-B, c1=BxC, e2=A-C, c2=CxA, N=(B-A)x(C-A), A=(Ax,Ay,Az).
// Verifies e0+e1+e2==0 and AxB==c0, CxA==c2 so synthetic inputs that violate the layout
// fall back to [-1e30, +1e30] (never prune).
inline void recover_tri_yz(const double* t, double out_yz[4]) {
    out_yz[0] = -1e30;
    out_yz[1] = 1e30;
    out_yz[2] = -1e30;
    out_yz[3] = 1e30;
    for (int k = 0; k < 24; ++k) {
        if (!std::isfinite(t[k])) return;
    }
    const double ax = t[21], ay = t[22], az = t[23];
    const double bx = ax + t[0], by = ay + t[1], bz = az + t[2];
    const double cx = ax - t[12], cy = ay - t[13], cz = az - t[14];
    const double scale = 1.0 + std::fabs(ax) + std::fabs(ay) + std::fabs(az) +
                         std::fabs(bx) + std::fabs(by) + std::fabs(bz) +
                         std::fabs(cx) + std::fabs(cy) + std::fabs(cz);
    const double tol_e = 1e-9 * scale;
    if (std::fabs(t[0] + t[6] + t[12]) > tol_e ||
        std::fabs(t[1] + t[7] + t[13]) > tol_e ||
        std::fabs(t[2] + t[8] + t[14]) > tol_e) {
        return;
    }
    const double tol_c = 1e-9 * scale * scale;
    const double abx = ay * bz - az * by, aby = az * bx - ax * bz, abz = ax * by - ay * bx;
    const double cax = cy * az - cz * ay, cay = cz * ax - cx * az, caz = cx * ay - cy * ax;
    if (std::fabs(abx - t[3]) > tol_c || std::fabs(aby - t[4]) > tol_c || std::fabs(abz - t[5]) > tol_c ||
        std::fabs(cax - t[15]) > tol_c || std::fabs(cay - t[16]) > tol_c || std::fabs(caz - t[17]) > tol_c) {
        return;
    }
    const double cy2 = by + t[7];
    const double cz2 = bz + t[8];
    out_yz[0] = std::min(std::min(ay, by), std::min(cy, cy2)) - tol_e;
    out_yz[1] = std::max(std::max(ay, by), std::max(cy, cy2)) + tol_e;
    out_yz[2] = std::min(std::min(az, bz), std::min(cz, cz2)) - tol_e;
    out_yz[3] = std::max(std::max(az, bz), std::max(cz, cz2)) + tol_e;
}

#if DSFF_HAS_SSE2
// Portable 4-wide SSE2 / WASM-SIMD128 conservative rotated-arc test:
// Any hit Q = (Q_x, Q_y, Q_z) at rotation theta satisfies Q_z * cos(theta) - Q_y * sin(theta) == z.
// Prunes boxes whose [min, max] range over theta in [2*atan(rem_lo), 2*atan(rem_hi)] cannot contain z.
inline __m128 arc_cull_sse2(
    const float* lo_y,
    const float* hi_y,
    const float* lo_z,
    const float* hi_z,
    __m128 vz,
    const GapList& gaps,
    __m128 vsign,
    __m128 vrel,
    __m128 vabs
) {
    const __m128 vly = _mm_loadu_ps(lo_y);
    const __m128 vhy = _mm_loadu_ps(hi_y);
    const __m128 vlz = _mm_loadu_ps(lo_z);
    const __m128 vhz = _mm_loadu_ps(hi_z);
    const __m128 vcmin = _mm_set1_ps(gaps.c_min);
    const __m128 vcmax = _mm_set1_ps(gaps.c_max);
    const __m128 vsmin = _mm_set1_ps(gaps.s_min);
    const __m128 vsmax = _mm_set1_ps(gaps.s_max);

    const __m128 zc_min = _mm_min_ps(_mm_mul_ps(vlz, vcmin), _mm_mul_ps(vlz, vcmax));
    const __m128 zc_max = _mm_max_ps(_mm_mul_ps(vhz, vcmin), _mm_mul_ps(vhz, vcmax));
    const __m128 ys0 = _mm_mul_ps(vly, vsmin);
    const __m128 ys1 = _mm_mul_ps(vly, vsmax);
    const __m128 ys2 = _mm_mul_ps(vhy, vsmin);
    const __m128 ys3 = _mm_mul_ps(vhy, vsmax);
    const __m128 ys_min = _mm_min_ps(_mm_min_ps(ys0, ys1), _mm_min_ps(ys2, ys3));
    const __m128 ys_max = _mm_max_ps(_mm_max_ps(ys0, ys1), _mm_max_ps(ys2, ys3));
    const __m128 lhs_min = _mm_sub_ps(zc_min, ys_max);
    const __m128 lhs_max = _mm_sub_ps(zc_max, ys_min);
    const __m128 mag = _mm_max_ps(
        _mm_andnot_ps(vsign, vz),
        _mm_max_ps(_mm_andnot_ps(vsign, lhs_min), _mm_andnot_ps(vsign, lhs_max))
    );
    const __m128 pad = _mm_add_ps(_mm_mul_ps(mag, vrel), vabs);
    return _mm_and_ps(
        _mm_cmple_ps(_mm_sub_ps(lhs_min, pad), vz),
        _mm_cmpge_ps(_mm_add_ps(lhs_max, pad), vz)
    );
}
#else
inline bool arc_cull_scalar(
    float ly, float hy, float lz, float hz, float fz, const GapList& gaps
) {
    const float zc_min = std::min(lz * gaps.c_min, lz * gaps.c_max);
    const float zc_max = std::max(hz * gaps.c_min, hz * gaps.c_max);
    const float ys0 = ly * gaps.s_min;
    const float ys1 = ly * gaps.s_max;
    const float ys2 = hy * gaps.s_min;
    const float ys3 = hy * gaps.s_max;
    const float ys_min = std::min(std::min(ys0, ys1), std::min(ys2, ys3));
    const float ys_max = std::max(std::max(ys0, ys1), std::max(ys2, ys3));
    const float lhs_min = zc_min - ys_max;
    const float lhs_max = zc_max - ys_min;
    const float mag = std::max(std::fabs(fz), std::max(std::fabs(lhs_min), std::fabs(lhs_max)));
    const float pad = mag * 5e-4f + 1e-4f;
    return (lhs_min - pad <= fz) && (lhs_max + pad >= fz);
}
#endif

struct TurnBvh {
    PodBuf<TurnQNode> qnodes;
    PodBuf<TurnLeaf> leaves;
    PodBuf<double> leaf_bounds;  // contiguous (n * 4)
    PodBuf<double> leaf_tris;    // contiguous (n * 24)
    int32_t root = TURN_CHILD_EMPTY;

    void destroy() {
        qnodes.destroy();
        leaves.destroy();
        leaf_bounds.destroy();
        leaf_tris.destroy();
        root = TURN_CHILD_EMPTY;
    }

    bool build(const double* src_bounds, const double* src_tris, int64_t n) {
        PodBuf<int32_t> order;
        PodBuf<TurnBuildNode> bnodes;
        PodBuf<double> cx, cr, cy, cz, r0_arr, r1_arr, yz_arr;
        auto cleanup = [&]() {
            order.destroy();
            bnodes.destroy();
            cx.destroy();
            cr.destroy();
            cy.destroy();
            cz.destroy();
            r0_arr.destroy();
            r1_arr.destroy();
            yz_arr.destroy();
        };
        if (!order.reserve(n) || !bnodes.reserve(n * 2 + 4) || !cx.reserve(n) || !cr.reserve(n) ||
            !cy.reserve(n) || !cz.reserve(n) || !r0_arr.reserve(n) || !r1_arr.reserve(n) || !yz_arr.reserve(n * 4)) {
            cleanup();
            return false;
        }
        for (int64_t i = 0; i < n; ++i) {
            const double* b = src_bounds + i * 4;
            order.data[i] = static_cast<int32_t>(i);
            cx.data[i] = 0.5 * (b[0] + b[1]);
            const double r0 = b[2] > 0.0 ? std::sqrt(b[2]) : 0.0;
            const double r1 = b[3] > 0.0 ? std::sqrt(b[3]) : 0.0;
            r0_arr.data[i] = r0;
            r1_arr.data[i] = r1;
            cr.data[i] = 0.5 * (r0 + r1);
            double yz[4];
            recover_tri_yz(src_tris + i * 24, yz);
            std::memcpy(yz_arr.data + i * 4, yz, 4 * sizeof(double));
            cy.data[i] = (yz[1] < 1e20) ? 0.5 * (yz[0] + yz[1]) : 0.0;
            cz.data[i] = (yz[3] < 1e20) ? 0.5 * (yz[2] + yz[3]) : 0.0;
        }
        order.len = n;
        if (!bnodes.push({})) {
            cleanup();
            return false;
        }
        const bool ok = build_node(
            bnodes, order.data, src_bounds, cx.data, cr.data, cy.data, cz.data,
            r0_arr.data, r1_arr.data, yz_arr.data, 0, 0, static_cast<int32_t>(n), 0
        );
        if (!ok) {
            cleanup();
            return false;
        }
        PodBuf<double> leaf_yz;
        if (!leaf_bounds.reserve(n * 4) || !leaf_tris.reserve(n * 24) || !leaf_yz.reserve(n * 4) ||
            !qnodes.reserve(bnodes.len / 2 + 16) || !leaves.reserve(bnodes.len / 2 + 16)) {
            leaf_yz.destroy();
            cleanup();
            return false;
        }
        for (int64_t i = 0; i < n; ++i) {
            const int32_t idx = order.data[i];
            std::memcpy(leaf_bounds.data + i * 4, src_bounds + static_cast<int64_t>(idx) * 4, 4 * sizeof(double));
            std::memcpy(leaf_tris.data + i * 24, src_tris + static_cast<int64_t>(idx) * 24, 24 * sizeof(double));
            std::memcpy(leaf_yz.data + i * 4, yz_arr.data + static_cast<int64_t>(idx) * 4, 4 * sizeof(double));
        }
        leaf_bounds.len = n * 4;
        leaf_tris.len = n * 24;
        root = collapse(bnodes.data, leaf_yz.data, 0);
        leaf_yz.destroy();
        cleanup();
        return root != TURN_CHILD_EMPTY;
    }

    static bool build_node(
        PodBuf<TurnBuildNode>& bnodes,
        int32_t* order,
        const double* src_bounds,
        const double* cx,
        const double* cr,
        const double* cy,
        const double* cz,
        const double* r0_arr,
        const double* r1_arr,
        const double* yz_arr,
        int32_t ni,
        int32_t start,
        int32_t count,
        int depth
    ) {
        double lo_x = 1e300, hi_x = -1e300, rmin2 = 1e300, rmax2 = -1e300;
        double lo_y = 1e300, hi_y = -1e300, lo_z = 1e300, hi_z = -1e300;
        double clo[4] = {1e300, 1e300, 1e300, 1e300};
        double chi[4] = {-1e300, -1e300, -1e300, -1e300};
        for (int32_t i = start; i < start + count; ++i) {
            const int32_t idx = order[i];
            const double* b = src_bounds + static_cast<int64_t>(idx) * 4;
            const double* yz = yz_arr + static_cast<int64_t>(idx) * 4;
            if (b[0] < lo_x) lo_x = b[0];
            if (b[1] > hi_x) hi_x = b[1];
            if (b[2] < rmin2) rmin2 = b[2];
            if (b[3] > rmax2) rmax2 = b[3];
            if (yz[0] < lo_y) lo_y = yz[0];
            if (yz[1] > hi_y) hi_y = yz[1];
            if (yz[2] < lo_z) lo_z = yz[2];
            if (yz[3] > hi_z) hi_z = yz[3];
            const double kv[4] = {cx[idx], cr[idx], cy[idx], cz[idx]};
            for (int a = 0; a < 4; ++a) {
                if (kv[a] < clo[a]) clo[a] = kv[a];
                if (kv[a] > chi[a]) chi[a] = kv[a];
            }
        }
        TurnBuildNode& nd = bnodes.data[ni];
        nd.box[0] = lo_x;
        nd.box[1] = hi_x;
        nd.box[2] = rmin2;
        nd.box[3] = rmax2;
        nd.box[4] = lo_y;
        nd.box[5] = hi_y;
        nd.box[6] = lo_z;
        nd.box[7] = hi_z;
        if (count <= 4 || depth >= 48) {
            nd.left = -1;
            nd.start = start;
            nd.count = count;
            return true;
        }

        const double* keys[4] = {cx, cr, cy, cz};
        int32_t mid = start;
        if (count > 32) {
            // 8-bin 4D SAH over (x, r, y, z) separates lower-body and opposite-arc triangles cleanly.
            constexpr int BINS = 8;
            int best_axis = -1;
            double best_split = 0.0;
            double best_cost = 1e300;
            for (int axis = 0; axis < 4; ++axis) {
                const double lo = clo[axis];
                const double hi = chi[axis];
                const double span = hi - lo;
                if (!(span > 1e-12) || span > 1e20) continue;
                const double* key = keys[axis];
                double b0[4][BINS], b1[4][BINS];
                int32_t bcnt[BINS];
                for (int b = 0; b < BINS; ++b) {
                    bcnt[b] = 0;
                    for (int d = 0; d < 4; ++d) {
                        b0[d][b] = 1e300;
                        b1[d][b] = -1e300;
                    }
                }
                const double scale = static_cast<double>(BINS) / span;
                for (int32_t i = start; i < start + count; ++i) {
                    const int32_t idx = order[i];
                    int b = static_cast<int>((key[idx] - lo) * scale);
                    if (b < 0) b = 0;
                    else if (b >= BINS) b = BINS - 1;
                    const double* bb = src_bounds + static_cast<int64_t>(idx) * 4;
                    const double* yz = yz_arr + static_cast<int64_t>(idx) * 4;
                    if (bb[0] < b0[0][b]) b0[0][b] = bb[0];
                    if (bb[1] > b1[0][b]) b1[0][b] = bb[1];
                    if (r0_arr[idx] < b0[1][b]) b0[1][b] = r0_arr[idx];
                    if (r1_arr[idx] > b1[1][b]) b1[1][b] = r1_arr[idx];
                    if (yz[0] < b0[2][b]) b0[2][b] = yz[0];
                    if (yz[1] > b1[2][b]) b1[2][b] = yz[1];
                    if (yz[2] < b0[3][b]) b0[3][b] = yz[2];
                    if (yz[3] > b1[3][b]) b1[3][b] = yz[3];
                    bcnt[b]++;
                }
                double r0s[4][BINS - 1], r1s[4][BINS - 1];
                int32_t rcnt[BINS - 1];
                double a0[4] = {1e300, 1e300, 1e300, 1e300};
                double a1[4] = {-1e300, -1e300, -1e300, -1e300};
                int32_t ac = 0;
                for (int b = BINS - 1; b >= 1; --b) {
                    if (bcnt[b] > 0) {
                        for (int d = 0; d < 4; ++d) {
                            if (b0[d][b] < a0[d]) a0[d] = b0[d][b];
                            if (b1[d][b] > a1[d]) a1[d] = b1[d][b];
                        }
                        ac += bcnt[b];
                    }
                    for (int d = 0; d < 4; ++d) {
                        r0s[d][b - 1] = a0[d];
                        r1s[d][b - 1] = a1[d];
                    }
                    rcnt[b - 1] = ac;
                }
                for (int d = 0; d < 4; ++d) {
                    a0[d] = 1e300;
                    a1[d] = -1e300;
                }
                ac = 0;
                for (int b = 0; b < BINS - 1; ++b) {
                    if (bcnt[b] > 0) {
                        for (int d = 0; d < 4; ++d) {
                            if (b0[d][b] < a0[d]) a0[d] = b0[d][b];
                            if (b1[d][b] > a1[d]) a1[d] = b1[d][b];
                        }
                        ac += bcnt[b];
                    }
                    if (ac == 0 || rcnt[b] == 0) continue;
                    double lper = 0.0;
                    double rper = 0.0;
                    for (int d = 0; d < 4; ++d) {
                        const double ls = a1[d] - a0[d];
                        const double rs = r1s[d][b] - r0s[d][b];
                        if (ls < 1e20) lper += ls;
                        if (rs < 1e20) rper += rs;
                    }
                    const double cost = lper * static_cast<double>(ac) + rper * static_cast<double>(rcnt[b]);
                    if (cost < best_cost) {
                        best_cost = cost;
                        best_axis = axis;
                        best_split = lo + span * (static_cast<double>(b + 1) / static_cast<double>(BINS));
                    }
                }
            }
            if (best_axis >= 0) {
                const double* key = keys[best_axis];
                int32_t* p = std::partition(order + start, order + start + count, [key, best_split](int32_t idx) {
                    return key[idx] < best_split;
                });
                mid = static_cast<int32_t>(p - order);
            }
        }
        if (mid == start || mid == start + count) {
            int best_a = 0;
            double best_sp = -1.0;
            for (int a = 0; a < 4; ++a) {
                const double sp = chi[a] - clo[a];
                if (sp < 1e20 && sp > best_sp) {
                    best_sp = sp;
                    best_a = a;
                }
            }
            if (!(best_sp > 1e-12)) {
                bnodes.data[ni].left = -1;
                bnodes.data[ni].start = start;
                bnodes.data[ni].count = count;
                return true;
            }
            const double* key = keys[best_a];
            mid = start + count / 2;
            std::nth_element(order + start, order + mid, order + start + count, [key](int32_t a, int32_t b) {
                return key[a] < key[b];
            });
        }

        const int32_t left = static_cast<int32_t>(bnodes.len);
        bnodes.data[ni].left = left;
        bnodes.data[ni].start = 0;
        bnodes.data[ni].count = 0;
        if (!bnodes.push({}) || !bnodes.push({})) return false;
        return build_node(bnodes, order, src_bounds, cx, cr, cy, cz, r0_arr, r1_arr, yz_arr, left, start, mid - start, depth + 1) &&
               build_node(bnodes, order, src_bounds, cx, cr, cy, cz, r0_arr, r1_arr, yz_arr, left + 1, mid, start + count - mid, depth + 1);
    }

    int32_t collapse(const TurnBuildNode* bnodes, const double* leaf_yz, int32_t bi) {
        const TurnBuildNode& bn = bnodes[bi];
        if (bn.left < 0) {
            const int32_t li = static_cast<int32_t>(leaves.len);
            TurnLeaf lf{};
            lf.start = bn.start;
            lf.count = bn.count;
            if (bn.count <= 4) {
                lf.valid_mask = (1 << bn.count) - 1;
                for (int c = 0; c < 4; ++c) {
                    if (c < bn.count) {
                        const int64_t ti = static_cast<int64_t>(bn.start + c);
                        const double* b = leaf_bounds.data + ti * 4;
                        const double* yz = leaf_yz + ti * 4;
                        lf.lo_x[c] = turn_f32_lo(b[0]);
                        lf.hi_x[c] = turn_f32_hi(b[1]);
                        lf.rmin2[c] = turn_f32_lo(b[2]);
                        lf.rmax2[c] = turn_f32_hi(b[3]);
                        lf.lo_y[c] = turn_f32_lo(yz[0]);
                        lf.hi_y[c] = turn_f32_hi(yz[1]);
                        lf.lo_z[c] = turn_f32_lo(yz[2]);
                        lf.hi_z[c] = turn_f32_hi(yz[3]);
                    } else {
                        lf.lo_x[c] = 1e30f;
                        lf.hi_x[c] = -1e30f;
                        lf.rmin2[c] = 1e30f;
                        lf.rmax2[c] = -1e30f;
                        lf.lo_y[c] = 1e30f;
                        lf.hi_y[c] = -1e30f;
                        lf.lo_z[c] = 1e30f;
                        lf.hi_z[c] = -1e30f;
                    }
                }
            } else {
                lf.valid_mask = -1;
            }
            if (!leaves.push(lf)) return TURN_CHILD_EMPTY;
            return ~li;
        }
        int32_t ch[4] = {bn.left, bn.left + 1, -1, -1};
        int nc = 2;
        while (nc < 4) {
            int pick = -1;
            double best_perim = -1.0;
            for (int i = 0; i < nc; ++i) {
                if (bnodes[ch[i]].left >= 0) {
                    const double* b = bnodes[ch[i]].box;
                    const double perim = (b[1] - b[0]) + (b[3] - b[2]);
                    if (perim > best_perim) {
                        best_perim = perim;
                        pick = i;
                    }
                }
            }
            if (pick < 0) break;
            const int32_t exp = ch[pick];
            ch[pick] = bnodes[exp].left;
            ch[nc++] = bnodes[exp].left + 1;
        }
        const int32_t qi = static_cast<int32_t>(qnodes.len);
        if (!qnodes.push({})) return TURN_CHILD_EMPTY;
        qnodes.data[qi].valid_mask = (1 << nc) - 1;
        for (int c = 0; c < 4; ++c) {
            if (c < nc) {
                const double* b = bnodes[ch[c]].box;
                qnodes.data[qi].lo_x[c] = turn_f32_lo(b[0]);
                qnodes.data[qi].hi_x[c] = turn_f32_hi(b[1]);
                qnodes.data[qi].rmin2[c] = turn_f32_lo(b[2]);
                qnodes.data[qi].rmax2[c] = turn_f32_hi(b[3]);
                qnodes.data[qi].lo_y[c] = turn_f32_lo(b[4]);
                qnodes.data[qi].hi_y[c] = turn_f32_hi(b[5]);
                qnodes.data[qi].lo_z[c] = turn_f32_lo(b[6]);
                qnodes.data[qi].hi_z[c] = turn_f32_hi(b[7]);
                const int32_t sub = collapse(bnodes, leaf_yz, ch[c]);
                if (sub == TURN_CHILD_EMPTY) return TURN_CHILD_EMPTY;
                qnodes.data[qi].child[c] = sub;
            } else {
                qnodes.data[qi].lo_x[c] = 1e30f;
                qnodes.data[qi].hi_x[c] = -1e30f;
                qnodes.data[qi].rmin2[c] = 1e30f;
                qnodes.data[qi].rmax2[c] = -1e30f;
                qnodes.data[qi].lo_y[c] = 1e30f;
                qnodes.data[qi].hi_y[c] = -1e30f;
                qnodes.data[qi].lo_z[c] = 1e30f;
                qnodes.data[qi].hi_z[c] = -1e30f;
                qnodes.data[qi].child[c] = TURN_CHILD_EMPTY;
            }
        }
        return qi;
    }

    void visit_gaps(const double* ray, GapList& gaps) const {
        const double x = ray[0], y = ray[1], z = ray[2], dx = ray[3], dy = ray[4];
        const double ydx = y * dx;
        const double z2 = z * z;
        const double dx2 = dx * dx;
        const double zdx = z * dx;
        const double zdy = z * dy;
        const bool dx_nz = (dx != 0.0);
        const double moment = x * dy - ydx;

        // If ray coordinates exceed float32 safe magnitude, fall back to exact linear scan.
        const double ray_mag = std::fabs(x) + std::fabs(y) + std::fabs(z) + std::fabs(dx) + std::fabs(dy);
        if (!(ray_mag < 1e4)) {
            gaps.overflow = true;
            return;
        }

        const float fx = static_cast<float>(x);
        const float fz = static_cast<float>(z);
        const float fydx = static_cast<float>(ydx);
        const float fdy = static_cast<float>(dy);
        const float fz2 = static_cast<float>(z2);
        const float fdx2 = static_cast<float>(dx2);
        const float eps_x = std::fabs(fx) * 1e-5f + 1e-5f;

        // Minimum origin height over theta in [-pi/2, +pi/2]: p_y(theta) = y*cos - z*sin.
        // Since d_y(theta) = dy * cos(theta) >= 0 (for dy >= 0), any hit Q has Q.y >= y_orig_min.
        const double y_orig_min_d = (y >= 0.0) ? -std::fabs(z) : -std::hypot(y, z);
        const float fy_min = (dy >= 0.0)
            ? turn_f32_lo(y_orig_min_d - (std::fabs(y_orig_min_d) * 1e-4 + 1e-4))
            : -1e30f;

#if DSFF_HAS_SSE2
        const __m128 vx = _mm_set1_ps(fx);
        const __m128 vx_lo = _mm_set1_ps(fx - eps_x);
        const __m128 vz = _mm_set1_ps(fz);
        const __m128 vydx = _mm_set1_ps(fydx);
        const __m128 vdy = _mm_set1_ps(fdy);
        const __m128 vz2 = _mm_set1_ps(fz2);
        const __m128 vdx2 = _mm_set1_ps(fdx2);
        const __m128 vy_min = _mm_set1_ps(fy_min);
        const __m128 vzero = _mm_setzero_ps();
        const __m128 vsign = _mm_set1_ps(-0.0f);
        const __m128 vrel = _mm_set1_ps(5e-4f);
        const __m128 vabs = _mm_set1_ps(1e-4f);
#endif

        const TurnQNode* ndata = qnodes.data;
        const TurnLeaf* ldata = leaves.data;
        const double* lb = leaf_bounds.data;
        const double* lt = leaf_tris.data;

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = root;
        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const TurnLeaf& lf = ldata[~cur];
#if DSFF_HAS_SSE2
                if (lf.valid_mask >= 0) {
                    const __m128 vlo = _mm_loadu_ps(lf.lo_x);
                    const __m128 vhi = _mm_loadu_ps(lf.hi_x);
                    __m128 ok = _mm_and_ps(_mm_cmple_ps(vx_lo, vhi), _mm_cmpge_ps(_mm_loadu_ps(lf.hi_y), vy_min));
                    int lmask = _mm_movemask_ps(ok) & lf.valid_mask;
                    if (!lmask) continue;
                    const __m128 d0 = _mm_max_ps(vzero, _mm_sub_ps(vlo, vx));
                    const __m128 a = _mm_add_ps(vydx, _mm_mul_ps(vdy, d0));
                    const __m128 b = _mm_add_ps(vydx, _mm_mul_ps(vdy, _mm_sub_ps(vhi, vx)));
                    const __m128 neg_b = _mm_sub_ps(vzero, b);
                    const __m128 near_r = _mm_max_ps(vzero, _mm_max_ps(a, neg_b));
                    const __m128 near2 = _mm_mul_ps(near_r, near_r);
                    const __m128 rmax_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(lf.rmax2), vz2), vdx2);
                    const __m128 rmax_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(near2, _mm_andnot_ps(vsign, rmax_rhs)), vrel), vabs);
                    ok = _mm_and_ps(ok, _mm_cmple_ps(near2, _mm_add_ps(rmax_rhs, rmax_pad)));
                    if (dx_nz) {
                        const __m128 neg_a = _mm_sub_ps(vzero, a);
                        const __m128 far_r = _mm_max_ps(neg_a, b);
                        const __m128 far2 = _mm_mul_ps(far_r, far_r);
                        const __m128 rmin_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(lf.rmin2), vz2), vdx2);
                        const __m128 rmin_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(far2, _mm_andnot_ps(vsign, rmin_rhs)), vrel), vabs);
                        ok = _mm_and_ps(ok, _mm_cmpge_ps(_mm_add_ps(far2, rmin_pad), rmin_rhs));
                    }
                    lmask = _mm_movemask_ps(ok) & lf.valid_mask;
                    if (!lmask) continue;
                    ok = _mm_and_ps(ok, arc_cull_sse2(lf.lo_y, lf.hi_y, lf.lo_z, lf.hi_z, vz, gaps, vsign, vrel, vabs));
                    lmask = _mm_movemask_ps(ok) & lf.valid_mask;
                    if (!lmask) continue;
                    for (int c = 0; c < lf.count; ++c) {
                        if (!(lmask & (1 << c))) continue;
                        const int32_t k = lf.start + c;
                        const double* tb = lb + static_cast<int64_t>(k) * 4;
                        if (x > tb[1]) continue;
                        const double td0 = tb[0] - x;
                        const double ta = ydx + dy * (td0 > 0.0 ? td0 : 0.0);
                        const double tb_v = ydx + dy * (tb[1] - x);
                        const double tab = ta > -tb_v ? ta : -tb_v;
                        const double tnear = tab > 0.0 ? tab : 0.0;
                        if (tnear * tnear > (tb[3] - z2) * dx2) continue;
                        if (dx_nz) {
                            const double tfar = -ta > tb_v ? -ta : tb_v;
                            if (tfar * tfar < (tb[2] - z2) * dx2) continue;
                        }
                        triangle_turn_gaps(x, y, z, dx, dy, zdx, zdy, moment, lt + static_cast<int64_t>(k) * 24, gaps);
                        if (gaps.full() || gaps.overflow) return;
                    }
                    continue;
                }
#endif
                const int32_t end = lf.start + lf.count;
                for (int32_t k = lf.start; k < end; ++k) {
                    const double* tb = lb + static_cast<int64_t>(k) * 4;
                    if (x > tb[1]) continue;
                    const double td0 = tb[0] - x;
                    const double ta = ydx + dy * (td0 > 0.0 ? td0 : 0.0);
                    const double tb_v = ydx + dy * (tb[1] - x);
                    const double tab = ta > -tb_v ? ta : -tb_v;
                    const double tnear = tab > 0.0 ? tab : 0.0;
                    if (tnear * tnear > (tb[3] - z2) * dx2) continue;
                    if (dx_nz) {
                        const double tfar = -ta > tb_v ? -ta : tb_v;
                        if (tfar * tfar < (tb[2] - z2) * dx2) continue;
                    }
                    triangle_turn_gaps(x, y, z, dx, dy, zdx, zdy, moment, lt + static_cast<int64_t>(k) * 24, gaps);
                    if (gaps.full() || gaps.overflow) return;
                }
                continue;
            }
            const TurnQNode& nd = ndata[cur];
            int mask = 0;
#if DSFF_HAS_SSE2
            const __m128 vlo = _mm_loadu_ps(nd.lo_x);
            const __m128 vhi = _mm_loadu_ps(nd.hi_x);
            __m128 ok = _mm_and_ps(_mm_cmple_ps(vx_lo, vhi), _mm_cmpge_ps(_mm_loadu_ps(nd.hi_y), vy_min));
            if (!(_mm_movemask_ps(ok) & nd.valid_mask)) continue;
            const __m128 d0 = _mm_max_ps(vzero, _mm_sub_ps(vlo, vx));
            const __m128 a = _mm_add_ps(vydx, _mm_mul_ps(vdy, d0));
            const __m128 b = _mm_add_ps(vydx, _mm_mul_ps(vdy, _mm_sub_ps(vhi, vx)));
            const __m128 neg_b = _mm_sub_ps(vzero, b);
            const __m128 near_r = _mm_max_ps(vzero, _mm_max_ps(a, neg_b));
            const __m128 near2 = _mm_mul_ps(near_r, near_r);
            const __m128 rmax_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(nd.rmax2), vz2), vdx2);
            const __m128 rmax_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(near2, _mm_andnot_ps(vsign, rmax_rhs)), vrel), vabs);
            ok = _mm_and_ps(ok, _mm_cmple_ps(near2, _mm_add_ps(rmax_rhs, rmax_pad)));
            if (dx_nz) {
                const __m128 neg_a = _mm_sub_ps(vzero, a);
                const __m128 far_r = _mm_max_ps(neg_a, b);
                const __m128 far2 = _mm_mul_ps(far_r, far_r);
                const __m128 rmin_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(nd.rmin2), vz2), vdx2);
                const __m128 rmin_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(far2, _mm_andnot_ps(vsign, rmin_rhs)), vrel), vabs);
                ok = _mm_and_ps(ok, _mm_cmpge_ps(_mm_add_ps(far2, rmin_pad), rmin_rhs));
            }
            mask = _mm_movemask_ps(ok) & nd.valid_mask;
            if (!mask) continue;
            ok = _mm_and_ps(ok, arc_cull_sse2(nd.lo_y, nd.hi_y, nd.lo_z, nd.hi_z, vz, gaps, vsign, vrel, vabs));
            mask = _mm_movemask_ps(ok) & nd.valid_mask;
#else
            for (int c = 0; c < 4; ++c) {
                if (nd.child[c] == TURN_CHILD_EMPTY) continue;
                if (fx - eps_x > nd.hi_x[c] || nd.hi_y[c] < fy_min) continue;
                const float d0 = nd.lo_x[c] - fx;
                const float a = fydx + fdy * (d0 > 0.0f ? d0 : 0.0f);
                const float b = fydx + fdy * (nd.hi_x[c] - fx);
                const float ab_max = a > -b ? a : -b;
                const float near_r = ab_max > 0.0f ? ab_max : 0.0f;
                const float near2 = near_r * near_r;
                const float rmax_rhs = (nd.rmax2[c] - fz2) * fdx2;
                const float rmax_pad = std::max(near2, std::fabs(rmax_rhs)) * 5e-4f + 1e-4f;
                if (near2 > rmax_rhs + rmax_pad) continue;
                if (dx_nz) {
                    const float far_r = -a > b ? -a : b;
                    const float far2 = far_r * far_r;
                    const float rmin_rhs = (nd.rmin2[c] - fz2) * fdx2;
                    const float rmin_pad = std::max(far2, std::fabs(rmin_rhs)) * 5e-4f + 1e-4f;
                    if (far2 + rmin_pad < rmin_rhs) continue;
                }
                if (!arc_cull_scalar(nd.lo_y[c], nd.hi_y[c], nd.lo_z[c], nd.hi_z[c], fz, gaps)) continue;
                mask |= (1 << c);
            }
#endif
            if (!mask) continue;
            // Push farthest lo_x first so nearest lo_x pops first and saturates GapList early.
            int32_t ch[4];
            float key[4];
            int nh = 0;
            for (int c = 0; c < 4; ++c) {
                if (mask & (1 << c)) {
                    const float kc = nd.lo_x[c];
                    int j = nh++;
                    while (j > 0 && key[j - 1] < kc) {
                        key[j] = key[j - 1];
                        ch[j] = ch[j - 1];
                        --j;
                    }
                    key[j] = kc;
                    ch[j] = nd.child[c];
                }
            }
            for (int i = 0; i < nh; ++i) stack[sp++] = ch[i];
        }
    }
};

struct TurnBvhCacheSlot {
    int64_t n = 0;
    uint64_t hash = 0;
    uint64_t stamp = 0;
    double* bounds_copy = nullptr;
    double* tris_copy = nullptr;
    TurnBvh bvh;
};

constexpr int TURN_CACHE_SLOTS = 8;
TurnBvhCacheSlot g_turn_cache[TURN_CACHE_SLOTS];
uint64_t g_turn_cache_clock = 0;
#if !defined(__EMSCRIPTEN__)
std::mutex g_turn_cache_mu;
#endif

inline uint64_t fnv1a_bytes(const void* data, size_t len, uint64_t seed = 14695981039346656037ULL) {
    const uint64_t* p64 = static_cast<const uint64_t*>(data);
    const size_t n64 = len / 8;
    const size_t step = n64 > 2048 ? (n64 / 2048) : 1;
    uint64_t h = seed ^ static_cast<uint64_t>(len);
    for (size_t i = 0; i < n64; i += step) {
        h ^= p64[i];
        h *= 1099511628211ULL;
    }
    if (n64 > 0) {
        h ^= p64[n64 - 1];
        h *= 1099511628211ULL;
    }
    return h;
}

} // namespace

// rays: (R,5) in the upward frame, bounds: (2*N,4), tri: (N,4,6)
// (three edges B-A, A cross B and one plane normal, point).
DSFF_API int32_t dsff_wheel_turn(const double* rays, int64_t nr, const double* bounds,
                                const double* tri, int64_t n, double* blocked) {
    if (n <= 0) return -2;
    if (nr <= 0) return 0;
    const double* leaf_bounds = bounds + n * 4;
    const bool use_cache = (n >= 32 && n <= 120000);
    TurnBvh local_bvh;
    const TurnBvh* active_bvh = nullptr;
    bool use_bvh = false;
#if !defined(__EMSCRIPTEN__)
    std::unique_lock<std::mutex> lock(g_turn_cache_mu, std::defer_lock);
#endif

    if (use_cache) {
        const size_t b_bytes = static_cast<size_t>(n) * 4u * sizeof(double);
        const size_t t_bytes = static_cast<size_t>(n) * 24u * sizeof(double);
        uint64_t h = fnv1a_bytes(leaf_bounds, b_bytes);
        h = fnv1a_bytes(tri, t_bytes, h);
#if !defined(__EMSCRIPTEN__)
        lock.lock();
#endif
        int hit_slot = -1;
        for (int s = 0; s < TURN_CACHE_SLOTS; ++s) {
            if (g_turn_cache[s].n == n && g_turn_cache[s].hash == h &&
                g_turn_cache[s].bounds_copy && g_turn_cache[s].tris_copy &&
                std::memcmp(g_turn_cache[s].bounds_copy, leaf_bounds, b_bytes) == 0 &&
                std::memcmp(g_turn_cache[s].tris_copy, tri, t_bytes) == 0) {
                hit_slot = s;
                break;
            }
        }
        if (hit_slot >= 0) {
            g_turn_cache[hit_slot].stamp = ++g_turn_cache_clock;
            active_bvh = &g_turn_cache[hit_slot].bvh;
            use_bvh = true;
        } else {
            int victim = 0;
            for (int s = 1; s < TURN_CACHE_SLOTS; ++s) {
                if (g_turn_cache[s].stamp < g_turn_cache[victim].stamp) victim = s;
            }
            TurnBvhCacheSlot& slot = g_turn_cache[victim];
            slot.bvh.destroy();
            std::free(slot.bounds_copy);
            std::free(slot.tris_copy);
            slot.bounds_copy = nullptr;
            slot.tris_copy = nullptr;
            slot.n = 0;
            slot.hash = 0;
            if (slot.bvh.build(leaf_bounds, tri, n)) {
                slot.bounds_copy = static_cast<double*>(std::malloc(b_bytes));
                slot.tris_copy = static_cast<double*>(std::malloc(t_bytes));
                if (slot.bounds_copy && slot.tris_copy) {
                    std::memcpy(slot.bounds_copy, leaf_bounds, b_bytes);
                    std::memcpy(slot.tris_copy, tri, t_bytes);
                    slot.n = n;
                    slot.hash = h;
                    slot.stamp = ++g_turn_cache_clock;
                } else {
                    std::free(slot.bounds_copy);
                    std::free(slot.tris_copy);
                    slot.bounds_copy = nullptr;
                    slot.tris_copy = nullptr;
                }
                active_bvh = &slot.bvh;
                use_bvh = true;
            }
        }
    } else if (n >= 32) {
        if (local_bvh.build(leaf_bounds, tri, n)) {
            active_bvh = &local_bvh;
            use_bvh = true;
        }
    }

    PodBuf<Interval> hits;
    GapList gaps;
    const double full_angle = 2.0 * (std::atan(1.0) - std::atan(-1.0));
    for (int64_t i = 0; i < nr; ++i) {
        if (use_bvh) {
            gaps.reset();
            active_bvh->visit_gaps(rays + i * 5, gaps);
            if (!gaps.overflow) {
                blocked[i] = gaps.blocked_angle(full_angle);
                continue;
            }
        }
        hits.len = 0;
        bool full_cover = false;
        if (!visit_turn(rays + i * 5, bounds, tri, n, hits, full_cover)) {
            hits.destroy();
            local_bvh.destroy();
            return -1;
        }
        if (full_cover) {
            blocked[i] = full_angle;
            continue;
        }
        blocked[i] = 0.0;
        if (!hits.len) continue;
        std::sort(hits.data, hits.data + hits.len,
                  [](Interval a, Interval b) { return a.lo < b.lo; });
        Interval span = hits.data[0];
        for (int64_t j = 1; j < hits.len; ++j) {
            const Interval next = hits.data[j];
            if (next.lo <= span.hi) span.hi = std::max(span.hi, next.hi);
            else {
                blocked[i] += 2.0 * (std::atan(span.hi) - std::atan(span.lo));
                span = next;
            }
        }
        blocked[i] += 2.0 * (std::atan(span.hi) - std::atan(span.lo));
    }
    hits.destroy();
    local_bvh.destroy();
    return 0;
}

// Exact replacement for wheels._scatter_depth_needed and _scatter_depth_full.
// tc: (mt, 3, 3) float64; w: (ns, 3) float64
// needed_flat: nullable (n_grid*n_grid,) uint8; depth_flat: (n_grid*n_grid,) float64
// Returns in-box sample count (used when needed_flat == nullptr).
DSFF_API int64_t dsff_wheel_side_depth_scatter(
    const double* tc,
    int64_t mt,
    const double* w,
    int64_t ns,
    int32_t all_in,
    const uint8_t* needed_flat,
    double* depth_flat,
    int32_t n_grid,
    double oz,
    double oy,
    double inv_cell,
    double cz,
    double cy,
    double r2,
    double face,
    double outboard,
    double lo0,
    double lo1,
    double lo2,
    double hi0,
    double hi1,
    double hi2
) {
    if (n_grid <= 0) return -2;
    const double ng_d = static_cast<double>(n_grid);
    int64_t cnt = 0;
    for (int64_t t = 0; t < mt; ++t) {
        const double* tr = tc + t * 9;
        const double t0x = tr[0], t0y = tr[1], t0z = tr[2];
        const double t1x = tr[3], t1y = tr[4], t1z = tr[5];
        const double t2x = tr[6], t2y = tr[7], t2z = tr[8];
        for (int64_t s = 0; s < ns; ++s) {
            const double w0 = w[s * 3 + 0];
            const double w1 = w[s * 3 + 1];
            const double w2 = w[s * 3 + 2];
            const double pz = (w0 * t0z + w1 * t1z) + w2 * t2z;
            const double py = (w0 * t0y + w1 * t1y) + w2 * t2y;
            if (needed_flat) {
                const double fi_d = std::floor((pz - oz) * inv_cell);
                if (!(fi_d >= 0.0 && fi_d < ng_d)) continue;
                const double ui_d = std::floor((py - oy) * inv_cell);
                if (!(ui_d >= 0.0 && ui_d < ng_d)) continue;
                const int32_t fi = static_cast<int32_t>(fi_d);
                const int32_t ui = static_cast<int32_t>(ui_d);
                const int64_t flat = static_cast<int64_t>(fi) * n_grid + ui;
                if (!needed_flat[flat]) continue;
                const double px = (w0 * t0x + w1 * t1x) + w2 * t2x;
                if (!all_in) {
                    if (px < lo0 || px > hi0 || py < lo1 || py > hi1 || pz < lo2 || pz > hi2) continue;
                }
                const double x = px * outboard;
                if (x > depth_flat[flat]) {
                    const double dz = pz - cz;
                    const double dy = py - cy;
                    if (!((dz * dz + dy * dy < r2) && (x < face))) {
                        depth_flat[flat] = x;
                    }
                }
            } else {
                const double px = (w0 * t0x + w1 * t1x) + w2 * t2x;
                if (!all_in) {
                    if (px < lo0 || px > hi0 || py < lo1 || py > hi1 || pz < lo2 || pz > hi2) continue;
                }
                ++cnt;
                const double fi_d = std::floor((pz - oz) * inv_cell);
                if (!(fi_d >= 0.0 && fi_d < ng_d)) continue;
                const double ui_d = std::floor((py - oy) * inv_cell);
                if (!(ui_d >= 0.0 && ui_d < ng_d)) continue;
                const int32_t fi = static_cast<int32_t>(fi_d);
                const int32_t ui = static_cast<int32_t>(ui_d);
                const int64_t flat = static_cast<int64_t>(fi) * n_grid + ui;
                const double x = px * outboard;
                if (x > depth_flat[flat]) {
                    const double dz = pz - cz;
                    const double dy = py - cy;
                    if (!((dz * dz + dy * dy < r2) && (x < face))) {
                        depth_flat[flat] = x;
                    }
                }
            }
        }
    }
    return cnt;
}

// Exact bit-for-bit implementation of forza2dsf.wheels.face_raster.
// tris: (n_tris, 3, 3) float64; radii: (n_radii,) float64; cos_a/sin_a: (angles,) float64.
// index_out: (n_radii, angles) int64 initialized to -1; weights_out: (n_radii, angles, 3) float64.
DSFF_API int32_t dsff_wheel_face_raster(
    const double* tris,
    int64_t n_tris,
    double cy,
    double cz,
    const double* radii,
    int32_t n_radii,
    const double* cos_a,
    const double* sin_a,
    int32_t angles,
    double edge_eps,
    int64_t* index_out,
    double* weights_out
) {
    if (n_tris < 0 || n_radii < 0 || angles <= 0) return -2;
    const int64_t total_cells = static_cast<int64_t>(n_radii) * angles;
    for (int64_t i = 0; i < total_cells; ++i) {
        index_out[i] = -1;
        weights_out[i * 3 + 0] = 0.0;
        weights_out[i * 3 + 1] = 0.0;
        weights_out[i * 3 + 2] = 0.0;
    }
    if (n_tris == 0 || n_radii == 0) return 0;

    PodBuf<double> depth;
    if (!depth.reserve(total_cells)) return -1;
    const double inf = HUGE_VAL;
    for (int64_t i = 0; i < total_cells; ++i) depth.data[i] = inf;

    constexpr double TWO_PI = 6.283185307179586476925286766559;
    const double inv_2pi = static_cast<double>(angles) / TWO_PI;

    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris + t * 9;
        bool finite = true;
        for (int k = 0; k < 9; ++k) {
            if (!std::isfinite(tr[k])) {
                finite = false;
                break;
            }
        }
        if (!finite) continue;
        const double x0 = tr[0], x1 = tr[3], x2 = tr[6];
        const double y0 = tr[1] - cy, y1 = tr[4] - cy, y2 = tr[7] - cy;
        const double z0 = tr[2] - cz, z1 = tr[5] - cz, z2 = tr[8] - cz;
        const double dz12 = z1 - z2;
        const double dy21 = y2 - y1;
        const double dz20 = z2 - z0;
        const double dy02 = y0 - y2;
        const double d = dz12 * (y0 - y2) + dy21 * (z0 - z2);
        if (!(std::fabs(d) > 1e-12)) continue;

        const double lo_y = std::min(y0, std::min(y1, y2));
        const double hi_y = std::max(y0, std::max(y1, y2));
        const double lo_z = std::min(z0, std::min(z1, z2));
        const double hi_z = std::max(z0, std::max(z1, z2));
        const double ny = std::max(0.0, std::max(lo_y, -hi_y));
        const double nz = std::max(0.0, std::max(lo_z, -hi_z));
        const double fy = std::max(std::fabs(lo_y), std::fabs(hi_y));
        const double fz = std::max(std::fabs(lo_z), std::fabs(hi_z));
        const double near_r = std::hypot(ny, nz);
        const double far_r = std::hypot(fy, fz);

        // Conservative angular range of the (y, z) bbox; falls back to full 0..angles when bbox contains origin.
        bool full_circle = (lo_y <= 0.0 && hi_y >= 0.0 && lo_z <= 0.0 && hi_z >= 0.0);
        int32_t a_start = 0, a_count = angles;
        if (!full_circle) {
            const double c_y[4] = {lo_y, hi_y, lo_y, hi_y};
            const double c_z[4] = {lo_z, lo_z, hi_z, hi_z};
            double ang[4];
            for (int i = 0; i < 4; ++i) {
                double a = std::atan2(c_z[i], c_y[i]);
                if (a < 0.0) a += TWO_PI;
                ang[i] = a;
            }
            std::sort(ang, ang + 4);
            // Largest gap between consecutive sorted angles gives the complement of the bbox's arc.
            double max_gap = (ang[0] + TWO_PI) - ang[3];
            int gap_idx = 3;
            for (int i = 0; i < 3; ++i) {
                const double g = ang[i + 1] - ang[i];
                if (g > max_gap) {
                    max_gap = g;
                    gap_idx = i;
                }
            }
            if (max_gap < 1e-4) {
                full_circle = true;
            } else {
                const double arc_lo = ang[(gap_idx + 1) & 3];
                const double arc_span = TWO_PI - max_gap;
                int32_t i0 = static_cast<int32_t>(std::floor(arc_lo * inv_2pi)) - 1;
                int32_t i1 = static_cast<int32_t>(std::ceil((arc_lo + arc_span) * inv_2pi)) + 1;
                if (i1 - i0 >= angles) {
                    full_circle = true;
                } else {
                    a_start = i0;
                    a_count = i1 - i0 + 1;
                }
            }
        }

        for (int32_t k = 0; k < n_radii; ++k) {
            const double r = radii[k];
            if (r < near_r || r > far_r) continue;
            const int64_t row_off = static_cast<int64_t>(k) * angles;
            if (full_circle) {
                for (int32_t a = 0; a < angles; ++a) {
                    const double qy = r * cos_a[a] - y2;
                    const double qz = r * sin_a[a] - z2;
                    const double l1 = (dz12 * qy + dy21 * qz) / d;
                    if (!(l1 >= -edge_eps)) continue;
                    const double l2 = (dz20 * qy + dy02 * qz) / d;
                    if (!(l2 >= -edge_eps)) continue;
                    const double l3 = (1.0 - l1) - l2;
                    if (!(l3 >= -edge_eps)) continue;
                    const double at = (l1 * x0 + l2 * x1) + l3 * x2;
                    const int64_t cell = row_off + a;
                    if (at < depth.data[cell]) {
                        depth.data[cell] = at;
                        index_out[cell] = t;
                        weights_out[cell * 3 + 0] = l1;
                        weights_out[cell * 3 + 1] = l2;
                        weights_out[cell * 3 + 2] = l3;
                    }
                }
            } else {
                for (int32_t s = 0; s < a_count; ++s) {
                    int32_t a = (a_start + s) % angles;
                    if (a < 0) a += angles;
                    const double qy = r * cos_a[a] - y2;
                    const double qz = r * sin_a[a] - z2;
                    const double l1 = (dz12 * qy + dy21 * qz) / d;
                    if (!(l1 >= -edge_eps)) continue;
                    const double l2 = (dz20 * qy + dy02 * qz) / d;
                    if (!(l2 >= -edge_eps)) continue;
                    const double l3 = (1.0 - l1) - l2;
                    if (!(l3 >= -edge_eps)) continue;
                    const double at = (l1 * x0 + l2 * x1) + l3 * x2;
                    const int64_t cell = row_off + a;
                    if (at < depth.data[cell]) {
                        depth.data[cell] = at;
                        index_out[cell] = t;
                        weights_out[cell * 3 + 0] = l1;
                        weights_out[cell * 3 + 1] = l2;
                        weights_out[cell * 3 + 2] = l3;
                    }
                }
            }
        }
    }
    depth.destroy();
    return 0;
}
