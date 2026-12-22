#include "accel.h"

#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <immintrin.h>
#include <intrin.h>
#include <algorithm>
#include <cmath>

namespace dsff_wheels {

struct Interval {
    double lo, hi;
};

struct alignas(32) TurnONode {
    float lo_x[8], hi_x[8], rmin2[8], rmax2[8];
    int32_t child[8];
    int32_t valid_mask;
};

struct alignas(32) TurnLeafOct {
    float lo_x[8], hi_x[8], rmin2[8], rmax2[8];
    int32_t start;
    int32_t count;
    int32_t valid_mask;
};

// SoA layout for 3 edges + 1 plane per triangle: 4 lanes (0,1,2=edges, 3=plane) x 6 doubles = 24 doubles.
struct alignas(32) TurnTriSoa {
    double e0[4], e1[4], e2[4];
    double c0[4], c1[4], c2[4];
};

namespace {

inline bool merge_hits_check_full(PodBuf<Interval>& hits) {
    if (hits.len <= 1) {
        return hits.len == 1 && hits.data[0].lo <= -1.0 && hits.data[0].hi >= 1.0;
    }
    std::sort(hits.data, hits.data + hits.len, [](Interval a, Interval b) { return a.lo < b.lo; });
    int64_t out = 0;
    Interval span = hits.data[0];
    for (int64_t i = 1; i < hits.len; ++i) {
        const Interval nx = hits.data[i];
        if (nx.lo <= span.hi) {
            if (nx.hi > span.hi) span.hi = nx.hi;
        } else {
            hits.data[out++] = span;
            span = nx;
        }
    }
    hits.data[out++] = span;
    hits.len = out;
    return out == 1 && hits.data[0].lo <= -1.0 && hits.data[0].hi >= 1.0;
}

inline bool triangle_turn_avx2(
    double x,
    double y,
    double z,
    double dx,
    double dy,
    double zdx,
    double zdy,
    double moment,
    const TurnTriSoa& tri,
    PodBuf<Interval>& hits,
    bool& full_cover
) {
    // Evaluate plane quadratic (lane 3) first — cheapest and rejects ~50% early.
    const double pe0 = tri.e0[3], pe1 = tri.e1[3], pe2 = tri.e2[3];
    const double pc0 = tri.c0[3], pc1 = tri.c1[3], pc2 = tri.c2[3];
    const double pbase = (pc0 - x) * pe0 + pc1 * pe1 + pc2 * pe2;
    const double pcos = -y * pe1 - z * pe2;
    const double psin = z * pe1 - y * pe2;
    const double pqa = pbase - pcos;
    const double pqb = 2.0 * psin;
    const double pqc = pbase + pcos;

    // Evaluate all 3 edge quadratics in AVX2 (lanes 0..2) plus lane 3 overwritten with plane.
    const __m256d ve0 = _mm256_load_pd(tri.e0);
    const __m256d ve1 = _mm256_load_pd(tri.e1);
    const __m256d ve2 = _mm256_load_pd(tri.e2);
    const __m256d vc0 = _mm256_load_pd(tri.c0);
    const __m256d vc1 = _mm256_load_pd(tri.c1);
    const __m256d vc2 = _mm256_load_pd(tri.c2);

    const __m256d vdx = _mm256_set1_pd(dx);
    const __m256d vdy = _mm256_set1_pd(dy);
    const __m256d vzdx = _mm256_set1_pd(zdx);
    const __m256d vzdy = _mm256_set1_pd(zdy);
    const __m256d vmom = _mm256_set1_pd(moment);

    const __m256d base = _mm256_sub_pd(_mm256_mul_pd(vdx, vc0), _mm256_mul_pd(vzdy, ve0));
    const __m256d cosine = _mm256_add_pd(
        _mm256_add_pd(_mm256_mul_pd(vdy, vc1), _mm256_mul_pd(vzdx, ve1)),
        _mm256_mul_pd(vmom, ve2)
    );
    const __m256d sine = _mm256_add_pd(
        _mm256_sub_pd(_mm256_mul_pd(vdy, vc2), _mm256_mul_pd(vmom, ve1)),
        _mm256_mul_pd(vzdx, ve2)
    );
    const __m256d vqa = _mm256_blend_pd(_mm256_sub_pd(base, cosine), _mm256_set1_pd(pqa), 0x8);
    const __m256d vqb = _mm256_blend_pd(_mm256_add_pd(sine, sine), _mm256_set1_pd(pqb), 0x8);
    const __m256d vqc = _mm256_blend_pd(_mm256_add_pd(base, cosine), _mm256_set1_pd(pqc), 0x8);
    const __m256d vdisc = _mm256_sub_pd(_mm256_mul_pd(vqb, vqb), _mm256_mul_pd(_mm256_set1_pd(4.0), _mm256_mul_pd(vqa, vqc)));

    // Fast vectorized constant-sign check on [-1, 1] for all 4 quadratics simultaneously:
    const __m256d vsign = _mm256_set1_pd(-0.0);
    const __m256d vzero = _mm256_setzero_pd();
    const __m256d vabs_b = _mm256_andnot_pd(vsign, vqb);
    const __m256d vsum_ac = _mm256_add_pd(vqa, vqc);
    const __m256d vguard = _mm256_add_pd(_mm256_mul_pd(vabs_b, _mm256_set1_pd(1.0 + 1e-12)), _mm256_set1_pd(1e-12));
    const __m256d v2a = _mm256_mul_pd(vqa, _mm256_set1_pd(2.0 * (1.0 + 1e-12)));
    const __m256d vneg2a = _mm256_sub_pd(vzero, v2a);

    const __m256d disc_neg = _mm256_cmp_pd(vdisc, vzero, _CMP_LT_OQ);
    const __m256d const_pos = _mm256_and_pd(
        _mm256_cmp_pd(vqc, vzero, _CMP_GT_OQ),
        _mm256_or_pd(
            disc_neg,
            _mm256_and_pd(
                _mm256_cmp_pd(vsum_ac, vguard, _CMP_GT_OQ),
                _mm256_or_pd(_mm256_cmp_pd(vqa, vzero, _CMP_LE_OQ), _mm256_cmp_pd(vabs_b, v2a, _CMP_GE_OQ))
            )
        )
    );
    const __m256d const_neg = _mm256_and_pd(
        _mm256_cmp_pd(vqc, vzero, _CMP_LT_OQ),
        _mm256_or_pd(
            disc_neg,
            _mm256_and_pd(
                _mm256_cmp_pd(vsum_ac, _mm256_sub_pd(vzero, vguard), _CMP_LT_OQ),
                _mm256_or_pd(_mm256_cmp_pd(vqa, vzero, _CMP_GE_OQ), _mm256_cmp_pd(vabs_b, vneg2a, _CMP_GE_OQ))
            )
        )
    );
    const int pos_m = _mm256_movemask_pd(const_pos);
    const int neg_m = _mm256_movemask_pd(const_neg);
    if (pos_m && neg_m) return true;  // Strictly positive & strictly negative quadratics -> empty intersection!

    const int const_m = pos_m | neg_m;
    alignas(32) double qa[4], qb[4], qc[4], disc[4];
    _mm256_store_pd(qc, vqc);
    if (const_m == 0xF) {
        // All 4 quadratics have constant strict sign and agree on sign!
        if (qc[0] + qc[1] + qc[2] != 0.0) {
            full_cover = true;
            if (!hits.push({-1.0, 1.0})) return false;
        }
        return true;
    }

    _mm256_store_pd(qa, vqa);
    _mm256_store_pd(qb, vqb);
    _mm256_store_pd(disc, vdisc);
    double cuts[10] = {-1.0, 1.0};
    int count = 2;
    bool can_pos = (neg_m == 0);
    bool can_neg = (pos_m == 0);

    for (int k = 0; k < 4; ++k) {
        if (const_m & (1 << k)) continue;
        if (disc[k] < 0.0) {
            if (qc[k] > 0.0) { can_neg = false; if (!can_pos) return true; }
            else if (qc[k] < 0.0) { can_pos = false; if (!can_neg) return true; }
            continue;
        }
        const int prev = count;
        const double q = -0.5 * (qb[k] + std::copysign(std::sqrt(disc[k]), qb[k]));
        if (std::fabs(q) < std::fabs(qa[k])) cuts[count++] = q / qa[k];
        if (std::fabs(qc[k]) < std::fabs(q)) cuts[count++] = qc[k] / q;
        if (count == prev) {
            const double abs_b = std::fabs(qb[k]);
            if (qc[k] > 0.0 && qa[k] + qc[k] > abs_b) {
                can_neg = false;
                if (!can_pos) return true;
            } else if (qc[k] < 0.0 && qa[k] + qc[k] < -abs_b) {
                can_pos = false;
                if (!can_neg) return true;
            }
        }
    }
    if (count == 2) {
        const double a = qc[0], b = qc[1], c = qc[2], d = qc[3];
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
        const double a = (qa[0] * t + qb[0]) * t + qc[0];
        const double b = (qa[1] * t + qb[1]) * t + qc[1];
        const double c = (qa[2] * t + qb[2]) * t + qc[2];
        const double d = (qa[3] * t + qb[3]) * t + qc[3];
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0 &&
            !hits.push({cuts[k - 1], cuts[k]})) {
            return false;
        }
    }
    return true;
}

}  // namespace

bool visit_turn_bvh_avx2(
    const double* ray,
    const TurnONode* ndata,
    const TurnLeafOct* ldata,
    const double* lb,
    const TurnTriSoa* lt,
    int64_t n_tris,
    int32_t root,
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

    const double ray_mag = std::fabs(x) + std::fabs(y) + std::fabs(z) + std::fabs(dx) + std::fabs(dy);
    if (!(ray_mag < 1e4)) {
        int64_t next_merge = 8;
        for (int64_t k = 0; k < n_tris; ++k) {
            const double* tb = lb + k * 4;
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
            if (!triangle_turn_avx2(x, y, z, dx, dy, zdx, zdy, moment, lt[k], hits, full_cover)) {
                return false;
            }
            if (full_cover) return true;
            if (hits.len >= next_merge) {
                if (merge_hits_check_full(hits)) {
                    full_cover = true;
                    return true;
                }
                next_merge = hits.len + 8;
            }
        }
        return true;
    }

    const float fx = static_cast<float>(x);
    const float fydx = static_cast<float>(ydx);
    const float fdy = static_cast<float>(dy);
    const float fz2 = static_cast<float>(z2);
    const float fdx2 = static_cast<float>(dx2);
    const float eps_x = std::fabs(fx) * 1e-5f + 1e-5f;

    const __m256 vx = _mm256_set1_ps(fx);
    const __m256 vx_lo = _mm256_set1_ps(fx - eps_x);
    const __m256 vydx = _mm256_set1_ps(fydx);
    const __m256 vdy = _mm256_set1_ps(fdy);
    const __m256 vz2 = _mm256_set1_ps(fz2);
    const __m256 vdx2 = _mm256_set1_ps(fdx2);
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 vsign = _mm256_set1_ps(-0.0f);
    const __m256 vrel = _mm256_set1_ps(5e-5f);
    const __m256 vabs = _mm256_set1_ps(1e-7f);

    int32_t stack[256];
    int sp = 0;
    stack[sp++] = root;
    int64_t next_merge = 8;

    while (sp > 0) {
        const int32_t cur = stack[--sp];
        if (cur < 0) {
            const TurnLeafOct& lf = ldata[~cur];
            if (lf.valid_mask >= 0) {
                const __m256 vlo = _mm256_load_ps(lf.lo_x);
                const __m256 vhi = _mm256_load_ps(lf.hi_x);
                __m256 ok = _mm256_cmp_ps(vx_lo, vhi, _CMP_LE_OQ);
                uint32_t lmask = static_cast<uint32_t>(_mm256_movemask_ps(ok)) & static_cast<uint32_t>(lf.valid_mask);
                if (!lmask) continue;
                const __m256 d0 = _mm256_max_ps(vzero, _mm256_sub_ps(vlo, vx));
                const __m256 a = _mm256_add_ps(vydx, _mm256_mul_ps(vdy, d0));
                const __m256 b = _mm256_add_ps(vydx, _mm256_mul_ps(vdy, _mm256_sub_ps(vhi, vx)));
                const __m256 neg_b = _mm256_sub_ps(vzero, b);
                const __m256 near_r = _mm256_max_ps(vzero, _mm256_max_ps(a, neg_b));
                const __m256 near2 = _mm256_mul_ps(near_r, near_r);
                const __m256 rmax_rhs = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(lf.rmax2), vz2), vdx2);
                const __m256 rmax_pad = _mm256_add_ps(_mm256_mul_ps(_mm256_max_ps(near2, _mm256_andnot_ps(vsign, rmax_rhs)), vrel), vabs);
                ok = _mm256_and_ps(ok, _mm256_cmp_ps(near2, _mm256_add_ps(rmax_rhs, rmax_pad), _CMP_LE_OQ));
                if (dx_nz) {
                    const __m256 neg_a = _mm256_sub_ps(vzero, a);
                    const __m256 far_r = _mm256_max_ps(neg_a, b);
                    const __m256 far2 = _mm256_mul_ps(far_r, far_r);
                    const __m256 rmin_rhs = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(lf.rmin2), vz2), vdx2);
                    const __m256 rmin_pad = _mm256_add_ps(_mm256_mul_ps(_mm256_max_ps(far2, _mm256_andnot_ps(vsign, rmin_rhs)), vrel), vabs);
                    ok = _mm256_and_ps(ok, _mm256_cmp_ps(_mm256_add_ps(far2, rmin_pad), rmin_rhs, _CMP_GE_OQ));
                }
                lmask = static_cast<uint32_t>(_mm256_movemask_ps(ok)) & static_cast<uint32_t>(lf.valid_mask);
                while (lmask) {
                    unsigned long c = 0;
                    _BitScanForward(&c, lmask);
                    lmask &= lmask - 1u;
                    const int32_t k = lf.start + static_cast<int32_t>(c);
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
                    if (!triangle_turn_avx2(x, y, z, dx, dy, zdx, zdy, moment, lt[k], hits, full_cover)) {
                        return false;
                    }
                    if (full_cover) return true;
                    if (hits.len >= next_merge) {
                        if (merge_hits_check_full(hits)) {
                            full_cover = true;
                            return true;
                        }
                        next_merge = hits.len + 8;
                    }
                }
                continue;
            }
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
                if (!triangle_turn_avx2(x, y, z, dx, dy, zdx, zdy, moment, lt[k], hits, full_cover)) {
                    return false;
                }
                if (full_cover) return true;
                if (hits.len >= next_merge) {
                    if (merge_hits_check_full(hits)) {
                        full_cover = true;
                        return true;
                    }
                    next_merge = hits.len + 8;
                }
            }
            continue;
        }
        const TurnONode& nd = ndata[cur];
        const __m256 vlo = _mm256_load_ps(nd.lo_x);
        const __m256 vhi = _mm256_load_ps(nd.hi_x);
        __m256 ok = _mm256_cmp_ps(vx_lo, vhi, _CMP_LE_OQ);
        if (!(static_cast<uint32_t>(_mm256_movemask_ps(ok)) & static_cast<uint32_t>(nd.valid_mask))) continue;
        const __m256 d0 = _mm256_max_ps(vzero, _mm256_sub_ps(vlo, vx));
        const __m256 a = _mm256_add_ps(vydx, _mm256_mul_ps(vdy, d0));
        const __m256 b = _mm256_add_ps(vydx, _mm256_mul_ps(vdy, _mm256_sub_ps(vhi, vx)));
        const __m256 neg_b = _mm256_sub_ps(vzero, b);
        const __m256 near_r = _mm256_max_ps(vzero, _mm256_max_ps(a, neg_b));
        const __m256 near2 = _mm256_mul_ps(near_r, near_r);
        const __m256 rmax_rhs = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(nd.rmax2), vz2), vdx2);
        const __m256 rmax_pad = _mm256_add_ps(_mm256_mul_ps(_mm256_max_ps(near2, _mm256_andnot_ps(vsign, rmax_rhs)), vrel), vabs);
        ok = _mm256_and_ps(ok, _mm256_cmp_ps(near2, _mm256_add_ps(rmax_rhs, rmax_pad), _CMP_LE_OQ));
        if (dx_nz) {
            const __m256 neg_a = _mm256_sub_ps(vzero, a);
            const __m256 far_r = _mm256_max_ps(neg_a, b);
            const __m256 far2 = _mm256_mul_ps(far_r, far_r);
            const __m256 rmin_rhs = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(nd.rmin2), vz2), vdx2);
            const __m256 rmin_pad = _mm256_add_ps(_mm256_mul_ps(_mm256_max_ps(far2, _mm256_andnot_ps(vsign, rmin_rhs)), vrel), vabs);
            ok = _mm256_and_ps(ok, _mm256_cmp_ps(_mm256_add_ps(far2, rmin_pad), rmin_rhs, _CMP_GE_OQ));
        }
        uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(ok)) & static_cast<uint32_t>(nd.valid_mask);
        // Children are pre-sorted by rmin2 ascending, so push highest bit first to visit wheel arch liner first.
        while (mask) {
            unsigned long c = 0;
            _BitScanReverse(&c, mask);
            mask &= ~(1u << c);
            stack[sp++] = nd.child[c];
        }
    }
    return true;
}

void march_wheel_rays_avx2(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double h,
    double inv_h,
    double lo0,
    double lo1,
    double lo2,
    double d0_d,
    double d1_d,
    double d2_d,
    int64_t b2,
    int64_t bs0,
    const uint64_t* bricks,
    int32_t skip_end,
    int32_t n_ticks,
    double sky_side,
    double* vis_out,
    bool per_ray
) {
    const __m256d vlo0 = _mm256_set1_pd(lo0);
    const __m256d vlo1 = _mm256_set1_pd(lo1);
    const __m256d vlo2 = _mm256_set1_pd(lo2);
    const __m256d vinv_h = _mm256_set1_pd(inv_h);
    const __m256d vd0 = _mm256_set1_pd(d0_d);
    const __m256d vd1 = _mm256_set1_pd(d1_d);
    const __m256d vd2 = _mm256_set1_pd(d2_d);
    const __m256d vzero = _mm256_setzero_pd();

    for (int64_t v = 0; v < n_pts; ++v) {
        const double px0 = pts[v * 3 + 0];
        const double py0 = pts[v * 3 + 1];
        const double pz0 = pts[v * 3 + 2];
        const double nx = nrm[v * 3 + 0];
        const double ny = nrm[v * 3 + 1];
        const double nz = nrm[v * 3 + 2];

        const double hx = std::fabs(nx) < 0.9 ? 1.0 : 0.0;
        const double hy = std::fabs(nx) < 0.9 ? 0.0 : 1.0;
        double tx = -nz * hy;
        double ty = nz * hx;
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
        alignas(32) double sx_a[4], sy_a[4], sz_a[4];
        int32_t r_idx[4];
        int np = 0;

        auto flush4 = [&]() {
            if (np == 0) return;
            for (int k = np; k < 4; ++k) {
                sx_a[k] = 0.0; sy_a[k] = 0.0; sz_a[k] = 0.0;
            }
            __m256d cx = _mm256_set1_pd(base_x);
            __m256d cy = _mm256_set1_pd(base_y);
            __m256d cz = _mm256_set1_pd(base_z);
            const __m256d stx = _mm256_load_pd(sx_a);
            const __m256d sty = _mm256_load_pd(sy_a);
            const __m256d stz = _mm256_load_pd(sz_a);
            uint32_t active = (1u << np) - 1u;
            double rl[4] = {0.0, 0.0, 0.0, 0.0};

            int32_t s = 0;
            for (; s < skip_end && active; ++s) {
                const __m256d ux = _mm256_mul_pd(_mm256_sub_pd(cx, vlo0), vinv_h);
                const __m256d uy = _mm256_mul_pd(_mm256_sub_pd(cy, vlo1), vinv_h);
                const __m256d uz = _mm256_mul_pd(_mm256_sub_pd(cz, vlo2), vinv_h);
                const __m256d front = _mm256_cmp_pd(ux, vd0, _CMP_GE_OQ);
                const __m256d oob = _mm256_or_pd(
                    _mm256_or_pd(_mm256_cmp_pd(ux, vzero, _CMP_LT_OQ), front),
                    _mm256_or_pd(
                        _mm256_or_pd(_mm256_cmp_pd(uy, vzero, _CMP_LT_OQ), _mm256_cmp_pd(uy, vd1, _CMP_GE_OQ)),
                        _mm256_or_pd(_mm256_cmp_pd(uz, vzero, _CMP_LT_OQ), _mm256_cmp_pd(uz, vd2, _CMP_GE_OQ))
                    )
                );
                uint32_t om = static_cast<uint32_t>(_mm256_movemask_pd(oob)) & active;
                if (om) {
                    const uint32_t fm = static_cast<uint32_t>(_mm256_movemask_pd(front));
                    while (om) {
                        unsigned long k = 0;
                        _BitScanForward(&k, om);
                        om &= om - 1u;
                        rl[k] = (fm & (1u << k)) ? 1.0 : sky_side;
                        active &= ~(1u << k);
                    }
                    if (!active) break;
                }
                cx = _mm256_add_pd(cx, stx);
                cy = _mm256_add_pd(cy, sty);
                cz = _mm256_add_pd(cz, stz);
            }
            for (; s < n_ticks && active; ++s) {
                const __m256d ux = _mm256_mul_pd(_mm256_sub_pd(cx, vlo0), vinv_h);
                const __m256d uy = _mm256_mul_pd(_mm256_sub_pd(cy, vlo1), vinv_h);
                const __m256d uz = _mm256_mul_pd(_mm256_sub_pd(cz, vlo2), vinv_h);
                const __m256d front = _mm256_cmp_pd(ux, vd0, _CMP_GE_OQ);
                const __m256d oob = _mm256_or_pd(
                    _mm256_or_pd(_mm256_cmp_pd(ux, vzero, _CMP_LT_OQ), front),
                    _mm256_or_pd(
                        _mm256_or_pd(_mm256_cmp_pd(uy, vzero, _CMP_LT_OQ), _mm256_cmp_pd(uy, vd1, _CMP_GE_OQ)),
                        _mm256_or_pd(_mm256_cmp_pd(uz, vzero, _CMP_LT_OQ), _mm256_cmp_pd(uz, vd2, _CMP_GE_OQ))
                    )
                );
                uint32_t om = static_cast<uint32_t>(_mm256_movemask_pd(oob)) & active;
                if (om) {
                    const uint32_t fm = static_cast<uint32_t>(_mm256_movemask_pd(front));
                    while (om) {
                        unsigned long k = 0;
                        _BitScanForward(&k, om);
                        om &= om - 1u;
                        rl[k] = (fm & (1u << k)) ? 1.0 : sky_side;
                        active &= ~(1u << k);
                    }
                    if (!active) break;
                }
                const __m128i ixv = _mm256_cvttpd_epi32(ux);
                const __m128i iyv = _mm256_cvttpd_epi32(uy);
                const __m128i izv = _mm256_cvttpd_epi32(uz);
                if (active & 1u) {
                    const int32_t ix = _mm_cvtsi128_si32(ixv);
                    const int32_t iy = _mm_cvtsi128_si32(iyv);
                    const int32_t iz = _mm_cvtsi128_si32(izv);
                    const uint64_t bval = bricks[static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)];
                    if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) active &= ~1u;
                }
                if (active & 2u) {
                    const int32_t ix = _mm_extract_epi32(ixv, 1);
                    const int32_t iy = _mm_extract_epi32(iyv, 1);
                    const int32_t iz = _mm_extract_epi32(izv, 1);
                    const uint64_t bval = bricks[static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)];
                    if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) active &= ~2u;
                }
                if (active & 4u) {
                    const int32_t ix = _mm_extract_epi32(ixv, 2);
                    const int32_t iy = _mm_extract_epi32(iyv, 2);
                    const int32_t iz = _mm_extract_epi32(izv, 2);
                    const uint64_t bval = bricks[static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)];
                    if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) active &= ~4u;
                }
                if (active & 8u) {
                    const int32_t ix = _mm_extract_epi32(ixv, 3);
                    const int32_t iy = _mm_extract_epi32(iyv, 3);
                    const int32_t iz = _mm_extract_epi32(izv, 3);
                    const uint64_t bval = bricks[static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)];
                    if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) active &= ~8u;
                }
                if (!active) break;
                cx = _mm256_add_pd(cx, stx);
                cy = _mm256_add_pd(cy, sty);
                cz = _mm256_add_pd(cz, stz);
                // Drop to tight scalar loop when only 1 ray remains active.
                if ((active & (active - 1u)) == 0u) {
                    unsigned long lane = 0;
                    _BitScanForward(&lane, active);
                    alignas(32) double cx_a[4], cy_a[4], cz_a[4];
                    _mm256_store_pd(cx_a, cx);
                    _mm256_store_pd(cy_a, cy);
                    _mm256_store_pd(cz_a, cz);
                    double scx = cx_a[lane], scy = cy_a[lane], scz = cz_a[lane];
                    const double sstx = sx_a[lane], ssty = sy_a[lane], sstz = sz_a[lane];
                    for (int32_t ss = s + 1; ss < n_ticks; ++ss) {
                        const double sux = (scx - lo0) * inv_h;
                        const double suy = (scy - lo1) * inv_h;
                        const double suz = (scz - lo2) * inv_h;
                        if (sux < 0.0 || sux >= d0_d || suy < 0.0 || suy >= d1_d || suz < 0.0 || suz >= d2_d) {
                            rl[lane] = (sux >= d0_d) ? 1.0 : sky_side;
                            break;
                        }
                        const int32_t ix = static_cast<int32_t>(sux);
                        const int32_t iy = static_cast<int32_t>(suy);
                        const int32_t iz = static_cast<int32_t>(suz);
                        const uint64_t bval = bricks[static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)];
                        if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) break;
                        scx += sstx; scy += ssty; scz += sstz;
                    }
                    break;
                }
            }
            for (int k = 0; k < np; ++k) {
                if (per_ray) vis_out[v * n_rays + r_idx[k]] = rl[k];
                light_sum += rl[k];
            }
            np = 0;
        };

        for (int32_t r = 0; r < n_rays; ++r) {
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dir_x = (hu * tx + hv * btx) + hw * nx;
            if (per_ray) vis_out[v * n_rays + r] = 0.0;
            if (!(dir_x >= 0.0)) continue;
            const double dir_y = (hu * ty + hv * bty) + hw * ny;
            const double dir_z = (hu * tz + hv * btz) + hw * nz;
            sx_a[np] = dir_x * h;
            sy_a[np] = dir_y * h;
            sz_a[np] = dir_z * h;
            r_idx[np] = r;
            if (++np == 4) flush4();
        }
        flush4();
        if (!per_ray) vis_out[v] = light_sum / static_cast<double>(n_rays);
    }
}

int64_t wheel_side_depth_scatter_avx2(
    const double* tc,
    int64_t mt,
    const double* w0_arr,
    const double* w1_arr,
    const double* w2_arr,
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
    const double ng_d = static_cast<double>(n_grid);
    const __m256d voz = _mm256_set1_pd(oz);
    const __m256d voy = _mm256_set1_pd(oy);
    const __m256d vinv = _mm256_set1_pd(inv_cell);
    const __m256d vzero = _mm256_setzero_pd();
    const __m256d vng = _mm256_set1_pd(ng_d);
    int64_t cnt = 0;

    for (int64_t t = 0; t < mt; ++t) {
        const double* tr = tc + t * 9;
        const double t0x = tr[0], t0y = tr[1], t0z = tr[2];
        const double t1x = tr[3], t1y = tr[4], t1z = tr[5];
        const double t2x = tr[6], t2y = tr[7], t2z = tr[8];
        const __m256d vt0z = _mm256_set1_pd(t0z), vt1z = _mm256_set1_pd(t1z), vt2z = _mm256_set1_pd(t2z);
        const __m256d vt0y = _mm256_set1_pd(t0y), vt1y = _mm256_set1_pd(t1y), vt2y = _mm256_set1_pd(t2y);

        int64_t s = 0;
        if (needed_flat) {
            for (; s + 4 <= ns; s += 4) {
                const __m256d vw0 = _mm256_loadu_pd(w0_arr + s);
                const __m256d vw1 = _mm256_loadu_pd(w1_arr + s);
                const __m256d vw2 = _mm256_loadu_pd(w2_arr + s);
                const __m256d pz = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(vw0, vt0z), _mm256_mul_pd(vw1, vt1z)), _mm256_mul_pd(vw2, vt2z));
                const __m256d fz = _mm256_mul_pd(_mm256_sub_pd(pz, voz), vinv);
                const __m256d okz = _mm256_and_pd(_mm256_cmp_pd(fz, vzero, _CMP_GE_OQ), _mm256_cmp_pd(fz, vng, _CMP_LT_OQ));
                if (!_mm256_movemask_pd(okz)) continue;
                const __m256d py = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(vw0, vt0y), _mm256_mul_pd(vw1, vt1y)), _mm256_mul_pd(vw2, vt2y));
                const __m256d fy = _mm256_mul_pd(_mm256_sub_pd(py, voy), vinv);
                const __m256d ok = _mm256_and_pd(okz, _mm256_and_pd(_mm256_cmp_pd(fy, vzero, _CMP_GE_OQ), _mm256_cmp_pd(fy, vng, _CMP_LT_OQ)));
                uint32_t om = static_cast<uint32_t>(_mm256_movemask_pd(ok));
                if (!om) continue;
                alignas(16) int32_t fiv[4], uiv[4];
                alignas(32) double pzv[4], pyv[4];
                _mm_store_si128(reinterpret_cast<__m128i*>(fiv), _mm256_cvttpd_epi32(fz));
                _mm_store_si128(reinterpret_cast<__m128i*>(uiv), _mm256_cvttpd_epi32(fy));
                _mm256_store_pd(pzv, pz);
                _mm256_store_pd(pyv, py);
                while (om) {
                    unsigned long lane = 0;
                    _BitScanForward(&lane, om);
                    om &= om - 1u;
                    const int64_t flat = static_cast<int64_t>(fiv[lane]) * n_grid + uiv[lane];
                    if (!needed_flat[flat]) continue;
                    const int64_t si = s + static_cast<int64_t>(lane);
                    const double px = (w0_arr[si] * t0x + w1_arr[si] * t1x) + w2_arr[si] * t2x;
                    if (!all_in) {
                        if (px < lo0 || px > hi0 || pyv[lane] < lo1 || pyv[lane] > hi1 || pzv[lane] < lo2 || pzv[lane] > hi2) continue;
                    }
                    const double x = px * outboard;
                    if (x > depth_flat[flat]) {
                        const double dz = pzv[lane] - cz;
                        const double dy = pyv[lane] - cy;
                        if (!((dz * dz + dy * dy < r2) && (x < face))) {
                            depth_flat[flat] = x;
                        }
                    }
                }
            }
        } else {
            const __m256d vt0x = _mm256_set1_pd(t0x), vt1x = _mm256_set1_pd(t1x), vt2x = _mm256_set1_pd(t2x);
            for (; s + 4 <= ns; s += 4) {
                const __m256d vw0 = _mm256_loadu_pd(w0_arr + s);
                const __m256d vw1 = _mm256_loadu_pd(w1_arr + s);
                const __m256d vw2 = _mm256_loadu_pd(w2_arr + s);
                const __m256d px = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(vw0, vt0x), _mm256_mul_pd(vw1, vt1x)), _mm256_mul_pd(vw2, vt2x));
                const __m256d py = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(vw0, vt0y), _mm256_mul_pd(vw1, vt1y)), _mm256_mul_pd(vw2, vt2y));
                const __m256d pz = _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(vw0, vt0z), _mm256_mul_pd(vw1, vt1z)), _mm256_mul_pd(vw2, vt2z));
                alignas(32) double pxv[4], pyv[4], pzv[4];
                _mm256_store_pd(pxv, px);
                _mm256_store_pd(pyv, py);
                _mm256_store_pd(pzv, pz);
                const __m256d fz = _mm256_mul_pd(_mm256_sub_pd(pz, voz), vinv);
                const __m256d fy = _mm256_mul_pd(_mm256_sub_pd(py, voy), vinv);
                const __m256d ok = _mm256_and_pd(
                    _mm256_and_pd(_mm256_cmp_pd(fz, vzero, _CMP_GE_OQ), _mm256_cmp_pd(fz, vng, _CMP_LT_OQ)),
                    _mm256_and_pd(_mm256_cmp_pd(fy, vzero, _CMP_GE_OQ), _mm256_cmp_pd(fy, vng, _CMP_LT_OQ))
                );
                const uint32_t om = static_cast<uint32_t>(_mm256_movemask_pd(ok));
                alignas(16) int32_t fiv[4], uiv[4];
                _mm_store_si128(reinterpret_cast<__m128i*>(fiv), _mm256_cvttpd_epi32(fz));
                _mm_store_si128(reinterpret_cast<__m128i*>(uiv), _mm256_cvttpd_epi32(fy));
                for (int lane = 0; lane < 4; ++lane) {
                    if (!all_in) {
                        if (pxv[lane] < lo0 || pxv[lane] > hi0 || pyv[lane] < lo1 || pyv[lane] > hi1 || pzv[lane] < lo2 || pzv[lane] > hi2) continue;
                    }
                    ++cnt;
                    if (!(om & (1u << lane))) continue;
                    const int64_t flat = static_cast<int64_t>(fiv[lane]) * n_grid + uiv[lane];
                    const double x = pxv[lane] * outboard;
                    if (x > depth_flat[flat]) {
                        const double dz = pzv[lane] - cz;
                        const double dy = pyv[lane] - cy;
                        if (!((dz * dz + dy * dy < r2) && (x < face))) {
                            depth_flat[flat] = x;
                        }
                    }
                }
            }
        }
        for (; s < ns; ++s) {
            const double w0 = w0_arr[s], w1 = w1_arr[s], w2 = w2_arr[s];
            const double pz = (w0 * t0z + w1 * t1z) + w2 * t2z;
            const double py = (w0 * t0y + w1 * t1y) + w2 * t2y;
            if (needed_flat) {
                const double fz = (pz - oz) * inv_cell;
                if (!(fz >= 0.0 && fz < ng_d)) continue;
                const double fy = (py - oy) * inv_cell;
                if (!(fy >= 0.0 && fy < ng_d)) continue;
                const int64_t flat = static_cast<int64_t>(static_cast<int32_t>(fz)) * n_grid + static_cast<int32_t>(fy);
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
                const double fz = (pz - oz) * inv_cell;
                if (!(fz >= 0.0 && fz < ng_d)) continue;
                const double fy = (py - oy) * inv_cell;
                if (!(fy >= 0.0 && fy < ng_d)) continue;
                const int64_t flat = static_cast<int64_t>(static_cast<int32_t>(fz)) * n_grid + static_cast<int32_t>(fy);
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

int32_t voxelize_wheel_tris_avx2(
    const double* tri,
    int64_t n_tri,
    double h,
    double lo0,
    double lo1,
    double lo2,
    int64_t d0,
    int64_t d1,
    int64_t d2,
    int64_t b2,
    int64_t bs0,
    uint64_t* bricks
) {
    const double d0_d = static_cast<double>(d0);
    const double d1_d = static_cast<double>(d1);
    const double d2_d = static_cast<double>(d2);
    const int64_t grid_n = d0 * d1 * d2;
    const __m256d vlo0 = _mm256_set1_pd(lo0);
    const __m256d vlo1 = _mm256_set1_pd(lo1);
    const __m256d vlo2 = _mm256_set1_pd(lo2);
    const __m256d vh = _mm256_set1_pd(h);
    const __m256d vzero = _mm256_setzero_pd();
    const __m256d vd0 = _mm256_set1_pd(d0_d);
    const __m256d vd1 = _mm256_set1_pd(d1_d);
    const __m256d vd2 = _mm256_set1_pd(d2_d);

    alignas(32) double fv_stack[260];
    double* fv_heap = nullptr;
    int32_t fv_cap = 260;

    for (int64_t t = 0; t < n_tri; ++t) {
        const double* a = tri + t * 9;
        const double* b = a + 3;
        const double* c = a + 6;
        const double ba0 = b[0] - a[0], ba1 = b[1] - a[1], ba2 = b[2] - a[2];
        const double cb0 = c[0] - b[0], cb1 = c[1] - b[1], cb2 = c[2] - b[2];
        const double ca0 = c[0] - a[0], ca1 = c[1] - a[1], ca2 = c[2] - a[2];
        const double l_ba = std::sqrt(ba0 * ba0 + ba1 * ba1 + ba2 * ba2);
        const double l_cb = std::sqrt(cb0 * cb0 + cb1 * cb1 + cb2 * cb2);
        const double l_ca = std::sqrt(ca0 * ca0 + ca1 * ca1 + ca2 * ca2);
        const double longest = std::max(std::max(l_ba, l_cb), l_ca);
        const double raw_steps = longest / (0.5 * h);
        if (!std::isfinite(raw_steps) || raw_steps > 16384.0) {
            std::free(fv_heap);
            return -2;
        }
        const int32_t steps = std::max<int32_t>(1, static_cast<int32_t>(std::ceil(raw_steps)));
        const double steps_d = static_cast<double>(steps);
        double* fv_arr = fv_stack;
        if (steps + 4 > fv_cap) {
            double* nf = static_cast<double*>(std::realloc(fv_heap, static_cast<size_t>(steps + 4) * sizeof(double)));
            if (!nf) {
                std::free(fv_heap);
                return -1;
            }
            fv_heap = nf;
            fv_cap = steps + 4;
        }
        if (steps + 4 > 260) fv_arr = fv_heap;
        for (int32_t jj = 0; jj <= steps; ++jj) {
            fv_arr[jj] = static_cast<double>(jj) / steps_d;
        }

        const __m256d vca0 = _mm256_set1_pd(ca0);
        const __m256d vca1 = _mm256_set1_pd(ca1);
        const __m256d vca2 = _mm256_set1_pd(ca2);

        for (int32_t ii = 0; ii <= steps; ++ii) {
            const double fu = fv_arr[ii];
            const double bx0 = fu * ba0 + a[0];
            const double by0 = fu * ba1 + a[1];
            const double bz0 = fu * ba2 + a[2];
            const int32_t lim = steps - ii;
            int32_t jj = 0;
            if (lim >= 3) {
                const __m256d vbx0 = _mm256_set1_pd(bx0);
                const __m256d vby0 = _mm256_set1_pd(by0);
                const __m256d vbz0 = _mm256_set1_pd(bz0);
                for (; jj + 4 <= lim + 1; jj += 4) {
                    const __m256d vfv = _mm256_loadu_pd(fv_arr + jj);
                    const __m256d u0 = _mm256_div_pd(_mm256_sub_pd(_mm256_add_pd(vbx0, _mm256_mul_pd(vfv, vca0)), vlo0), vh);
                    const __m256d u1 = _mm256_div_pd(_mm256_sub_pd(_mm256_add_pd(vby0, _mm256_mul_pd(vfv, vca1)), vlo1), vh);
                    const __m256d u2 = _mm256_div_pd(_mm256_sub_pd(_mm256_add_pd(vbz0, _mm256_mul_pd(vfv, vca2)), vlo2), vh);
                    const __m256d ok = _mm256_and_pd(
                        _mm256_and_pd(_mm256_cmp_pd(u0, vzero, _CMP_GE_OQ), _mm256_cmp_pd(u0, vd0, _CMP_LT_OQ)),
                        _mm256_and_pd(
                            _mm256_and_pd(_mm256_cmp_pd(u1, vzero, _CMP_GE_OQ), _mm256_cmp_pd(u1, vd1, _CMP_LT_OQ)),
                            _mm256_and_pd(_mm256_cmp_pd(u2, vzero, _CMP_GE_OQ), _mm256_cmp_pd(u2, vd2, _CMP_LT_OQ))
                        )
                    );
                    const int om = _mm256_movemask_pd(ok);
                    if (om == 0xF) {
                        alignas(16) int32_t k0v[4], k1v[4], k2v[4];
                        _mm_store_si128(reinterpret_cast<__m128i*>(k0v), _mm256_cvttpd_epi32(u0));
                        _mm_store_si128(reinterpret_cast<__m128i*>(k1v), _mm256_cvttpd_epi32(u1));
                        _mm_store_si128(reinterpret_cast<__m128i*>(k2v), _mm256_cvttpd_epi32(u2));
                        for (int l = 0; l < 4; ++l) {
                            const int64_t k0 = k0v[l], k1 = k1v[l], k2 = k2v[l];
                            const int64_t bidx = (k0 >> 2) * bs0 + (k1 >> 2) * b2 + (k2 >> 2);
                            const int bit = static_cast<int>(((k0 & 3) << 4) | ((k1 & 3) << 2) | (k2 & 3));
                            bricks[bidx] |= (1ULL << bit);
                        }
                    } else {
                        alignas(32) double u0v[4], u1v[4], u2v[4];
                        _mm256_store_pd(u0v, u0);
                        _mm256_store_pd(u1v, u1);
                        _mm256_store_pd(u2v, u2);
                        for (int l = 0; l < 4; ++l) {
                            if (om & (1 << l)) {
                                const int64_t k0 = static_cast<int64_t>(u0v[l]);
                                const int64_t k1 = static_cast<int64_t>(u1v[l]);
                                const int64_t k2 = static_cast<int64_t>(u2v[l]);
                                const int64_t bidx = (k0 >> 2) * bs0 + (k1 >> 2) * b2 + (k2 >> 2);
                                const int bit = static_cast<int>(((k0 & 3) << 4) | ((k1 & 3) << 2) | (k2 & 3));
                                bricks[bidx] |= (1ULL << bit);
                            } else {
                                const int64_t k0 = static_cast<int64_t>(std::floor(u0v[l]));
                                const int64_t k1 = static_cast<int64_t>(std::floor(u1v[l]));
                                const int64_t k2 = static_cast<int64_t>(std::floor(u2v[l]));
                                const int64_t cell = (k0 * d1 + k1) * d2 + k2;
                                if (cell >= 0 && cell < grid_n) {
                                    const int64_t c0 = cell / (d1 * d2);
                                    const int64_t rem = cell - c0 * (d1 * d2);
                                    const int64_t c1 = rem / d2;
                                    const int64_t c2 = rem - c1 * d2;
                                    const int64_t bidx = (c0 >> 2) * bs0 + (c1 >> 2) * b2 + (c2 >> 2);
                                    const int bit = static_cast<int>(((c0 & 3) << 4) | ((c1 & 3) << 2) | (c2 & 3));
                                    bricks[bidx] |= (1ULL << bit);
                                }
                            }
                        }
                    }
                }
            }
            for (; jj <= lim; ++jj) {
                const double fv = fv_arr[jj];
                const double u0 = (bx0 + fv * ca0 - lo0) / h;
                const double u1 = (by0 + fv * ca1 - lo1) / h;
                const double u2 = (bz0 + fv * ca2 - lo2) / h;
                if (u0 >= 0.0 && u0 < d0_d && u1 >= 0.0 && u1 < d1_d && u2 >= 0.0 && u2 < d2_d) {
                    const int64_t k0 = static_cast<int64_t>(u0);
                    const int64_t k1 = static_cast<int64_t>(u1);
                    const int64_t k2 = static_cast<int64_t>(u2);
                    const int64_t bidx = (k0 >> 2) * bs0 + (k1 >> 2) * b2 + (k2 >> 2);
                    const int bit = static_cast<int>(((k0 & 3) << 4) | ((k1 & 3) << 2) | (k2 & 3));
                    bricks[bidx] |= (1ULL << bit);
                } else {
                    const int64_t k0 = static_cast<int64_t>(std::floor(u0));
                    const int64_t k1 = static_cast<int64_t>(std::floor(u1));
                    const int64_t k2 = static_cast<int64_t>(std::floor(u2));
                    const int64_t cell = (k0 * d1 + k1) * d2 + k2;
                    if (cell >= 0 && cell < grid_n) {
                        const int64_t c0 = cell / (d1 * d2);
                        const int64_t rem = cell - c0 * (d1 * d2);
                        const int64_t c1 = rem / d2;
                        const int64_t c2 = rem - c1 * d2;
                        const int64_t bidx = (c0 >> 2) * bs0 + (c1 >> 2) * b2 + (c2 >> 2);
                        const int bit = static_cast<int>(((c0 & 3) << 4) | ((c1 & 3) << 2) | (c2 & 3));
                        bricks[bidx] |= (1ULL << bit);
                    }
                }
            }
        }
    }
    std::free(fv_heap);
    return 0;
}

}  // namespace dsff_wheels

#endif
