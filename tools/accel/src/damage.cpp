#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>

#if defined(_MSC_VER) && defined(_M_X64)
#include <intrin.h>
namespace dsff_damage {
void leaf_d2_avx2(
    double qx,
    double qy,
    double qz,
    const double* px,
    const double* py,
    const double* pz,
    int64_t n,
    double* out_d2
);
}  // namespace dsff_damage
#endif

#if defined(__SSE2__) || defined(_M_X64) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

// Exact bit-for-bit native accelerators for damage/ (core.Grid.nearest_arrays,
// uv.Uv1Field._lookup_group, plan.DamagePlan._votes).
// Compiled under strict IEEE-754 semantics (/fp:precise or -fno-fast-math -ffp-contract=off).

namespace {

inline bool cpu_has_avx2_dmg() {
#if defined(_MSC_VER) && defined(_M_X64)
    static const bool detected = []() -> bool {
        int regs[4] = {0, 0, 0, 0};
        __cpuid(regs, 0);
        if (regs[0] < 7) return false;
        __cpuid(regs, 1);
        const bool osxsave = (regs[2] & (1 << 27)) != 0;
        const bool avx = (regs[2] & (1 << 28)) != 0;
        if (!osxsave || !avx) return false;
        const uint64_t xcr0 = _xgetbv(0);
        if ((xcr0 & 0x6ULL) != 0x6ULL) return false;
        __cpuidex(regs, 7, 0);
        return (regs[1] & (1 << 5)) != 0;
    }();
    return detected;
#else
    return false;
#endif
}

// Exact Dekker error-free square for |a| in [0, 2]: a*a = p + err (no FMA required).
inline void two_sq(double a, double& p, double& err) {
    p = a * a;
    const double c = 134217729.0 * a;
    const double hi = c - (c - a);
    const double lo = a - hi;
    err = ((hi * hi - p) + 2.0 * hi * lo) + lo * lo;
}

// Correctly-rounded 3D Euclidean distance matching Python math.dist bit-for-bit
// via power-of-2 frexp/ldexp scaling + Dekker compensated sum + compensated sqrt.
inline double math_dist3(double ax, double ay, double az, double bx, double by, double bz) {
    const double dx = std::fabs(ax - bx);
    const double dy = std::fabs(ay - by);
    const double dz = std::fabs(az - bz);
    if (!std::isfinite(dx) || !std::isfinite(dy) || !std::isfinite(dz)) {
        if (std::isinf(dx) || std::isinf(dy) || std::isinf(dz)) return HUGE_VAL;
        return std::numeric_limits<double>::quiet_NaN();
    }
    const double m = std::max(dx, std::max(dy, dz));
    if (!(m > 0.0)) return m;
    int max_e = 0;
    (void)std::frexp(m, &max_e);
    const double scale = std::ldexp(1.0, -max_e);
    const double xs[3] = {dx * scale, dy * scale, dz * scale};
    double csum = 0.0;
    double lo = 0.0;
    for (int i = 0; i < 3; ++i) {
        double p, e;
        two_sq(xs[i], p, e);
        const double s = csum + p;
        const double v = s - csum;
        lo += (csum - (s - v)) + (p - v) + e;
        csum = s;
    }
    const double h = std::sqrt(csum);
    double hp, he;
    two_sq(h, hp, he);
    const double rem = (csum - hp) + (lo - he);
    return std::ldexp(h + rem / (2.0 * h), max_e);
}

inline uint16_t dmg_f64_to_f16_bits(double v) {
    uint64_t bits;
    std::memcpy(&bits, &v, sizeof(bits));
    const uint16_t sign = static_cast<uint16_t>((bits >> 48) & 0x8000U);
    const uint64_t exp_raw = (bits >> 52) & 0x7FFULL;
    const uint64_t sig = bits & 0x000FFFFFFFFFFFFFULL;
    if (exp_raw == 0x7FFULL) {
        if (sig == 0) return static_cast<uint16_t>(sign | 0x7C00U);
        return static_cast<uint16_t>(sign | 0x7E00U | static_cast<uint16_t>(sig >> 42));
    }
    const int32_t exp = static_cast<int32_t>(exp_raw) - 1023;
    if (exp > 15) return static_cast<uint16_t>(sign | 0x7C00U);
    if (exp >= -14) {
        uint64_t h_exp = static_cast<uint64_t>(exp + 15);
        uint64_t h_sig = sig >> 42;
        const uint64_t rem = sig & ((1ULL << 42) - 1ULL);
        constexpr uint64_t half_ulp = 1ULL << 41;
        if (rem > half_ulp || (rem == half_ulp && (h_sig & 1ULL))) {
            ++h_sig;
            if (h_sig == 1024ULL) {
                h_sig = 0;
                ++h_exp;
                if (h_exp >= 31ULL) return static_cast<uint16_t>(sign | 0x7C00U);
            }
        }
        return static_cast<uint16_t>(sign | (h_exp << 10) | h_sig);
    }
    if (exp >= -25) {
        const uint64_t full_sig = sig | 0x0010000000000000ULL;
        const int shift = 28 - exp;
        uint64_t h_sig = full_sig >> shift;
        const uint64_t half_ulp = 1ULL << (shift - 1);
        const uint64_t rem = full_sig & ((1ULL << shift) - 1ULL);
        if (rem > half_ulp || (rem == half_ulp && (h_sig & 1ULL))) ++h_sig;
        return static_cast<uint16_t>(sign | h_sig);
    }
    return sign;
}

inline void dmg_write_le16(uint8_t* dst, uint16_t v) {
    dst[0] = static_cast<uint8_t>(v & 0xFFU);
    dst[1] = static_cast<uint8_t>((v >> 8) & 0xFFU);
}

struct DmgNormalTables {
    double sn_sin[256];
    double sn_cos[256];
    uint8_t same_d0[256];
    uint8_t same_d1[3][256];  // 0: sin(a0)<0, 1: sin(a0)==0, 2: sin(a0)>0

    DmgNormalTables() {
        static constexpr double PI = 3.141592653589793238462643383279502884;
        static constexpr double TWO_PI = 2.0 * PI;
        auto py_mod_2pi = [](double x) -> double {
            double r = std::fmod(x, TWO_PI);
            if (r < 0.0) r += TWO_PI;
            if (r >= TWO_PI) r = 0.0;
            return r;
        };
        for (int b = 0; b < 256; ++b) {
            const double ang = (static_cast<double>(b) / 255.0) * TWO_PI - PI;
            sn_sin[b] = std::sin(ang);
            sn_cos[b] = std::cos(ang);
            const double ny_c = (sn_cos[b] < -1.0) ? -1.0 : ((sn_cos[b] > 1.0) ? 1.0 : sn_cos[b]);
            const double dp = py_mod_2pi((std::acos(ny_c) - ang) + PI) - PI;
            double r0 = std::nearbyint(((dp + PI) / TWO_PI) * 255.0);
            if (r0 < 0.0) r0 = 0.0;
            else if (r0 > 255.0) r0 = 255.0;
            same_d0[b] = static_cast<uint8_t>(r0);
        }
        const double signs[3] = {-1.0, 0.0, 1.0};
        for (int s = 0; s < 3; ++s) {
            for (int b1 = 0; b1 < 256; ++b1) {
                const double a1 = (static_cast<double>(b1) / 255.0) * TWO_PI - PI;
                const double vnx = signs[s] * sn_sin[b1];
                const double vnz = signs[s] * sn_cos[b1];
                const double da = py_mod_2pi((std::atan2(vnx, vnz) - a1) + PI) - PI;
                double r1 = std::nearbyint(((da + PI) / TWO_PI) * 255.0);
                if (r1 < 0.0) r1 = 0.0;
                else if (r1 > 255.0) r1 = 255.0;
                same_d1[s][b1] = static_cast<uint8_t>(r1);
            }
        }
    }
};

static const DmgNormalTables& dmg_normal_tables() {
    static const DmgNormalTables tbl;
    return tbl;
}

inline double closest_on_tri(
    double px, double py, double pz,
    double ax, double ay, double az,
    double bx, double by, double bz,
    double cx, double cy, double cz,
    double abx, double aby, double abz,
    double acx, double acy, double acz,
    double& b0, double& b1, double& b2
) {
    const double apx = px - ax, apy = py - ay, apz = pz - az;
    const double d1 = abx * apx + aby * apy + abz * apz;
    const double d2 = acx * apx + acy * apy + acz * apz;
    if (d1 <= 0.0 && d2 <= 0.0) {
        b0 = 1.0;
        b1 = 0.0;
        b2 = 0.0;
    } else {
        const double bpx = px - bx, bpy = py - by, bpz = pz - bz;
        const double d3 = abx * bpx + aby * bpy + abz * bpz;
        const double d4 = acx * bpx + acy * bpy + acz * bpz;
        const double cpx = px - cx, cpy = py - cy, cpz = pz - cz;
        const double d5 = abx * cpx + aby * cpy + abz * cpz;
        const double d6 = acx * cpx + acy * cpy + acz * cpz;
        if (d3 >= 0.0 && d4 <= d3) {
            b0 = 0.0;
            b1 = 1.0;
            b2 = 0.0;
        } else if (d6 >= 0.0 && d5 <= d6) {
            b0 = 0.0;
            b1 = 0.0;
            b2 = 1.0;
        } else {
            const double vc = d1 * d4 - d3 * d2;
            const double vb = d5 * d2 - d1 * d6;
            const double va = d3 * d6 - d5 * d4;
            if (vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0) {
                const double t = (d1 != d3) ? (d1 / (d1 - d3)) : 0.0;
                b0 = 1.0 - t;
                b1 = t;
                b2 = 0.0;
            } else if (vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0) {
                const double t = (d2 != d6) ? (d2 / (d2 - d6)) : 0.0;
                b0 = 1.0 - t;
                b1 = 0.0;
                b2 = t;
            } else {
                const double e = d4 - d3;
                const double f = d5 - d6;
                if (va <= 0.0 && e >= 0.0 && f >= 0.0) {
                    const double ef = e + f;
                    const double t = (ef != 0.0) ? (e / ef) : 0.0;
                    b0 = 0.0;
                    b1 = 1.0 - t;
                    b2 = t;
                } else {
                    const double denom = va + vb + vc;
                    const double v = (denom != 0.0) ? (vb / denom) : 0.0;
                    const double w = (denom != 0.0) ? (vc / denom) : 0.0;
                    b0 = (1.0 - v) - w;
                    b1 = v;
                    b2 = w;
                }
            }
        }
    }
    const double dx = px - ((b0 * ax + b1 * bx) + b2 * cx);
    const double dy = py - ((b0 * ay + b1 * by) + b2 * cy);
    const double dz = pz - ((b0 * az + b1 * bz) + b2 * cz);
    return (dx * dx + dy * dy) + dz * dz;
}

inline double neumaier3(double a, double b, double c) {
    double total = a;
    double comp = 0.0;
    double t = total + b;
    comp += (std::fabs(total) >= std::fabs(b)) ? ((total - t) + b) : ((b - t) + total);
    total = t;
    t = total + c;
    comp += (std::fabs(total) >= std::fabs(c)) ? ((total - t) + c) : ((c - t) + total);
    total = t;
    return (comp != 0.0 && std::isfinite(comp)) ? (total + comp) : total;
}

struct DistIdx {
    double d;
    int64_t idx;
};

inline bool dist_idx_less(const DistIdx& a, const DistIdx& b) {
    return (a.d < b.d) || (a.d == b.d && a.idx < b.idx);
}

// Keep top `cap` entries sorted by (d, idx) in `top[0..len)`.
// If an entry is rejected (or evicted), track the smallest rejected distance in `min_rej`.
inline void topk_insert(DistIdx* top, int32_t& len, int32_t cap, double d, int64_t idx, double& min_rej) {
    if (len < cap) {
        int32_t pos = len++;
        while (pos > 0 && (d < top[pos - 1].d || (d == top[pos - 1].d && idx < top[pos - 1].idx))) {
            top[pos] = top[pos - 1];
            --pos;
        }
        top[pos] = {d, idx};
        return;
    }
    const DistIdx& last = top[cap - 1];
    if (d > last.d || (d == last.d && idx >= last.idx)) {
        if (d < min_rej) min_rej = d;
        return;
    }
    if (last.d < min_rej) min_rej = last.d;
    int32_t pos = cap - 1;
    while (pos > 0 && (d < top[pos - 1].d || (d == top[pos - 1].d && idx < top[pos - 1].idx))) {
        top[pos] = top[pos - 1];
        --pos;
    }
    top[pos] = {d, idx};
}

inline int64_t lookup_code_bsearch(const int64_t* codes, int64_t n_cells, int64_t target) {
    int64_t lo = 0, hi = n_cells;
    while (lo < hi) {
        const int64_t mid = lo + ((hi - lo) >> 1);
        if (codes[mid] < target) lo = mid + 1;
        else hi = mid;
    }
    return (lo < n_cells && codes[lo] == target) ? lo : -1;
}

struct GridBvhNode {
    double x0[2], x1[2];
    double y0[2], y1[2];
    double z0[2], z1[2];
    int32_t child[2];  // >= 0: internal; < 0: leaf (~child)
};

struct GridBvhLeaf {
    int32_t start;
    int32_t count;
};

struct GridBvh {
    GridBvhNode* nodes = nullptr;
    GridBvhLeaf* leaves = nullptr;
    double* px = nullptr;
    double* py = nullptr;
    double* pz = nullptr;
    int64_t* idx = nullptr;
    int32_t root = -1;
    bool all_finite = false;

    void destroy() {
        std::free(nodes);
        std::free(leaves);
        std::free(px);
        std::free(py);
        std::free(pz);
        std::free(idx);
        nodes = nullptr;
        leaves = nullptr;
        px = py = pz = nullptr;
        idx = nullptr;
        root = -1;
        all_finite = false;
    }

    bool build(const double* pts, int64_t n_pts) {
        if (n_pts <= 64 || n_pts > INT32_MAX) return true;
        for (int64_t i = 0; i < n_pts * 3; ++i) {
            if (!std::isfinite(pts[i])) return true;  // keep grid fallback for non-finite point sets
        }
        int32_t* perm = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(int32_t)));
        if (!perm) return false;
        for (int64_t i = 0; i < n_pts; ++i) perm[i] = static_cast<int32_t>(i);

        PodBuf<GridBvhNode> nbuf;
        PodBuf<GridBvhLeaf> lbuf;
        px = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
        py = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
        pz = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
        idx = static_cast<int64_t*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(int64_t)));
        if (!px || !py || !pz || !idx) {
            std::free(perm);
            nbuf.destroy();
            lbuf.destroy();
            destroy();
            return false;
        }
        int64_t out_pos = 0;

        struct Task {
            int32_t start, count, parent, slot;
        };
        PodBuf<Task> stk;
        if (!stk.push({0, static_cast<int32_t>(n_pts), -1, 0})) {
            std::free(perm);
            stk.destroy();
            nbuf.destroy();
            lbuf.destroy();
            destroy();
            return false;
        }

        constexpr int32_t LEAF_MAX = 16;
        while (stk.len > 0) {
            const Task t = stk.data[--stk.len];
            double x0 = HUGE_VAL, x1 = -HUGE_VAL;
            double y0 = HUGE_VAL, y1 = -HUGE_VAL;
            double z0 = HUGE_VAL, z1 = -HUGE_VAL;
            for (int32_t i = t.start; i < t.start + t.count; ++i) {
                const double* p = pts + static_cast<int64_t>(perm[i]) * 3;
                if (p[0] < x0) x0 = p[0];
                if (p[0] > x1) x1 = p[0];
                if (p[1] < y0) y0 = p[1];
                if (p[1] > y1) y1 = p[1];
                if (p[2] < z0) z0 = p[2];
                if (p[2] > z1) z1 = p[2];
            }
            if (t.parent >= 0) {
                GridBvhNode& pn = nbuf.data[t.parent];
                pn.x0[t.slot] = x0; pn.x1[t.slot] = x1;
                pn.y0[t.slot] = y0; pn.y1[t.slot] = y1;
                pn.z0[t.slot] = z0; pn.z1[t.slot] = z1;
            }
            if (t.count <= LEAF_MAX) {
                const int32_t lid = static_cast<int32_t>(lbuf.len);
                const int32_t lstart = static_cast<int32_t>(out_pos);
                for (int32_t i = t.start; i < t.start + t.count; ++i) {
                    const int32_t pi = perm[i];
                    px[out_pos] = pts[static_cast<int64_t>(pi) * 3 + 0];
                    py[out_pos] = pts[static_cast<int64_t>(pi) * 3 + 1];
                    pz[out_pos] = pts[static_cast<int64_t>(pi) * 3 + 2];
                    idx[out_pos] = pi;
                    ++out_pos;
                }
                if (!lbuf.push({lstart, t.count})) {
                    std::free(perm);
                    stk.destroy();
                    nbuf.destroy();
                    lbuf.destroy();
                    destroy();
                    return false;
                }
                if (t.parent < 0) root = ~lid;
                else nbuf.data[t.parent].child[t.slot] = ~lid;
                continue;
            }
            const double ex = x1 - x0, ey = y1 - y0, ez = z1 - z0;
            const int axis = (ex >= ey && ex >= ez) ? 0 : ((ey >= ez) ? 1 : 2);
            const int32_t mid = t.start + (t.count >> 1);
            std::nth_element(perm + t.start, perm + mid, perm + t.start + t.count, [pts, axis](int32_t a, int32_t b) {
                return pts[static_cast<int64_t>(a) * 3 + axis] < pts[static_cast<int64_t>(b) * 3 + axis];
            });
            const int32_t nid = static_cast<int32_t>(nbuf.len);
            GridBvhNode nd{};
            nd.child[0] = -1;
            nd.child[1] = -1;
            if (!nbuf.push(nd)) {
                std::free(perm);
                stk.destroy();
                nbuf.destroy();
                lbuf.destroy();
                destroy();
                return false;
            }
            if (t.parent < 0) root = nid;
            else nbuf.data[t.parent].child[t.slot] = nid;
            if (!stk.push({mid, t.start + t.count - mid, nid, 1}) ||
                !stk.push({t.start, mid - t.start, nid, 0})) {
                std::free(perm);
                stk.destroy();
                nbuf.destroy();
                lbuf.destroy();
                destroy();
                return false;
            }
        }
        std::free(perm);
        stk.destroy();
        nodes = nbuf.release();
        leaves = lbuf.release();
        all_finite = true;
        return true;
    }
};

struct GridView {
    const double* pts;
    const double* pts_ord;  // optional (n_pts * 3) reordered by corder for sequential L1 loads
    const double* pts_x;    // optional SoA (n_pts)
    const double* pts_y;
    const double* pts_z;
    const double* pts_ord_x;  // optional SoA reordered by corder
    const double* pts_ord_y;
    const double* pts_ord_z;
    int64_t n_pts;
    double cell;
    int64_t lo0, lo1, lo2;
    int64_t s0, s1, s2;
    const int64_t* ckeys_s;
    const int64_t* codes_s;
    const int64_t* cstart_s;
    const int64_t* ccount_s;
    int64_t n_cells;
    const int64_t* corder;
    const int32_t* dense;
    const GridBvh* bvh;
};

struct GridHandle {
    double* pts;
    double* pts_ord;
    double* pts_x;
    double* pts_y;
    double* pts_z;
    double* pts_ord_x;
    double* pts_ord_y;
    double* pts_ord_z;
    int64_t* ckeys_s;
    int64_t* codes_s;
    int64_t* cstart_s;
    int64_t* ccount_s;
    int64_t* corder;
    int32_t* dense;
    GridBvh bvh;
    GridView view;
};

static int32_t* build_dense_table(
    int64_t n_pts,
    int64_t s0,
    int64_t s1,
    int64_t s2,
    const int64_t* codes_s,
    int64_t n_cells
) {
    constexpr int64_t MAX_DENSE = 2000000;
    if (!(n_pts > 256 && s0 > 0 && s1 > 0 && s2 > 0 && s0 <= MAX_DENSE / s1 && s0 * s1 <= MAX_DENSE / s2)) {
        return nullptr;
    }
    const int64_t dense_n = s0 * s1 * s2;
    int32_t* dense = static_cast<int32_t*>(std::malloc(static_cast<size_t>(dense_n) * sizeof(int32_t)));
    if (!dense) return nullptr;
    std::memset(dense, 0xFF, static_cast<size_t>(dense_n) * sizeof(int32_t));
    for (int64_t ci = 0; ci < n_cells; ++ci) {
        const int64_t code = codes_s[ci];
        if (code >= 0 && code < dense_n) dense[code] = static_cast<int32_t>(ci);
    }
    return dense;
}

// Single-query exact k-nearest using squared-distance top-k during scanning (sqrt only at shell stop & finalization).
// Returns: 0 = ok (top[0..want) populated with sqrt distances & sorted by (d, idx)), 1 = slow/ambiguous, -1 = OOM.
static inline int32_t grid_nearest_one(
    const GridView& g,
    double qx,
    double qy,
    double qz,
    int32_t want,
    int32_t cap,
    double slack,
    double inv_cell,
    double two_slack,
    int64_t hi0,
    int64_t hi1,
    int64_t hi2,
    PodBuf<int64_t>& cell_ring,
    PodBuf<int32_t>& far_order,
    DistIdx* top,
    bool check_cell_boundary = true
) {
    if (!(std::isfinite(qx) && std::isfinite(qy) && std::isfinite(qz))) {
        return 1;
    }
    const int64_t n_pts = g.n_pts;
    const double cell = g.cell;
    const double* pts = g.pts;
    const double* pts_ord = g.pts_ord;
    const int64_t lo0 = g.lo0, lo1 = g.lo1, lo2 = g.lo2;
    const int64_t s1 = g.s1, s2 = g.s2;
    const int64_t* ckeys_s = g.ckeys_s;
    const int64_t* codes_s = g.codes_s;
    const int64_t* cstart_s = g.cstart_s;
    const int64_t* ccount_s = g.ccount_s;
    const int64_t n_cells = g.n_cells;
    const int64_t* corder = g.corder;
    const int32_t* dense = g.dense;

    int32_t len = 0;
    double min_rej_d2 = HUGE_VAL;
    bool bad = false;

    if (g.bvh != nullptr && g.bvh->all_finite) {
        const GridBvh& bvh = *g.bvh;
        const bool use_avx2 = cpu_has_avx2_dmg();
        double prune_d2 = HUGE_VAL;
        double tracked_kth_d2 = HUGE_VAL;

        auto update_prune = [&]() {
            if (len >= want && top[want - 1].d < tracked_kth_d2) {
                tracked_kth_d2 = top[want - 1].d;
                const double lim = std::sqrt(tracked_kth_d2) + 4.0 * slack;
                prune_d2 = lim * lim;
                if (len == cap && top[cap - 1].d > prune_d2) {
                    prune_d2 = top[cap - 1].d + 1e-12;
                }
            }
        };

        int32_t st_node[128];
        double st_d2[128];
        int sp = 0;
        st_node[sp] = bvh.root;
        st_d2[sp] = 0.0;
        ++sp;

#if DSFF_HAS_SSE2
        const __m128d vqx = _mm_set1_pd(qx);
        const __m128d vqy = _mm_set1_pd(qy);
        const __m128d vqz = _mm_set1_pd(qz);
        const __m128d vzero = _mm_setzero_pd();
#endif

        while (sp > 0 && !bad) {
            --sp;
            if (st_d2[sp] > prune_d2) continue;
            const int32_t cur = st_node[sp];
            if (cur < 0) {
                const GridBvhLeaf& lf = bvh.leaves[~cur];
                const double* px_a = bvh.px + lf.start;
                const double* py_a = bvh.py + lf.start;
                const double* pz_a = bvh.pz + lf.start;
                const int64_t* id_a = bvh.idx + lf.start;
                const int32_t cnt = lf.count;
                alignas(32) double d2_buf[16];
#if defined(_MSC_VER) && defined(_M_X64)
                if (use_avx2) {
                    dsff_damage::leaf_d2_avx2(qx, qy, qz, px_a, py_a, pz_a, cnt, d2_buf);
                } else
#endif
                {
#if DSFF_HAS_SSE2
                    int32_t j = 0;
                    for (; j + 1 < cnt; j += 2) {
                        const __m128d dx = _mm_sub_pd(vqx, _mm_loadu_pd(px_a + j));
                        const __m128d dy = _mm_sub_pd(vqy, _mm_loadu_pd(py_a + j));
                        const __m128d dz = _mm_sub_pd(vqz, _mm_loadu_pd(pz_a + j));
                        const __m128d d2v = _mm_add_pd(
                            _mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy)), _mm_mul_pd(dz, dz)
                        );
                        _mm_storeu_pd(d2_buf + j, d2v);
                    }
                    if (j < cnt) {
                        const double dx = qx - px_a[j], dy = qy - py_a[j], dz = qz - pz_a[j];
                        d2_buf[j] = (dx * dx + dy * dy) + dz * dz;
                    }
#else
                    for (int32_t j = 0; j < cnt; ++j) {
                        const double dx = qx - px_a[j], dy = qy - py_a[j], dz = qz - pz_a[j];
                        d2_buf[j] = (dx * dx + dy * dy) + dz * dz;
                    }
#endif
                }
                for (int32_t j = 0; j < cnt; ++j) {
                    const double d2 = d2_buf[j];
                    if (!std::isfinite(d2)) {
                        bad = true;
                        break;
                    }
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, id_a[j], min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
                update_prune();
            } else {
                const GridBvhNode& nd = bvh.nodes[cur];
                double cd2[2];
#if DSFF_HAS_SSE2
                const __m128d dx = _mm_max_pd(
                    vzero, _mm_max_pd(_mm_sub_pd(_mm_loadu_pd(nd.x0), vqx), _mm_sub_pd(vqx, _mm_loadu_pd(nd.x1)))
                );
                const __m128d dy = _mm_max_pd(
                    vzero, _mm_max_pd(_mm_sub_pd(_mm_loadu_pd(nd.y0), vqy), _mm_sub_pd(vqy, _mm_loadu_pd(nd.y1)))
                );
                const __m128d dz = _mm_max_pd(
                    vzero, _mm_max_pd(_mm_sub_pd(_mm_loadu_pd(nd.z0), vqz), _mm_sub_pd(vqz, _mm_loadu_pd(nd.z1)))
                );
                const __m128d d2v = _mm_add_pd(_mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy)), _mm_mul_pd(dz, dz));
                _mm_storeu_pd(cd2, d2v);
#else
                for (int s = 0; s < 2; ++s) {
                    const double dx = (qx < nd.x0[s]) ? (nd.x0[s] - qx) : ((qx > nd.x1[s]) ? (qx - nd.x1[s]) : 0.0);
                    const double dy = (qy < nd.y0[s]) ? (nd.y0[s] - qy) : ((qy > nd.y1[s]) ? (qy - nd.y1[s]) : 0.0);
                    const double dz = (qz < nd.z0[s]) ? (nd.z0[s] - qz) : ((qz > nd.z1[s]) ? (qz - nd.z1[s]) : 0.0);
                    cd2[s] = (dx * dx + dy * dy) + dz * dz;
                }
#endif
                const bool h0 = cd2[0] <= prune_d2;
                const bool h1 = cd2[1] <= prune_d2;
                if (h0 && h1) {
                    if (cd2[0] <= cd2[1]) {
                        st_node[sp] = nd.child[1]; st_d2[sp] = cd2[1]; ++sp;
                        st_node[sp] = nd.child[0]; st_d2[sp] = cd2[0]; ++sp;
                    } else {
                        st_node[sp] = nd.child[0]; st_d2[sp] = cd2[0]; ++sp;
                        st_node[sp] = nd.child[1]; st_d2[sp] = cd2[1]; ++sp;
                    }
                } else if (h0) {
                    st_node[sp] = nd.child[0]; st_d2[sp] = cd2[0]; ++sp;
                } else if (h1) {
                    st_node[sp] = nd.child[1]; st_d2[sp] = cd2[1]; ++sp;
                }
            }
        }
        (void)use_avx2;
    } else if (n_pts <= 256) {
#if DSFF_HAS_SSE2
        if (g.pts_x) {
            const double* px_a = g.pts_x;
            const double* py_a = g.pts_y;
            const double* pz_a = g.pts_z;
            const __m128d vqx = _mm_set1_pd(qx);
            const __m128d vqy = _mm_set1_pd(qy);
            const __m128d vqz = _mm_set1_pd(qz);
            const __m128d vhuge = _mm_set1_pd(HUGE_VAL);
            __m128d vmin_rej = _mm_set1_pd(min_rej_d2);
            int64_t pi = 0;
            for (; pi + 1 < n_pts; pi += 2) {
                const __m128d dx = _mm_sub_pd(vqx, _mm_loadu_pd(px_a + pi));
                const __m128d dy = _mm_sub_pd(vqy, _mm_loadu_pd(py_a + pi));
                const __m128d dz = _mm_sub_pd(vqz, _mm_loadu_pd(pz_a + pi));
                const __m128d d2v = _mm_add_pd(_mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy)), _mm_mul_pd(dz, dz));
                if (_mm_movemask_pd(_mm_cmplt_pd(d2v, vhuge)) != 3) {
                    bad = true;
                    break;
                }
                if (len == cap) {
                    const __m128d vth = _mm_set1_pd(top[cap - 1].d);
                    if (_mm_movemask_pd(_mm_cmple_pd(d2v, vth)) == 0) {
                        vmin_rej = _mm_min_pd(vmin_rej, d2v);
                        continue;
                    }
                }
                alignas(16) double d2_arr[2];
                _mm_store_pd(d2_arr, d2v);
                for (int lane = 0; lane < 2; ++lane) {
                    const double d2 = d2_arr[lane];
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, pi + lane, min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
            }
            alignas(16) double mr[2];
            _mm_store_pd(mr, vmin_rej);
            if (mr[0] < min_rej_d2) min_rej_d2 = mr[0];
            if (mr[1] < min_rej_d2) min_rej_d2 = mr[1];
            if (!bad && pi < n_pts) {
                const double dx = qx - px_a[pi];
                const double dy = qy - py_a[pi];
                const double dz = qz - pz_a[pi];
                const double d2 = (dx * dx + dy * dy) + dz * dz;
                if (!std::isfinite(d2)) {
                    bad = true;
                } else if (len < cap || d2 <= top[cap - 1].d) {
                    topk_insert(top, len, cap, d2, pi, min_rej_d2);
                } else if (d2 < min_rej_d2) {
                    min_rej_d2 = d2;
                }
            }
        } else
#endif
        for (int64_t pi = 0; pi < n_pts; ++pi) {
            const double dx = qx - pts[pi * 3 + 0];
            const double dy = qy - pts[pi * 3 + 1];
            const double dz = qz - pts[pi * 3 + 2];
            const double d2 = (dx * dx + dy * dy) + dz * dz;
            if (!std::isfinite(d2)) {
                bad = true;
                break;
            }
            if (len < cap || d2 <= top[cap - 1].d) {
                topk_insert(top, len, cap, d2, pi, min_rej_d2);
            } else if (d2 < min_rej_d2) {
                min_rej_d2 = d2;
            }
        }
    } else {
        const int64_t qk0 = static_cast<int64_t>(std::floor(qx * inv_cell));
        const int64_t qk1 = static_cast<int64_t>(std::floor(qy * inv_cell));
        const int64_t qk2 = static_cast<int64_t>(std::floor(qz * inv_cell));
        const int64_t last_ring = std::max(
            std::max(std::llabs(lo0 - qk0), std::llabs(hi0 - qk0)),
            std::max(
                std::max(std::llabs(lo1 - qk1), std::llabs(hi1 - qk1)),
                std::max(std::llabs(lo2 - qk2), std::llabs(hi2 - qk2))
            )
        );
        int64_t visited_pts = 0;
        bool stopped = false;

        auto visit_cell = [&](int64_t ci) {
            const int64_t st = cstart_s[ci];
            const int64_t cnt = ccount_s[ci];
            visited_pts += cnt;
#if DSFF_HAS_SSE2
            if (g.pts_ord_x) {
                const double* px_a = g.pts_ord_x + st;
                const double* py_a = g.pts_ord_y + st;
                const double* pz_a = g.pts_ord_z + st;
                const int64_t* co = corder + st;
                const __m128d vqx = _mm_set1_pd(qx);
                const __m128d vqy = _mm_set1_pd(qy);
                const __m128d vqz = _mm_set1_pd(qz);
                const __m128d vhuge = _mm_set1_pd(HUGE_VAL);
                __m128d vmin_rej = _mm_set1_pd(min_rej_d2);
                int64_t j = 0;
                for (; j + 1 < cnt; j += 2) {
                    const __m128d dx = _mm_sub_pd(vqx, _mm_loadu_pd(px_a + j));
                    const __m128d dy = _mm_sub_pd(vqy, _mm_loadu_pd(py_a + j));
                    const __m128d dz = _mm_sub_pd(vqz, _mm_loadu_pd(pz_a + j));
                    const __m128d d2v = _mm_add_pd(_mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy)), _mm_mul_pd(dz, dz));
                    if (_mm_movemask_pd(_mm_cmplt_pd(d2v, vhuge)) != 3) {
                        bad = true;
                        return;
                    }
                    if (len == cap) {
                        const __m128d vth = _mm_set1_pd(top[cap - 1].d);
                        if (_mm_movemask_pd(_mm_cmple_pd(d2v, vth)) == 0) {
                            vmin_rej = _mm_min_pd(vmin_rej, d2v);
                            continue;
                        }
                    }
                    alignas(16) double d2_arr[2];
                    _mm_store_pd(d2_arr, d2v);
                    for (int lane = 0; lane < 2; ++lane) {
                        const double d2 = d2_arr[lane];
                        if (len < cap || d2 <= top[cap - 1].d) {
                            topk_insert(top, len, cap, d2, co[j + lane], min_rej_d2);
                        } else if (d2 < min_rej_d2) {
                            min_rej_d2 = d2;
                        }
                    }
                }
                alignas(16) double mr[2];
                _mm_store_pd(mr, vmin_rej);
                if (mr[0] < min_rej_d2) min_rej_d2 = mr[0];
                if (mr[1] < min_rej_d2) min_rej_d2 = mr[1];
                if (j < cnt) {
                    const double dx = qx - px_a[j];
                    const double dy = qy - py_a[j];
                    const double dz = qz - pz_a[j];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    if (!std::isfinite(d2)) {
                        bad = true;
                        return;
                    }
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, co[j], min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
                return;
            }
#endif
            if (pts_ord) {
                const double* po = pts_ord + st * 3;
                const int64_t* co = corder + st;
                for (int64_t j = 0; j < cnt; ++j) {
                    const double dx = qx - po[j * 3 + 0];
                    const double dy = qy - po[j * 3 + 1];
                    const double dz = qz - po[j * 3 + 2];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    if (!std::isfinite(d2)) {
                        bad = true;
                        return;
                    }
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, co[j], min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
            } else {
                for (int64_t p = st; p < st + cnt; ++p) {
                    const int64_t pi = corder[p];
                    const double dx = qx - pts[pi * 3 + 0];
                    const double dy = qy - pts[pi * 3 + 1];
                    const double dz = qz - pts[pi * 3 + 2];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    if (!std::isfinite(d2)) {
                        bad = true;
                        return;
                    }
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, pi, min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
            }
        };

        auto check_stop = [&](int64_t r) -> bool {
            if (bad) return true;
            if (visited_pts == n_pts) return true;
            if (len < want) return false;
            const double kth_d = std::sqrt(top[want - 1].d);
            const double r_bound = static_cast<double>(r) * cell;
            if (kth_d > 0.0 && std::fabs(kth_d - r_bound) <= slack) {
                bad = true;
                return true;
            }
            return kth_d <= r_bound - slack;
        };

        int64_t max_shell_r = 0;
        const int64_t direct_limit = dense ? 3 : 2;
        for (int64_t r = 0; r <= direct_limit && r <= last_ring; ++r) {
            const int64_t x_lo = std::max(lo0, qk0 - r);
            const int64_t x_hi = std::min(hi0, qk0 + r);
            const int64_t y_lo = std::max(lo1, qk1 - r);
            const int64_t y_hi = std::min(hi1, qk1 + r);
            const int64_t z_lo = std::max(lo2, qk2 - r);
            const int64_t z_hi = std::min(hi2, qk2 + r);
            if (x_lo <= x_hi && y_lo <= y_hi && z_lo <= z_hi) {
                for (int64_t cx = x_lo; cx <= x_hi && !bad; ++cx) {
                    const bool x_edge = (std::llabs(cx - qk0) == r);
                    const int64_t row_x = (cx - lo0) * s1;
                    for (int64_t cy = y_lo; cy <= y_hi && !bad; ++cy) {
                        const bool xy_edge = x_edge || (std::llabs(cy - qk1) == r);
                        const int64_t row_xy = (row_x + (cy - lo1)) * s2;
                        if (xy_edge) {
                            for (int64_t cz = z_lo; cz <= z_hi && !bad; ++cz) {
                                const int64_t code = row_xy + (cz - lo2);
                                const int64_t ci = dense ? static_cast<int64_t>(dense[code])
                                                         : lookup_code_bsearch(codes_s, n_cells, code);
                                if (ci >= 0) visit_cell(ci);
                            }
                        } else {
                            const int64_t zs[2] = {qk2 - r, qk2 + r};
                            for (int zi = 0; zi < 2 && !bad; ++zi) {
                                const int64_t cz = zs[zi];
                                if (cz >= z_lo && cz <= z_hi) {
                                    const int64_t code = row_xy + (cz - lo2);
                                    const int64_t ci = dense ? static_cast<int64_t>(dense[code])
                                                             : lookup_code_bsearch(codes_s, n_cells, code);
                                    if (ci >= 0) visit_cell(ci);
                                }
                            }
                        }
                    }
                }
            }
            max_shell_r = r;
            if (check_stop(r)) {
                stopped = true;
                break;
            }
        }

        if (!stopped && !bad) {
            if (!cell_ring.reserve(n_cells) || !far_order.reserve(n_cells)) {
                return -1;
            }
            // If we already have `want` points, any cell at ring r > floor((kth_d + slack) / cell) + 1
            // can never be visited before check_stop terminates.
            int64_t r_cap = last_ring;
            if (len >= want) {
                const double kth_d = std::sqrt(top[want - 1].d);
                const double r_lim_d = std::floor((kth_d + slack) * inv_cell) + 2.0;
                if (std::isfinite(r_lim_d) && r_lim_d < static_cast<double>(r_cap)) {
                    r_cap = static_cast<int64_t>(r_lim_d);
                }
            }
            far_order.len = 0;
            int64_t max_r_found = max_shell_r;
            for (int64_t ci = 0; ci < n_cells; ++ci) {
                const int64_t d0 = std::llabs(ckeys_s[ci * 3 + 0] - qk0);
                const int64_t d1 = std::llabs(ckeys_s[ci * 3 + 1] - qk1);
                const int64_t d2 = std::llabs(ckeys_s[ci * 3 + 2] - qk2);
                const int64_t r = std::max(d0, std::max(d1, d2));
                cell_ring.data[ci] = r;
                if (r > max_shell_r && r <= r_cap) {
                    far_order.data[far_order.len++] = static_cast<int32_t>(ci);
                    if (r > max_r_found) max_r_found = r;
                }
            }
            const int64_t* cr = cell_ring.data;
            if (far_order.len > 1) {
                std::sort(far_order.data, far_order.data + far_order.len, [cr](int32_t a, int32_t b) {
                    return cr[a] < cr[b];
                });
            }
            int64_t idx_f = 0;
            while (idx_f < far_order.len && !bad) {
                const int64_t r = cr[far_order.data[idx_f]];
                if (r > max_shell_r + 1 && check_stop(r - 1)) {
                    break;
                }
                while (idx_f < far_order.len && cr[far_order.data[idx_f]] == r && !bad) {
                    visit_cell(far_order.data[idx_f]);
                    ++idx_f;
                }
                max_shell_r = r;
                if (check_stop(r)) break;
            }
            (void)max_r_found;
        }
    }

    if (bad || len < want) return 1;

    // Convert top[0..len) from squared distance to exact Euclidean distance and restore (d, idx) order.
    for (int32_t j = 0; j < len; ++j) {
        top[j].d = std::sqrt(top[j].d);
    }
    for (int32_t i = 1; i < len; ++i) {
        const DistIdx key = top[i];
        int32_t j = i - 1;
        while (j >= 0 && dist_idx_less(key, top[j])) {
            top[j + 1] = top[j];
            --j;
        }
        top[j + 1] = key;
    }

    const double kth_d = top[want - 1].d;
    const double min_rej = (min_rej_d2 < HUGE_VAL) ? std::sqrt(min_rej_d2) : HUGE_VAL;
    if (check_cell_boundary) {
        if (kth_d > 0.0 && std::fabs(kth_d - std::nearbyint(kth_d / cell) * cell) <= slack) {
            return 1;
        }
        if (min_rej - kth_d <= two_slack) {
            return 1;
        }
        if (len > want && (top[want].d - kth_d) <= two_slack) {
            const int64_t ref = top[want - 1].idx;
            const double rx = pts[ref * 3 + 0];
            const double ry = pts[ref * 3 + 1];
            const double rz = pts[ref * 3 + 2];
            for (int32_t m = 0; m < len; ++m) {
                if (std::fabs(top[m].d - kth_d) <= two_slack) {
                    const int64_t oi = top[m].idx;
                    if (pts[oi * 3 + 0] != rx || pts[oi * 3 + 1] != ry || pts[oi * 3 + 2] != rz) {
                        return 1;
                    }
                }
            }
        }
        return 0;
    }
    if (g.bvh == nullptr && n_pts > 64 && kth_d > 0.0 &&
        std::fabs(kth_d - std::nearbyint(kth_d / cell) * cell) <= slack) {
        return 1;
    }
    if (min_rej - kth_d <= two_slack) {
        return 1;
    }
    if (len > want && (top[want].d - kth_d) <= two_slack) {
        // Re-rank top[0..len) by exact math_dist3 (bit-exact with Python math.dist).
        for (int32_t j = 0; j < len; ++j) {
            const double* gp = pts + top[j].idx * 3;
            top[j].d = math_dist3(qx, qy, qz, gp[0], gp[1], gp[2]);
        }
        for (int32_t i = 1; i < len; ++i) {
            const DistIdx key = top[i];
            int32_t j = i - 1;
            while (j >= 0 && dist_idx_less(key, top[j])) {
                top[j + 1] = top[j];
                --j;
            }
            top[j + 1] = key;
        }
        // Only fall back on genuine 1e-14 cross-position ties (e.g., 1-ULP centroid sum rounding).
        const double kth_ex = top[want - 1].d;
        const double tol_ex = 1e-14 * (1.0 + kth_ex);
        if (top[want].d - kth_ex <= tol_ex) {
            const int64_t ref = top[want - 1].idx;
            const double adx = std::fabs(qx - pts[ref * 3 + 0]);
            const double ady = std::fabs(qy - pts[ref * 3 + 1]);
            const double adz = std::fabs(qz - pts[ref * 3 + 2]);
            for (int32_t m = 0; m < len; ++m) {
                if (std::fabs(top[m].d - kth_ex) <= tol_ex) {
                    const int64_t oi = top[m].idx;
                    if (std::fabs(qx - pts[oi * 3 + 0]) != adx ||
                        std::fabs(qy - pts[oi * 3 + 1]) != ady ||
                        std::fabs(qz - pts[oi * 3 + 2]) != adz) {
                        return 1;
                    }
                }
            }
        }
    }
    return 0;
}

static int32_t grid_nearest_impl(
    const GridView& g,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double slack,
    double* out_d,
    int64_t* out_i,
    int64_t* out_c,
    uint8_t* out_slow
) {
    if (g.n_pts <= 0 || n_q <= 0 || k <= 0 || !(std::isfinite(g.cell) && g.cell > 0.0)) return -2;
    if (queries == nullptr || out_d == nullptr || out_i == nullptr || out_c == nullptr || out_slow == nullptr) {
        return -2;
    }
    const int64_t n_pts = g.n_pts;
    const int32_t want = (k < n_pts) ? k : static_cast<int32_t>(n_pts);
    const int32_t cap = (want + 8 < n_pts) ? (want + 8) : static_cast<int32_t>(n_pts);
    if (cap > 128) return -2;

    const int64_t hi0 = g.lo0 + g.s0 - 1;
    const int64_t hi1 = g.lo1 + g.s1 - 1;
    const int64_t hi2 = g.lo2 + g.s2 - 1;
    const double inv_cell = 1.0 / g.cell;
    const double two_slack = 2.0 * slack;

    PodBuf<int64_t> cell_ring;
    PodBuf<int32_t> far_order;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        DistIdx top[128];
        const int32_t rc = grid_nearest_one(
            g,
            queries[qi * 3 + 0],
            queries[qi * 3 + 1],
            queries[qi * 3 + 2],
            want,
            cap,
            slack,
            inv_cell,
            two_slack,
            hi0,
            hi1,
            hi2,
            cell_ring,
            far_order,
            top
        );
        if (rc < 0) {
            cell_ring.destroy();
            far_order.destroy();
            return rc;
        }
        if (rc != 0) {
            out_slow[qi] = 1;
            out_c[qi] = 0;
        } else {
            out_slow[qi] = 0;
            out_c[qi] = want;
            const int64_t base = qi * want;
            for (int32_t j = 0; j < want; ++j) {
                out_d[base + j] = top[j].d;
                out_i[base + j] = top[j].idx;
            }
        }
    }

    cell_ring.destroy();
    far_order.destroy();
    return 0;
}

}  // namespace

DSFF_API void dsff_grid_destroy(void* handle);

// Persistent spatial grid handle avoiding repeated dense-table allocation/fill per query batch.
DSFF_API void* dsff_grid_create(
    const double* pts,
    int64_t n_pts,
    double cell,
    int64_t lo0,
    int64_t lo1,
    int64_t lo2,
    int64_t s0,
    int64_t s1,
    int64_t s2,
    const int64_t* ckeys_s,
    const int64_t* codes_s,
    const int64_t* cstart_s,
    const int64_t* ccount_s,
    int64_t n_cells,
    const int64_t* corder
) {
    if (n_pts <= 0 || n_cells < 0 || n_cells > INT32_MAX || !(std::isfinite(cell) && cell > 0.0)) {
        return nullptr;
    }
    if (pts == nullptr) return nullptr;
    constexpr size_t MAX_SZ = SIZE_MAX / 24;
    if (static_cast<size_t>(n_pts) > MAX_SZ || static_cast<size_t>(n_cells) > MAX_SZ) {
        return nullptr;
    }
    // Fast BVH-only handle creation when n_pts > 64 and caller omits cell-grid arrays (n_cells == 0, corder == nullptr).
    if (n_cells == 0 && corder == nullptr) {
        if (n_pts <= 64) return nullptr;
        GridHandle* h = static_cast<GridHandle*>(std::calloc(1, sizeof(GridHandle)));
        if (!h) return nullptr;
        const size_t pts_bytes = static_cast<size_t>(n_pts) * 3 * sizeof(double);
        h->pts = static_cast<double*>(std::malloc(pts_bytes));
        if (!h->pts) {
            std::free(h);
            return nullptr;
        }
        std::memcpy(h->pts, pts, pts_bytes);
        if (!h->bvh.build(h->pts, n_pts) || !h->bvh.all_finite) {
            dsff_grid_destroy(h);
            return nullptr;
        }
        h->view = {
            h->pts, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
            n_pts, cell, 0, 0, 0, 0, 0, 0, nullptr, nullptr, nullptr, nullptr, 0, nullptr, nullptr,
            &h->bvh,
        };
        return h;
    }
    if (corder == nullptr) return nullptr;
    if (n_cells > 0 && (ckeys_s == nullptr || codes_s == nullptr || cstart_s == nullptr || ccount_s == nullptr)) {
        return nullptr;
    }
    for (int64_t p = 0; p < n_pts; ++p) {
        const int64_t pi = corder[p];
        if (pi < 0 || pi >= n_pts) return nullptr;
    }
    for (int64_t c = 0; c < n_cells; ++c) {
        const int64_t st = cstart_s[c];
        const int64_t cn = ccount_s[c];
        if (st < 0 || cn < 0 || st > n_pts || cn > n_pts - st) return nullptr;
    }

    GridHandle* h = static_cast<GridHandle*>(std::calloc(1, sizeof(GridHandle)));
    if (!h) return nullptr;

    const size_t pts_bytes = static_cast<size_t>(n_pts) * 3 * sizeof(double);
    const size_t axis_bytes = static_cast<size_t>(n_pts) * sizeof(double);
    const size_t ord_bytes = static_cast<size_t>(n_pts) * sizeof(int64_t);
    const size_t ck_bytes = static_cast<size_t>(n_cells) * 3 * sizeof(int64_t);
    const size_t c1_bytes = static_cast<size_t>(n_cells) * sizeof(int64_t);

    h->pts = static_cast<double*>(std::malloc(pts_bytes));
    h->pts_ord = static_cast<double*>(std::malloc(pts_bytes));
    h->pts_x = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_y = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_z = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_ord_x = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_ord_y = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_ord_z = static_cast<double*>(std::malloc(axis_bytes));
    h->corder = static_cast<int64_t*>(std::malloc(ord_bytes));
    if (n_cells > 0) {
        h->ckeys_s = static_cast<int64_t*>(std::malloc(ck_bytes));
        h->codes_s = static_cast<int64_t*>(std::malloc(c1_bytes));
        h->cstart_s = static_cast<int64_t*>(std::malloc(c1_bytes));
        h->ccount_s = static_cast<int64_t*>(std::malloc(c1_bytes));
    }
    if (!h->pts || !h->pts_ord || !h->pts_x || !h->pts_y || !h->pts_z ||
        !h->pts_ord_x || !h->pts_ord_y || !h->pts_ord_z || !h->corder ||
        (n_cells > 0 && (!h->ckeys_s || !h->codes_s || !h->cstart_s || !h->ccount_s))) {
        std::free(h->pts);
        std::free(h->pts_ord);
        std::free(h->pts_x);
        std::free(h->pts_y);
        std::free(h->pts_z);
        std::free(h->pts_ord_x);
        std::free(h->pts_ord_y);
        std::free(h->pts_ord_z);
        std::free(h->corder);
        std::free(h->ckeys_s);
        std::free(h->codes_s);
        std::free(h->cstart_s);
        std::free(h->ccount_s);
        std::free(h);
        return nullptr;
    }

    std::memcpy(h->pts, pts, pts_bytes);
    std::memcpy(h->corder, corder, ord_bytes);
    for (int64_t p = 0; p < n_pts; ++p) {
        h->pts_x[p] = pts[p * 3 + 0];
        h->pts_y[p] = pts[p * 3 + 1];
        h->pts_z[p] = pts[p * 3 + 2];
        const int64_t pi = corder[p];
        const double ox = pts[pi * 3 + 0];
        const double oy = pts[pi * 3 + 1];
        const double oz = pts[pi * 3 + 2];
        h->pts_ord[p * 3 + 0] = ox;
        h->pts_ord[p * 3 + 1] = oy;
        h->pts_ord[p * 3 + 2] = oz;
        h->pts_ord_x[p] = ox;
        h->pts_ord_y[p] = oy;
        h->pts_ord_z[p] = oz;
    }
    if (n_cells > 0) {
        std::memcpy(h->ckeys_s, ckeys_s, ck_bytes);
        std::memcpy(h->codes_s, codes_s, c1_bytes);
        std::memcpy(h->cstart_s, cstart_s, c1_bytes);
        std::memcpy(h->ccount_s, ccount_s, c1_bytes);
    }
    h->dense = build_dense_table(n_pts, s0, s1, s2, h->codes_s, n_cells);
    if (!h->bvh.build(h->pts, n_pts)) {
        dsff_grid_destroy(h);
        return nullptr;
    }
    h->view = {
        h->pts,
        h->pts_ord,
        h->pts_x,
        h->pts_y,
        h->pts_z,
        h->pts_ord_x,
        h->pts_ord_y,
        h->pts_ord_z,
        n_pts,
        cell,
        lo0,
        lo1,
        lo2,
        s0,
        s1,
        s2,
        h->ckeys_s,
        h->codes_s,
        h->cstart_s,
        h->ccount_s,
        n_cells,
        h->corder,
        h->dense,
        h->bvh.all_finite ? &h->bvh : nullptr,
    };
    return h;
}

DSFF_API int32_t dsff_grid_nearest_handle(
    const void* handle,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double slack,
    double* out_d,
    int64_t* out_i,
    int64_t* out_c,
    uint8_t* out_slow
) {
    if (!handle) return -2;
    const GridHandle* h = static_cast<const GridHandle*>(handle);
    return grid_nearest_impl(h->view, queries, n_q, k, slack, out_d, out_i, out_c, out_slow);
}

DSFF_API void dsff_grid_destroy(void* handle) {
    if (!handle) return;
    GridHandle* h = static_cast<GridHandle*>(handle);
    h->bvh.destroy();
    std::free(h->dense);
    std::free(h->ccount_s);
    std::free(h->cstart_s);
    std::free(h->codes_s);
    std::free(h->ckeys_s);
    std::free(h->corder);
    std::free(h->pts_ord_z);
    std::free(h->pts_ord_y);
    std::free(h->pts_ord_x);
    std::free(h->pts_z);
    std::free(h->pts_y);
    std::free(h->pts_x);
    std::free(h->pts_ord);
    std::free(h->pts);
    std::free(h);
}

// 1. Exact k-nearest on a 3D spatial grid matching damage.core.Grid.nearest_arrays.
// pts: (n_pts, 3) float64
// ckeys_s: (n_cells, 3) int64 (in sorted code order)
// codes_s: (n_cells,) int64 (strictly increasing linear cell codes)
// cstart_s, ccount_s: (n_cells,) int64 (slices into corder, in sorted code order)
// corder: (n_pts,) int64
// queries: (n_q, 3) float64
// out_d: (n_q * want,) float64; out_i: (n_q * want,) int64; out_c: (n_q,) int64; out_slow: (n_q,) uint8
DSFF_API int32_t dsff_grid_nearest(
    const double* pts,
    int64_t n_pts,
    double cell,
    double slack,
    int64_t lo0,
    int64_t lo1,
    int64_t lo2,
    int64_t s0,
    int64_t s1,
    int64_t s2,
    const int64_t* ckeys_s,
    const int64_t* codes_s,
    const int64_t* cstart_s,
    const int64_t* ccount_s,
    int64_t n_cells,
    const int64_t* corder,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double* out_d,
    int64_t* out_i,
    int64_t* out_c,
    uint8_t* out_slow
) {
    if (n_pts <= 0 || n_q <= 0 || k <= 0 || !(std::isfinite(cell) && cell > 0.0)) return -2;
    const int32_t want = (k < n_pts) ? k : static_cast<int32_t>(n_pts);
    const int32_t cap = (want + 8 < n_pts) ? (want + 8) : static_cast<int32_t>(n_pts);
    if (cap > 128) return -2;

    int32_t* dense = build_dense_table(n_pts, s0, s1, s2, codes_s, n_cells);
    const GridView gv{
        pts, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
        n_pts, cell, lo0, lo1, lo2, s0, s1, s2, ckeys_s, codes_s, cstart_s, ccount_s, n_cells, corder, dense, nullptr,
    };
    const int32_t rc = grid_nearest_impl(gv, queries, n_q, k, slack, out_d, out_i, out_c, out_slow);
    std::free(dense);
    return rc;
}

// 2b. Persistent-GridHandle fused nearest-k + UV1 closest-triangle scoring + Neumaier3 interpolation.
// Reuses GridHandle's prebuilt dense table & corder-contiguous points without intermediate (n_q, k) buffers.
DSFF_API int32_t dsff_uv1_lookup_handle(
    const void* grid_handle,
    const int64_t* grid_values,
    const double* corners,
    const double* edges,
    const double* tnormals,
    const double* tuvs,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    int32_t k,
    double slack,
    double facing_weight,
    double* out_u,
    double* out_v,
    int64_t* out_tri,
    uint8_t* out_bad
) {
    if (n_q <= 0) return 0;
    if (!grid_handle || !grid_values || !corners || !edges || !tnormals || !tuvs || n_tris <= 0 ||
        !q_pts || !has_nrm || !nrm_pts || !out_u || !out_v || !out_tri || !out_bad || k <= 0) {
        return -2;
    }
    const GridHandle* gh = static_cast<const GridHandle*>(grid_handle);
    const GridView& g = gh->view;
    if (g.n_pts <= 0 || !(std::isfinite(g.cell) && g.cell > 0.0)) return -2;
    const int32_t want = (k < g.n_pts) ? k : static_cast<int32_t>(g.n_pts);
    const int32_t cap = (want + 24 < g.n_pts) ? (want + 24) : static_cast<int32_t>(g.n_pts);
    if (cap > 128) return -2;

    const int64_t hi0 = g.lo0 + g.s0 - 1;
    const int64_t hi1 = g.lo1 + g.s1 - 1;
    const int64_t hi2 = g.lo2 + g.s2 - 1;
    const double inv_cell = 1.0 / g.cell;
    const double two_slack = 2.0 * slack;

    PodBuf<int64_t> cell_ring;
    PodBuf<int32_t> far_order;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        DistIdx top[128];
        const int32_t rc = grid_nearest_one(
            g, px, py, pz, want, cap, slack, inv_cell, two_slack, hi0, hi1, hi2, cell_ring, far_order, top, false
        );
        if (rc < 0) {
            cell_ring.destroy();
            far_order.destroy();
            return rc;
        }
        if (rc != 0) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
            continue;
        }

        bool has_inner_tie = false;
        for (int32_t j = 0; j + 1 < want; ++j) {
            if (top[j + 1].d - top[j].d <= two_slack) {
                has_inner_tie = true;
                break;
            }
        }
        bool exact_pos_tie = false;
        if (has_inner_tie) {
            // Re-rank top[0..want) using bit-exact math_dist3 matching Python math.dist.
            for (int32_t j = 0; j < want; ++j) {
                const double* gp = g.pts + top[j].idx * 3;
                top[j].d = math_dist3(px, py, pz, gp[0], gp[1], gp[2]);
            }
            for (int32_t i = 1; i < want; ++i) {
                const DistIdx key = top[i];
                int32_t j = i - 1;
                while (j >= 0 && dist_idx_less(key, top[j])) {
                    top[j + 1] = top[j];
                    --j;
                }
                top[j + 1] = key;
            }
            for (int32_t j = 0; j + 1 < want; ++j) {
                const double d_tol = 1e-14 * (1.0 + top[j].d);
                if (top[j + 1].d - top[j].d <= d_tol) {
                    const double* pa = g.pts + top[j].idx * 3;
                    const double* pb = g.pts + top[j + 1].idx * 3;
                    if (std::fabs(px - pa[0]) != std::fabs(px - pb[0]) ||
                        std::fabs(py - pa[1]) != std::fabs(py - pb[1]) ||
                        std::fabs(pz - pa[2]) != std::fabs(pz - pb[2])) {
                        exact_pos_tie = true;
                        break;
                    }
                }
            }
        }

        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];

        double best_score = HUGE_VAL;
        double wb0 = 0.0, wb1 = 0.0, wb2 = 0.0;
        int64_t win_t = -1;
        bool bad = false;
        bool score_tied = false;

        for (int32_t c = 0; c < want; ++c) {
            const int64_t ti = grid_values[top[c].idx];
            if (ti < 0 || ti >= n_tris) {
                bad = true;
                break;
            }
            const double* co = corners + ti * 9;
            const double* ed = edges + ti * 6;
            const double* tn = tnormals + ti * 3;
            const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
            const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
            if (win_t >= 0 && std::isfinite(pen) &&
                std::isfinite(((co[0] + co[1]) + (co[2] + co[3])) + ((co[4] + co[5]) + ((co[6] + co[7]) + co[8])))) {
                const double xlo = std::min(co[0], std::min(co[3], co[6]));
                const double xhi = std::max(co[0], std::max(co[3], co[6]));
                const double ylo = std::min(co[1], std::min(co[4], co[7]));
                const double yhi = std::max(co[1], std::max(co[4], co[7]));
                const double zlo = std::min(co[2], std::min(co[5], co[8]));
                const double zhi = std::max(co[2], std::max(co[5], co[8]));
                const double bx = (px < xlo) ? (xlo - px) : ((px > xhi) ? (px - xhi) : 0.0);
                const double by = (py < ylo) ? (ylo - py) : ((py > yhi) ? (py - yhi) : 0.0);
                const double bz = (pz < zlo) ? (zlo - pz) : ((pz > zhi) ? (pz - zhi) : 0.0);
                const double d_box2 = (bx * bx + by * by) + bz * bz;
                const double budget = (best_score - pen) + (exact_pos_tie ? 1e-10 : 1e-11);
                if (budget <= 0.0 || d_box2 > budget * budget) {
                    continue;
                }
            }
            double b0, b1, b2;
            const double d = closest_on_tri(
                px, py, pz,
                co[0], co[1], co[2],
                co[3], co[4], co[5],
                co[6], co[7], co[8],
                ed[0], ed[1], ed[2],
                ed[3], ed[4], ed[5],
                b0, b1, b2
            );
            const double score = std::sqrt(d) + pen;
            if (!std::isfinite(score)) {
                bad = true;
            } else if (win_t < 0 || score < best_score) {
                if (exact_pos_tie && win_t >= 0 && (best_score - score) <= 1e-12 && ti != win_t) {
                    score_tied = true;
                } else {
                    score_tied = false;
                }
                best_score = score;
                win_t = ti;
                wb0 = b0;
                wb1 = b1;
                wb2 = b2;
            } else if (exact_pos_tie && (score - best_score) <= 1e-12 && ti != win_t) {
                score_tied = true;
            }
        }

        if (bad || score_tied || win_t < 0) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
        } else {
            out_bad[qi] = 0;
            out_tri[qi] = win_t;
            const double* uv = tuvs + win_t * 6;
            out_u[qi] = neumaier3(wb0 * uv[0], wb1 * uv[1], wb2 * uv[2]);
            out_v[qi] = neumaier3(wb0 * uv[3], wb1 * uv[4], wb2 * uv[5]);
        }
    }

    cell_ring.destroy();
    far_order.destroy();
    return 0;
}

// 2. Exact UV1 closest-triangle scoring + Neumaier3 interpolation matching damage.uv.Uv1Field._lookup_group.
// corners: (n_tris, 9) [ax,ay,az,bx,by,bz,cx,cy,cz]
// edges: (n_tris, 6) [abx,aby,abz,acx,acy,acz]
// tnormals: (n_tris, 3) [nx,ny,nz]
// tuvs: (n_tris, 6) [u0,u1,u2,v0,v1,v2]
// q_pts: (n_q, 3); has_nrm: (n_q,) uint8; nrm_pts: (n_q, 3)
// tri_idx: (sum(lens),) int64; lens: (n_q,) int64
// out_u, out_v: (n_q,) float64; out_tri: (n_q,) int64; out_bad: (n_q,) uint8
DSFF_API int32_t dsff_uv1_lookup(
    const double* corners,
    const double* edges,
    const double* tnormals,
    const double* tuvs,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    const int64_t* tri_idx,
    const int64_t* lens,
    int64_t n_q,
    double facing_weight,
    double* out_u,
    double* out_v,
    int64_t* out_tri,
    uint8_t* out_bad
) {
    if (n_q <= 0) return 0;
    if (n_tris <= 0) return -2;

    int64_t pos = 0;
    for (int64_t qi = 0; qi < n_q; ++qi) {
        const int64_t cnt = lens[qi];
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];

        double best_score = HUGE_VAL;
        double wb0 = 0.0, wb1 = 0.0, wb2 = 0.0;
        int64_t win_t = -1;
        bool bad = (cnt <= 0);

        for (int64_t c = 0; c < cnt; ++c) {
            const int64_t ti = tri_idx[pos + c];
            const double* co = corners + ti * 9;
            const double* ed = edges + ti * 6;
            const double* tn = tnormals + ti * 3;
            const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
            const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
            if (win_t >= 0 && std::isfinite(pen) &&
                std::isfinite(((co[0] + co[1]) + (co[2] + co[3])) + ((co[4] + co[5]) + ((co[6] + co[7]) + co[8])))) {
                const double xlo = std::min(co[0], std::min(co[3], co[6]));
                const double xhi = std::max(co[0], std::max(co[3], co[6]));
                const double ylo = std::min(co[1], std::min(co[4], co[7]));
                const double yhi = std::max(co[1], std::max(co[4], co[7]));
                const double zlo = std::min(co[2], std::min(co[5], co[8]));
                const double zhi = std::max(co[2], std::max(co[5], co[8]));
                const double bx = (px < xlo) ? (xlo - px) : ((px > xhi) ? (px - xhi) : 0.0);
                const double by = (py < ylo) ? (ylo - py) : ((py > yhi) ? (py - yhi) : 0.0);
                const double bz = (pz < zlo) ? (zlo - pz) : ((pz > zhi) ? (pz - zhi) : 0.0);
                const double d_box2 = (bx * bx + by * by) + bz * bz;
                const double budget = (best_score - pen) + 1e-11;
                if (budget <= 0.0 || d_box2 > budget * budget) {
                    continue;
                }
            }
            double b0, b1, b2;
            const double d = closest_on_tri(
                px, py, pz,
                co[0], co[1], co[2],
                co[3], co[4], co[5],
                co[6], co[7], co[8],
                ed[0], ed[1], ed[2],
                ed[3], ed[4], ed[5],
                b0, b1, b2
            );
            const double score = std::sqrt(d) + pen;
            if (!std::isfinite(score)) {
                bad = true;
            } else if (win_t < 0 || score < best_score) {
                best_score = score;
                win_t = ti;
                wb0 = b0;
                wb1 = b1;
                wb2 = b2;
            }
        }
        pos += cnt;

        if (bad || win_t < 0) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
        } else {
            out_bad[qi] = 0;
            out_tri[qi] = win_t;
            const double* uv = tuvs + win_t * 6;
            out_u[qi] = neumaier3(wb0 * uv[0], wb1 * uv[1], wb2 * uv[2]);
            out_v[qi] = neumaier3(wb0 * uv[3], wb1 * uv[4], wb2 * uv[5]);
        }
    }
    return 0;
}

namespace {

inline int64_t floor_div_pow2(int64_t x, int shift) {
    if (shift == 0) return x;
    const int64_t mask = (static_cast<int64_t>(1) << shift) - 1;
    return (x >= 0) ? (x >> shift) : -((-x + mask) >> shift);
}

struct VotesIndex {
    const double* corners = nullptr;
    const double* edges = nullptr;
    const double* tnormals = nullptr;
    const int64_t* lo = nullptr;
    const int64_t* hi = nullptr;
    const int32_t* rank = nullptr;
    const int32_t* pair_id = nullptr;
    int64_t n_tris = 0;

    int shift = 0;
    bool use_blocks = false;
    bool all_finite = false;
    int64_t blo_min[3] = {0, 0, 0};
    int64_t bs0 = 0, bs1 = 0, bs2 = 0;
    int32_t* blk_head = nullptr;
    int32_t* blk_items = nullptr;
    uint8_t* col_nonempty = nullptr;
    double* tbox = nullptr;  // (n_tris * 6): xlo, xhi, ylo, yhi, zlo, zhi

    void destroy_blocks() {
        std::free(blk_head);
        std::free(blk_items);
        std::free(col_nonempty);
        std::free(tbox);
        blk_head = nullptr;
        blk_items = nullptr;
        col_nonempty = nullptr;
        tbox = nullptr;
        use_blocks = false;
        all_finite = false;
    }

    bool build_blocks() {
        if (n_tris <= 0) return true;
        tbox = static_cast<double*>(std::malloc(static_cast<size_t>(n_tris) * 6 * sizeof(double)));
        if (!tbox) return false;
        bool fin = true;
        for (int64_t t = 0; t < n_tris; ++t) {
            const double* co = corners + t * 9;
            const double* tn = tnormals + t * 3;
            double* tb = tbox + t * 6;
            tb[0] = std::min(co[0], std::min(co[3], co[6]));
            tb[1] = std::max(co[0], std::max(co[3], co[6]));
            tb[2] = std::min(co[1], std::min(co[4], co[7]));
            tb[3] = std::max(co[1], std::max(co[4], co[7]));
            tb[4] = std::min(co[2], std::min(co[5], co[8]));
            tb[5] = std::max(co[2], std::max(co[5], co[8]));
            if (fin) {
                for (int k = 0; k < 9; ++k) {
                    if (!std::isfinite(co[k])) {
                        fin = false;
                        break;
                    }
                }
                if (fin && !(std::isfinite(tn[0]) && std::isfinite(tn[1]) && std::isfinite(tn[2]))) {
                    fin = false;
                }
            }
        }
        all_finite = fin;
        constexpr int64_t MAX_BLOCKS = 262144;
        const int64_t max_refs = std::max<int64_t>(n_tris * 12, 65536);

        // Pick finest power-of-2 block shift (0 -> 1x1x1, 1 -> 2x2x2, 2 -> 4x4x4) that fits memory & ref budget.
        for (int s = 0; s <= 2; ++s) {
            int64_t bmin[3] = {
                floor_div_pow2(lo[0], s),
                floor_div_pow2(lo[1], s),
                floor_div_pow2(lo[2], s),
            };
            int64_t bmax[3] = {
                floor_div_pow2(hi[0], s),
                floor_div_pow2(hi[1], s),
                floor_div_pow2(hi[2], s),
            };
            for (int64_t t = 1; t < n_tris; ++t) {
                for (int a = 0; a < 3; ++a) {
                    const int64_t bl = floor_div_pow2(lo[t * 3 + a], s);
                    const int64_t bh = floor_div_pow2(hi[t * 3 + a], s);
                    if (bl < bmin[a]) bmin[a] = bl;
                    if (bh > bmax[a]) bmax[a] = bh;
                }
            }
            const int64_t s0 = bmax[0] - bmin[0] + 1;
            const int64_t s1 = bmax[1] - bmin[1] + 1;
            const int64_t s2 = bmax[2] - bmin[2] + 1;
            if (!(s0 > 0 && s1 > 0 && s2 > 0 && s0 <= MAX_BLOCKS / s1 && s0 * s1 <= MAX_BLOCKS / s2)) {
                continue;
            }
            int64_t total_refs = 0;
            bool too_many = false;
            for (int64_t t = 0; t < n_tris; ++t) {
                const int64_t dx = floor_div_pow2(hi[t * 3 + 0], s) - floor_div_pow2(lo[t * 3 + 0], s) + 1;
                const int64_t dy = floor_div_pow2(hi[t * 3 + 1], s) - floor_div_pow2(lo[t * 3 + 1], s) + 1;
                const int64_t dz = floor_div_pow2(hi[t * 3 + 2], s) - floor_div_pow2(lo[t * 3 + 2], s) + 1;
                total_refs += dx * dy * dz;
                if (s < 2 && total_refs > max_refs) {
                    too_many = true;
                    break;
                }
            }
            if (too_many) continue;

            const int64_t n_blocks = s0 * s1 * s2;
            blk_head = static_cast<int32_t*>(std::calloc(static_cast<size_t>(n_blocks + 1), sizeof(int32_t)));
            if (!blk_head) return false;
            for (int64_t t = 0; t < n_tris; ++t) {
                const int64_t x0 = floor_div_pow2(lo[t * 3 + 0], s) - bmin[0];
                const int64_t x1 = floor_div_pow2(hi[t * 3 + 0], s) - bmin[0];
                const int64_t y0 = floor_div_pow2(lo[t * 3 + 1], s) - bmin[1];
                const int64_t y1 = floor_div_pow2(hi[t * 3 + 1], s) - bmin[1];
                const int64_t z0 = floor_div_pow2(lo[t * 3 + 2], s) - bmin[2];
                const int64_t z1 = floor_div_pow2(hi[t * 3 + 2], s) - bmin[2];
                for (int64_t bx = x0; bx <= x1; ++bx) {
                    for (int64_t by = y0; by <= y1; ++by) {
                        const int64_t base = (bx * s1 + by) * s2;
                        for (int64_t bz = z0; bz <= z1; ++bz) {
                            blk_head[base + bz + 1]++;
                        }
                    }
                }
            }
            for (int64_t b = 1; b <= n_blocks; ++b) {
                blk_head[b] += blk_head[b - 1];
            }
            blk_items = static_cast<int32_t*>(
                std::malloc(static_cast<size_t>(total_refs > 0 ? total_refs : 1) * sizeof(int32_t))
            );
            int32_t* blk_cur = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_blocks) * sizeof(int32_t)));
            if (!blk_items || !blk_cur) {
                std::free(blk_cur);
                destroy_blocks();
                return false;
            }
            std::memcpy(blk_cur, blk_head, static_cast<size_t>(n_blocks) * sizeof(int32_t));
            for (int64_t t = 0; t < n_tris; ++t) {
                const int64_t x0 = floor_div_pow2(lo[t * 3 + 0], s) - bmin[0];
                const int64_t x1 = floor_div_pow2(hi[t * 3 + 0], s) - bmin[0];
                const int64_t y0 = floor_div_pow2(lo[t * 3 + 1], s) - bmin[1];
                const int64_t y1 = floor_div_pow2(hi[t * 3 + 1], s) - bmin[1];
                const int64_t z0 = floor_div_pow2(lo[t * 3 + 2], s) - bmin[2];
                const int64_t z1 = floor_div_pow2(hi[t * 3 + 2], s) - bmin[2];
                for (int64_t bx = x0; bx <= x1; ++bx) {
                    for (int64_t by = y0; by <= y1; ++by) {
                        const int64_t base = (bx * s1 + by) * s2;
                        for (int64_t bz = z0; bz <= z1; ++bz) {
                            blk_items[blk_cur[base + bz]++] = static_cast<int32_t>(t);
                        }
                    }
                }
            }
            std::free(blk_cur);
            col_nonempty = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(s0 * s1), 1));
            if (col_nonempty) {
                for (int64_t bx = 0; bx < s0; ++bx) {
                    for (int64_t by = 0; by < s1; ++by) {
                        const int64_t base = (bx * s1 + by) * s2;
                        if (blk_head[base + s2] > blk_head[base]) {
                            col_nonempty[bx * s1 + by] = 1;
                        }
                    }
                }
            }
            shift = s;
            blo_min[0] = bmin[0];
            blo_min[1] = bmin[1];
            blo_min[2] = bmin[2];
            bs0 = s0;
            bs1 = s1;
            bs2 = s2;
            use_blocks = true;
            return true;
        }
        return true;
    }
};

struct DamageVotesHandle {
    double* corners;
    double* edges;
    double* tnormals;
    int64_t* lo;
    int64_t* hi;
    int32_t* rank;
    int32_t* pair_id;
    VotesIndex index;
};

static int32_t damage_votes_query_impl(
    const VotesIndex& vi,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    double cell,
    double facing_weight,
    int32_t has_reach,
    double reach,
    int32_t* out_pair,
    uint8_t* out_slow
) {
    if (n_q <= 0) return 0;
    if (vi.n_tris <= 0 || !(std::isfinite(cell) && cell > 0.0)) {
        for (int64_t i = 0; i < n_q; ++i) {
            out_pair[i] = -1;
            out_slow[i] = 0;
        }
        return 0;
    }

    uint32_t* seen_gen = nullptr;
    if (vi.use_blocks) {
        seen_gen = static_cast<uint32_t*>(std::calloc(static_cast<size_t>(vi.n_tris), sizeof(uint32_t)));
        if (!seen_gen) return -1;
    }

    const double* corners = vi.corners;
    const double* edges = vi.edges;
    const double* tnormals = vi.tnormals;
    const int64_t* lo = vi.lo;
    const int64_t* hi = vi.hi;
    const int32_t* rank = vi.rank;
    const int32_t* pair_id = vi.pair_id;
    const int64_t n_tris = vi.n_tris;
    const int shift = vi.shift;
    const bool use_blocks = vi.use_blocks;
    const int64_t blo0 = vi.blo_min[0], blo1 = vi.blo_min[1], blo2 = vi.blo_min[2];
    const int64_t bs0 = vi.bs0, bs1 = vi.bs1, bs2 = vi.bs2;
    const int32_t* blk_head = vi.blk_head;
    const int32_t* blk_items = vi.blk_items;
    const uint8_t* col_nonempty = vi.col_nonempty;

    struct VoteCand {
        double score;
        int32_t rank;
        int32_t pair;
        int32_t dlo;
        int32_t dhi;
    };
    struct DefCand {
        int32_t t;
        int32_t dlo;
        int32_t dhi;
        double box_d2;
        double pen;
    };
    PodBuf<VoteCand> cands;
    PodBuf<VoteCand> active;
    PodBuf<DefCand> deferred;
    const double* tbox = vi.tbox;
    const bool tri_fin = vi.all_finite && (tbox != nullptr);
    uint32_t gen = 0;
    const double inv_cell = 1.0 / cell;
    double limit[8];
    for (int r = 0; r < 8; ++r) limit[r] = static_cast<double>(r) * cell;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];
        const bool can_reject = tri_fin && (!has || (std::isfinite(nx) && std::isfinite(ny) && std::isfinite(nz)));
        out_pair[qi] = -1;
        out_slow[qi] = 0;
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz))) {
            out_slow[qi] = 1;
            continue;
        }
        const int64_t qk0 = static_cast<int64_t>(std::floor(px * inv_cell));
        const int64_t qk1 = static_cast<int64_t>(std::floor(py * inv_cell));
        const int64_t qk2 = static_cast<int64_t>(std::floor(pz * inv_cell));

        cands.len = 0;
        deferred.len = 0;
        if (use_blocks) {
            if (++gen == 0) {
                std::memset(seen_gen, 0, static_cast<size_t>(n_tris) * sizeof(uint32_t));
                gen = 1;
            }
        }

        bool bad = false;
        int32_t stop_r = -1;
        int32_t prev_rmax = -1;

        for (int32_t rmax = 0; rmax <= 7; ++rmax) {
            const double lim_rmax = limit[rmax];
            // Track 3rd-best score at this ring so once 3 votes <= lim_rmax exist, we prune
            // remaining triangles tightly against top3[2] instead of lim_rmax.
            double top3[3] = {HUGE_VAL, HUGE_VAL, HUGE_VAL};
            auto add_top3 = [&](double sc, int32_t mult) {
                if (sc > lim_rmax || sc >= top3[2] || mult <= 0) return;
                const int32_t reps = (mult > 3) ? 3 : mult;
                for (int32_t k = 0; k < reps && sc < top3[2]; ++k) {
                    if (sc < top3[0]) {
                        top3[2] = top3[1];
                        top3[1] = top3[0];
                        top3[0] = sc;
                    } else if (sc < top3[1]) {
                        top3[2] = top3[1];
                        top3[1] = sc;
                    } else {
                        top3[2] = sc;
                    }
                }
            };
            for (int64_t c = 0; c < cands.len; ++c) {
                const VoteCand& vc = cands.data[c];
                if (vc.score <= lim_rmax && vc.dlo <= rmax) {
                    const int32_t m = ((vc.dhi < rmax) ? vc.dhi : rmax) - vc.dlo + 1;
                    add_top3(vc.score, m);
                }
            }

            // Drain any deferred triangles that could now contribute at this rmax (no sqrt!).
            if (deferred.len > 0) {
                int64_t keep_n = 0;
                for (int64_t di = 0; di < deferred.len && !bad; ++di) {
                    const DefCand dc = deferred.data[di];
                    const bool have3 = (top3[2] <= lim_rmax);
                    const double eff_lim = have3 ? top3[2] : lim_rmax;
                    const double budget = (eff_lim - dc.pen) + 1e-9;
                    if (budget <= 0.0 || dc.box_d2 > budget * budget) {
                        if (!have3) deferred.data[keep_n++] = dc;
                        continue;
                    }
                    const int64_t t = dc.t;
                    const double* co = corners + t * 9;
                    const double* ed = edges + t * 6;
                    double b0, b1, b2;
                    const double d = closest_on_tri(
                        px, py, pz,
                        co[0], co[1], co[2],
                        co[3], co[4], co[5],
                        co[6], co[7], co[8],
                        ed[0], ed[1], ed[2],
                        ed[3], ed[4], ed[5],
                        b0, b1, b2
                    );
                    const double score = std::sqrt(d) + dc.pen;
                    if (!std::isfinite(score)) {
                        bad = true;
                        break;
                    }
                    cands.push({score, rank[t], pair_id[t], dc.dlo, dc.dhi});
                    if (score <= lim_rmax && dc.dlo <= rmax) {
                        const int32_t m = ((dc.dhi < rmax) ? dc.dhi : rmax) - dc.dlo + 1;
                        add_top3(score, m);
                    }
                }
                deferred.len = keep_n;
                if (bad) break;
            }

            auto eval_tri = [&](int64_t t) {
                if (use_blocks) {
                    if (seen_gen[t] == gen) return;
                }
                const int64_t dl0 = lo[t * 3 + 0] - qk0;
                const int64_t dh0 = qk0 - hi[t * 3 + 0];
                const int64_t dl1 = lo[t * 3 + 1] - qk1;
                const int64_t dh1 = qk1 - hi[t * 3 + 1];
                const int64_t dl2 = lo[t * 3 + 2] - qk2;
                const int64_t dh2 = qk2 - hi[t * 3 + 2];
                const int64_t dmin = std::max<int64_t>(
                    0, std::max(std::max(dl0, dh0), std::max(std::max(dl1, dh1), std::max(dl2, dh2)))
                );
                if (dmin > rmax) return;
                if (!use_blocks && dmin <= prev_rmax) return;
                if (use_blocks) {
                    seen_gen[t] = gen;
                }
                const double* tn = tnormals + t * 3;
                const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
                const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
                const int64_t dmax = std::max(
                    std::max(std::llabs(dl0), std::llabs(dh0)),
                    std::max(std::max(std::llabs(dl1), std::llabs(dh1)), std::max(std::llabs(dl2), std::llabs(dh2)))
                );
                const int32_t dhi_c = dmax > 7 ? 7 : static_cast<int32_t>(dmax);
                if (can_reject) {
                    const double* tb = tbox + t * 6;
                    const double bx = (px < tb[0]) ? (tb[0] - px) : ((px > tb[1]) ? (px - tb[1]) : 0.0);
                    const double by = (py < tb[2]) ? (tb[2] - py) : ((py > tb[3]) ? (py - tb[3]) : 0.0);
                    const double bz = (pz < tb[4]) ? (tb[4] - pz) : ((pz > tb[5]) ? (pz - tb[5]) : 0.0);
                    const double box_d2 = (bx * bx + by * by) + bz * bz;
                    const bool have3 = (top3[2] <= lim_rmax);
                    if (have3) {
                        const double bt = (top3[2] - pen) + 1e-9;
                        if (bt <= 0.0 || box_d2 > bt * bt) {
                            return;
                        }
                    } else {
                        const double b7 = (limit[7] - pen) + 1e-9;
                        if (b7 <= 0.0 || box_d2 > b7 * b7) {
                            return;
                        }
                        const double br = (lim_rmax - pen) + 1e-9;
                        if (br <= 0.0 || box_d2 > br * br) {
                            deferred.push({static_cast<int32_t>(t), static_cast<int32_t>(dmin), dhi_c, box_d2, pen});
                            return;
                        }
                    }
                }
                const double* co = corners + t * 9;
                const double* ed = edges + t * 6;
                double b0, b1, b2;
                const double d = closest_on_tri(
                    px, py, pz,
                    co[0], co[1], co[2],
                    co[3], co[4], co[5],
                    co[6], co[7], co[8],
                    ed[0], ed[1], ed[2],
                    ed[3], ed[4], ed[5],
                    b0, b1, b2
                );
                const double score = std::sqrt(d) + pen;
                if (!std::isfinite(score)) {
                    bad = true;
                    return;
                }
                cands.push({score, rank[t], pair_id[t], static_cast<int32_t>(dmin), dhi_c});
                if (score <= lim_rmax) {
                    const int32_t m = ((dhi_c < rmax) ? dhi_c : rmax) - static_cast<int32_t>(dmin) + 1;
                    add_top3(score, m);
                }
            };

            if (use_blocks) {
                const int64_t bx0 = std::max<int64_t>(0, floor_div_pow2(qk0 - rmax, shift) - blo0);
                const int64_t bx1 = std::min<int64_t>(bs0 - 1, floor_div_pow2(qk0 + rmax, shift) - blo0);
                const int64_t by0 = std::max<int64_t>(0, floor_div_pow2(qk1 - rmax, shift) - blo1);
                const int64_t by1 = std::min<int64_t>(bs1 - 1, floor_div_pow2(qk1 + rmax, shift) - blo1);
                const int64_t bz0 = std::max<int64_t>(0, floor_div_pow2(qk2 - rmax, shift) - blo2);
                const int64_t bz1 = std::min<int64_t>(bs2 - 1, floor_div_pow2(qk2 + rmax, shift) - blo2);

                const int64_t blk_w = static_cast<int64_t>(1) << shift;
                int64_t sx0 = 1, sx1 = 0, sy0 = 1, sy1 = 0, sz0 = 1, sz1 = 0;
                if (prev_rmax >= 0) {
                    sx0 = floor_div_pow2(qk0 - prev_rmax + blk_w - 1, shift) - blo0;
                    sx1 = floor_div_pow2(qk0 + prev_rmax - (blk_w - 1), shift) - blo0;
                    sy0 = floor_div_pow2(qk1 - prev_rmax + blk_w - 1, shift) - blo1;
                    sy1 = floor_div_pow2(qk1 + prev_rmax - (blk_w - 1), shift) - blo1;
                    sz0 = floor_div_pow2(qk2 - prev_rmax + blk_w - 1, shift) - blo2;
                    sz1 = floor_div_pow2(qk2 + prev_rmax - (blk_w - 1), shift) - blo2;
                }
                const bool has_skip = (sx0 <= sx1 && sy0 <= sy1 && sz0 <= sz1);

                for (int64_t bx = bx0; bx <= bx1 && !bad; ++bx) {
                    const bool in_x = has_skip && (bx >= sx0 && bx <= sx1);
                    const int64_t col_x = bx * bs1;
                    for (int64_t by = by0; by <= by1 && !bad; ++by) {
                        if (col_nonempty && !col_nonempty[col_x + by]) continue;
                        const bool in_xy = in_x && (by >= sy0 && by <= sy1);
                        const int64_t base = (col_x + by) * bs2;
                        for (int64_t bz = bz0; bz <= bz1 && !bad; ++bz) {
                            if (in_xy && bz >= sz0 && bz <= sz1) continue;
                            const int64_t bid = base + bz;
                            const int32_t st = blk_head[bid];
                            const int32_t en = blk_head[bid + 1];
                            for (int32_t p = st; p < en && !bad; ++p) {
                                eval_tri(blk_items[p]);
                            }
                        }
                    }
                }
            } else {
                for (int64_t t = 0; t < n_tris && !bad; ++t) {
                    eval_tri(t);
                }
            }
            if (bad) break;

            if (top3[2] <= lim_rmax) {
                stop_r = rmax;
                break;
            }
            prev_rmax = rmax;
        }

        if (bad || stop_r < 0) {
            out_slow[qi] = 1;
            continue;
        }

        const double lim_s = limit[stop_r];
        active.len = 0;
        for (int64_t c = 0; c < cands.len; ++c) {
            const VoteCand& vc = cands.data[c];
            if (vc.score <= lim_s && vc.dlo <= stop_r) {
                const int32_t m = ((vc.dhi < stop_r) ? vc.dhi : stop_r) - vc.dlo + 1;
                if (m > 0) {
                    active.push({vc.score, vc.rank, vc.pair, m, 0});
                }
            }
        }
        std::sort(active.data, active.data + active.len, [](const VoteCand& a, const VoteCand& b) {
            return (a.score < b.score) || (a.score == b.score && a.rank < b.rank);
        });

        int32_t v_pair[3];
        double v_weight[3];
        int32_t n_pairs = 0;
        int32_t taken = 0;
        for (int64_t c = 0; c < active.len && taken < 3; ++c) {
            const VoteCand& vc = active.data[c];
            const int32_t take = std::min<int32_t>(vc.dlo, 3 - taken);
            taken += take;
            if (has_reach && vc.score > reach) continue;
            const double w = 1.0 / (vc.score + 0.005);
            for (int32_t rep = 0; rep < take; ++rep) {
                int32_t slot = -1;
                for (int32_t k = 0; k < n_pairs; ++k) {
                    if (v_pair[k] == vc.pair) {
                        slot = k;
                        break;
                    }
                }
                if (slot < 0) {
                    v_pair[n_pairs] = vc.pair;
                    v_weight[n_pairs] = w;
                    ++n_pairs;
                } else {
                    v_weight[slot] += w;
                }
            }
        }
        if (n_pairs > 0) {
            int32_t best_k = 0;
            for (int32_t k = 1; k < n_pairs; ++k) {
                if (v_weight[k] > v_weight[best_k]) best_k = k;
            }
            out_pair[qi] = v_pair[best_k];
        }
    }

    cands.destroy();
    active.destroy();
    deferred.destroy();
    std::free(seen_gen);
    return 0;
}

}  // namespace

// Persistent handle for DamagePlan._votes avoiding repeated CSR block-index builds across queries.
DSFF_API void* dsff_damage_votes_create(
    const double* corners,
    const double* edges,
    const double* tnormals,
    const int64_t* lo,
    const int64_t* hi,
    const int32_t* rank,
    const int32_t* pair_id,
    int64_t n_tris
) {
    if (n_tris < 0 || n_tris > INT32_MAX) return nullptr;
    if (n_tris > 0 && (!corners || !edges || !tnormals || !lo || !hi || !rank || !pair_id)) return nullptr;

    DamageVotesHandle* h = static_cast<DamageVotesHandle*>(std::calloc(1, sizeof(DamageVotesHandle)));
    if (!h) return nullptr;
    if (n_tris > 0) {
        const size_t c_bytes = static_cast<size_t>(n_tris) * 9 * sizeof(double);
        const size_t e_bytes = static_cast<size_t>(n_tris) * 6 * sizeof(double);
        const size_t n_bytes = static_cast<size_t>(n_tris) * 3 * sizeof(double);
        const size_t lh_bytes = static_cast<size_t>(n_tris) * 3 * sizeof(int64_t);
        const size_t i32_bytes = static_cast<size_t>(n_tris) * sizeof(int32_t);
        h->corners = static_cast<double*>(std::malloc(c_bytes));
        h->edges = static_cast<double*>(std::malloc(e_bytes));
        h->tnormals = static_cast<double*>(std::malloc(n_bytes));
        h->lo = static_cast<int64_t*>(std::malloc(lh_bytes));
        h->hi = static_cast<int64_t*>(std::malloc(lh_bytes));
        h->rank = static_cast<int32_t*>(std::malloc(i32_bytes));
        h->pair_id = static_cast<int32_t*>(std::malloc(i32_bytes));
        if (!h->corners || !h->edges || !h->tnormals || !h->lo || !h->hi || !h->rank || !h->pair_id) {
            std::free(h->corners);
            std::free(h->edges);
            std::free(h->tnormals);
            std::free(h->lo);
            std::free(h->hi);
            std::free(h->rank);
            std::free(h->pair_id);
            std::free(h);
            return nullptr;
        }
        std::memcpy(h->corners, corners, c_bytes);
        std::memcpy(h->edges, edges, e_bytes);
        std::memcpy(h->tnormals, tnormals, n_bytes);
        std::memcpy(h->lo, lo, lh_bytes);
        std::memcpy(h->hi, hi, lh_bytes);
        std::memcpy(h->rank, rank, i32_bytes);
        std::memcpy(h->pair_id, pair_id, i32_bytes);
    }
    h->index.corners = h->corners;
    h->index.edges = h->edges;
    h->index.tnormals = h->tnormals;
    h->index.lo = h->lo;
    h->index.hi = h->hi;
    h->index.rank = h->rank;
    h->index.pair_id = h->pair_id;
    h->index.n_tris = n_tris;
    if (!h->index.build_blocks()) {
        std::free(h->corners);
        std::free(h->edges);
        std::free(h->tnormals);
        std::free(h->lo);
        std::free(h->hi);
        std::free(h->rank);
        std::free(h->pair_id);
        std::free(h);
        return nullptr;
    }
    return h;
}

DSFF_API int32_t dsff_damage_votes_query(
    const void* handle,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    double cell,
    double facing_weight,
    int32_t has_reach,
    double reach,
    int32_t* out_pair,
    uint8_t* out_slow
) {
    if (!handle) return -2;
    const DamageVotesHandle* h = static_cast<const DamageVotesHandle*>(handle);
    return damage_votes_query_impl(
        h->index, q_pts, has_nrm, nrm_pts, n_q, cell, facing_weight, has_reach, reach, out_pair, out_slow
    );
}

DSFF_API void dsff_damage_votes_destroy(void* handle) {
    if (!handle) return;
    DamageVotesHandle* h = static_cast<DamageVotesHandle*>(handle);
    h->index.destroy_blocks();
    std::free(h->pair_id);
    std::free(h->rank);
    std::free(h->hi);
    std::free(h->lo);
    std::free(h->tnormals);
    std::free(h->edges);
    std::free(h->corners);
    std::free(h);
}

// 3. Exact triangle-box Chebyshev-ring panel voting matching damage.plan.DamagePlan._votes.
// corners: (n_tris, 9); edges: (n_tris, 6); tnormals: (n_tris, 3)
// lo, hi: (n_tris, 3) int64; rank, pair_id: (n_tris,) int32
// q_pts: (n_q, 3); has_nrm: (n_q,) uint8; nrm_pts: (n_q, 3)
// out_pair: (n_q,) int32 (-1 if None); out_slow: (n_q,) uint8 (1 if fallback to _vote needed)
DSFF_API int32_t dsff_damage_votes(
    const double* corners,
    const double* edges,
    const double* tnormals,
    const int64_t* lo,
    const int64_t* hi,
    const int32_t* rank,
    const int32_t* pair_id,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    double cell,
    double facing_weight,
    int32_t has_reach,
    double reach,
    int32_t* out_pair,
    uint8_t* out_slow
) {
    if (n_q <= 0) return 0;
    if (n_tris <= 0 || !(std::isfinite(cell) && cell > 0.0)) {
        for (int64_t i = 0; i < n_q; ++i) {
            out_pair[i] = -1;
            out_slow[i] = 0;
        }
        return 0;
    }
    VotesIndex vi;
    vi.corners = corners;
    vi.edges = edges;
    vi.tnormals = tnormals;
    vi.lo = lo;
    vi.hi = hi;
    vi.rank = rank;
    vi.pair_id = pair_id;
    vi.n_tris = n_tris;
    if (!vi.build_blocks()) return -1;
    const int32_t rc = damage_votes_query_impl(
        vi, q_pts, has_nrm, nrm_pts, n_q, cell, facing_weight, has_reach, reach, out_pair, out_slow
    );
    vi.destroy_blocks();
    return rc;
}

// Exact bit-for-bit implementation of DamagePlan._border_motion's 27-neighbor spatial search.
// pts: (n_pts, 3) float64; pair_ids: (n_pts,) int32; seam_border: float64.
// out_best_m: (n_pts,) int32: >= 0 nearest rigid index with different pair, -1 none, -2 tie/boundary fallback.
DSFF_API int32_t dsff_border_motion(
    const double* pts,
    const int32_t* pair_ids,
    int64_t n_pts,
    double seam_border,
    int32_t* out_best_m
) {
    if (n_pts <= 0) return 0;
    if (!(std::isfinite(seam_border) && seam_border > 0.0)) return -2;

    PodBuf<int64_t> keys;
    if (!keys.reserve(n_pts * 3)) return -1;
    int64_t lo0 = INT64_MAX, lo1 = INT64_MAX, lo2 = INT64_MAX;
    int64_t hi0 = INT64_MIN, hi1 = INT64_MIN, hi2 = INT64_MIN;
    for (int64_t i = 0; i < n_pts; ++i) {
        const double x = pts[i * 3 + 0];
        const double y = pts[i * 3 + 1];
        const double z = pts[i * 3 + 2];
        if (!(std::isfinite(x) && std::isfinite(y) && std::isfinite(z))) {
            keys.destroy();
            return -2;
        }
        const int64_t kx = static_cast<int64_t>(std::floor(x / seam_border));
        const int64_t ky = static_cast<int64_t>(std::floor(y / seam_border));
        const int64_t kz = static_cast<int64_t>(std::floor(z / seam_border));
        keys.data[i * 3 + 0] = kx;
        keys.data[i * 3 + 1] = ky;
        keys.data[i * 3 + 2] = kz;
        if (kx < lo0) lo0 = kx;
        if (ky < lo1) lo1 = ky;
        if (kz < lo2) lo2 = kz;
        if (kx > hi0) hi0 = kx;
        if (ky > hi1) hi1 = ky;
        if (kz > hi2) hi2 = kz;
    }

    const int64_t s0 = hi0 - lo0 + 1;
    const int64_t s1 = hi1 - lo1 + 1;
    const int64_t s2 = hi2 - lo2 + 1;
    if (s0 <= 0 || s1 <= 0 || s2 <= 0) {
        keys.destroy();
        return -2;
    }
    if (s0 > INT64_MAX / s1 || s0 * s1 > INT64_MAX / s2) {
        keys.destroy();
        return -2;
    }

    struct CellItem {
        int64_t code;
        int32_t idx;
    };
    PodBuf<CellItem> items;
    if (!items.reserve(n_pts)) {
        keys.destroy();
        return -1;
    }
    for (int64_t i = 0; i < n_pts; ++i) {
        const int64_t c0 = keys.data[i * 3 + 0] - lo0;
        const int64_t c1 = keys.data[i * 3 + 1] - lo1;
        const int64_t c2 = keys.data[i * 3 + 2] - lo2;
        items.data[i] = {(c0 * s1 + c1) * s2 + c2, static_cast<int32_t>(i)};
    }
    std::sort(items.data, items.data + n_pts, [](const CellItem& a, const CellItem& b) {
        return (a.code < b.code) || (a.code == b.code && a.idx < b.idx);
    });

    PodBuf<int64_t> c_code;
    PodBuf<int32_t> c_start;
    PodBuf<int32_t> c_count;
    if (!c_code.reserve(n_pts) || !c_start.reserve(n_pts) || !c_count.reserve(n_pts)) {
        keys.destroy();
        items.destroy();
        c_code.destroy();
        c_start.destroy();
        c_count.destroy();
        return -1;
    }
    int64_t n_cells = 0;
    for (int64_t i = 0; i < n_pts;) {
        const int64_t code = items.data[i].code;
        int64_t j = i + 1;
        while (j < n_pts && items.data[j].code == code) ++j;
        c_code.data[n_cells] = code;
        c_start.data[n_cells] = static_cast<int32_t>(i);
        c_count.data[n_cells] = static_cast<int32_t>(j - i);
        ++n_cells;
        i = j;
    }

    const int64_t total_grid = s0 * s1 * s2;
    int32_t* dense = nullptr;
    if (total_grid <= 2000000) {
        dense = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total_grid) * sizeof(int32_t)));
        if (dense) {
            std::fill(dense, dense + total_grid, -1);
            for (int64_t c = 0; c < n_cells; ++c) {
                dense[c_code.data[c]] = static_cast<int32_t>(c);
            }
        }
    }

    constexpr double TOL = 1e-12;
    const double lim_hi = seam_border + TOL;
    const double lim_hi2 = lim_hi * lim_hi;

    for (int64_t i = 0; i < n_pts; ++i) {
        const double px = pts[i * 3 + 0];
        const double py = pts[i * 3 + 1];
        const double pz = pts[i * 3 + 2];
        const int32_t pi = pair_ids[i];
        const int64_t kx = keys.data[i * 3 + 0];
        const int64_t ky = keys.data[i * 3 + 1];
        const int64_t kz = keys.data[i * 3 + 2];

        double best_d = HUGE_VAL;
        int32_t best_m = -1;
        bool ambig = false;

        for (int dx = -1; dx <= 1 && !ambig; ++dx) {
            const int64_t nx = kx + dx;
            if (nx < lo0 || nx > hi0) continue;
            const int64_t xoff = (nx - lo0) * s1;
            for (int dy = -1; dy <= 1 && !ambig; ++dy) {
                const int64_t ny = ky + dy;
                if (ny < lo1 || ny > hi1) continue;
                const int64_t xyoff = (xoff + (ny - lo1)) * s2;
                for (int dz = -1; dz <= 1; ++dz) {
                    const int64_t nz = kz + dz;
                    if (nz < lo2 || nz > hi2) continue;
                    const int64_t code = xyoff + (nz - lo2);
                    int32_t ci = -1;
                    if (dense) {
                        ci = dense[code];
                    } else {
                        const int64_t* it = std::lower_bound(c_code.data, c_code.data + n_cells, code);
                        if (it != c_code.data + n_cells && *it == code) {
                            ci = static_cast<int32_t>(it - c_code.data);
                        }
                    }
                    if (ci < 0) continue;
                    const int32_t st = c_start.data[ci];
                    const int32_t en = st + c_count.data[ci];
                    for (int32_t pos = st; pos < en; ++pos) {
                        const int32_t m = items.data[pos].idx;
                        if (pair_ids[m] == pi) continue;
                        const double mx = pts[m * 3 + 0];
                        const double my = pts[m * 3 + 1];
                        const double mz = pts[m * 3 + 2];
                        const double ex = mx - px;
                        const double ey = my - py;
                        const double ez = mz - pz;
                        const double d2 = (ex * ex + ey * ey) + ez * ez;
                        if (d2 > lim_hi2) continue;
                        double d = std::sqrt(d2);
                        // Resolve near-boundary or near-tie in exact Python cell & index order using math_dist3.
                        if (std::fabs(d - seam_border) <= TOL || (best_m >= 0 && std::fabs(d - best_d) <= TOL)) {
                            d = math_dist3(mx, my, mz, px, py, pz);
                            if (best_m >= 0) {
                                const double bd_exact = math_dist3(
                                    pts[best_m * 3 + 0], pts[best_m * 3 + 1], pts[best_m * 3 + 2], px, py, pz
                                );
                                best_d = bd_exact;
                            }
                            if (std::fabs(d - seam_border) <= 1e-15 * (1.0 + seam_border)) {
                                ambig = true;
                                break;
                            }
                            if (d <= seam_border) {
                                if (best_m >= 0 && pair_ids[m] != pair_ids[best_m] &&
                                    std::fabs(d - best_d) <= 1e-15 * (1.0 + best_d) &&
                                    (mx != pts[best_m * 3 + 0] || my != pts[best_m * 3 + 1] || mz != pts[best_m * 3 + 2])) {
                                    ambig = true;
                                    break;
                                }
                                if (best_m < 0 || d < best_d) {
                                    best_d = d;
                                    best_m = m;
                                }
                            }
                        } else if (d <= seam_border) {
                            if (best_m < 0 || d < best_d) {
                                best_d = d;
                                best_m = m;
                            }
                        }
                    }
                    if (ambig) break;
                }
            }
        }
        out_best_m[i] = ambig ? -2 : best_m;
    }

    std::free(dense);
    keys.destroy();
    items.destroy();
    c_code.destroy();
    c_start.destroy();
    c_count.destroy();
    return 0;
}

// Exact bit-for-bit C++ replacement for convert/damage/plan.py:_write_normal_deltas.
// buf: vertex buffer bytes (modified in-place at v_arr[i] * stride + o5 + 2..3).
// tri_loc: (n_tris * 3) int32 local indices into 0..nv-1.
// pos, dmg: (nv * 3) float64; v_arr: (nv,) int64 vertex indices into buf.
DSFF_API int32_t dsff_damage_normal_deltas(
    uint8_t* buf,
    int64_t buf_len,
    int32_t stride,
    int32_t o5,
    const int32_t* tri_loc,
    int64_t n_tris,
    const int64_t* v_arr,
    const double* pos,
    const double* dmg,
    int64_t nv,
    int32_t same_pos
) {
    if (nv < 0 || n_tris < 0 || stride <= 0 || o5 < 0 || o5 + 4 > stride) return -2;
    if (nv == 0) return 0;
    if (!buf || !v_arr || !pos || !dmg || (n_tris > 0 && !tri_loc)) return -2;

    double n0_stk[2048 * 3];
    double n1_stk[2048 * 3];
    double* n0 = nullptr;
    double* n1 = nullptr;
    if (nv <= 2048) {
        n0 = n0_stk;
        std::memset(n0, 0, static_cast<size_t>(nv) * 3 * sizeof(double));
        if (!same_pos) {
            n1 = n1_stk;
            std::memset(n1, 0, static_cast<size_t>(nv) * 3 * sizeof(double));
        }
    } else {
        n0 = static_cast<double*>(std::calloc(static_cast<size_t>(nv) * 3, sizeof(double)));
        n1 = same_pos ? nullptr : static_cast<double*>(std::calloc(static_cast<size_t>(nv) * 3, sizeof(double)));
        if (!n0 || (!same_pos && !n1)) {
            std::free(n0);
            std::free(n1);
            return -1;
        }
    }
    auto free_n = [&]() {
        if (n0 != n0_stk) std::free(n0);
        if (n1 && n1 != n1_stk) std::free(n1);
    };

    for (int64_t t = 0; t < n_tris; ++t) {
        const int32_t a = tri_loc[t * 3 + 0];
        const int32_t b = tri_loc[t * 3 + 1];
        const int32_t c = tri_loc[t * 3 + 2];
        if (a < 0 || a >= nv || b < 0 || b >= nv || c < 0 || c >= nv) {
            free_n();
            return -2;
        }
        const double* pa = pos + static_cast<int64_t>(a) * 3;
        const double* pb = pos + static_cast<int64_t>(b) * 3;
        const double* pc = pos + static_cast<int64_t>(c) * 3;
        const double e1x = pb[0] - pa[0], e1y = pb[1] - pa[1], e1z = pb[2] - pa[2];
        const double e2x = pc[0] - pa[0], e2y = pc[1] - pa[1], e2z = pc[2] - pa[2];
        const double fx = e1y * e2z - e1z * e2y;
        const double fy = e1z * e2x - e1x * e2z;
        const double fz = e1x * e2y - e1y * e2x;
        n0[static_cast<int64_t>(a) * 3 + 0] += fx;
        n0[static_cast<int64_t>(a) * 3 + 1] += fy;
        n0[static_cast<int64_t>(a) * 3 + 2] += fz;
        n0[static_cast<int64_t>(b) * 3 + 0] += fx;
        n0[static_cast<int64_t>(b) * 3 + 1] += fy;
        n0[static_cast<int64_t>(b) * 3 + 2] += fz;
        n0[static_cast<int64_t>(c) * 3 + 0] += fx;
        n0[static_cast<int64_t>(c) * 3 + 1] += fy;
        n0[static_cast<int64_t>(c) * 3 + 2] += fz;

        if (!same_pos) {
            const double* da = dmg + static_cast<int64_t>(a) * 3;
            const double* db = dmg + static_cast<int64_t>(b) * 3;
            const double* dc = dmg + static_cast<int64_t>(c) * 3;
            const double d1x = db[0] - da[0], d1y = db[1] - da[1], d1z = db[2] - da[2];
            const double d2x = dc[0] - da[0], d2y = dc[1] - da[1], d2z = dc[2] - da[2];
            const double gx = d1y * d2z - d1z * d2y;
            const double gy = d1z * d2x - d1x * d2z;
            const double gz = d1x * d2y - d1y * d2x;
            n1[static_cast<int64_t>(a) * 3 + 0] += gx;
            n1[static_cast<int64_t>(a) * 3 + 1] += gy;
            n1[static_cast<int64_t>(a) * 3 + 2] += gz;
            n1[static_cast<int64_t>(b) * 3 + 0] += gx;
            n1[static_cast<int64_t>(b) * 3 + 1] += gy;
            n1[static_cast<int64_t>(b) * 3 + 2] += gz;
            n1[static_cast<int64_t>(c) * 3 + 0] += gx;
            n1[static_cast<int64_t>(c) * 3 + 1] += gy;
            n1[static_cast<int64_t>(c) * 3 + 2] += gz;
        }
    }

    static constexpr double PI = 3.141592653589793238462643383279502884;
    static constexpr double TWO_PI = 2.0 * PI;
    const DmgNormalTables& tbl = dmg_normal_tables();
    const double* sn_sin = tbl.sn_sin;
    const double* sn_cos = tbl.sn_cos;

    auto py_mod_two_pi = [](double x) -> double {
        double r = std::fmod(x, TWO_PI);
        if (r < 0.0) r += TWO_PI;
        if (r >= TWO_PI) r = 0.0;
        return r;
    };

    for (int64_t i = 0; i < nv; ++i) {
        const int64_t off = v_arr[i] * static_cast<int64_t>(stride) + static_cast<int64_t>(o5);
        if (off < 0 || off + 4 > buf_len) {
            free_n();
            return -2;
        }
        const double x0 = n0[i * 3 + 0], y0 = n0[i * 3 + 1], z0 = n0[i * 3 + 2];
        const double l0 = std::sqrt((x0 * x0 + y0 * y0) + z0 * z0);
        if (same_pos) {
            if (!(l0 > 1e-12)) {
                buf[off + 2] = 128;
                buf[off + 3] = 128;
                continue;
            }
            const uint8_t b0 = buf[off + 0];
            const uint8_t b1 = buf[off + 1];
            const double sa0 = sn_sin[b0];
            const int s_idx = (sa0 < 0.0) ? 0 : ((sa0 > 0.0) ? 2 : 1);
            buf[off + 2] = tbl.same_d0[b0];
            buf[off + 3] = tbl.same_d1[s_idx][b1];
            continue;
        }
        const double x1 = n1[i * 3 + 0], y1 = n1[i * 3 + 1], z1 = n1[i * 3 + 2];
        const double l1 = std::sqrt((x1 * x1 + y1 * y1) + z1 * z1);
        if (!(l0 > 1e-12 && l1 > 1e-12)) {
            buf[off + 2] = 128;
            buf[off + 3] = 128;
            continue;
        }
        const uint8_t b0 = buf[off + 0];
        const uint8_t b1 = buf[off + 1];
        const double a0 = (static_cast<double>(b0) / 255.0) * TWO_PI - PI;
        const double a1 = (static_cast<double>(b1) / 255.0) * TWO_PI - PI;
        const double sa0 = sn_sin[b0];
        double vnx = sa0 * sn_sin[b1];
        double vny = sn_cos[b0];
        double vnz = sa0 * sn_cos[b1];
        const double il0 = 1.0 / l0;
        const double il1 = 1.0 / l1;
        const double f0x = x0 * il0, f0y = y0 * il0, f0z = z0 * il0;
        const double f1x = x1 * il1, f1y = y1 * il1, f1z = z1 * il1;
        const double cx = f0y * f1z - f0z * f1y;
        const double cy = f0z * f1x - f0x * f1z;
        const double cz = f0x * f1y - f0y * f1x;
        const double s = std::sqrt((cx * cx + cy * cy) + cz * cz);
        if (s >= 1e-9) {
            const double cr = (f0x * f1x + f0y * f1y) + f0z * f1z;
            const double omc = 1.0 - cr;
            const double kx = cx / s, ky = cy / s, kz = cz / s;
            const double kd = (kx * vnx + ky * vny) + kz * vnz;
            const double nx_r = vnx * cr + (ky * vnz - kz * vny) * s + kx * kd * omc;
            const double ny_r = vny * cr + (kz * vnx - kx * vnz) * s + ky * kd * omc;
            const double nz_r = vnz * cr + (kx * vny - ky * vnx) * s + kz * kd * omc;
            vnx = nx_r;
            vny = ny_r;
            vnz = nz_r;
        }
        const double ny_c = (vny < -1.0) ? -1.0 : ((vny > 1.0) ? 1.0 : vny);
        const double dp = py_mod_two_pi((std::acos(ny_c) - a0) + PI) - PI;
        const double da = py_mod_two_pi((std::atan2(vnx, vnz) - a1) + PI) - PI;
        double r0 = std::nearbyint(((dp + PI) / TWO_PI) * 255.0);
        if (r0 < 0.0) r0 = 0.0;
        else if (r0 > 255.0) r0 = 255.0;
        double r1 = std::nearbyint(((da + PI) / TWO_PI) * 255.0);
        if (r1 < 0.0) r1 = 0.0;
        else if (r1 > 255.0) r1 = 255.0;
        buf[off + 2] = static_cast<uint8_t>(r0);
        buf[off + 3] = static_cast<uint8_t>(r1);
    }

    free_n();
    return 0;
}

// Exact bit-for-bit replacement for convert/damage/plan.py:_pin_weights_batch / _pin_weight.
// Uses a 3D cell grid (cell = seam_reach) + SSE2 squared-distance scan over the 27 neighbor cells.
DSFF_API int32_t dsff_pin_weights(
    const double* pts,
    int64_t n_pts,
    const double* queries,
    int64_t n_q,
    double seam_reach,
    double* out_w
) {
    if (n_q < 0 || n_pts < 0 || !(std::isfinite(seam_reach) && seam_reach > 0.0)) return -2;
    if (n_q == 0) return 0;
    if (!queries || !out_w) return -2;
    if (n_pts == 0) {
        for (int64_t i = 0; i < n_q; ++i) out_w[i] = 1.0;
        return 0;
    }
    if (!pts) return -2;

    const double inv_r = 1.0 / seam_reach;
    const double r2_max = seam_reach * seam_reach;

    struct PinKey {
        int32_t cx, cy, cz;
        int32_t idx;
    };
    struct PinRun {
        int32_t cx, cy, cz;
        int32_t start, end;
    };

    PinKey* items = static_cast<PinKey*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(PinKey)));
    double* px = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
    double* py = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
    double* pz = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
    if (!items || !px || !py || !pz) {
        std::free(items);
        std::free(px);
        std::free(py);
        std::free(pz);
        return -1;
    }
    for (int64_t i = 0; i < n_pts; ++i) {
        items[i].cx = static_cast<int32_t>(std::floor(pts[i * 3 + 0] * inv_r));
        items[i].cy = static_cast<int32_t>(std::floor(pts[i * 3 + 1] * inv_r));
        items[i].cz = static_cast<int32_t>(std::floor(pts[i * 3 + 2] * inv_r));
        items[i].idx = static_cast<int32_t>(i);
    }
    std::sort(items, items + n_pts, [](const PinKey& a, const PinKey& b) {
        if (a.cx != b.cx) return a.cx < b.cx;
        if (a.cy != b.cy) return a.cy < b.cy;
        return a.cz < b.cz;
    });

    PodBuf<PinRun> runs;
    for (int64_t i = 0; i < n_pts;) {
        const int32_t cx = items[i].cx, cy = items[i].cy, cz = items[i].cz;
        int64_t j = i + 1;
        while (j < n_pts && items[j].cx == cx && items[j].cy == cy && items[j].cz == cz) ++j;
        for (int64_t k = i; k < j; ++k) {
            const int32_t orig = items[k].idx;
            px[k] = pts[orig * 3 + 0];
            py[k] = pts[orig * 3 + 1];
            pz[k] = pts[orig * 3 + 2];
        }
        if (!runs.push({cx, cy, cz, static_cast<int32_t>(i), static_cast<int32_t>(j)})) {
            runs.destroy();
            std::free(items);
            std::free(px);
            std::free(py);
            std::free(pz);
            return -1;
        }
        i = j;
    }
    std::free(items);

    auto hash3 = [](int32_t cx, int32_t cy, int32_t cz) -> uint64_t {
        uint64_t h = static_cast<uint64_t>(static_cast<uint32_t>(cx)) * 0x9E3779B185EBCA87ULL;
        h ^= static_cast<uint64_t>(static_cast<uint32_t>(cy)) * 0xC2B2AE3D27D4EB4FULL;
        h ^= static_cast<uint64_t>(static_cast<uint32_t>(cz)) * 0x165667B19E3779F9ULL;
        h ^= h >> 33;
        h *= 0xFF51AFD7ED558CCDULL;
        h ^= h >> 33;
        return h;
    };

    size_t cap = 16;
    while (cap < static_cast<size_t>(runs.len) * 2) cap <<= 1;
    const size_t mask = cap - 1;
    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!htab) {
        runs.destroy();
        std::free(px);
        std::free(py);
        std::free(pz);
        return -1;
    }
    for (size_t i = 0; i < cap; ++i) htab[i] = -1;
    for (int64_t r = 0; r < runs.len; ++r) {
        size_t slot = static_cast<size_t>(hash3(runs.data[r].cx, runs.data[r].cy, runs.data[r].cz)) & mask;
        while (htab[slot] != -1) slot = (slot + 1) & mask;
        htab[slot] = static_cast<int32_t>(r);
    }

    auto lookup = [&](int32_t cx, int32_t cy, int32_t cz) -> int32_t {
        size_t slot = static_cast<size_t>(hash3(cx, cy, cz)) & mask;
        while (htab[slot] != -1) {
            const int32_t r = htab[slot];
            if (runs.data[r].cx == cx && runs.data[r].cy == cy && runs.data[r].cz == cz) return r;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double qx = queries[qi * 3 + 0];
        const double qy = queries[qi * 3 + 1];
        const double qz = queries[qi * 3 + 2];
        const int32_t cx = static_cast<int32_t>(std::floor(qx * inv_r));
        const int32_t cy = static_cast<int32_t>(std::floor(qy * inv_r));
        const int32_t cz = static_cast<int32_t>(std::floor(qz * inv_r));

        double best2 = r2_max;
#if DSFF_HAS_SSE2
        const __m128d vqx = _mm_set1_pd(qx);
        const __m128d vqy = _mm_set1_pd(qy);
        const __m128d vqz = _mm_set1_pd(qz);
        __m128d vbest = _mm_set1_pd(r2_max);
#endif
        bool any_cell = false;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                for (int dz = -1; dz <= 1; ++dz) {
                    const int32_t r = lookup(cx + dx, cy + dy, cz + dz);
                    if (r < 0) continue;
                    any_cell = true;
                    const int32_t st = runs.data[r].start;
                    const int32_t en = runs.data[r].end;
                    int32_t k = st;
#if DSFF_HAS_SSE2
                    for (; k + 1 < en; k += 2) {
                        const __m128d ex = _mm_sub_pd(_mm_loadu_pd(px + k), vqx);
                        const __m128d ey = _mm_sub_pd(_mm_loadu_pd(py + k), vqy);
                        const __m128d ez = _mm_sub_pd(_mm_loadu_pd(pz + k), vqz);
                        const __m128d d2 = _mm_add_pd(_mm_add_pd(_mm_mul_pd(ex, ex), _mm_mul_pd(ey, ey)), _mm_mul_pd(ez, ez));
                        vbest = _mm_min_pd(vbest, d2);
                    }
#endif
                    for (; k < en; ++k) {
                        const double ex = px[k] - qx;
                        const double ey = py[k] - qy;
                        const double ez = pz[k] - qz;
                        const double d2 = (ex * ex + ey * ey) + ez * ez;
                        if (d2 < best2) best2 = d2;
                    }
                }
            }
        }
        if (!any_cell) {
            out_w[qi] = 1.0;
            continue;
        }
#if DSFF_HAS_SSE2
        alignas(16) double b_arr[2];
        _mm_store_pd(b_arr, vbest);
        if (b_arr[0] < best2) best2 = b_arr[0];
        if (b_arr[1] < best2) best2 = b_arr[1];
#endif
        if (best2 >= r2_max) {
            out_w[qi] = 1.0;
        } else {
            const double t = std::sqrt(best2) * inv_r;
            out_w[qi] = t * t * (3.0 - 2.0 * t);
        }
    }

    std::free(htab);
    runs.destroy();
    std::free(px);
    std::free(py);
    std::free(pz);
    return 0;
}

// Direct UV1 lookup for small grids (n_grid <= 128) avoiding Grid._ensure_arrays and dsff_grid_create.
DSFF_API int32_t dsff_uv1_lookup_direct(
    const double* centroids,
    const int64_t* grid_values,
    int64_t n_grid,
    const double* corners,
    const double* edges,
    const double* tnormals,
    const double* tuvs,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    int32_t k,
    double slack,
    double facing_weight,
    double* out_u,
    double* out_v,
    int64_t* out_tri,
    uint8_t* out_bad
) {
    if (n_q <= 0) return 0;
    if (!centroids || !grid_values || n_grid <= 0 || n_grid > 128 || !corners || !edges || !tnormals || !tuvs ||
        n_tris <= 0 || !q_pts || !has_nrm || !nrm_pts || !out_u || !out_v || !out_tri || !out_bad || k <= 0) {
        return -2;
    }

    const int32_t want = (k < n_grid) ? k : static_cast<int32_t>(n_grid);
    const int32_t cap = (want + 24 < n_grid) ? (want + 24) : static_cast<int32_t>(n_grid);
    if (cap > 128) return -2;

    alignas(32) double gx[128], gy[128], gz[128];
    for (int64_t i = 0; i < n_grid; ++i) {
        const int64_t ti = grid_values[i];
        if (ti < 0 || ti >= n_tris) return -2;
        gx[i] = centroids[ti * 3 + 0];
        gy[i] = centroids[ti * 3 + 1];
        gz[i] = centroids[ti * 3 + 2];
    }

    const bool use_avx2 = cpu_has_avx2_dmg();
    const double two_slack = 2.0 * slack;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz))) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
            continue;
        }
        alignas(32) double d2_buf[128];
#if defined(_MSC_VER) && defined(_M_X64)
        if (use_avx2) {
            dsff_damage::leaf_d2_avx2(px, py, pz, gx, gy, gz, n_grid, d2_buf);
        } else
#endif
        {
            for (int64_t i = 0; i < n_grid; ++i) {
                const double dx = px - gx[i], dy = py - gy[i], dz = pz - gz[i];
                d2_buf[i] = (dx * dx + dy * dy) + dz * dz;
            }
        }
        (void)use_avx2;

        DistIdx top[128];
        int32_t len = 0;
        double min_rej_d2 = HUGE_VAL;
        bool bad_d = false;
        for (int64_t i = 0; i < n_grid; ++i) {
            const double d2 = d2_buf[i];
            if (!std::isfinite(d2)) {
                bad_d = true;
                break;
            }
            if (len < cap || d2 <= top[cap - 1].d) {
                topk_insert(top, len, cap, d2, i, min_rej_d2);
            } else if (d2 < min_rej_d2) {
                min_rej_d2 = d2;
            }
        }
        if (bad_d || len < want) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
            continue;
        }
        for (int32_t j = 0; j < len; ++j) top[j].d = std::sqrt(top[j].d);
        for (int32_t i = 1; i < len; ++i) {
            const DistIdx key = top[i];
            int32_t j = i - 1;
            while (j >= 0 && dist_idx_less(key, top[j])) {
                top[j + 1] = top[j];
                --j;
            }
            top[j + 1] = key;
        }
        // Check outer k-th tie when n_grid > want.
        bool outer_ambig = false;
        if (n_grid > want) {
            const double kth_d = top[want - 1].d;
            const double min_rej = (min_rej_d2 < HUGE_VAL) ? std::sqrt(min_rej_d2) : HUGE_VAL;
            if (min_rej - kth_d <= two_slack) {
                outer_ambig = true;
            } else if (len > want && (top[want].d - kth_d) <= two_slack) {
                for (int32_t j = 0; j < len; ++j) {
                    const int64_t idx_j = top[j].idx;
                    top[j].d = math_dist3(px, py, pz, gx[idx_j], gy[idx_j], gz[idx_j]);
                }
                for (int32_t i = 1; i < len; ++i) {
                    const DistIdx key = top[i];
                    int32_t j = i - 1;
                    while (j >= 0 && dist_idx_less(key, top[j])) {
                        top[j + 1] = top[j];
                        --j;
                    }
                    top[j + 1] = key;
                }
                const double kth_ex = top[want - 1].d;
                const double tol_ex = 1e-14 * (1.0 + kth_ex);
                if (top[want].d - kth_ex <= tol_ex) {
                    const int64_t ref = top[want - 1].idx;
                    const double adx = std::fabs(px - gx[ref]);
                    const double ady = std::fabs(py - gy[ref]);
                    const double adz = std::fabs(pz - gz[ref]);
                    for (int32_t m = 0; m < len; ++m) {
                        if (std::fabs(top[m].d - kth_ex) <= tol_ex) {
                            const int64_t oi = top[m].idx;
                            if (std::fabs(px - gx[oi]) != adx ||
                                std::fabs(py - gy[oi]) != ady ||
                                std::fabs(pz - gz[oi]) != adz) {
                                outer_ambig = true;
                                break;
                            }
                        }
                    }
                }
            }
        }
        if (outer_ambig) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
            continue;
        }

        bool has_inner_tie = false;
        for (int32_t j = 0; j + 1 < want; ++j) {
            if (top[j + 1].d - top[j].d <= two_slack) {
                has_inner_tie = true;
                break;
            }
        }
        bool exact_pos_tie = false;
        if (has_inner_tie) {
            for (int32_t j = 0; j < want; ++j) {
                const int64_t idx_j = top[j].idx;
                top[j].d = math_dist3(px, py, pz, gx[idx_j], gy[idx_j], gz[idx_j]);
            }
            for (int32_t i = 1; i < want; ++i) {
                const DistIdx key = top[i];
                int32_t j = i - 1;
                while (j >= 0 && dist_idx_less(key, top[j])) {
                    top[j + 1] = top[j];
                    --j;
                }
                top[j + 1] = key;
            }
            for (int32_t j = 0; j + 1 < want; ++j) {
                const double d_tol = 1e-14 * (1.0 + top[j].d);
                if (top[j + 1].d - top[j].d <= d_tol) {
                    const int64_t a = top[j].idx, b = top[j + 1].idx;
                    if (std::fabs(px - gx[a]) != std::fabs(px - gx[b]) ||
                        std::fabs(py - gy[a]) != std::fabs(py - gy[b]) ||
                        std::fabs(pz - gz[a]) != std::fabs(pz - gz[b])) {
                        exact_pos_tie = true;
                        break;
                    }
                }
            }
        }

        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];

        double best_score = HUGE_VAL;
        double wb0 = 0.0, wb1 = 0.0, wb2 = 0.0;
        int64_t win_t = -1;
        bool bad = false;
        bool score_tied = false;

        for (int32_t c = 0; c < want; ++c) {
            const int64_t ti = grid_values[top[c].idx];
            const double* co = corners + ti * 9;
            const double* ed = edges + ti * 6;
            const double* tn = tnormals + ti * 3;
            const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
            const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
            if (win_t >= 0 && std::isfinite(pen) &&
                std::isfinite(((co[0] + co[1]) + (co[2] + co[3])) + ((co[4] + co[5]) + ((co[6] + co[7]) + co[8])))) {
                const double xlo = std::min(co[0], std::min(co[3], co[6]));
                const double xhi = std::max(co[0], std::max(co[3], co[6]));
                const double ylo = std::min(co[1], std::min(co[4], co[7]));
                const double yhi = std::max(co[1], std::max(co[4], co[7]));
                const double zlo = std::min(co[2], std::min(co[5], co[8]));
                const double zhi = std::max(co[2], std::max(co[5], co[8]));
                const double bx = (px < xlo) ? (xlo - px) : ((px > xhi) ? (px - xhi) : 0.0);
                const double by = (py < ylo) ? (ylo - py) : ((py > yhi) ? (py - yhi) : 0.0);
                const double bz = (pz < zlo) ? (zlo - pz) : ((pz > zhi) ? (pz - zhi) : 0.0);
                const double d_box2 = (bx * bx + by * by) + bz * bz;
                const double budget = (best_score - pen) + (exact_pos_tie ? 1e-10 : 1e-11);
                if (budget <= 0.0 || d_box2 > budget * budget) continue;
            }
            double b0, b1, b2;
            const double d = closest_on_tri(
                px, py, pz,
                co[0], co[1], co[2],
                co[3], co[4], co[5],
                co[6], co[7], co[8],
                ed[0], ed[1], ed[2],
                ed[3], ed[4], ed[5],
                b0, b1, b2
            );
            const double score = std::sqrt(d) + pen;
            if (!std::isfinite(score)) {
                bad = true;
            } else if (win_t < 0 || score < best_score) {
                if (exact_pos_tie && win_t >= 0 && (best_score - score) <= 1e-12 && ti != win_t) {
                    score_tied = true;
                } else {
                    score_tied = false;
                }
                best_score = score;
                win_t = ti;
                wb0 = b0;
                wb1 = b1;
                wb2 = b2;
            } else if (exact_pos_tie && (score - best_score) <= 1e-12 && ti != win_t) {
                score_tied = true;
            }
        }
        if (bad || score_tied || win_t < 0) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
        } else {
            out_bad[qi] = 0;
            out_tri[qi] = win_t;
            const double* uv = tuvs + win_t * 6;
            out_u[qi] = neumaier3(wb0 * uv[0], wb1 * uv[1], wb2 * uv[2]);
            out_v[qi] = neumaier3(wb0 * uv[3], wb1 * uv[4], wb2 * uv[5]);
        }
    }
    return 0;
}

// Fused GridHandle BVH k-nearest + inverse-distance-weighted crush displacement (_disp_array).
DSFF_API int32_t dsff_damage_disp_handle(
    const void* grid_handle,
    const int64_t* grid_values,
    const double* f_disp,
    int64_t n_fdisp,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double slack,
    double sx,
    double sy,
    double sz,
    int32_t flip_x,
    double* out_disp,
    uint8_t* out_slow
) {
    if (n_q <= 0) return 0;
    if (!grid_handle || !grid_values || !f_disp || n_fdisp <= 0 || !queries || !out_disp || !out_slow || k <= 0) {
        return -2;
    }
    const GridHandle* gh = static_cast<const GridHandle*>(grid_handle);
    const GridView& g = gh->view;
    if (g.n_pts <= 0 || !(std::isfinite(g.cell) && g.cell > 0.0)) return -2;
    const int32_t want = (k < g.n_pts) ? k : static_cast<int32_t>(g.n_pts);
    const int32_t cap = (want + 24 < g.n_pts) ? (want + 24) : static_cast<int32_t>(g.n_pts);
    if (cap > 128) return -2;

    const int64_t hi0 = g.lo0 + g.s0 - 1;
    const int64_t hi1 = g.lo1 + g.s1 - 1;
    const int64_t hi2 = g.lo2 + g.s2 - 1;
    const double inv_cell = 1.0 / g.cell;
    const double two_slack = 2.0 * slack;
    const double x_sign = flip_x ? -1.0 : 1.0;

    PodBuf<int64_t> cell_ring;
    PodBuf<int32_t> far_order;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double qx = queries[qi * 3 + 0];
        const double qy = queries[qi * 3 + 1];
        const double qz = queries[qi * 3 + 2];
        DistIdx top[128];
        const int32_t rc = grid_nearest_one(
            g, qx, qy, qz, want, cap, slack, inv_cell, two_slack, hi0, hi1, hi2, cell_ring, far_order, top, false
        );
        if (rc < 0) {
            cell_ring.destroy();
            far_order.destroy();
            return rc;
        }
        if (rc != 0) {
            out_slow[qi] = 1;
            out_disp[qi * 3 + 0] = 0.0;
            out_disp[qi * 3 + 1] = 0.0;
            out_disp[qi * 3 + 2] = 0.0;
            continue;
        }
        // Compute exact scaled-norm math_dist3 on the k winners and preserve exact (d, idx) order,
        // matching Python DamagePlan._disp / _disp_prefetch bit-for-bit.
        for (int32_t j = 0; j < want; ++j) {
            const double* gp = g.pts + top[j].idx * 3;
            top[j].d = math_dist3(qx, qy, qz, gp[0], gp[1], gp[2]);
        }
        for (int32_t i = 1; i < want; ++i) {
            const DistIdx key = top[i];
            int32_t j = i - 1;
            while (j >= 0 && dist_idx_less(key, top[j])) {
                top[j + 1] = top[j];
                --j;
            }
            top[j + 1] = key;
        }
        double wsum = 0.0, a0 = 0.0, a1 = 0.0, a2 = 0.0;
        bool bad_val = false;
        for (int32_t j = 0; j < want; ++j) {
            const int64_t vi = grid_values[top[j].idx];
            if (vi < 0 || vi >= n_fdisp) {
                bad_val = true;
                break;
            }
            const double dt = top[j].d + 0.02;
            const double w = 1.0 / (dt * dt);
            const double* dp = f_disp + vi * 3;
            a0 += w * (x_sign * dp[0]);
            a1 += w * dp[1];
            a2 += w * dp[2];
            wsum += w;
        }
        if (bad_val) {
            out_slow[qi] = 1;
            out_disp[qi * 3 + 0] = 0.0;
            out_disp[qi * 3 + 1] = 0.0;
            out_disp[qi * 3 + 2] = 0.0;
        } else {
            out_slow[qi] = 0;
            if (wsum != 0.0) {
                out_disp[qi * 3 + 0] = (a0 / wsum) * sx;
                out_disp[qi * 3 + 1] = (a1 / wsum) * sy;
                out_disp[qi * 3 + 2] = (a2 / wsum) * sz;
            } else {
                out_disp[qi * 3 + 0] = 0.0;
                out_disp[qi * 3 + 1] = 0.0;
                out_disp[qi * 3 + 2] = 0.0;
            }
        }
    }

    cell_ring.destroy();
    far_order.destroy();
    return 0;
}

namespace {

struct PinRunH {
    int32_t cx, cy, cz;
    int32_t start, end;
};

struct PinGridHandle {
    double seam_reach;
    double inv_r;
    double r2_max;
    double* px;
    double* py;
    double* pz;
    PinRunH* runs;
    int64_t n_runs;
    int32_t* htab;
    size_t mask;
};

inline uint64_t pin_hash3(int32_t cx, int32_t cy, int32_t cz) {
    uint64_t h = static_cast<uint64_t>(static_cast<uint32_t>(cx)) * 0x9E3779B185EBCA87ULL;
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(cy)) * 0xC2B2AE3D27D4EB4FULL;
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(cz)) * 0x165667B19E3779F9ULL;
    h ^= h >> 33;
    h *= 0xFF51AFD7ED558CCDULL;
    h ^= h >> 33;
    return h;
}

}  // namespace

// Persistent 3D pin-seam spatial hash grid avoiding 300+ rebuilds per car.
DSFF_API void* dsff_pin_grid_create(const double* pts, int64_t n_pts, double seam_reach) {
    if (n_pts <= 0 || !pts || !(std::isfinite(seam_reach) && seam_reach > 0.0)) return nullptr;
    const double inv_r = 1.0 / seam_reach;
    struct PinKey {
        int32_t cx, cy, cz, idx;
    };
    PinKey* items = static_cast<PinKey*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(PinKey)));
    PinGridHandle* h = static_cast<PinGridHandle*>(std::calloc(1, sizeof(PinGridHandle)));
    if (!items || !h) {
        std::free(items);
        std::free(h);
        return nullptr;
    }
    h->seam_reach = seam_reach;
    h->inv_r = inv_r;
    h->r2_max = seam_reach * seam_reach;
    h->px = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
    h->py = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
    h->pz = static_cast<double*>(std::malloc(static_cast<size_t>(n_pts) * sizeof(double)));
    if (!h->px || !h->py || !h->pz) {
        std::free(items);
        std::free(h->px);
        std::free(h->py);
        std::free(h->pz);
        std::free(h);
        return nullptr;
    }
    for (int64_t i = 0; i < n_pts; ++i) {
        items[i].cx = static_cast<int32_t>(std::floor(pts[i * 3 + 0] * inv_r));
        items[i].cy = static_cast<int32_t>(std::floor(pts[i * 3 + 1] * inv_r));
        items[i].cz = static_cast<int32_t>(std::floor(pts[i * 3 + 2] * inv_r));
        items[i].idx = static_cast<int32_t>(i);
    }
    std::sort(items, items + n_pts, [](const PinKey& a, const PinKey& b) {
        if (a.cx != b.cx) return a.cx < b.cx;
        if (a.cy != b.cy) return a.cy < b.cy;
        return a.cz < b.cz;
    });
    PodBuf<PinRunH> runs;
    for (int64_t i = 0; i < n_pts;) {
        const int32_t cx = items[i].cx, cy = items[i].cy, cz = items[i].cz;
        int64_t j = i + 1;
        while (j < n_pts && items[j].cx == cx && items[j].cy == cy && items[j].cz == cz) ++j;
        for (int64_t k = i; k < j; ++k) {
            const int32_t orig = items[k].idx;
            h->px[k] = pts[orig * 3 + 0];
            h->py[k] = pts[orig * 3 + 1];
            h->pz[k] = pts[orig * 3 + 2];
        }
        if (!runs.push({cx, cy, cz, static_cast<int32_t>(i), static_cast<int32_t>(j)})) {
            runs.destroy();
            std::free(items);
            std::free(h->px);
            std::free(h->py);
            std::free(h->pz);
            std::free(h);
            return nullptr;
        }
        i = j;
    }
    std::free(items);
    size_t cap = 16;
    while (cap < static_cast<size_t>(runs.len) * 2) cap <<= 1;
    h->mask = cap - 1;
    h->htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!h->htab) {
        runs.destroy();
        std::free(h->px);
        std::free(h->py);
        std::free(h->pz);
        std::free(h);
        return nullptr;
    }
    for (size_t i = 0; i < cap; ++i) h->htab[i] = -1;
    for (int64_t r = 0; r < runs.len; ++r) {
        size_t slot = static_cast<size_t>(pin_hash3(runs.data[r].cx, runs.data[r].cy, runs.data[r].cz)) & h->mask;
        while (h->htab[slot] != -1) slot = (slot + 1) & h->mask;
        h->htab[slot] = static_cast<int32_t>(r);
    }
    h->n_runs = runs.len;
    h->runs = runs.release();
    return h;
}

// Returns 1 if any weight < 1.0, 0 if all weights == 1.0, < 0 on error.
DSFF_API int32_t dsff_pin_grid_query(
    const void* handle,
    const double* queries,
    int64_t n_q,
    double* out_w
) {
    if (n_q < 0) return -2;
    if (n_q == 0) return 0;
    if (!handle || !queries || !out_w) return -2;
    const PinGridHandle* h = static_cast<const PinGridHandle*>(handle);
    const double inv_r = h->inv_r;
    const double r2_max = h->r2_max;
    const double* px = h->px;
    const double* py = h->py;
    const double* pz = h->pz;
    const PinRunH* runs = h->runs;
    const int32_t* htab = h->htab;
    const size_t mask = h->mask;

    auto lookup = [&](int32_t cx, int32_t cy, int32_t cz) -> int32_t {
        size_t slot = static_cast<size_t>(pin_hash3(cx, cy, cz)) & mask;
        while (htab[slot] != -1) {
            const int32_t r = htab[slot];
            if (runs[r].cx == cx && runs[r].cy == cy && runs[r].cz == cz) return r;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    int32_t any_less = 0;
    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double qx = queries[qi * 3 + 0];
        const double qy = queries[qi * 3 + 1];
        const double qz = queries[qi * 3 + 2];
        const int32_t cx = static_cast<int32_t>(std::floor(qx * inv_r));
        const int32_t cy = static_cast<int32_t>(std::floor(qy * inv_r));
        const int32_t cz = static_cast<int32_t>(std::floor(qz * inv_r));

        double best2 = r2_max;
#if DSFF_HAS_SSE2
        const __m128d vqx = _mm_set1_pd(qx);
        const __m128d vqy = _mm_set1_pd(qy);
        const __m128d vqz = _mm_set1_pd(qz);
        __m128d vbest = _mm_set1_pd(r2_max);
#endif
        bool any_cell = false;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                for (int dz = -1; dz <= 1; ++dz) {
                    const int32_t r = lookup(cx + dx, cy + dy, cz + dz);
                    if (r < 0) continue;
                    any_cell = true;
                    const int32_t st = runs[r].start;
                    const int32_t en = runs[r].end;
                    int32_t k = st;
#if DSFF_HAS_SSE2
                    for (; k + 1 < en; k += 2) {
                        const __m128d ex = _mm_sub_pd(_mm_loadu_pd(px + k), vqx);
                        const __m128d ey = _mm_sub_pd(_mm_loadu_pd(py + k), vqy);
                        const __m128d ez = _mm_sub_pd(_mm_loadu_pd(pz + k), vqz);
                        const __m128d d2 = _mm_add_pd(
                            _mm_add_pd(_mm_mul_pd(ex, ex), _mm_mul_pd(ey, ey)), _mm_mul_pd(ez, ez)
                        );
                        vbest = _mm_min_pd(vbest, d2);
                    }
#endif
                    for (; k < en; ++k) {
                        const double ex = px[k] - qx;
                        const double ey = py[k] - qy;
                        const double ez = pz[k] - qz;
                        const double d2 = (ex * ex + ey * ey) + ez * ez;
                        if (d2 < best2) best2 = d2;
                    }
                }
            }
        }
        if (!any_cell) {
            out_w[qi] = 1.0;
            continue;
        }
#if DSFF_HAS_SSE2
        alignas(16) double b_arr[2];
        _mm_store_pd(b_arr, vbest);
        if (b_arr[0] < best2) best2 = b_arr[0];
        if (b_arr[1] < best2) best2 = b_arr[1];
#endif
        if (best2 >= r2_max) {
            out_w[qi] = 1.0;
        } else {
            const double t = std::sqrt(best2) * inv_r;
            out_w[qi] = t * t * (3.0 - 2.0 * t);
            any_less = 1;
        }
    }
    return any_less;
}

DSFF_API void dsff_pin_grid_destroy(void* handle) {
    if (!handle) return;
    PinGridHandle* h = static_cast<PinGridHandle*>(handle);
    std::free(h->htab);
    std::free(h->runs);
    std::free(h->pz);
    std::free(h->py);
    std::free(h->px);
    std::free(h);
}

// Exact C++ replacement for convert/damage/plan.py:_group_seam_cells_packed.
// Writes path-compressed canonical root index (smallest code wins) to out_root[0..n-1].
DSFF_API int32_t dsff_seam_group_packed(
    const int64_t* codes,
    const int64_t* pair_masks,
    int64_t n,
    double near,
    int32_t* out_root
) {
    if (n < 0 || n > INT32_MAX || !(std::isfinite(near) && near > 0.0)) return -2;
    if (n == 0) return 0;
    if (!codes || !pair_masks || !out_root) return -2;

    const double near2 = near * near;
    struct SeamItem {
        int32_t cx, cy, cz;
        int32_t idx;
    };
    struct SeamCell {
        int32_t cx, cy, cz;
        int32_t start, end;
        int64_t uniform_mask;  // >= 0 if all items share one pair_mask, else -1
    };

    SeamItem* items = static_cast<SeamItem*>(std::malloc(static_cast<size_t>(n) * sizeof(SeamItem)));
    int32_t* kx = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n) * sizeof(int32_t)));
    int32_t* ky = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n) * sizeof(int32_t)));
    int32_t* kz = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n) * sizeof(int32_t)));
    if (!items || !kx || !ky || !kz) {
        std::free(items);
        std::free(kx);
        std::free(ky);
        std::free(kz);
        return -1;
    }

    for (int64_t i = 0; i < n; ++i) {
        const uint64_t c = static_cast<uint64_t>(codes[i]);
        const int32_t x = static_cast<int32_t>((c >> 32) & 0xFFFFULL) - 32768;
        const int32_t y = static_cast<int32_t>((c >> 16) & 0xFFFFULL) - 32768;
        const int32_t z = static_cast<int32_t>(c & 0xFFFFULL) - 32768;
        kx[i] = x;
        ky[i] = y;
        kz[i] = z;
        items[i] = {
            static_cast<int32_t>(std::floor(static_cast<double>(x) / near)),
            static_cast<int32_t>(std::floor(static_cast<double>(y) / near)),
            static_cast<int32_t>(std::floor(static_cast<double>(z) / near)),
            static_cast<int32_t>(i),
        };
        out_root[i] = static_cast<int32_t>(i);
    }

    std::sort(items, items + n, [](const SeamItem& a, const SeamItem& b) {
        if (a.cx != b.cx) return a.cx < b.cx;
        if (a.cy != b.cy) return a.cy < b.cy;
        if (a.cz != b.cz) return a.cz < b.cz;
        return a.idx < b.idx;
    });

    PodBuf<SeamCell> cells;
    for (int64_t i = 0; i < n;) {
        const int32_t cx = items[i].cx, cy = items[i].cy, cz = items[i].cz;
        int64_t j = i + 1;
        int64_t umask = pair_masks[items[i].idx];
        while (j < n && items[j].cx == cx && items[j].cy == cy && items[j].cz == cz) {
            if (umask >= 0 && pair_masks[items[j].idx] != umask) umask = -1;
            ++j;
        }
        if (!cells.push({cx, cy, cz, static_cast<int32_t>(i), static_cast<int32_t>(j), umask})) {
            cells.destroy();
            std::free(items);
            std::free(kx);
            std::free(ky);
            std::free(kz);
            return -1;
        }
        i = j;
    }

    size_t cap = 16;
    while (cap < static_cast<size_t>(cells.len) * 2) cap <<= 1;
    const size_t mask = cap - 1;
    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!htab) {
        cells.destroy();
        std::free(items);
        std::free(kx);
        std::free(ky);
        std::free(kz);
        return -1;
    }
    for (size_t i = 0; i < cap; ++i) htab[i] = -1;
    for (int64_t c = 0; c < cells.len; ++c) {
        size_t slot = static_cast<size_t>(pin_hash3(cells.data[c].cx, cells.data[c].cy, cells.data[c].cz)) & mask;
        while (htab[slot] != -1) slot = (slot + 1) & mask;
        htab[slot] = static_cast<int32_t>(c);
    }

    auto lookup = [&](int32_t cx, int32_t cy, int32_t cz) -> int32_t {
        size_t slot = static_cast<size_t>(pin_hash3(cx, cy, cz)) & mask;
        while (htab[slot] != -1) {
            const int32_t c = htab[slot];
            if (cells.data[c].cx == cx && cells.data[c].cy == cy && cells.data[c].cz == cz) return c;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    auto find_root = [out_root](int32_t x) -> int32_t {
        while (out_root[x] != x) {
            out_root[x] = out_root[out_root[x]];
            x = out_root[x];
        }
        return x;
    };

    auto union_pair = [&](int32_t ia, int32_t ib) {
        if (pair_masks[ia] == pair_masks[ib]) return;
        const double ex = static_cast<double>(kx[ia] - kx[ib]);
        const double ey = static_cast<double>(ky[ia] - ky[ib]);
        const double ez = static_cast<double>(kz[ia] - kz[ib]);
        if ((ex * ex + ey * ey) + ez * ez > near2) return;
        const int32_t ra = find_root(ia);
        const int32_t rb = find_root(ib);
        if (ra != rb) {
            if (codes[ra] < codes[rb]) out_root[rb] = ra;
            else out_root[ra] = rb;
        }
    };

    static constexpr int FWD13[13][3] = {
        {0, 0, 1}, {0, 1, -1}, {0, 1, 0}, {0, 1, 1},
        {1, -1, -1}, {1, -1, 0}, {1, -1, 1},
        {1, 0, -1}, {1, 0, 0}, {1, 0, 1},
        {1, 1, -1}, {1, 1, 0}, {1, 1, 1},
    };

    for (int64_t ci = 0; ci < cells.len; ++ci) {
        const SeamCell& ca = cells.data[ci];
        if (ca.uniform_mask < 0) {
            for (int32_t a = ca.start; a < ca.end; ++a) {
                const int32_t ia = items[a].idx;
                for (int32_t b = a + 1; b < ca.end; ++b) {
                    union_pair(ia, items[b].idx);
                }
            }
        }
        for (int f = 0; f < 13; ++f) {
            const int32_t nb = lookup(ca.cx + FWD13[f][0], ca.cy + FWD13[f][1], ca.cz + FWD13[f][2]);
            if (nb < 0) continue;
            const SeamCell& cb = cells.data[nb];
            if (ca.uniform_mask >= 0 && cb.uniform_mask == ca.uniform_mask) continue;
            for (int32_t a = ca.start; a < ca.end; ++a) {
                const int32_t ia = items[a].idx;
                for (int32_t b = cb.start; b < cb.end; ++b) {
                    union_pair(ia, items[b].idx);
                }
            }
        }
    }

    for (int64_t i = 0; i < n; ++i) {
        out_root[i] = find_root(static_cast<int32_t>(i));
    }

    std::free(htab);
    cells.destroy();
    std::free(items);
    std::free(kx);
    std::free(ky);
    std::free(kz);
    return 0;
}

// Exact C++ replacement for convert/damage/plan.py:DamagePlan._expose.
// Scans v_arr for EXPOSED_SENTINEL u32s at offset +8, writes projected UV0 (<2e at +8) and sky (<h at +6) in place.
// tag_kind: 0=bay, 1=boot, 2=rear, 3=front, 4=inner.
// box arrays have 6 slots: 0=bay, 1=boot, 2=rear, 3=front, 4=hood, 5=trunk.
// inner_box_choice: 4=hood, 5=trunk, -1=pick nearer z between valid hood(4)/trunk(5).
DSFF_API int32_t dsff_damage_expose(
    uint8_t* buf,
    int64_t buf_len,
    int32_t stride,
    int32_t o5,
    const int64_t* v_arr,
    int64_t nv,
    const uint32_t* sentinel_u32,
    const double* tag_rect,
    const int32_t* tag_au,
    const int32_t* tag_av,
    const int32_t* tag_kind,
    int32_t n_tags,
    const double* zone_sky,
    double inner_sky,
    const uint8_t* box_valid,
    const double* box_lo,
    const double* box_hi,
    int32_t inner_box_choice,
    double position_units,
    int64_t* kind_counts_out
) {
    if (nv < 0 || stride < 12 || o5 < 0 || o5 + 2 > stride || n_tags <= 0 || n_tags > 64) return -2;
    if (!kind_counts_out) return -2;
    for (int k = 0; k < 5; ++k) kind_counts_out[k] = 0;
    if (nv == 0) return 0;
    if (!buf || !v_arr || !sentinel_u32 || !tag_rect || !tag_au || !tag_av || !tag_kind ||
        !zone_sky || !box_valid || !box_lo || !box_hi) {
        return -2;
    }

    uint32_t min_u32 = sentinel_u32[0], max_u32 = sentinel_u32[0];
    for (int32_t i = 1; i < n_tags; ++i) {
        if (sentinel_u32[i] < min_u32) min_u32 = sentinel_u32[i];
        if (sentinel_u32[i] > max_u32) max_u32 = sentinel_u32[i];
    }
    const DmgNormalTables& tbl = dmg_normal_tables();
    const double* sn_cos = tbl.sn_cos;

    for (int64_t i = 0; i < nv; ++i) {
        const int64_t at = v_arr[i] * static_cast<int64_t>(stride);
        if (at < 0 || at + stride > buf_len) return -2;
        uint32_t code;
        std::memcpy(&code, buf + at + 8, 4);
        if (code < min_u32 || code > max_u32) continue;
        int32_t ti = -1;
        for (int32_t j = 0; j < n_tags; ++j) {
            if (sentinel_u32[j] == code) {
                ti = j;
                break;
            }
        }
        if (ti < 0) continue;

        int16_t raw_p[3];
        std::memcpy(raw_p, buf + at, 6);
        const double p[3] = {
            static_cast<double>(raw_p[0]) / position_units,
            static_cast<double>(raw_p[1]) / position_units,
            static_cast<double>(raw_p[2]) / position_units,
        };
        const int32_t kind = tag_kind[ti];
        int32_t b_idx = -1;
        if (kind == 4) {
            if (inner_box_choice == 4 || inner_box_choice == 5) {
                if (box_valid[inner_box_choice]) b_idx = inner_box_choice;
            } else {
                const bool has_h = box_valid[4] != 0;
                const bool has_t = box_valid[5] != 0;
                if (has_h && has_t) {
                    const double ch = 0.5 * (box_lo[4 * 3 + 2] + box_hi[4 * 3 + 2]);
                    const double ct = 0.5 * (box_lo[5 * 3 + 2] + box_hi[5 * 3 + 2]);
                    b_idx = (std::fabs(ch - p[2]) <= std::fabs(ct - p[2])) ? 4 : 5;
                } else if (has_h) {
                    b_idx = 4;
                } else if (has_t) {
                    b_idx = 5;
                }
            }
        } else if (kind >= 0 && kind < 4 && box_valid[kind]) {
            b_idx = kind;
        }

        const double* rect = tag_rect + ti * 4;
        double u_val, v_val;
        if (b_idx < 0) {
            u_val = (rect[0] + rect[1]) / 2.0;
            v_val = (rect[2] + rect[3]) / 2.0;
        } else {
            const int32_t au = tag_au[ti];
            const int32_t av = tag_av[ti];
            const double* blo = box_lo + b_idx * 3;
            const double* bhi = box_hi + b_idx * 3;
            const double su = bhi[au] - blo[au];
            const double sv = bhi[av] - blo[av];
            double tu = (su > 1e-3) ? ((p[au] - blo[au]) / su) : 0.5;
            double tv = (sv > 1e-3) ? ((p[av] - blo[av]) / sv) : 0.5;
            if (tu < 0.0) tu = 0.0; else if (tu > 1.0) tu = 1.0;
            if (tv < 0.0) tv = 0.0; else if (tv > 1.0) tv = 1.0;
            u_val = rect[0] + tu * (rect[1] - rect[0]);
            v_val = (av == 1) ? (rect[3] - tv * (rect[3] - rect[2])) : (rect[2] + tv * (rect[3] - rect[2]));
        }
        dmg_write_le16(buf + at + 8, dmg_f64_to_f16_bits(u_val));
        dmg_write_le16(buf + at + 10, dmg_f64_to_f16_bits(v_val));

        double sky;
        if (kind == 4) {
            sky = inner_sky;
        } else {
            const double ny = sn_cos[buf[at + o5]];
            const double lo_s = zone_sky[kind * 3 + 0];
            const double mid_s = zone_sky[kind * 3 + 1];
            const double hi_s = zone_sky[kind * 3 + 2];
            sky = (ny >= 0.0) ? (mid_s + (hi_s - mid_s) * ny) : (mid_s + (mid_s - lo_s) * ny);
        }
        const int16_t sky_i16 = static_cast<int16_t>(std::nearbyint(sky * position_units));
        dmg_write_le16(buf + at + 6, static_cast<uint16_t>(sky_i16));
        if (kind >= 0 && kind < 5) kind_counts_out[kind]++;
    }
    return 0;
}

// Exact C++ replacement for convert/damage/parts.py:part_components_arrays.
// Assigns connected component IDs (0, 1, 2, ...) in exact first-appearance order.
DSFF_API int32_t dsff_part_components(
    const int32_t* tri_vids,
    int64_t n_tris,
    int64_t n_verts,
    int32_t* out_comp
) {
    if (n_tris < 0 || n_verts < 0 || n_tris > INT32_MAX || n_verts > INT32_MAX) return -2;
    if (n_tris == 0) return 0;
    if (!tri_vids || !out_comp) return -2;

    int32_t* parent = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(int32_t)));
    int32_t* first = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_verts > 0 ? n_verts : 1) * sizeof(int32_t)));
    int32_t* root_to_cid = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(int32_t)));
    if (!parent || !first || !root_to_cid) {
        std::free(parent);
        std::free(first);
        std::free(root_to_cid);
        return -1;
    }
    for (int64_t t = 0; t < n_tris; ++t) {
        parent[t] = static_cast<int32_t>(t);
        root_to_cid[t] = -1;
    }
    for (int64_t v = 0; v < n_verts; ++v) first[v] = -1;

    for (int64_t t = 0; t < n_tris; ++t) {
        const int32_t ti = static_cast<int32_t>(t);
        for (int c = 0; c < 3; ++c) {
            const int32_t k = tri_vids[t * 3 + c];
            if (k < 0 || k >= n_verts) {
                std::free(parent);
                std::free(first);
                std::free(root_to_cid);
                return -2;
            }
            const int32_t m = first[k];
            if (m < 0) {
                first[k] = ti;
            } else if (m != ti) {
                int32_t a = ti;
                while (parent[a] != a) {
                    parent[a] = parent[parent[a]];
                    a = parent[a];
                }
                int32_t b = m;
                while (parent[b] != b) {
                    parent[b] = parent[parent[b]];
                    b = parent[b];
                }
                if (a != b) parent[a] = b;
            }
        }
    }

    int32_t next_cid = 0;
    for (int64_t t = 0; t < n_tris; ++t) {
        int32_t r = static_cast<int32_t>(t);
        while (parent[r] != r) {
            parent[r] = parent[parent[r]];
            r = parent[r];
        }
        int32_t cid = root_to_cid[r];
        if (cid < 0) {
            cid = next_cid++;
            root_to_cid[r] = cid;
        }
        out_comp[t] = cid;
    }

    std::free(parent);
    std::free(first);
    std::free(root_to_cid);
    return next_cid;
}
