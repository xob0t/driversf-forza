#include "accel.h"

#include <algorithm>
#include <climits>
#include <cmath>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_GLASS_HAS_SSE2 1
#else
#define DSFF_GLASS_HAS_SSE2 0
#endif

namespace {

static inline bool bary2d(const double* q, double px, double py, double& w0, double& w1, double& w2) {
    const double ax = q[0], ay = q[1];
    const double bx = q[2], by = q[3];
    const double cx = q[4], cy = q[5];
    const double d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
    if (std::fabs(d) < 1e-12) return false;
    w0 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / d;
    w1 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / d;
    w2 = (1.0 - w0) - w1;
    return true;
}

static double tri_dist2d(const double* q, double px, double py) {
    double w0, w1, w2;
    if (bary2d(q, px, py, w0, w1, w2)) {
        const double mn = std::min(std::min(w0, w1), w2);
        if (mn >= 0.0) return 0.0;
    }
    double best = HUGE_VAL;
    for (int e = 0; e < 3; ++e) {
        const double ax = q[e * 2 + 0], ay = q[e * 2 + 1];
        const int e2 = (e + 1) % 3;
        const double bx = q[e2 * 2 + 0], by = q[e2 * 2 + 1];
        const double ex = bx - ax, ey = by - ay;
        const double ee = ex * ex + ey * ey;
        double f = 0.0;
        if (ee > 0.0) {
            f = ((px - ax) * ex + (py - ay) * ey) / ee;
            if (f < 0.0) f = 0.0;
            else if (f > 1.0) f = 1.0;
        }
        const double dist = std::hypot(px - ax - f * ex, py - ay - f * ey);
        if (dist < best) best = dist;
    }
    return best;
}

// Python round(x, 4) for non-negative miss values; sets ambiguous=true near exact half-steps so
// caller can fall back to Python's correctly-rounded IEEE decimal round().
static inline double round4(double x, bool& ambiguous) {
    const double scaled = x * 10000.0;
    const double fl = std::floor(scaled);
    const double diff = scaled - fl;
    if (std::fabs(diff - 0.5) < 1e-7) {
        ambiguous = true;
    }
    double r;
    if (diff < 0.5) r = fl;
    else if (diff > 0.5) r = fl + 1.0;
    else r = (std::fmod(fl, 2.0) == 0.0) ? fl : (fl + 1.0);
    return r / 10000.0;
}

static inline uint64_t hash_3i(int64_t x, int64_t y, int64_t z) {
    uint64_t h = static_cast<uint64_t>(x) * 0x9E3779B185EBCA87ULL;
    h ^= static_cast<uint64_t>(y) * 0xC2B2AE3D27D4EB4FULL;
    h ^= static_cast<uint64_t>(z) * 0x165667B19E3779F9ULL;
    h ^= h >> 33;
    h *= 0xFF51AFD7ED558CCDULL;
    h ^= h >> 33;
    return h;
}

}  // namespace

// Exact replacement for glass._pane_filled_grid + _pane_rim.
// Writes filled_2d ((ni+1)*(nj+1) uint8) and rim_out (n_rim * 4 float64: sx, sy, dx, dy).
// Returns n_rim (>= 0), or -1 on allocation failure.
DSFF_API int64_t dsff_glass_filled_and_rim(
    const int32_t* c_ci,
    const int32_t* c_cj,
    int64_t n_c,
    double s0,
    double t0,
    double cell,
    int32_t* ni_out,
    int32_t* nj_out,
    uint8_t** filled_2d_out,
    double** rim_out
) {
    *filled_2d_out = nullptr;
    *rim_out = nullptr;
    if (n_c <= 0) {
        *ni_out = 0;
        *nj_out = 0;
        return 0;
    }
    int32_t max_i = c_ci[0], max_j = c_cj[0];
    for (int64_t k = 1; k < n_c; ++k) {
        if (c_ci[k] > max_i) max_i = c_ci[k];
        if (c_cj[k] > max_j) max_j = c_cj[k];
    }
    if (max_i < -3 || max_j < -3 || max_i > 16384 || max_j > 16384) return -2;
    const int32_t ni = max_i + 3;
    const int32_t nj = max_j + 3;
    *ni_out = ni;
    *nj_out = nj;

    const int64_t sw = static_cast<int64_t>(ni) + 4;
    const int64_t sh = static_cast<int64_t>(nj) + 4;
    constexpr int64_t MAX_CELLS = 64LL * 1024LL * 1024LL;
    if (sw <= 0 || sh <= 0 || sw > MAX_CELLS / sh) return -2;
    const size_t total = static_cast<size_t>(sw) * static_cast<size_t>(sh);
    size_t stack_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(total), sizeof(int64_t), stack_bytes)) return -1;
    uint8_t* blocked = static_cast<uint8_t*>(std::calloc(total, 1));
    uint8_t* out = static_cast<uint8_t*>(std::calloc(total, 1));
    int64_t* stack = static_cast<int64_t*>(std::malloc(stack_bytes));
    if (!blocked || !out || !stack) {
        std::free(blocked);
        std::free(out);
        std::free(stack);
        return -1;
    }

    std::memset(blocked, 1, static_cast<size_t>(sh));
    std::memset(blocked + static_cast<size_t>(sw - 1) * static_cast<size_t>(sh), 1, static_cast<size_t>(sh));
    for (int64_t r = 1; r < sw - 1; ++r) {
        blocked[static_cast<size_t>(r) * static_cast<size_t>(sh)] = 1;
        blocked[static_cast<size_t>(r) * static_cast<size_t>(sh) + static_cast<size_t>(sh - 1)] = 1;
    }
    for (int64_t k = 0; k < n_c; ++k) {
        const int32_t ci = c_ci[k], cj = c_cj[k];
        if (ci >= -1 && ci <= ni && cj >= -1 && cj <= nj) {
            blocked[static_cast<size_t>(ci + 2) * static_cast<size_t>(sh) + static_cast<size_t>(cj + 2)] = 1;
        }
    }

    const int64_t start = 2 * sh + 2;
    if (!blocked[start]) {
        out[start] = 1;
        int64_t top = 0;
        stack[top++] = start;
        while (top > 0) {
            const int64_t idx = stack[--top];
            int64_t nb = idx + sh;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
            nb = idx - sh;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
            nb = idx + 1;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
            nb = idx - 1;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
        }
    }
    std::free(blocked);
    std::free(stack);

    const int32_t fh = ni + 1;
    const int32_t fw = nj + 1;
    uint8_t* filled = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(fh) * fw));
    if (!filled) {
        std::free(out);
        return -1;
    }
    for (int32_t i = 0; i < fh; ++i) {
        const uint8_t* src = out + static_cast<size_t>(i + 2) * sh + 2;
        uint8_t* dst = filled + static_cast<size_t>(i) * fw;
        for (int32_t j = 0; j < fw; ++j) {
            dst[j] = src[j] == 0 ? 1 : 0;
        }
    }
    std::free(out);

    // Compute rim from filled (matching _pane_rim exactly, sorted in (i, j) order which
    // matches (s0 + (i+0.5)*cell, t0 + (j+0.5)*cell) lexicographical sort!).
    PodBuf<double> rim;
    for (int32_t i = 0; i < fh; ++i) {
        const uint8_t* row = filled + static_cast<size_t>(i) * fw;
        for (int32_t j = 0; j < fw; ++j) {
            if (!row[j]) continue;
            const bool is_int = (i > 0 && i + 1 < fh && j > 0 && j + 1 < fw) &&
                                filled[static_cast<size_t>(i - 1) * fw + j] &&
                                filled[static_cast<size_t>(i + 1) * fw + j] &&
                                row[j - 1] && row[j + 1];
            if (is_int) continue;
            int32_t ds = 0, dt = 0;
            const int32_t di0 = std::max(-4, -i);
            const int32_t di1 = std::min(4, fh - 1 - i);
            const int32_t dj0 = std::max(-4, -j);
            const int32_t dj1 = std::min(4, fw - 1 - j);
            for (int32_t di = di0; di <= di1; ++di) {
                const uint8_t* nrow = filled + static_cast<size_t>(i + di) * fw;
                for (int32_t dj = dj0; dj <= dj1; ++dj) {
                    if (di == 0 && dj == 0) continue;
                    if (nrow[j + dj]) {
                        ds += di;
                        dt += dj;
                    }
                }
            }
            const double len = std::hypot(static_cast<double>(ds), static_cast<double>(dt));
            if (len > 1e-6) {
                if (!rim.reserve(rim.len + 4)) {
                    std::free(filled);
                    rim.destroy();
                    return -1;
                }
                rim.data[rim.len++] = s0 + (static_cast<double>(i) + 0.5) * cell;
                rim.data[rim.len++] = t0 + (static_cast<double>(j) + 0.5) * cell;
                rim.data[rim.len++] = static_cast<double>(ds) / len;
                rim.data[rim.len++] = static_cast<double>(dt) / len;
            }
        }
    }

    *filled_2d_out = filled;
    const int64_t n_rim = rim.len / 4;
    *rim_out = rim.release();
    return n_rim;
}

// Batch _Pane.past over n_q query points (n_q, 2) float64.
// Exact bit-for-bit replacement for _Pane.past: checks cell (i, j) first for O(1) interior hit,
// then evaluates active triangles directly with SSE2 2-wide AABB pruning and squared-distance
// edge pre-filtering before calling exact std::hypot (eliminating per-query far_buf sorting).
DSFF_API int32_t dsff_glass_pane_past_batch(
    const double* tri_q,
    int64_t n_tris,
    int32_t gw,
    int32_t gh,
    const int32_t* t_starts,
    const int32_t* t_ends,
    const int32_t* t_tris,
    const int32_t* t_ci,
    const int32_t* t_cj,
    const int32_t* t_flat,
    int64_t n_t_occ,
    const uint8_t* filled_2d,
    int32_t fh,
    int32_t fw,
    double s0,
    double t0,
    double cell,
    const double* qpts,
    int64_t n_q,
    double* out
) {
    (void)t_ci;
    (void)t_cj;
    if (n_q <= 0) return 0;
    if (n_tris <= 0 || n_t_occ <= 0) {
        for (int64_t q = 0; q < n_q; ++q) {
            const double px = qpts[q * 2 + 0];
            const double py = qpts[q * 2 + 1];
            const int32_t i = static_cast<int32_t>((px - s0) / cell);
            const int32_t j = static_cast<int32_t>((py - t0) / cell);
            const bool in_filled = (i >= 0 && i < fh && j >= 0 && j < fw && filled_2d[static_cast<size_t>(i) * fw + j]);
            const bool touch_has = (i >= 0 && i < gw && j >= 0 && j < gh &&
                                    t_starts[i * gh + j] < t_ends[i * gh + j]);
            out[q] = (in_filled && !touch_has) ? 0.0 : HUGE_VAL;
        }
        return 0;
    }

    // Collect the exact set of active triangles present in t_tris (preserves synthetic-test parity).
    if (n_tris > INT32_MAX) return -2;
    size_t act_id_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(int32_t), act_id_bytes)) return -1;
    uint8_t* active_flag = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(n_tris), 1));
    int32_t* active_ids = static_cast<int32_t*>(std::malloc(act_id_bytes));
    if (!active_flag || !active_ids) {
        std::free(active_flag);
        std::free(active_ids);
        return -1;
    }
    int64_t n_act = 0;
    for (int64_t m = 0; m < n_t_occ; ++m) {
        const int32_t flat = t_flat[m];
        const int32_t a = t_starts[flat], b = t_ends[flat];
        for (int32_t pos = a; pos < b; ++pos) {
            const int32_t k = t_tris[pos];
            if (k >= 0 && k < n_tris && !active_flag[k]) {
                active_flag[k] = 1;
                active_ids[n_act++] = k;
            }
        }
    }
    std::free(active_flag);
    if (n_act == 0) {
        std::free(active_ids);
        for (int64_t q = 0; q < n_q; ++q) {
            const double px = qpts[q * 2 + 0];
            const double py = qpts[q * 2 + 1];
            const int32_t i = static_cast<int32_t>((px - s0) / cell);
            const int32_t j = static_cast<int32_t>((py - t0) / cell);
            const bool in_filled = (i >= 0 && i < fh && j >= 0 && j < fw && filled_2d[static_cast<size_t>(i) * fw + j]);
            out[q] = in_filled ? 0.0 : HUGE_VAL;
        }
        return 0;
    }

    struct PastTri {
        double ax, ay, bx, by, cx, cy;
        double d_bary;
        double ex0, ey0, ee0;
        double ex1, ey1, ee1;
        double ex2, ey2, ee2;
        uint8_t valid_d;
    };
    const uint64_t n_act_u = static_cast<uint64_t>(n_act);
    const uint64_t pad_u = (n_act_u + 1u) & ~uint64_t(1);
    size_t ptris_bytes = 0, pad_bytes = 0;
    if (!dsff_mul_size(n_act_u, sizeof(PastTri), ptris_bytes) ||
        !dsff_mul_size(pad_u, sizeof(double), pad_bytes)) {
        std::free(active_ids);
        return -1;
    }
    const size_t n_act_sz = static_cast<size_t>(n_act_u);
    const size_t pad_sz = static_cast<size_t>(pad_u);
    PastTri* ptris = static_cast<PastTri*>(std::malloc(ptris_bytes));
    double* min_xs = static_cast<double*>(std::malloc(pad_bytes));
    double* max_xs = static_cast<double*>(std::malloc(pad_bytes));
    double* min_ys = static_cast<double*>(std::malloc(pad_bytes));
    double* max_ys = static_cast<double*>(std::malloc(pad_bytes));
    if (!ptris || !min_xs || !max_xs || !min_ys || !max_ys) {
        std::free(active_ids);
        std::free(ptris);
        std::free(min_xs);
        std::free(max_xs);
        std::free(min_ys);
        std::free(max_ys);
        return -1;
    }

    for (int64_t idx = 0; idx < n_act; ++idx) {
        const double* q = tri_q + static_cast<size_t>(active_ids[idx]) * 6u;
        const double ax = q[0], ay = q[1];
        const double bx = q[2], by = q[3];
        const double cx = q[4], cy = q[5];
        const double d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        const double ex0 = bx - ax, ey0 = by - ay;
        const double ex1 = cx - bx, ey1 = cy - by;
        const double ex2 = ax - cx, ey2 = ay - cy;
        ptris[idx] = {
            ax, ay, bx, by, cx, cy,
            d,
            ex0, ey0, ex0 * ex0 + ey0 * ey0,
            ex1, ey1, ex1 * ex1 + ey1 * ey1,
            ex2, ey2, ex2 * ex2 + ey2 * ey2,
            static_cast<uint8_t>(std::fabs(d) >= 1e-12 ? 1 : 0),
        };
        min_xs[idx] = std::min(std::min(ax, bx), cx);
        max_xs[idx] = std::max(std::max(ax, bx), cx);
        min_ys[idx] = std::min(std::min(ay, by), cy);
        max_ys[idx] = std::max(std::max(ay, by), cy);
    }
    if (pad_sz > n_act_sz) {
        min_xs[n_act_sz] = HUGE_VAL;
        max_xs[n_act_sz] = -HUGE_VAL;
        min_ys[n_act_sz] = HUGE_VAL;
        max_ys[n_act_sz] = -HUGE_VAL;
    }
    std::free(active_ids);

    auto eval_tri_dist = [](const PastTri& pt, double px, double py, double best, double best_sq_hi) -> double {
        if (pt.valid_d) {
            const double w0 = ((pt.by - pt.cy) * (px - pt.cx) + (pt.cx - pt.bx) * (py - pt.cy)) / pt.d_bary;
            const double w1 = ((pt.cy - pt.ay) * (px - pt.cx) + (pt.ax - pt.cx) * (py - pt.cy)) / pt.d_bary;
            const double w2 = (1.0 - w0) - w1;
            if (std::min(std::min(w0, w1), w2) >= 0.0) return 0.0;
        }
        auto check_edge = [&](double ax, double ay, double ex, double ey, double ee) {
            double f = 0.0;
            if (ee > 0.0) {
                f = ((px - ax) * ex + (py - ay) * ey) / ee;
                if (f < 0.0) f = 0.0;
                else if (f > 1.0) f = 1.0;
            }
            const double rx = px - ax - f * ex;
            const double ry = py - ay - f * ey;
            if (rx * rx + ry * ry <= best_sq_hi) {
                const double dist = std::hypot(rx, ry);
                if (dist < best) {
                    best = dist;
                    best_sq_hi = (best < 1e150) ? (best * best * (1.0 + 1e-11)) : HUGE_VAL;
                }
            }
        };
        check_edge(pt.ax, pt.ay, pt.ex0, pt.ey0, pt.ee0);
        check_edge(pt.bx, pt.by, pt.ex1, pt.ey1, pt.ee1);
        check_edge(pt.cx, pt.cy, pt.ex2, pt.ey2, pt.ee2);
        return best;
    };

    for (int64_t q = 0; q < n_q; ++q) {
        const double px = qpts[q * 2 + 0];
        const double py = qpts[q * 2 + 1];
        const int32_t i = static_cast<int32_t>((px - s0) / cell);
        const int32_t j = static_cast<int32_t>((py - t0) / cell);

        const bool in_filled = (i >= 0 && i < fh && j >= 0 && j < fw && filled_2d[static_cast<size_t>(i) * fw + j]);
        const bool touch_has = (i >= 0 && i < gw && j >= 0 && j < gh &&
                                t_starts[i * gh + j] < t_ends[i * gh + j]);
        if (in_filled && !touch_has) {
            out[q] = 0.0;
            continue;
        }

        double best = HUGE_VAL;
        // Fast O(1) check of the query's own cell (i, j) to hit best == 0.0 immediately on interior points.
        if (touch_has) {
            const int32_t flat = i * gh + j;
            const int32_t a = t_starts[flat], b = t_ends[flat];
            for (int32_t pos = a; pos < b; ++pos) {
                const double d = tri_dist2d(tri_q + static_cast<size_t>(t_tris[pos]) * 6u, px, py);
                if (d < best) {
                    best = d;
                    if (best == 0.0) break;
                }
            }
            if (best == 0.0) {
                out[q] = 0.0;
                continue;
            }
        }

        double best_sq_hi = (best < 1e150) ? (best * best * (1.0 + 1e-11)) : HUGE_VAL;
        int64_t idx = 0;
#if DSFF_GLASS_HAS_SSE2
        const __m128d vpx = _mm_set1_pd(px);
        const __m128d vpy = _mm_set1_pd(py);
        const __m128d vzero = _mm_setzero_pd();
        __m128d vbest_sq = _mm_set1_pd(best_sq_hi);
        for (; idx < n_act; idx += 2) {
            const __m128d vmin_x = _mm_loadu_pd(min_xs + idx);
            const __m128d vmax_x = _mm_loadu_pd(max_xs + idx);
            const __m128d dx = _mm_max_pd(vzero, _mm_max_pd(_mm_sub_pd(vmin_x, vpx), _mm_sub_pd(vpx, vmax_x)));
            const __m128d vmin_y = _mm_loadu_pd(min_ys + idx);
            const __m128d vmax_y = _mm_loadu_pd(max_ys + idx);
            const __m128d dy = _mm_max_pd(vzero, _mm_max_pd(_mm_sub_pd(vmin_y, vpy), _mm_sub_pd(vpy, vmax_y)));
            const __m128d d2 = _mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy));
            const int mask = _mm_movemask_pd(_mm_cmple_pd(d2, vbest_sq));
            if (mask == 0) continue;
            if (mask & 1) {
                const double nd = eval_tri_dist(ptris[idx], px, py, best, best_sq_hi);
                if (nd < best) {
                    best = nd;
                    if (best == 0.0) break;
                    best_sq_hi = (best < 1e150) ? (best * best * (1.0 + 1e-11)) : HUGE_VAL;
                    vbest_sq = _mm_set1_pd(best_sq_hi);
                }
            }
            if ((mask & 2) && idx + 1 < n_act) {
                const double nd = eval_tri_dist(ptris[idx + 1], px, py, best, best_sq_hi);
                if (nd < best) {
                    best = nd;
                    if (best == 0.0) break;
                    best_sq_hi = (best < 1e150) ? (best * best * (1.0 + 1e-11)) : HUGE_VAL;
                    vbest_sq = _mm_set1_pd(best_sq_hi);
                }
            }
        }
#else
        for (; idx < n_act; ++idx) {
            const double dx = px < min_xs[idx] ? (min_xs[idx] - px) : (px > max_xs[idx] ? (px - max_xs[idx]) : 0.0);
            if (dx > best) continue;
            const double dy = py < min_ys[idx] ? (min_ys[idx] - py) : (py > max_ys[idx] ? (py - max_ys[idx]) : 0.0);
            if (dy > best) continue;
            if (dx * dx + dy * dy > best_sq_hi) continue;
            const double nd = eval_tri_dist(ptris[idx], px, py, best, best_sq_hi);
            if (nd < best) {
                best = nd;
                if (best == 0.0) break;
                best_sq_hi = (best < 1e150) ? (best * best * (1.0 + 1e-11)) : HUGE_VAL;
            }
        }
#endif
        out[q] = best;
    }

    std::free(ptris);
    std::free(min_xs);
    std::free(max_xs);
    std::free(min_ys);
    std::free(max_ys);
    return 0;
}

// Batch _Pane.lift over n_q query points (n_q, 2) float64.
// Exact bit-for-bit replacement: precomputes per-triangle barycentric denominators, skips sorting
// already-sorted ring lists, and indexes occupied cells by row so outside queries find min_r in
// O(min_r * log(row_len)) instead of sorting all n_c_occ cells per query.
DSFF_API int32_t dsff_glass_pane_lift_batch(
    const double* tri_q,
    const double* tri_pts,
    const double* tri_nrm,
    int64_t n_tris,
    const double* outward,
    int32_t gw,
    int32_t gh,
    const int32_t* c_starts,
    const int32_t* c_ends,
    const int32_t* c_tris,
    const int32_t* c_ci,
    const int32_t* c_cj,
    const int32_t* c_flat,
    int64_t n_c_occ,
    double s0,
    double t0,
    double cell,
    double lift,
    const double* qpts,
    int64_t n_q,
    uint8_t* ok_out,
    double* pos_out,
    double* nrm_out
) {
    if (n_q <= 0) return 0;
    if (n_c_occ <= 0 || n_tris <= 0) {
        std::memset(ok_out, 0, static_cast<size_t>(n_q));
        return 0;
    }

    size_t seen_bytes = 0, trid_bytes = 0, valid_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(uint32_t), seen_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(double), trid_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_tris), 1u, valid_bytes)) {
        return -1;
    }
    uint32_t* seen = static_cast<uint32_t*>(std::calloc(static_cast<size_t>(n_tris), sizeof(uint32_t)));
    double* tri_d = static_cast<double*>(std::malloc(trid_bytes));
    uint8_t* tri_valid = static_cast<uint8_t*>(std::malloc(valid_bytes));
    PodBuf<int32_t> ring_k;
    PodBuf<int32_t> min_r_flats;
    if (!seen || !tri_d || !tri_valid) {
        std::free(seen);
        std::free(tri_d);
        std::free(tri_valid);
        return -1;
    }

    for (int64_t k = 0; k < n_tris; ++k) {
        const double* q = tri_q + static_cast<size_t>(k) * 6u;
        const double d = (q[3] - q[5]) * (q[0] - q[4]) + (q[4] - q[2]) * (q[1] - q[5]);
        tri_d[k] = d;
        tri_valid[k] = std::fabs(d) >= 1e-12 ? 1u : 0u;
    }

    // Lazy row-sorted index of occupied cells (c_ci, c_cj, c_flat) for O(min_r * log(row_len)) far queries.
    bool row_index_ready = false;
    bool row_index_ok = false;
    int32_t* row_starts = nullptr;
    int32_t* row_ends = nullptr;
    int32_t* row_cjs = nullptr;
    int32_t* row_flats = nullptr;
    auto ensure_row_index = [&]() {
        if (row_index_ready) return;
        row_index_ready = true;
        if (gw <= 0) return;
        size_t gw_bytes = 0, occ_bytes = 0;
        if (!dsff_mul_size(static_cast<uint64_t>(gw), sizeof(int32_t), gw_bytes) ||
            !dsff_mul_size(static_cast<uint64_t>(n_c_occ), sizeof(int32_t), occ_bytes)) {
            return;
        }
        row_starts = static_cast<int32_t*>(std::calloc(static_cast<size_t>(gw), sizeof(int32_t)));
        row_ends = static_cast<int32_t*>(std::calloc(static_cast<size_t>(gw), sizeof(int32_t)));
        row_cjs = static_cast<int32_t*>(std::malloc(occ_bytes));
        row_flats = static_cast<int32_t*>(std::malloc(occ_bytes));
        if (!row_starts || !row_ends || !row_cjs || !row_flats) return;

        // Check if c_ci is already sorted ascending (always true from _bin_pane_csr / np.flatnonzero).
        bool in_bounds = true;
        for (int64_t m = 0; m < n_c_occ; ++m) {
            const int32_t ci = c_ci[m];
            if (ci < 0 || ci >= gw) { in_bounds = false; break; }
            row_ends[ci]++;
        }
        if (!in_bounds) return;
        int32_t acc = 0;
        for (int32_t ci = 0; ci < gw; ++ci) {
            row_starts[ci] = acc;
            acc += row_ends[ci];
            row_ends[ci] = row_starts[ci];
        }
        for (int64_t m = 0; m < n_c_occ; ++m) {
            const int32_t ci = c_ci[m];
            const int32_t dst = row_ends[ci]++;
            row_cjs[dst] = c_cj[m];
            row_flats[dst] = c_flat[m];
        }
        // Ensure each row's c_cj is sorted ascending for binary search.
        for (int32_t ci = 0; ci < gw; ++ci) {
            const int32_t s = row_starts[ci], e = row_ends[ci];
            bool sorted = true;
            for (int32_t p = s + 1; p < e; ++p) {
                if (row_cjs[p] < row_cjs[p - 1]) { sorted = false; break; }
            }
            if (!sorted) {
                // Rare unsorted synthetic input: simple insertion sort on (cj, flat) pairs.
                for (int32_t p = s + 1; p < e; ++p) {
                    const int32_t cj = row_cjs[p], fl = row_flats[p];
                    int32_t q = p - 1;
                    while (q >= s && row_cjs[q] > cj) {
                        row_cjs[q + 1] = row_cjs[q];
                        row_flats[q + 1] = row_flats[q];
                        --q;
                    }
                    row_cjs[q + 1] = cj;
                    row_flats[q + 1] = fl;
                }
            }
        }
        row_index_ok = true;
    };

    auto cleanup = [&]() {
        ring_k.destroy();
        min_r_flats.destroy();
        std::free(seen);
        std::free(tri_d);
        std::free(tri_valid);
        std::free(row_starts);
        std::free(row_ends);
        std::free(row_cjs);
        std::free(row_flats);
    };

    uint32_t stamp = 0;
    const double ox = outward[0], oy = outward[1], oz = outward[2];

    for (int64_t q = 0; q < n_q; ++q) {
        const double px = qpts[q * 2 + 0];
        const double py = qpts[q * 2 + 1];
        const int32_t i = static_cast<int32_t>((px - s0) / cell);
        const int32_t j = static_cast<int32_t>((py - t0) / cell);

        if (++stamp == 0) {
            std::memset(seen, 0, static_cast<size_t>(n_tris) * sizeof(uint32_t));
            stamp = 1;
        }

        bool has_best = false;
        bool ambiguous_round = false;
        double best_k0 = HUGE_VAL, best_k1 = HUGE_VAL;
        double best_pos[3] = {0, 0, 0};
        double best_nrm[3] = {ox, oy, oz};

        auto eval_tri = [&](int32_t k) {
            if (!tri_valid[k]) return;
            const double* tq = tri_q + static_cast<size_t>(k) * 6u;
            const double ax = tq[0], ay = tq[1], bx = tq[2], by = tq[3], cx = tq[4], cy = tq[5];
            const double d = tri_d[k];
            const double w0 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / d;
            const double w1 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / d;
            const double w2 = (1.0 - w0) - w1;
            const double mn = std::min(std::min(w0, w1), w2);
            const double miss = mn < 0.0 ? -mn : 0.0;
            const double k0 = round4(miss, ambiguous_round);
            if (has_best && k0 > best_k0) return;
            const double* tp = tri_pts + static_cast<size_t>(k) * 9u;
            const double p0 = (w0 * tp[0] + w1 * tp[3]) + w2 * tp[6];
            const double p1 = (w0 * tp[1] + w1 * tp[4]) + w2 * tp[7];
            const double p2 = (w0 * tp[2] + w1 * tp[5]) + w2 * tp[8];
            const double k1 = (p0 * ox + p1 * oy) + p2 * oz;
            if (has_best && !(k0 < best_k0 || (k0 == best_k0 && k1 < best_k1))) return;
            const double c0 = w0 > 0.0 ? w0 : 0.0;
            const double c1 = w1 > 0.0 ? w1 : 0.0;
            const double c2 = w2 > 0.0 ? w2 : 0.0;
            double total = (c0 + c1) + c2;
            if (total == 0.0) total = 1.0;
            const double d0 = c0 / total, d1 = c1 / total, d2 = c2 / total;
            const double* tn = tri_nrm + static_cast<size_t>(k) * 9u;
            const double nx = (d0 * tn[0] + d1 * tn[3]) + d2 * tn[6];
            const double ny = (d0 * tn[1] + d1 * tn[4]) + d2 * tn[7];
            const double nz = (d0 * tn[2] + d1 * tn[5]) + d2 * tn[8];
            const double nlen = std::sqrt((nx * nx + ny * ny) + nz * nz);
            has_best = true;
            best_k0 = k0;
            best_k1 = k1;
            best_pos[0] = p0;
            best_pos[1] = p1;
            best_pos[2] = p2;
            if (nlen > 1e-12) {
                best_nrm[0] = nx / nlen;
                best_nrm[1] = ny / nlen;
                best_nrm[2] = nz / nlen;
            } else {
                best_nrm[0] = ox;
                best_nrm[1] = oy;
                best_nrm[2] = oz;
            }
        };

        bool ring_sorted = true;
        int32_t ring_prev = -1;
        auto collect_cell = [&](int32_t flat) -> bool {
            const int32_t a = c_starts[flat], b = c_ends[flat];
            for (int32_t pos = a; pos < b; ++pos) {
                const int32_t k = c_tris[pos];
                if (seen[k] != stamp) {
                    seen[k] = stamp;
                    if (k < ring_prev) ring_sorted = false;
                    ring_prev = k;
                    if (!ring_k.push(k)) return false;
                }
            }
            return true;
        };

        for (int32_t r = 0; r < 4; ++r) {
            if (has_best && best_k0 == 0.0) break;
            ring_k.len = 0;
            ring_sorted = true;
            ring_prev = -1;
            if (r == 0) {
                if (i >= 0 && i < gw && j >= 0 && j < gh) {
                    if (!collect_cell(i * gh + j)) { cleanup(); return -1; }
                }
            } else {
                for (int32_t di = -r; di <= r; ++di) {
                    const int32_t ci = i + di;
                    if (ci < 0 || ci >= gw) continue;
                    if (di == -r || di == r) {
                        for (int32_t dj = -r; dj <= r; ++dj) {
                            const int32_t cj = j + dj;
                            if (cj >= 0 && cj < gh) {
                                if (!collect_cell(ci * gh + cj)) { cleanup(); return -1; }
                            }
                        }
                    } else {
                        int32_t cj = j - r;
                        if (cj >= 0 && cj < gh && !collect_cell(ci * gh + cj)) { cleanup(); return -1; }
                        cj = j + r;
                        if (cj >= 0 && cj < gh && !collect_cell(ci * gh + cj)) { cleanup(); return -1; }
                    }
                }
            }
            if (ring_k.len > 1 && !ring_sorted) {
                std::sort(ring_k.data, ring_k.data + ring_k.len);
            }
            for (int64_t m = 0; m < ring_k.len; ++m) eval_tri(ring_k.data[m]);
        }

        if (!has_best) {
            ensure_row_index();
            int32_t r_floor = 4;
            while (!has_best) {
                int32_t min_r = INT32_MAX;
                min_r_flats.len = 0;
                if (row_index_ok) {
                    // Check one row ci for occupied cells with Chebyshev distance >= r_floor and <= min_r.
                    auto check_row = [&](int32_t ci) -> bool {
                        const int32_t s = row_starts[ci], e = row_ends[ci];
                        if (s >= e) return true;
                        const int32_t di = std::abs(ci - i);
                        if (di > min_r) return true;
                        const int32_t* cjs = row_cjs + s;
                        const int32_t* fls = row_flats + s;
                        const int32_t len = e - s;
                        // Find closest valid cj to j (with Chebyshev distance r >= r_floor).
                        int32_t row_best_r = INT32_MAX;
                        auto consider_pos = [&](int32_t idx_p) {
                            const int32_t dj = std::abs(cjs[idx_p] - j);
                            const int32_t r = di > dj ? di : dj;
                            if (r >= r_floor && r < row_best_r) row_best_r = r;
                        };
                        if (di >= r_floor) {
                            const int32_t* it = std::lower_bound(cjs, cjs + len, j);
                            if (it < cjs + len) consider_pos(static_cast<int32_t>(it - cjs));
                            if (it > cjs) consider_pos(static_cast<int32_t>((it - cjs) - 1));
                        } else {
                            // di < r_floor, so valid cells must satisfy |cj - j| >= r_floor on either side.
                            const int64_t j_hi64 = static_cast<int64_t>(j) + static_cast<int64_t>(r_floor);
                            if (j_hi64 <= INT32_MAX) {
                                const int32_t* it_hi = std::lower_bound(cjs, cjs + len, static_cast<int32_t>(j_hi64));
                                if (it_hi < cjs + len) consider_pos(static_cast<int32_t>(it_hi - cjs));
                            }
                            const int64_t j_lo64 = static_cast<int64_t>(j) - static_cast<int64_t>(r_floor);
                            if (j_lo64 >= INT32_MIN) {
                                const int32_t* it_lo = std::upper_bound(cjs, cjs + len, static_cast<int32_t>(j_lo64));
                                if (it_lo > cjs) consider_pos(static_cast<int32_t>((it_lo - cjs) - 1));
                            }
                        }
                        if (row_best_r == INT32_MAX || row_best_r > min_r) return true;
                        if (row_best_r < min_r) {
                            min_r = row_best_r;
                            min_r_flats.len = 0;
                        }
                        // Collect all cells in this row with exact Chebyshev distance == min_r.
                        if (di == min_r) {
                            // All cj in [j - min_r, j + min_r] have max(di, dj) == min_r.
                            const int32_t* lo = std::lower_bound(cjs, cjs + len, j - min_r);
                            const int32_t* hi = std::upper_bound(cjs, cjs + len, j + min_r);
                            for (const int32_t* p = lo; p < hi; ++p) {
                                if (!min_r_flats.push(fls[p - cjs])) return false;
                            }
                        } else {
                            // Exact dj == min_r: cj == j - min_r or cj == j + min_r.
                            const int32_t targets[2] = {j - min_r, j + min_r};
                            for (int ti = 0; ti < 2; ++ti) {
                                const int32_t* p = std::lower_bound(cjs, cjs + len, targets[ti]);
                                while (p < cjs + len && *p == targets[ti]) {
                                    if (!min_r_flats.push(fls[p - cjs])) return false;
                                    ++p;
                                }
                            }
                        }
                        return true;
                    };

                    // Expand outward from the clamped starting row so min_r shrinks rapidly.
                    const int32_t ci0 = i < 0 ? 0 : (i >= gw ? gw - 1 : i);
                    if (!check_row(ci0)) { cleanup(); return -1; }
                    for (int32_t step = 1; ; ++step) {
                        const int32_t r_lo = ci0 - step;
                        const int32_t r_hi = ci0 + step;
                        const bool has_lo = (r_lo >= 0) && (std::abs(r_lo - i) <= min_r);
                        const bool has_hi = (r_hi < gw) && (std::abs(r_hi - i) <= min_r);
                        if (!has_lo && !has_hi) break;
                        if (has_lo && !check_row(r_lo)) { cleanup(); return -1; }
                        if (has_hi && !check_row(r_hi)) { cleanup(); return -1; }
                    }
                } else {
                    for (int64_t m = 0; m < n_c_occ; ++m) {
                        const int32_t di = std::abs(c_ci[m] - i);
                        const int32_t dj = std::abs(c_cj[m] - j);
                        const int32_t r = di > dj ? di : dj;
                        if (r >= r_floor && r <= min_r) {
                            if (r < min_r) {
                                min_r = r;
                                min_r_flats.len = 0;
                            }
                            if (!min_r_flats.push(c_flat[m])) { cleanup(); return -1; }
                        }
                    }
                }
                if (min_r == INT32_MAX) break;
                ring_k.len = 0;
                ring_sorted = true;
                ring_prev = -1;
                for (int64_t m = 0; m < min_r_flats.len; ++m) {
                    if (!collect_cell(min_r_flats.data[m])) { cleanup(); return -1; }
                }
                if (ring_k.len > 1 && !ring_sorted) {
                    std::sort(ring_k.data, ring_k.data + ring_k.len);
                }
                for (int64_t m = 0; m < ring_k.len; ++m) eval_tri(ring_k.data[m]);
                r_floor = min_r + 1;
            }
        }

        if (ambiguous_round) {
            cleanup();
            return -2;
        }
        if (has_best) {
            ok_out[q] = 1;
            pos_out[q * 3 + 0] = best_pos[0] - lift * ox;
            pos_out[q * 3 + 1] = best_pos[1] - lift * oy;
            pos_out[q * 3 + 2] = best_pos[2] - lift * oz;
            nrm_out[q * 3 + 0] = best_nrm[0];
            nrm_out[q * 3 + 1] = best_nrm[1];
            nrm_out[q * 3 + 2] = best_nrm[2];
        } else {
            ok_out[q] = 0;
        }
    }

    cleanup();
    return 0;
}

// Exact bit-for-bit replacement for glass._fin_heights.
// tris: (n_tris, 3, 3) float64; outward: (3,) float64; heights_out: (n_tris, 3) float64.
DSFF_API int32_t dsff_glass_fin_heights(
    const double* tris,
    int64_t n_tris,
    const double* outward,
    double piece_step,
    double* heights_out
) {
    if (n_tris <= 0) return 0;
    if (n_tris > INT32_MAX / 3) return -2;
    const double inv_step = 1.0 / piece_step;
    const int64_t n_verts = n_tris * 3;
    struct CellEnt { int64_t x, y, z; int32_t tri; };
    size_t k_bytes = 0, ent_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_verts), sizeof(int64_t), k_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_verts), sizeof(CellEnt), ent_bytes)) {
        return -1;
    }
    int64_t* kx = static_cast<int64_t*>(std::malloc(k_bytes));
    int64_t* ky = static_cast<int64_t*>(std::malloc(k_bytes));
    int64_t* kz = static_cast<int64_t*>(std::malloc(k_bytes));
    CellEnt* ents = static_cast<CellEnt*>(std::malloc(ent_bytes));
    if (!kx || !ky || !kz || !ents) {
        std::free(kx); std::free(ky); std::free(kz); std::free(ents);
        return -1;
    }

    auto py_round = [](double v) -> int64_t {
        const double fl = std::floor(v);
        const double diff = v - fl;
        if (diff < 0.5) return static_cast<int64_t>(fl);
        if (diff > 0.5) return static_cast<int64_t>(fl) + 1;
        const int64_t fi = static_cast<int64_t>(fl);
        return (fi & 1) == 0 ? fi : (fi + 1);
    };

    for (int64_t n = 0; n < n_tris; ++n) {
        for (int c = 0; c < 3; ++c) {
            const int64_t vi = n * 3 + c;
            const double* p = tris + vi * 3;
            kx[vi] = py_round(p[0] * inv_step);
            ky[vi] = py_round(p[1] * inv_step);
            kz[vi] = py_round(p[2] * inv_step);
            ents[vi] = {kx[vi], ky[vi], kz[vi], static_cast<int32_t>(n)};
        }
    }

    std::sort(ents, ents + n_verts, [](const CellEnt& a, const CellEnt& b) {
        if (a.x != b.x) return a.x < b.x;
        if (a.y != b.y) return a.y < b.y;
        if (a.z != b.z) return a.z < b.z;
        return a.tri < b.tri;
    });

    struct Run { int64_t x, y, z; int32_t s, e; };
    PodBuf<Run> runs;
    int64_t pos = 0;
    while (pos < n_verts) {
        int64_t end = pos + 1;
        while (end < n_verts && ents[end].x == ents[pos].x && ents[end].y == ents[pos].y && ents[end].z == ents[pos].z) {
            ++end;
        }
        if (!runs.push({ents[pos].x, ents[pos].y, ents[pos].z, static_cast<int32_t>(pos), static_cast<int32_t>(end)})) {
            runs.destroy(); std::free(kx); std::free(ky); std::free(kz); std::free(ents);
            return -1;
        }
        pos = end;
    }

    size_t cap = 16;
    if (!dsff_pow2_cap(static_cast<uint64_t>(runs.len) * 2u, sizeof(int32_t), cap, 16u)) {
        runs.destroy(); std::free(kx); std::free(ky); std::free(kz); std::free(ents);
        return -1;
    }
    const size_t mask = cap - 1;
    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!htab) {
        runs.destroy(); std::free(kx); std::free(ky); std::free(kz); std::free(ents);
        return -1;
    }
    for (size_t i = 0; i < cap; ++i) htab[i] = -1;
    for (int64_t r = 0; r < runs.len; ++r) {
        size_t slot = static_cast<size_t>(hash_3i(runs.data[r].x, runs.data[r].y, runs.data[r].z)) & mask;
        while (htab[slot] != -1) slot = (slot + 1) & mask;
        htab[slot] = static_cast<int32_t>(r);
    }

    auto lookup = [&](int64_t x, int64_t y, int64_t z) -> int32_t {
        size_t slot = static_cast<size_t>(hash_3i(x, y, z)) & mask;
        while (htab[slot] != -1) {
            const int32_t r = htab[slot];
            if (runs.data[r].x == x && runs.data[r].y == y && runs.data[r].z == z) return r;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    const double ox = outward[0], oy = outward[1], oz = outward[2];
    for (int64_t n = 0; n < n_tris; ++n) {
        for (int c = 0; c < 3; ++c) {
            const int64_t vi = n * 3 + c;
            const double px = tris[vi * 3 + 0], py = tris[vi * 3 + 1], pz = tris[vi * 3 + 2];
            const int64_t xk = kx[vi], yk = ky[vi], zk = kz[vi];
            double best_d2 = HUGE_VAL;
            bool has_q = false;
            double bqx = 0.0, bqy = 0.0, bqz = 0.0;
            for (int dx = -1; dx <= 1; ++dx) {
                for (int dy = -1; dy <= 1; ++dy) {
                    for (int dz = -1; dz <= 1; ++dz) {
                        const int32_t r = lookup(xk + dx, yk + dy, zk + dz);
                        if (r < 0) continue;
                        const Run& rn = runs.data[r];
                        for (int32_t ei = rn.s; ei < rn.e; ++ei) {
                            const int64_t m = ents[ei].tri;
                            for (int j = 0; j < 3; ++j) {
                                const int64_t vj = m * 3 + j;
                                const int64_t dkx = xk - kx[vj];
                                const int64_t dky = yk - ky[vj];
                                const int64_t dkz = zk - kz[vj];
                                if (dkx >= -1 && dkx <= 1 && dky >= -1 && dky <= 1 && dkz >= -1 && dkz <= 1) {
                                    continue;
                                }
                                const double qx = tris[vj * 3 + 0];
                                const double qy = tris[vj * 3 + 1];
                                const double qz = tris[vj * 3 + 2];
                                const double ddx = px - qx, ddy = py - qy, ddz = pz - qz;
                                const double d2 = (ddx * ddx + ddy * ddy) + ddz * ddz;
                                if (d2 < best_d2) {
                                    best_d2 = d2;
                                    has_q = true;
                                    bqx = qx; bqy = qy; bqz = qz;
                                }
                            }
                        }
                    }
                }
            }
            if (has_q) {
                const double h = ((px * ox + py * oy) + pz * oz) - ((bqx * ox + bqy * oy) + bqz * oz);
                heights_out[vi] = h > 0.0 ? h : 0.0;
            } else {
                heights_out[vi] = 0.0;
            }
        }
    }

    std::free(htab);
    runs.destroy();
    std::free(kx);
    std::free(ky);
    std::free(kz);
    std::free(ents);
    return 0;
}

namespace {

inline int64_t glass_py_round(double v) {
    const double fl = std::floor(v);
    const double diff = v - fl;
    if (diff < 0.5) return static_cast<int64_t>(fl);
    if (diff > 0.5) return static_cast<int64_t>(fl) + 1;
    const int64_t fi = static_cast<int64_t>(fl);
    return (fi & 1) == 0 ? fi : (fi + 1);
}

inline int32_t glass_uf_find(int32_t* parent, int32_t i) {
    int32_t r = i;
    while (parent[r] != r) r = parent[r];
    while (parent[i] != r) {
        const int32_t nxt = parent[i];
        parent[i] = r;
        i = nxt;
    }
    return r;
}

inline void glass_uf_union(int32_t* parent, int32_t a, int32_t b) {
    const int32_t ra = glass_uf_find(parent, a);
    const int32_t rb = glass_uf_find(parent, b);
    if (ra != rb) parent[ra] = rb;
}

struct PieceCell {
    int64_t x, y, z;
    int32_t rep;
    uint8_t used;
};

int32_t glass_pieces_impl(
    const double* tris,
    int64_t n_tris,
    double step,
    int32_t* group_id_out,
    int32_t* n_groups_out
) {
    if (n_tris == 0) {
        *n_groups_out = 0;
        return 0;
    }
    if (n_tris > INT32_MAX || !(step > 0.0) || !std::isfinite(step)) return -2;

    const int32_t nt = static_cast<int32_t>(n_tris);
    size_t parent_bytes = 0, cap = 64;
    const uint64_t min_cap = static_cast<uint64_t>(n_tris) * 6u + 16u;
    if (!dsff_mul_size(static_cast<uint64_t>(nt), sizeof(int32_t), parent_bytes) ||
        !dsff_pow2_cap(min_cap, sizeof(PieceCell), cap, 64u)) {
        return -1;
    }
    const size_t mask = cap - 1u;
    int32_t* parent = static_cast<int32_t*>(std::malloc(parent_bytes));
    PieceCell* table = static_cast<PieceCell*>(std::calloc(cap, sizeof(PieceCell)));
    PodBuf<size_t> used_slots;
    if (!parent || !table) {
        std::free(parent);
        std::free(table);
        return -1;
    }
    for (int32_t i = 0; i < nt; ++i) parent[i] = i;

    for (int32_t n = 0; n < nt; ++n) {
        const double* tp = tris + static_cast<size_t>(n) * 9u;
        for (int c = 0; c < 3; ++c) {
            const int64_t kx = glass_py_round(tp[c * 3 + 0] / step);
            const int64_t ky = glass_py_round(tp[c * 3 + 1] / step);
            const int64_t kz = glass_py_round(tp[c * 3 + 2] / step);
            size_t slot = static_cast<size_t>(hash_3i(kx, ky, kz)) & mask;
            while (table[slot].used) {
                if (table[slot].x == kx && table[slot].y == ky && table[slot].z == kz) {
                    if (table[slot].rep != n) glass_uf_union(parent, n, table[slot].rep);
                    goto next_corner;
                }
                slot = (slot + 1u) & mask;
            }
            table[slot] = {kx, ky, kz, n, 1};
            if (!used_slots.push(slot)) {
                used_slots.destroy();
                std::free(table);
                std::free(parent);
                return -1;
            }
        next_corner:;
        }
    }

    constexpr int64_t HALF_NB[13][3] = {
        {0, 0, 1}, {0, 1, -1}, {0, 1, 0}, {0, 1, 1},
        {1, -1, -1}, {1, -1, 0}, {1, -1, 1},
        {1, 0, -1}, {1, 0, 0}, {1, 0, 1},
        {1, 1, -1}, {1, 1, 0}, {1, 1, 1},
    };
    for (int64_t ui = 0; ui < used_slots.len; ++ui) {
        const PieceCell& cell = table[used_slots.data[ui]];
        for (int d = 0; d < 13; ++d) {
            const int64_t nx = cell.x + HALF_NB[d][0];
            const int64_t ny = cell.y + HALF_NB[d][1];
            const int64_t nz = cell.z + HALF_NB[d][2];
            size_t slot = static_cast<size_t>(hash_3i(nx, ny, nz)) & mask;
            while (table[slot].used) {
                if (table[slot].x == nx && table[slot].y == ny && table[slot].z == nz) {
                    glass_uf_union(parent, cell.rep, table[slot].rep);
                    break;
                }
                slot = (slot + 1u) & mask;
            }
        }
    }
    used_slots.destroy();
    std::free(table);

    int32_t* root_to_gid = static_cast<int32_t*>(std::malloc(static_cast<size_t>(nt) * sizeof(int32_t)));
    if (!root_to_gid) {
        std::free(parent);
        return -1;
    }
    for (int32_t i = 0; i < nt; ++i) root_to_gid[i] = -1;
    int32_t n_groups = 0;
    for (int32_t i = 0; i < nt; ++i) {
        const int32_t r = glass_uf_find(parent, i);
        int32_t gid = root_to_gid[r];
        if (gid < 0) {
            gid = n_groups++;
            root_to_gid[r] = gid;
        }
        group_id_out[i] = gid;
    }
    std::free(root_to_gid);
    std::free(parent);
    *n_groups_out = n_groups;
    return 0;
}

}  // namespace

// Exact replacement for glass._pieces(tris, step).
// tris: (n_tris, 3, 3) float64; writes deterministic 0..n_groups-1 group id per triangle.
DSFF_API int32_t dsff_glass_pieces(
    const double* tris,
    int64_t n_tris,
    double step,
    int32_t* group_id_out,
    int32_t* n_groups_out
) {
    if (n_tris < 0 || !n_groups_out) return -2;
    if (n_tris > 0 && (!tris || !group_id_out)) return -2;
    return glass_pieces_impl(tris, n_tris, step, group_id_out, n_groups_out);
}

// Exact replacement for glass._bin_pane_csr(tris, s0, t0).
// tri_q: (n_tris, 3, 2) float64; builds touch & covered CSR arrays in ascending triangle order.
DSFF_API int32_t dsff_glass_bin_pane(
    const double* tri_q,
    int64_t n_tris,
    double s0,
    double t0,
    double cell,
    int32_t* gw_out,
    int32_t* gh_out,
    int32_t** t_starts_out,
    int32_t** t_ends_out,
    int32_t** t_tris_out,
    int64_t* t_tris_len_out,
    int32_t** t_flat_out,
    int64_t* t_occ_len_out,
    int32_t** c_starts_out,
    int32_t** c_ends_out,
    int32_t** c_tris_out,
    int64_t* c_tris_len_out,
    int32_t** c_flat_out,
    int64_t* c_occ_len_out
) {
    if (n_tris <= 0 || !tri_q || !(cell > 0.0) || !std::isfinite(cell) || !std::isfinite(s0) || !std::isfinite(t0)) {
        return -2;
    }
    if (!gw_out || !gh_out || !t_starts_out || !t_ends_out || !t_tris_out || !t_tris_len_out ||
        !t_flat_out || !t_occ_len_out || !c_starts_out || !c_ends_out || !c_tris_out ||
        !c_tris_len_out || !c_flat_out || !c_occ_len_out) {
        return -2;
    }
    if (n_tris > INT32_MAX) return -2;

    const double inv_cell = 1.0 / cell;
    size_t i32_n_bytes = 0, dbl_n_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(int32_t), i32_n_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(double), dbl_n_bytes)) {
        return -1;
    }
    int32_t* b_i0 = static_cast<int32_t*>(std::malloc(i32_n_bytes));
    int32_t* b_i1 = static_cast<int32_t*>(std::malloc(i32_n_bytes));
    int32_t* b_j0 = static_cast<int32_t*>(std::malloc(i32_n_bytes));
    int32_t* b_j1 = static_cast<int32_t*>(std::malloc(i32_n_bytes));
    double* inv_ds = static_cast<double*>(std::malloc(dbl_n_bytes));
    uint8_t* valids = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tris)));
    if (!b_i0 || !b_i1 || !b_j0 || !b_j1 || !inv_ds || !valids) {
        std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
        return -1;
    }

    int32_t span_i = 0, span_j = 0;
    for (int64_t k = 0; k < n_tris; ++k) {
        const double* q = tri_q + static_cast<size_t>(k) * 6u;
        const double ax = q[0], ay = q[1], bx = q[2], by = q[3], cx = q[4], cy = q[5];
        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);
        const int32_t i0 = static_cast<int32_t>((min_x - s0) * inv_cell);
        const int32_t i1 = static_cast<int32_t>((max_x - s0) * inv_cell);
        const int32_t j0 = static_cast<int32_t>((min_y - t0) * inv_cell);
        const int32_t j1 = static_cast<int32_t>((max_y - t0) * inv_cell);
        if (i0 < 0 || j0 < 0 || i1 > 16384 || j1 > 16384) {
            std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
            return -2;
        }
        b_i0[k] = i0; b_i1[k] = i1; b_j0[k] = j0; b_j1[k] = j1;
        if (k == 0 || i1 > span_i) span_i = i1;
        if (k == 0 || j1 > span_j) span_j = j1;
        const double d_bary = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (std::fabs(d_bary) >= 1e-12) {
            valids[k] = 1;
            inv_ds[k] = 1.0 / d_bary;
        } else {
            valids[k] = 0;
            inv_ds[k] = 0.0;
        }
    }

    const int32_t gw = span_i + 1;
    const int32_t gh = span_j + 1;
    constexpr int64_t MAX_CELLS = 64LL * 1024LL * 1024LL;
    if (gw <= 0 || gh <= 0 || static_cast<int64_t>(gw) > MAX_CELLS / static_cast<int64_t>(gh)) {
        std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
        return -2;
    }
    const int64_t total = static_cast<int64_t>(gw) * static_cast<int64_t>(gh);
    int32_t* t_cnt = static_cast<int32_t*>(std::calloc(static_cast<size_t>(total), sizeof(int32_t)));
    int32_t* c_cnt = static_cast<int32_t*>(std::calloc(static_cast<size_t>(total), sizeof(int32_t)));
    if (!t_cnt || !c_cnt) {
        std::free(t_cnt); std::free(c_cnt);
        std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
        return -1;
    }

    // Pass 1: counts
    for (int64_t k = 0; k < n_tris; ++k) {
        const double* q = tri_q + static_cast<size_t>(k) * 6u;
        const double ax = q[0], ay = q[1], bx = q[2], by = q[3], cx = q[4], cy = q[5];
        const double by_cy = by - cy, cx_bx = cx - bx;
        const double cy_ay = cy - ay, ax_cx = ax - cx;
        const double inv_d = inv_ds[k];
        const bool vd = valids[k] != 0;
        const int32_t i0 = b_i0[k], i1 = b_i1[k], j0 = b_j0[k], j1 = b_j1[k];
        for (int32_t ci = i0; ci <= i1; ++ci) {
            const double px_c = s0 + (static_cast<double>(ci) + 0.5) * cell - cx;
            const int64_t row_flat = static_cast<int64_t>(ci) * static_cast<int64_t>(gh);
            for (int32_t cj = j0; cj <= j1; ++cj) {
                const int64_t flat = row_flat + cj;
                t_cnt[flat]++;
                if (vd) {
                    const double py_c = t0 + (static_cast<double>(cj) + 0.5) * cell - cy;
                    const double u = (by_cy * px_c + cx_bx * py_c) * inv_d;
                    const double v = (cy_ay * px_c + ax_cx * py_c) * inv_d;
                    if (u >= -1e-6 && v >= -1e-6 && (1.0 - u - v) >= -1e-6) {
                        c_cnt[flat]++;
                    }
                }
            }
        }
    }

    int32_t* t_starts = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total) * sizeof(int32_t)));
    int32_t* t_ends = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total) * sizeof(int32_t)));
    int32_t* c_starts = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total) * sizeof(int32_t)));
    int32_t* c_ends = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total) * sizeof(int32_t)));
    if (!t_starts || !t_ends || !c_starts || !c_ends) {
        std::free(t_starts); std::free(t_ends); std::free(c_starts); std::free(c_ends);
        std::free(t_cnt); std::free(c_cnt);
        std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
        return -1;
    }

    int64_t t_sum = 0, c_sum = 0, t_occ = 0, c_occ = 0;
    for (int64_t f = 0; f < total; ++f) {
        t_starts[f] = static_cast<int32_t>(t_sum);
        t_sum += t_cnt[f];
        t_ends[f] = static_cast<int32_t>(t_sum);
        if (t_cnt[f] > 0) ++t_occ;
        c_starts[f] = static_cast<int32_t>(c_sum);
        c_sum += c_cnt[f];
        c_ends[f] = static_cast<int32_t>(c_sum);
        if (c_cnt[f] > 0) ++c_occ;
    }

    size_t t_tris_bytes = 0, c_tris_bytes = 0, t_flat_bytes = 0, c_flat_bytes = 0;
    if (t_sum > INT32_MAX || c_sum > INT32_MAX ||
        !dsff_mul_size(static_cast<uint64_t>(t_sum), sizeof(int32_t), t_tris_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(c_sum), sizeof(int32_t), c_tris_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(t_occ), sizeof(int32_t), t_flat_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(c_occ), sizeof(int32_t), c_flat_bytes)) {
        std::free(t_starts); std::free(t_ends); std::free(c_starts); std::free(c_ends);
        std::free(t_cnt); std::free(c_cnt);
        std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
        return -1;
    }
    int32_t* t_tris = t_sum > 0 ? static_cast<int32_t*>(std::malloc(t_tris_bytes)) : nullptr;
    int32_t* c_tris = c_sum > 0 ? static_cast<int32_t*>(std::malloc(c_tris_bytes)) : nullptr;
    int32_t* t_flat = t_occ > 0 ? static_cast<int32_t*>(std::malloc(t_flat_bytes)) : nullptr;
    int32_t* c_flat = c_occ > 0 ? static_cast<int32_t*>(std::malloc(c_flat_bytes)) : nullptr;
    if ((t_sum > 0 && !t_tris) || (c_sum > 0 && !c_tris) || (t_occ > 0 && !t_flat) || (c_occ > 0 && !c_flat)) {
        std::free(t_tris); std::free(c_tris); std::free(t_flat); std::free(c_flat);
        std::free(t_starts); std::free(t_ends); std::free(c_starts); std::free(c_ends);
        std::free(t_cnt); std::free(c_cnt);
        std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);
        return -1;
    }

    int64_t ti_o = 0, ci_o = 0;
    for (int64_t f = 0; f < total; ++f) {
        if (t_cnt[f] > 0) t_flat[ti_o++] = static_cast<int32_t>(f);
        if (c_cnt[f] > 0) c_flat[ci_o++] = static_cast<int32_t>(f);
    }
    // Reuse t_cnt and c_cnt as write cursors initialized to t_starts / c_starts.
    std::memcpy(t_cnt, t_starts, static_cast<size_t>(total) * sizeof(int32_t));
    std::memcpy(c_cnt, c_starts, static_cast<size_t>(total) * sizeof(int32_t));

    // Pass 2: fill CSR lists in ascending k order
    for (int64_t k = 0; k < n_tris; ++k) {
        const int32_t k32 = static_cast<int32_t>(k);
        const double* q = tri_q + static_cast<size_t>(k) * 6u;
        const double ax = q[0], ay = q[1], bx = q[2], by = q[3], cx = q[4], cy = q[5];
        const double by_cy = by - cy, cx_bx = cx - bx;
        const double cy_ay = cy - ay, ax_cx = ax - cx;
        const double inv_d = inv_ds[k];
        const bool vd = valids[k] != 0;
        const int32_t i0 = b_i0[k], i1 = b_i1[k], j0 = b_j0[k], j1 = b_j1[k];
        for (int32_t ci = i0; ci <= i1; ++ci) {
            const double px_c = s0 + (static_cast<double>(ci) + 0.5) * cell - cx;
            const int64_t row_flat = static_cast<int64_t>(ci) * static_cast<int64_t>(gh);
            for (int32_t cj = j0; cj <= j1; ++cj) {
                const int64_t flat = row_flat + cj;
                t_tris[t_cnt[flat]++] = k32;
                if (vd) {
                    const double py_c = t0 + (static_cast<double>(cj) + 0.5) * cell - cy;
                    const double u = (by_cy * px_c + cx_bx * py_c) * inv_d;
                    const double v = (cy_ay * px_c + ax_cx * py_c) * inv_d;
                    if (u >= -1e-6 && v >= -1e-6 && (1.0 - u - v) >= -1e-6) {
                        c_tris[c_cnt[flat]++] = k32;
                    }
                }
            }
        }
    }

    std::free(t_cnt); std::free(c_cnt);
    std::free(b_i0); std::free(b_i1); std::free(b_j0); std::free(b_j1); std::free(inv_ds); std::free(valids);

    *gw_out = gw;
    *gh_out = gh;
    *t_starts_out = t_starts;
    *t_ends_out = t_ends;
    *t_tris_out = t_tris;
    *t_tris_len_out = t_sum;
    *t_flat_out = t_flat;
    *t_occ_len_out = t_occ;
    *c_starts_out = c_starts;
    *c_ends_out = c_ends;
    *c_tris_out = c_tris;
    *c_tris_len_out = c_sum;
    *c_flat_out = c_flat;
    *c_occ_len_out = c_occ;
    return 0;
}

// Direct replacement for _Rim(_Pane(pts, a_axis, b_axis, outward)) when only rim stats are needed.
// pts: (n_tris, 3, 3) float64; writes has_rim, centre[2], half[2], reach[rim_bins].
DSFF_API int32_t dsff_glass_window_rim(
    const double* pts,
    int64_t n_tris,
    const double* a_axis,
    const double* b_axis,
    double cell,
    int32_t rim_bins,
    int32_t* has_rim_out,
    double* centre_out,
    double* half_out,
    double* reach_out
) {
    if (n_tris < 0 || !a_axis || !b_axis || !(cell > 0.0) || rim_bins <= 0 ||
        !has_rim_out || !centre_out || !half_out || !reach_out) {
        return -2;
    }
    *has_rim_out = 0;
    if (n_tris == 0) return 0;
    if (!pts) return -2;

    const double a0 = a_axis[0], a1 = a_axis[1], a2 = a_axis[2];
    const double b0 = b_axis[0], b1 = b_axis[1], b2 = b_axis[2];
    PodBuf<double> qs;
    if (!qs.reserve(n_tris * 6)) return -1;
    double min_s = HUGE_VAL, min_t = HUGE_VAL;
    double max_s = -HUGE_VAL, max_t = -HUGE_VAL;
    int64_t n_kept = 0;
    for (int64_t k = 0; k < n_tris; ++k) {
        const double* tp = pts + static_cast<size_t>(k) * 9u;
        const double q0x = (tp[0] * a0 + tp[1] * a1) + tp[2] * a2;
        const double q0y = (tp[0] * b0 + tp[1] * b1) + tp[2] * b2;
        const double q1x = (tp[3] * a0 + tp[4] * a1) + tp[5] * a2;
        const double q1y = (tp[3] * b0 + tp[4] * b1) + tp[5] * b2;
        const double q2x = (tp[6] * a0 + tp[7] * a1) + tp[8] * a2;
        const double q2y = (tp[6] * b0 + tp[7] * b1) + tp[8] * b2;
        if (std::fabs((q1x - q0x) * (q2y - q0y) - (q1y - q0y) * (q2x - q0x)) < 1e-9) continue;
        qs.data[n_kept * 6 + 0] = q0x; qs.data[n_kept * 6 + 1] = q0y;
        qs.data[n_kept * 6 + 2] = q1x; qs.data[n_kept * 6 + 3] = q1y;
        qs.data[n_kept * 6 + 4] = q2x; qs.data[n_kept * 6 + 5] = q2y;
        ++n_kept;
        const double lo_x = std::min(std::min(q0x, q1x), q2x);
        const double hi_x = std::max(std::max(q0x, q1x), q2x);
        const double lo_y = std::min(std::min(q0y, q1y), q2y);
        const double hi_y = std::max(std::max(q0y, q1y), q2y);
        if (lo_x < min_s) min_s = lo_x;
        if (hi_x > max_s) max_s = hi_x;
        if (lo_y < min_t) min_t = lo_y;
        if (hi_y > max_t) max_t = hi_y;
    }
    if (n_kept == 0) {
        qs.destroy();
        return 0;
    }

    const double s0 = min_s - 2.0 * cell;
    const double t0 = min_t - 2.0 * cell;
    const double inv_cell = 1.0 / cell;
    const int32_t max_i_all = static_cast<int32_t>((max_s - s0) * inv_cell);
    const int32_t max_j_all = static_cast<int32_t>((max_t - t0) * inv_cell);
    if (max_i_all < 0 || max_j_all < 0 || max_i_all > 16384 || max_j_all > 16384) {
        qs.destroy();
        return -2;
    }
    const int32_t gw = max_i_all + 1;
    const int32_t gh = max_j_all + 1;
    uint8_t* occ = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(gw) * static_cast<size_t>(gh), 1));
    if (!occ) {
        qs.destroy();
        return -1;
    }

    int32_t max_ci = -1, max_cj = -1;
    for (int64_t k = 0; k < n_kept; ++k) {
        const double* q = qs.data + static_cast<size_t>(k) * 6u;
        const double ax = q[0], ay = q[1], bx = q[2], by = q[3], cx = q[4], cy = q[5];
        const double d_bary = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (std::fabs(d_bary) < 1e-12) continue;
        const double inv_d = 1.0 / d_bary;
        const double by_cy = by - cy, cx_bx = cx - bx;
        const double cy_ay = cy - ay, ax_cx = ax - cx;
        const int32_t i0 = static_cast<int32_t>((std::min(std::min(ax, bx), cx) - s0) * inv_cell);
        const int32_t i1 = static_cast<int32_t>((std::max(std::max(ax, bx), cx) - s0) * inv_cell);
        const int32_t j0 = static_cast<int32_t>((std::min(std::min(ay, by), cy) - t0) * inv_cell);
        const int32_t j1 = static_cast<int32_t>((std::max(std::max(ay, by), cy) - t0) * inv_cell);
        for (int32_t ci = i0; ci <= i1; ++ci) {
            const double px_c = s0 + (static_cast<double>(ci) + 0.5) * cell - cx;
            uint8_t* orow = occ + static_cast<size_t>(ci) * static_cast<size_t>(gh);
            for (int32_t cj = j0; cj <= j1; ++cj) {
                if (orow[cj]) continue;
                const double py_c = t0 + (static_cast<double>(cj) + 0.5) * cell - cy;
                const double u = (by_cy * px_c + cx_bx * py_c) * inv_d;
                const double v = (cy_ay * px_c + ax_cx * py_c) * inv_d;
                if (u >= -1e-6 && v >= -1e-6 && (1.0 - u - v) >= -1e-6) {
                    orow[cj] = 1;
                    if (ci > max_ci) max_ci = ci;
                    if (cj > max_cj) max_cj = cj;
                }
            }
        }
    }
    qs.destroy();

    if (max_ci < 0 || max_cj < 0) {
        std::free(occ);
        return 0;
    }

    const int32_t ni = max_ci + 3;
    const int32_t nj = max_cj + 3;
    const int64_t sw = static_cast<int64_t>(ni) + 4;
    const int64_t sh = static_cast<int64_t>(nj) + 4;
    constexpr int64_t MAX_CELLS = 64LL * 1024LL * 1024LL;
    if (sw <= 0 || sh <= 0 || sw > MAX_CELLS / sh) {
        std::free(occ);
        return -2;
    }
    const size_t total = static_cast<size_t>(sw) * static_cast<size_t>(sh);
    size_t stack_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(total), sizeof(int64_t), stack_bytes)) {
        std::free(occ);
        return -1;
    }
    uint8_t* blocked = static_cast<uint8_t*>(std::calloc(total, 1));
    uint8_t* out = static_cast<uint8_t*>(std::calloc(total, 1));
    int64_t* stack = static_cast<int64_t*>(std::malloc(stack_bytes));
    if (!blocked || !out || !stack) {
        std::free(occ); std::free(blocked); std::free(out); std::free(stack);
        return -1;
    }

    std::memset(blocked, 1, static_cast<size_t>(sh));
    std::memset(blocked + static_cast<size_t>(sw - 1) * static_cast<size_t>(sh), 1, static_cast<size_t>(sh));
    for (int64_t r = 1; r < sw - 1; ++r) {
        blocked[static_cast<size_t>(r) * static_cast<size_t>(sh)] = 1;
        blocked[static_cast<size_t>(r) * static_cast<size_t>(sh) + static_cast<size_t>(sh - 1)] = 1;
    }
    for (int32_t ci = 0; ci <= max_ci; ++ci) {
        const uint8_t* orow = occ + static_cast<size_t>(ci) * static_cast<size_t>(gh);
        uint8_t* brow = blocked + static_cast<size_t>(ci + 2) * static_cast<size_t>(sh) + 2;
        for (int32_t cj = 0; cj <= max_cj; ++cj) {
            if (orow[cj]) brow[cj] = 1;
        }
    }
    std::free(occ);

    const int64_t start = 2 * sh + 2;
    if (!blocked[start]) {
        out[start] = 1;
        int64_t top = 0;
        stack[top++] = start;
        while (top > 0) {
            const int64_t idx = stack[--top];
            int64_t nb = idx + sh;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
            nb = idx - sh;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
            nb = idx + 1;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
            nb = idx - 1;
            if (!blocked[nb] && !out[nb]) { out[nb] = 1; stack[top++] = nb; }
        }
    }
    std::free(blocked);
    std::free(stack);

    const int32_t fh = ni + 1;
    const int32_t fw = nj + 1;
    int32_t fi_min = fh, fi_max = -1, fj_min = fw, fj_max = -1;
    for (int32_t i = 0; i < fh; ++i) {
        const uint8_t* src = out + static_cast<size_t>(i + 2) * static_cast<size_t>(sh) + 2;
        for (int32_t j = 0; j < fw; ++j) {
            if (src[j] == 0) {
                if (i < fi_min) fi_min = i;
                if (i > fi_max) fi_max = i;
                if (j < fj_min) fj_min = j;
                if (j > fj_max) fj_max = j;
            }
        }
    }
    if (fi_max < fi_min) {
        std::free(out);
        return 0;
    }

    const double s_min = s0 + (static_cast<double>(fi_min) + 0.5) * cell;
    const double s_max = s0 + (static_cast<double>(fi_max) + 0.5) * cell;
    const double t_min = t0 + (static_cast<double>(fj_min) + 0.5) * cell;
    const double t_max = t0 + (static_cast<double>(fj_max) + 0.5) * cell;
    const double cs = (s_min + s_max) * 0.5;
    const double ct = (t_min + t_max) * 0.5;
    const double hs = (s_max - s_min) * 0.5 + cell * 0.5;
    const double ht = (t_max - t_min) * 0.5 + cell * 0.5;

    for (int32_t b = 0; b < rim_bins; ++b) reach_out[b] = -1.0;
    constexpr double PI = 3.14159265358979323846264338327950288;
    const double two_pi = 2.0 * PI;
    const double bins_d = static_cast<double>(rim_bins);
    for (int32_t i = fi_min; i <= fi_max; ++i) {
        const uint8_t* src = out + static_cast<size_t>(i + 2) * static_cast<size_t>(sh) + 2;
        const double x = (s0 + (static_cast<double>(i) + 0.5) * cell - cs) / hs;
        for (int32_t j = fj_min; j <= fj_max; ++j) {
            if (src[j] != 0) continue;
            const double y = (t0 + (static_cast<double>(j) + 0.5) * cell - ct) / ht;
            const double theta = std::atan2(y, x);
            const double rho = std::hypot(x, y);
            int64_t bin = static_cast<int64_t>(std::floor((theta + PI) / two_pi * bins_d)) % rim_bins;
            if (bin < 0) bin += rim_bins;
            if (rho > reach_out[bin]) reach_out[bin] = rho;
        }
    }
    std::free(out);

    uint8_t* known = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(rim_bins)));
    if (!known) return -1;
    for (int32_t k = 0; k < rim_bins; ++k) known[k] = reach_out[k] >= 0.0 ? 1u : 0u;
    for (int32_t k = 0; k < rim_bins; ++k) {
        if (known[k]) continue;
        int32_t best_d = rim_bins + 1;
        int32_t best_n = -1;
        for (int32_t n = 0; n < rim_bins; ++n) {
            if (!known[n]) continue;
            int32_t d = std::abs(n - k);
            if (rim_bins - d < d) d = rim_bins - d;
            if (d < best_d) {
                best_d = d;
                best_n = n;
            }
        }
        if (best_n >= 0) reach_out[k] = reach_out[best_n];
    }
    std::free(known);

    centre_out[0] = cs;
    centre_out[1] = ct;
    half_out[0] = hs;
    half_out[1] = ht;
    *has_rim_out = 1;
    return 0;
}

// Direct replacement for donor_set's piece clustering + per-piece (gs, gt, n_corners, r2).
// tris: (n_tris, 3, 3) float64 overlay triangles; returns n_pieces (>= 0) or <0 on error.
DSFF_API int64_t dsff_glass_donor_pieces(
    const double* tris,
    int64_t n_tris,
    const double* a_axis,
    const double* b_axis,
    double step,
    double** stats_out
) {
    if (n_tris < 0 || !a_axis || !b_axis || !stats_out) return -2;
    *stats_out = nullptr;
    if (n_tris == 0) return 0;
    if (!tris) return -2;

    size_t gids_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(int32_t), gids_bytes)) return -1;
    int32_t* gids = static_cast<int32_t*>(std::malloc(gids_bytes));
    if (!gids) return -1;
    int32_t n_groups = 0;
    const int32_t rc = glass_pieces_impl(tris, n_tris, step, gids, &n_groups);
    if (rc != 0) {
        std::free(gids);
        return rc;
    }

    size_t flat_bytes = 0, stats_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_tris) * 3u, sizeof(double), flat_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_groups) * 4u, sizeof(double), stats_bytes)) {
        std::free(gids);
        return -1;
    }
    double* sum_s = static_cast<double*>(std::calloc(static_cast<size_t>(n_groups), sizeof(double)));
    double* comp_s = static_cast<double*>(std::calloc(static_cast<size_t>(n_groups), sizeof(double)));
    double* sum_t = static_cast<double*>(std::calloc(static_cast<size_t>(n_groups), sizeof(double)));
    double* comp_t = static_cast<double*>(std::calloc(static_cast<size_t>(n_groups), sizeof(double)));
    double* comp_r2 = static_cast<double*>(std::calloc(static_cast<size_t>(n_groups), sizeof(double)));
    int64_t* cnt = static_cast<int64_t*>(std::calloc(static_cast<size_t>(n_groups), sizeof(int64_t)));
    double* flat_s = static_cast<double*>(std::malloc(flat_bytes));
    double* flat_t = static_cast<double*>(std::malloc(flat_bytes));
    double* stats = static_cast<double*>(std::calloc(static_cast<size_t>(n_groups) * 4u, sizeof(double)));
    if (!sum_s || !comp_s || !sum_t || !comp_t || !comp_r2 || !cnt || !flat_s || !flat_t || !stats) {
        std::free(gids); std::free(sum_s); std::free(comp_s); std::free(sum_t); std::free(comp_t);
        std::free(comp_r2); std::free(cnt); std::free(flat_s); std::free(flat_t); std::free(stats);
        return -1;
    }

    auto neumaier_add = [](double& s, double& c, double x) {
        const double t = s + x;
        if (std::fabs(s) >= std::fabs(x)) {
            c += (s - t) + x;
        } else {
            c += (x - t) + s;
        }
        s = t;
    };

    const double a0 = a_axis[0], a1 = a_axis[1], a2 = a_axis[2];
    const double b0 = b_axis[0], b1 = b_axis[1], b2 = b_axis[2];
    for (int64_t i = 0; i < n_tris; ++i) {
        const int32_t g = gids[i];
        const double* tp = tris + static_cast<size_t>(i) * 9u;
        for (int c = 0; c < 3; ++c) {
            const double px = tp[c * 3 + 0], py = tp[c * 3 + 1], pz = tp[c * 3 + 2];
            const double sv = (px * a0 + py * a1) + pz * a2;
            const double tv = (px * b0 + py * b1) + pz * b2;
            flat_s[i * 3 + c] = sv;
            flat_t[i * 3 + c] = tv;
            neumaier_add(sum_s[g], comp_s[g], sv);
            neumaier_add(sum_t[g], comp_t[g], tv);
            cnt[g] += 1;
        }
    }
    for (int32_t g = 0; g < n_groups; ++g) {
        const double nc = static_cast<double>(cnt[g]);
        stats[g * 4 + 0] = (sum_s[g] + comp_s[g]) / nc;
        stats[g * 4 + 1] = (sum_t[g] + comp_t[g]) / nc;
        stats[g * 4 + 2] = nc;
        stats[g * 4 + 3] = 0.0;
    }
    for (int64_t i = 0; i < n_tris; ++i) {
        const int32_t g = gids[i];
        const double gs = stats[g * 4 + 0];
        const double gt = stats[g * 4 + 1];
        for (int c = 0; c < 3; ++c) {
            const double ds = flat_s[i * 3 + c] - gs;
            const double dt = flat_t[i * 3 + c] - gt;
            neumaier_add(stats[g * 4 + 3], comp_r2[g], ds * ds + dt * dt);
        }
    }
    for (int32_t g = 0; g < n_groups; ++g) {
        stats[g * 4 + 3] = (stats[g * 4 + 3] + comp_r2[g]) / stats[g * 4 + 2];
    }

    std::free(gids);
    std::free(sum_s);
    std::free(comp_s);
    std::free(sum_t);
    std::free(comp_t);
    std::free(comp_r2);
    std::free(cnt);
    std::free(flat_s);
    std::free(flat_t);
    *stats_out = stats;
    return static_cast<int64_t>(n_groups);
}
