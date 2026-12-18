#include "accel.h"

#include <algorithm>
#include <cmath>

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
            for (int32_t jj = 0; jj <= steps - ii; ++jj) {
                const double fv = static_cast<double>(jj) / steps_d;
                const int64_t k0 = static_cast<int64_t>(std::floor(((fu * ba[0] + a[0]) + fv * ca[0] - lo[0]) / h));
                const int64_t k1 = static_cast<int64_t>(std::floor(((fu * ba[1] + a[1]) + fv * ca[1] - lo[1]) / h));
                const int64_t k2 = static_cast<int64_t>(std::floor(((fu * ba[2] + a[2]) + fv * ca[2] - lo[2]) / h));
                const int64_t cell = (k0 * d1 + k1) * d2 + k2;
                if (cell >= 0 && cell < grid_n) {
                    solid[cell] = 1;
                }
            }
        }
    }

    // Build tick mask matching `while travelled < length: ticks.append(travelled >= skip * h); travelled += h`.
    const double dx_len = static_cast<double>(d0) * h;
    const double dy_len = static_cast<double>(d1) * h;
    const double dz_len = static_cast<double>(d2) * h;
    const double length = std::sqrt(dx_len * dx_len + dy_len * dy_len + dz_len * dz_len);
    const double skip_dist = static_cast<double>(skip_voxels) * h;
    PodBuf<uint8_t> ticks;
    double travelled = 0.0;
    while (travelled < length) {
        if (!ticks.push(travelled >= skip_dist ? 1 : 0)) {
            std::free(solid);
            ticks.destroy();
            return -1;
        }
        travelled += h;
    }
    const int32_t n_ticks = static_cast<int32_t>(ticks.len);
    const double inv_h = 1.0 / h;
    const int64_t s0_stride = d1 * d2;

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

            for (int32_t s = 0; s < n_ticks; ++s) {
                const double gx = std::floor((cur_x - lo[0]) * inv_h);
                const double gy = std::floor((cur_y - lo[1]) * inv_h);
                const double gz = std::floor((cur_z - lo[2]) * inv_h);
                const bool front = gx >= static_cast<double>(d0);
                const bool inside = (gx >= 0.0) && !front &&
                                    (gy >= 0.0) && (gy < static_cast<double>(d1)) &&
                                    (gz >= 0.0) && (gz < static_cast<double>(d2));
                if (!inside) {
                    ray_light = front ? 1.0 : sky_side;
                    break;
                }
                if (ticks.data[s]) {
                    const int64_t ix = static_cast<int64_t>(gx);
                    const int64_t iy = static_cast<int64_t>(gy);
                    const int64_t iz = static_cast<int64_t>(gz);
                    if (solid[ix * s0_stride + iy * d2 + iz]) {
                        break;
                    }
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
    ticks.destroy();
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
    double eval(double t) const { return (a*t + b)*t + c; }

    void split(double* cuts, int& count) const {
        const double disc = b*b - 4*a*c;
        if (disc < 0) return; // no real roots; keep tangencies (disc == 0) as interval cuts
        const double q = -0.5 * (b + std::copysign(std::sqrt(disc), b));
        if (std::abs(q) < std::abs(a)) cuts[count++] = q/a;
        if (std::abs(c) < std::abs(q)) cuts[count++] = c/q;
    }
};

struct Interval { double lo, hi; };

bool triangle_turn(
    double x, double y, double z, double dx, double dy, double moment,
    const double* tri, PodBuf<Interval>& hits
) {
    Quadratic tests[4];
    double cuts[10] = {-1.0, 1.0}; // two horizon endpoints and at most two roots per test
    int count = 2;
    bool can_pos = true;
    bool can_neg = true;
    for (int k = 0; k < 4; ++k) {
        const double* e = tri + 6*k;
        const double* c = e + 3;
        const double base = k < 3 ? dx*c[0] - z*dy*e[0] : (c[0]-x)*e[0] + c[1]*e[1] + c[2]*e[2];
        const double cosine = k < 3 ? dy*c[1] + z*dx*e[1] + moment*e[2] : -y*e[1] - z*e[2];
        const double sine = k < 3 ? dy*c[2] - moment*e[1] + z*dx*e[2] : z*e[1] - y*e[2];
        const double qa = base - cosine;
        const double qb = 2.0 * sine;
        const double qc = base + cosine;
        tests[k] = {qa, qb, qc};
        const int prev = count;
        tests[k].split(cuts, count);
        if (count == prev) {
            // No roots strictly inside (-1, 1); if strictly same-signed at -1, 0, +1, sign is constant on (-1, 1).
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
        // Single interval [-1, 1] with midpoint t = 0 -> eval(0) == c.
        const double a = tests[0].c, b = tests[1].c, c = tests[2].c, d = tests[3].c;
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0))
            && a+b+c != 0 && !hits.push({-1.0, 1.0})) return false;
        return true;
    }
    // Insertion sort on <= 10 elements (cuts[0] == -1, cuts[1] == 1, cuts[2..count-1] in (-1, 1)).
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
        if (cuts[k] == cuts[k-1]) continue;
        const double t = (cuts[k-1] + cuts[k])*0.5;
        const double a = tests[0].eval(t), b = tests[1].eval(t);
        const double c = tests[2].eval(t), d = tests[3].eval(t);
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0))
            && a+b+c != 0 && !hits.push({cuts[k-1], cuts[k]})) return false;
    }
    return true;
}

// Binary tree of axial and radial bounds as in wheels._overlap. Leaves
// [n, 2*n) store the triangles in order of distance from the axle.
bool visit_turn(const double* ray, const double* bounds, const double* tri,
                int64_t n, PodBuf<Interval>& hits) {
    const double x = ray[0], y = ray[1], z = ray[2], dx = ray[3], dy = ray[4];
    const double ydx = y * dx;
    const double z2 = z * z;
    const double dx2 = dx * dx;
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
            if (!triangle_turn(x, y, z, dx, dy, moment, tri + (node - n) * 24, hits)) return false;
        } else {
            stack[sp++] = 2 * node + 1;
            stack[sp++] = 2 * node;
        }
    }
    return true;
}
struct TurnBvhNode {
    double box[4];   // lo_x, hi_x, rmin2, rmax2
    int32_t left;    // >= 0: left child (right = left + 1); < 0: leaf
    int32_t start;   // leaf range start in order[]
    int32_t count;   // leaf count
};

struct TurnBvh {
    PodBuf<TurnBvhNode> nodes;
    PodBuf<int32_t> order;

    void destroy() {
        nodes.destroy();
        order.destroy();
    }

    bool build(const double* leaf_bounds, int64_t n) {
        if (!order.reserve(n) || !nodes.reserve(n * 2 + 4)) return false;
        PodBuf<double> cx;
        PodBuf<double> cr;
        if (!cx.reserve(n) || !cr.reserve(n)) {
            cx.destroy();
            cr.destroy();
            return false;
        }
        for (int64_t i = 0; i < n; ++i) {
            const double* b = leaf_bounds + i * 4;
            order.data[i] = static_cast<int32_t>(i);
            cx.data[i] = 0.5 * (b[0] + b[1]);
            const double r0 = b[2] > 0.0 ? std::sqrt(b[2]) : 0.0;
            const double r1 = b[3] > 0.0 ? std::sqrt(b[3]) : 0.0;
            cr.data[i] = 0.5 * (r0 + r1);
        }
        order.len = n;
        if (!nodes.push({})) {
            cx.destroy();
            cr.destroy();
            return false;
        }
        const bool ok = build_node(leaf_bounds, cx.data, cr.data, 0, 0, static_cast<int32_t>(n), 0);
        cx.destroy();
        cr.destroy();
        return ok;
    }

    bool build_node(
        const double* leaf_bounds,
        const double* cx,
        const double* cr,
        int32_t ni,
        int32_t start,
        int32_t count,
        int depth
    ) {
        double lo_x = 1e300, hi_x = -1e300, rmin2 = 1e300, rmax2 = -1e300;
        double cx_lo = 1e300, cx_hi = -1e300, cr_lo = 1e300, cr_hi = -1e300;
        for (int32_t i = start; i < start + count; ++i) {
            const int32_t idx = order.data[i];
            const double* b = leaf_bounds + static_cast<int64_t>(idx) * 4;
            if (b[0] < lo_x) lo_x = b[0];
            if (b[1] > hi_x) hi_x = b[1];
            if (b[2] < rmin2) rmin2 = b[2];
            if (b[3] > rmax2) rmax2 = b[3];
            const double vx = cx[idx];
            const double vr = cr[idx];
            if (vx < cx_lo) cx_lo = vx;
            if (vx > cx_hi) cx_hi = vx;
            if (vr < cr_lo) cr_lo = vr;
            if (vr > cr_hi) cr_hi = vr;
        }
        TurnBvhNode& nd = nodes.data[ni];
        nd.box[0] = lo_x;
        nd.box[1] = hi_x;
        nd.box[2] = rmin2;
        nd.box[3] = rmax2;
        if (count <= 4 || depth >= 48) {
            nd.left = -1;
            nd.start = start;
            nd.count = count;
            return true;
        }

        const double span_x = cx_hi - cx_lo;
        const double span_r = cr_hi - cr_lo;
        if (!(span_x > 1e-12 || span_r > 1e-12)) {
            nd.left = -1;
            nd.start = start;
            nd.count = count;
            return true;
        }
        const double* key = span_x >= span_r ? cx : cr;
        const double split = span_x >= span_r ? 0.5 * (cx_lo + cx_hi) : 0.5 * (cr_lo + cr_hi);
        int32_t* p = std::partition(
            order.data + start,
            order.data + start + count,
            [key, split](int32_t idx) { return key[idx] < split; }
        );
        int32_t mid = static_cast<int32_t>(p - order.data);
        if (mid == start || mid == start + count) {
            mid = start + count / 2;
            std::nth_element(
                order.data + start,
                order.data + mid,
                order.data + start + count,
                [key](int32_t a, int32_t b) { return key[a] < key[b]; }
            );
        }

        const int32_t left = static_cast<int32_t>(nodes.len);
        nodes.data[ni].left = left;
        nodes.data[ni].start = 0;
        nodes.data[ni].count = 0;
        if (!nodes.push({}) || !nodes.push({})) return false;
        return build_node(leaf_bounds, cx, cr, left, start, mid - start, depth + 1) &&
               build_node(leaf_bounds, cx, cr, left + 1, mid, start + count - mid, depth + 1);
    }

    bool visit(
        const double* ray,
        const double* leaf_bounds,
        const double* tri,
        PodBuf<Interval>& hits
    ) const {
        const double x = ray[0], y = ray[1], z = ray[2], dx = ray[3], dy = ray[4];
        const double ydx = y * dx;
        const double z2 = z * z;
        const double dx2 = dx * dx;
        const bool dx_nz = (dx != 0.0);
        const double moment = x * dy - ydx;

        const TurnBvhNode* ndata = nodes.data;
        const int32_t* ord = order.data;
        int32_t stack[128];
        int sp = 0;
        stack[sp++] = 0;
        while (sp > 0) {
            const TurnBvhNode& nd = ndata[stack[--sp]];
            const double* box = nd.box;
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
            if (nd.left < 0) {
                const int32_t end = nd.start + nd.count;
                for (int32_t k = nd.start; k < end; ++k) {
                    const int32_t ti = ord[k];
                    const double* tb = leaf_bounds + static_cast<int64_t>(ti) * 4;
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
                    if (!triangle_turn(x, y, z, dx, dy, moment, tri + static_cast<int64_t>(ti) * 24, hits)) {
                        return false;
                    }
                }
            } else {
                stack[sp++] = nd.left + 1;
                stack[sp++] = nd.left;
            }
        }
        return true;
    }
};
} // namespace

// rays: (R,5) in the upward frame, bounds: (2*N,4), tri: (N,4,6)
// (three edges B-A, A cross B and one plane normal, point).
DSFF_API int32_t dsff_wheel_turn(const double* rays, int64_t nr, const double* bounds,
                                const double* tri, int64_t n, double* blocked) {
    if (n <= 0) return -2;
    if (nr <= 0) return 0;
    const double* leaf_bounds = bounds + n * 4;
    TurnBvh bvh;
    const bool use_bvh = (n >= 32) && bvh.build(leaf_bounds, n);
    PodBuf<Interval> hits;
    for (int64_t i = 0; i < nr; ++i) {
        hits.len = 0;
        const bool ok = use_bvh
            ? bvh.visit(rays + i * 5, leaf_bounds, tri, hits)
            : visit_turn(rays + i * 5, bounds, tri, n, hits);
        if (!ok) {
            hits.destroy();
            bvh.destroy();
            return -1;
        }
        blocked[i] = 0;
        if (!hits.len) continue;
        std::sort(hits.data, hits.data + hits.len,
                  [](Interval a, Interval b) { return a.lo < b.lo; });
        Interval span = hits.data[0];
        for (int64_t j = 1; j < hits.len; ++j) {
            const Interval next = hits.data[j];
            if (next.lo <= span.hi) span.hi = std::max(span.hi, next.hi);
            else {
                blocked[i] += 2*(std::atan(span.hi) - std::atan(span.lo));
                span = next;
            }
        }
        blocked[i] += 2*(std::atan(span.hi) - std::atan(span.lo));
    }
    hits.destroy();
    bvh.destroy();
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
