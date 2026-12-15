#include "accel.h"

#include <algorithm>
#include <cmath>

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
    uint8_t* blocked = static_cast<uint8_t*>(std::calloc(total, 1));
    uint8_t* out = static_cast<uint8_t*>(std::calloc(total, 1));
    int64_t* stack = static_cast<int64_t*>(std::malloc(total * sizeof(int64_t)));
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
    if (n_q <= 0) return 0;
    if (n_tris <= 0) {
        for (int64_t q = 0; q < n_q; ++q) out[q] = HUGE_VAL;
        return 0;
    }

    uint32_t* seen = static_cast<uint32_t*>(std::calloc(static_cast<size_t>(n_tris), sizeof(uint32_t)));
    struct FarItem { int32_t r; int32_t flat; };
    FarItem* far_buf = n_t_occ > 0
        ? static_cast<FarItem*>(std::malloc(static_cast<size_t>(n_t_occ) * sizeof(FarItem)))
        : nullptr;
    if (!seen || (n_t_occ > 0 && !far_buf)) {
        std::free(seen);
        std::free(far_buf);
        return -1;
    }
    uint32_t stamp = 0;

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

        if (++stamp == 0) {
            std::memset(seen, 0, static_cast<size_t>(n_tris) * sizeof(uint32_t));
            stamp = 1;
        }
        double best = HUGE_VAL;

        auto check_cell = [&](int32_t flat) {
            const int32_t a = t_starts[flat], b = t_ends[flat];
            for (int32_t pos = a; pos < b; ++pos) {
                const int32_t k = t_tris[pos];
                if (seen[k] != stamp) {
                    seen[k] = stamp;
                    const double d = tri_dist2d(tri_q + static_cast<size_t>(k) * 6, px, py);
                    if (d < best) {
                        best = d;
                        if (best == 0.0) return;
                    }
                }
            }
        };

        for (int32_t r = 0; r < 3; ++r) {
            if (static_cast<double>(r - 1) * cell >= best) break;
            if (r == 0) {
                if (i >= 0 && i < gw && j >= 0 && j < gh) check_cell(i * gh + j);
            } else {
                for (int32_t di = -r; di <= r && best > 0.0; ++di) {
                    const int32_t ci = i + di;
                    if (ci < 0 || ci >= gw) continue;
                    if (di == -r || di == r) {
                        for (int32_t dj = -r; dj <= r && best > 0.0; ++dj) {
                            const int32_t cj = j + dj;
                            if (cj >= 0 && cj < gh) check_cell(ci * gh + cj);
                        }
                    } else {
                        int32_t cj = j - r;
                        if (cj >= 0 && cj < gh) check_cell(ci * gh + cj);
                        if (best == 0.0) break;
                        cj = j + r;
                        if (cj >= 0 && cj < gh) check_cell(ci * gh + cj);
                    }
                }
            }
            if (best == 0.0) break;
        }

        if (best > 2.0 * cell && n_t_occ > 0) {
            int64_t nf = 0;
            for (int64_t m = 0; m < n_t_occ; ++m) {
                const int32_t di = std::abs(t_ci[m] - i);
                const int32_t dj = std::abs(t_cj[m] - j);
                const int32_t r = di > dj ? di : dj;
                if (r >= 3) far_buf[nf++] = {r, t_flat[m]};
            }
            if (nf > 0) {
                std::sort(far_buf, far_buf + nf, [](const FarItem& a, const FarItem& b) {
                    return a.r < b.r;
                });
                int64_t idx = 0;
                while (idx < nf) {
                    const int32_t r = far_buf[idx].r;
                    if (static_cast<double>(r - 1) * cell >= best) break;
                    int64_t end = idx + 1;
                    while (end < nf && far_buf[end].r == r) ++end;
                    for (int64_t m = idx; m < end && best > 0.0; ++m) {
                        check_cell(far_buf[m].flat);
                    }
                    if (best == 0.0) break;
                    idx = end;
                }
            }
        }
        out[q] = best;
    }

    std::free(seen);
    std::free(far_buf);
    return 0;
}

// Batch _Pane.lift over n_q query points (n_q, 2) float64.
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

    uint32_t* seen = static_cast<uint32_t*>(std::calloc(static_cast<size_t>(n_tris), sizeof(uint32_t)));
    PodBuf<int32_t> ring_k;
    struct FarItem { int32_t r; int32_t flat; };
    FarItem* far_buf = static_cast<FarItem*>(std::malloc(static_cast<size_t>(n_c_occ) * sizeof(FarItem)));
    if (!seen || !far_buf) {
        std::free(seen);
        std::free(far_buf);
        return -1;
    }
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
            double w0, w1, w2;
            if (!bary2d(tri_q + static_cast<size_t>(k) * 6, px, py, w0, w1, w2)) return;
            const double mn = std::min(std::min(w0, w1), w2);
            const double miss = mn < 0.0 ? -mn : 0.0;
            const double* tp = tri_pts + static_cast<size_t>(k) * 9;
            const double p0 = (w0 * tp[0] + w1 * tp[3]) + w2 * tp[6];
            const double p1 = (w0 * tp[1] + w1 * tp[4]) + w2 * tp[7];
            const double p2 = (w0 * tp[2] + w1 * tp[5]) + w2 * tp[8];
            const double k0 = round4(miss, ambiguous_round);
            const double k1 = (p0 * ox + p1 * oy) + p2 * oz;
            if (has_best && !(k0 < best_k0 || (k0 == best_k0 && k1 < best_k1))) return;
            const double c0 = w0 > 0.0 ? w0 : 0.0;
            const double c1 = w1 > 0.0 ? w1 : 0.0;
            const double c2 = w2 > 0.0 ? w2 : 0.0;
            double total = (c0 + c1) + c2;
            if (total == 0.0) total = 1.0;
            const double d0 = c0 / total, d1 = c1 / total, d2 = c2 / total;
            const double* tn = tri_nrm + static_cast<size_t>(k) * 9;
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

        auto collect_cell = [&](int32_t flat) -> bool {
            const int32_t a = c_starts[flat], b = c_ends[flat];
            for (int32_t pos = a; pos < b; ++pos) {
                const int32_t k = c_tris[pos];
                if (seen[k] != stamp) {
                    seen[k] = stamp;
                    if (!ring_k.push(k)) return false;
                }
            }
            return true;
        };

        for (int32_t r = 0; r < 4; ++r) {
            if (has_best && best_k0 == 0.0) break;
            ring_k.len = 0;
            if (r == 0) {
                if (i >= 0 && i < gw && j >= 0 && j < gh) {
                    if (!collect_cell(i * gh + j)) { ring_k.destroy(); std::free(seen); std::free(far_buf); return -1; }
                }
            } else {
                for (int32_t di = -r; di <= r; ++di) {
                    const int32_t ci = i + di;
                    if (ci < 0 || ci >= gw) continue;
                    if (di == -r || di == r) {
                        for (int32_t dj = -r; dj <= r; ++dj) {
                            const int32_t cj = j + dj;
                            if (cj >= 0 && cj < gh) {
                                if (!collect_cell(ci * gh + cj)) { ring_k.destroy(); std::free(seen); std::free(far_buf); return -1; }
                            }
                        }
                    } else {
                        int32_t cj = j - r;
                        if (cj >= 0 && cj < gh && !collect_cell(ci * gh + cj)) { ring_k.destroy(); std::free(seen); std::free(far_buf); return -1; }
                        cj = j + r;
                        if (cj >= 0 && cj < gh && !collect_cell(ci * gh + cj)) { ring_k.destroy(); std::free(seen); std::free(far_buf); return -1; }
                    }
                }
            }
            std::sort(ring_k.data, ring_k.data + ring_k.len);
            for (int64_t m = 0; m < ring_k.len; ++m) eval_tri(ring_k.data[m]);
        }

        if (!has_best) {
            int64_t nf = 0;
            for (int64_t m = 0; m < n_c_occ; ++m) {
                const int32_t di = std::abs(c_ci[m] - i);
                const int32_t dj = std::abs(c_cj[m] - j);
                const int32_t r = di > dj ? di : dj;
                if (r >= 4) far_buf[nf++] = {r, c_flat[m]};
            }
            if (nf > 0) {
                std::sort(far_buf, far_buf + nf, [](const FarItem& a, const FarItem& b) {
                    return a.r < b.r;
                });
                int64_t idx = 0;
                while (idx < nf && !has_best) {
                    const int32_t r = far_buf[idx].r;
                    int64_t end = idx + 1;
                    while (end < nf && far_buf[end].r == r) ++end;
                    ring_k.len = 0;
                    for (int64_t m = idx; m < end; ++m) {
                        if (!collect_cell(far_buf[m].flat)) { ring_k.destroy(); std::free(seen); std::free(far_buf); return -1; }
                    }
                    std::sort(ring_k.data, ring_k.data + ring_k.len);
                    for (int64_t m = 0; m < ring_k.len; ++m) eval_tri(ring_k.data[m]);
                    idx = end;
                }
            }
        }

        if (ambiguous_round) {
            ring_k.destroy();
            std::free(seen);
            std::free(far_buf);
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

    ring_k.destroy();
    std::free(seen);
    std::free(far_buf);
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
    const double inv_step = 1.0 / piece_step;
    const int64_t n_verts = n_tris * 3;
    int64_t* kx = static_cast<int64_t*>(std::malloc(static_cast<size_t>(n_verts) * sizeof(int64_t)));
    int64_t* ky = static_cast<int64_t*>(std::malloc(static_cast<size_t>(n_verts) * sizeof(int64_t)));
    int64_t* kz = static_cast<int64_t*>(std::malloc(static_cast<size_t>(n_verts) * sizeof(int64_t)));
    struct CellEnt { int64_t x, y, z; int32_t tri; };
    CellEnt* ents = static_cast<CellEnt*>(std::malloc(static_cast<size_t>(n_verts) * sizeof(CellEnt)));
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
    while (cap < static_cast<size_t>(runs.len) * 2) cap <<= 1;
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
