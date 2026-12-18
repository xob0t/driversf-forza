#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>

// Accelerators for game/gui_assets.py:
// 1. dsff_harmonic_fill: bit-exact IEEE-754 red-black SOR Laplace solver for _harmonic_fill.
// 2. dsff_backdrop_median: exact uint8 pixelwise median for recover_backdrop_from_masks.
// 3. dsff_match_glyph: branch-and-bound SSD template matcher for match_glyph.

namespace {

inline void sync_pad_borders(
    double* p,
    int32_t h,
    int32_t w,
    int32_t stride,
    bool top,
    bool bot,
    bool left,
    bool right
) {
    const size_t row_bytes = static_cast<size_t>(w) * 3u * sizeof(double);
    const int64_t s3 = static_cast<int64_t>(stride) * 3;
    if (top) {
        std::memcpy(p + 3, p + s3 + 3, row_bytes);
    }
    if (bot) {
        std::memcpy(p + static_cast<int64_t>(h + 1) * s3 + 3, p + static_cast<int64_t>(h) * s3 + 3, row_bytes);
    }
    if (left) {
        for (int32_t y = 1; y <= h; ++y) {
            double* row = p + static_cast<int64_t>(y) * s3;
            row[0] = row[3];
            row[1] = row[4];
            row[2] = row[5];
        }
    }
    if (right) {
        const int64_t last = static_cast<int64_t>(w) * 3;
        const int64_t pad = static_cast<int64_t>(w + 1) * 3;
        for (int32_t y = 1; y <= h; ++y) {
            double* row = p + static_cast<int64_t>(y) * s3;
            row[pad + 0] = row[last + 0];
            row[pad + 1] = row[last + 1];
            row[pad + 2] = row[last + 2];
        }
    }
}

inline double sor_pass(
    double* p,
    const int32_t* offs,
    int32_t count,
    int64_t s3,
    double omega,
    bool check
) {
    if (!check) {
        for (int32_t i = 0; i < count; ++i) {
            const int64_t o = offs[i];
            const double* pt = p + o - s3;
            const double* pb = p + o + s3;
            const double* pl = p + o - 3;
            const double* pr = p + o + 3;
            double* pc = p + o;
            const double avg0 = 0.25 * (((pt[0] + pb[0]) + pl[0]) + pr[0]);
            const double avg1 = 0.25 * (((pt[1] + pb[1]) + pl[1]) + pr[1]);
            const double avg2 = 0.25 * (((pt[2] + pb[2]) + pl[2]) + pr[2]);
            const double c0 = pc[0], c1 = pc[1], c2 = pc[2];
            pc[0] = c0 + omega * (avg0 - c0);
            pc[1] = c1 + omega * (avg1 - c1);
            pc[2] = c2 + omega * (avg2 - c2);
        }
        return 0.0;
    }
    double max_delta = 0.0;
    for (int32_t i = 0; i < count; ++i) {
        const int64_t o = offs[i];
        const double* pt = p + o - s3;
        const double* pb = p + o + s3;
        const double* pl = p + o - 3;
        const double* pr = p + o + 3;
        double* pc = p + o;
        for (int c = 0; c < 3; ++c) {
            const double avg = 0.25 * (((pt[c] + pb[c]) + pl[c]) + pr[c]);
            const double cur = pc[c];
            const double delta = omega * (avg - cur);
            pc[c] = cur + delta;
            const double ad = std::fabs(delta);
            if (ad > max_delta) max_delta = ad;
        }
    }
    return max_delta;
}

struct GlyphPx {
    int32_t off;
    int32_t r;
    int32_t g;
    int32_t b;
};

}  // namespace

// Exact bit-for-bit replacement for the red-black SOR loop in gui_assets._harmonic_fill.
// `p` is the pre-padded (h + 2, w + 2, 3) float64 array (mode="edge") and is updated in-place.
DSFF_API int32_t dsff_harmonic_fill(
    double* p,
    const uint8_t* known,
    int32_t h,
    int32_t w,
    int32_t max_iters,
    double omega,
    double tol
) {
    if (h <= 0 || w <= 0 || max_iters < 0 || !std::isfinite(omega) || !std::isfinite(tol)) {
        return -2;
    }
    if (p == nullptr || known == nullptr) {
        return -2;
    }
    const int64_t total_px = static_cast<int64_t>(h) * static_cast<int64_t>(w);
    const int32_t stride = w + 2;
    const int64_t s3 = static_cast<int64_t>(stride) * 3;
    if (static_cast<int64_t>(h + 2) * s3 > INT32_MAX) {
        return -2;
    }

    int32_t count[2] = {0, 0};
    bool top[2] = {false, false};
    bool bot[2] = {false, false};
    bool left[2] = {false, false};
    bool right[2] = {false, false};

    for (int32_t y = 0; y < h; ++y) {
        const uint8_t* krow = known + static_cast<int64_t>(y) * w;
        for (int32_t x = 0; x < w; ++x) {
            if (krow[x] == 0u) {
                const int par = (y + x) & 1;
                count[par]++;
                if (y == 0) top[par] = true;
                if (y == h - 1) bot[par] = true;
                if (x == 0) left[par] = true;
                if (x == w - 1) right[par] = true;
            }
        }
    }
    if (count[0] == 0 && count[1] == 0) {
        return 0;
    }

    int32_t* offs = static_cast<int32_t*>(std::malloc(static_cast<size_t>(count[0] + count[1]) * sizeof(int32_t)));
    if (!offs) {
        return -1;
    }
    int32_t* offs0 = offs;
    int32_t* offs1 = offs + count[0];
    int32_t i0 = 0, i1 = 0;
    for (int32_t y = 0; y < h; ++y) {
        const uint8_t* krow = known + static_cast<int64_t>(y) * w;
        const int32_t row_base = (y + 1) * stride + 1;
        for (int32_t x = 0; x < w; ++x) {
            if (krow[x] == 0u) {
                const int32_t o = (row_base + x) * 3;
                if (((y + x) & 1) == 0) {
                    offs0[i0++] = o;
                } else {
                    offs1[i1++] = o;
                }
            }
        }
    }

    for (int32_t it = 1; it <= max_iters; ++it) {
        const bool check = (it % 25) == 0;
        double max_delta = 0.0;
        if (count[0] > 0) {
            const double d0 = sor_pass(p, offs0, count[0], s3, omega, check);
            sync_pad_borders(p, h, w, stride, top[0], bot[0], left[0], right[0]);
            if (check && d0 > max_delta) max_delta = d0;
        }
        if (count[1] > 0) {
            const double d1 = sor_pass(p, offs1, count[1], s3, omega, check);
            sync_pad_borders(p, h, w, stride, top[1], bot[1], left[1], right[1]);
            if (check && d1 > max_delta) max_delta = d1;
        }
        if (check && max_delta < tol) {
            break;
        }
    }

    std::free(offs);
    (void)total_px;
    return 0;
}

// Exact bit-for-bit replacement for pixelwise median in gui_assets.recover_backdrop_from_masks.
DSFF_API int32_t dsff_backdrop_median(
    const uint8_t* pictures,
    const uint8_t* masks,
    int32_t n,
    int32_t h,
    int32_t w,
    int32_t x0,
    int32_t y0,
    int32_t x1,
    int32_t y1,
    int32_t min_obs,
    uint8_t* med_out,
    uint8_t* cov_out
) {
    if (n < 0 || h <= 0 || w <= 0 || x0 < 0 || y0 < 0 || x1 < x0 || y1 < y0 || x1 > w || y1 > h || min_obs < 1) {
        return -2;
    }
    const int32_t ph = y1 - y0;
    const int32_t pw = x1 - x0;
    if (ph == 0 || pw == 0) {
        return 0;
    }
    if (med_out == nullptr || cov_out == nullptr || (n > 0 && (pictures == nullptr || masks == nullptr))) {
        return -2;
    }

    std::memset(med_out, 0, static_cast<size_t>(ph) * static_cast<size_t>(pw) * 3u);
    std::memset(cov_out, 0, static_cast<size_t>(ph) * static_cast<size_t>(pw));
    if (n == 0) {
        return 0;
    }

    constexpr int32_t TILE = 64;
    uint8_t* buf = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(TILE) * 3u * static_cast<size_t>(n)));
    if (!buf) {
        return -1;
    }
    int32_t cnt[TILE];
    const size_t pic_stride = static_cast<size_t>(h) * static_cast<size_t>(w);

    for (int32_t py = 0; py < ph; ++py) {
        const size_t y_off = static_cast<size_t>(y0 + py) * static_cast<size_t>(w);
        for (int32_t px0 = 0; px0 < pw; px0 += TILE) {
            const int32_t tw = std::min(TILE, pw - px0);
            std::memset(cnt, 0, static_cast<size_t>(tw) * sizeof(int32_t));
            const size_t xy_off = y_off + static_cast<size_t>(x0 + px0);

            for (int32_t i = 0; i < n; ++i) {
                const size_t base = static_cast<size_t>(i) * pic_stride + xy_off;
                const uint8_t* mrow = masks + base;
                const uint8_t* prow = pictures + base * 4u;
                for (int32_t t = 0; t < tw; ++t) {
                    if (mrow[t] == 0u && prow[t * 4 + 3] >= 250u) {
                        const int32_t c = cnt[t]++;
                        uint8_t* dst = buf + static_cast<size_t>(t) * 3u * static_cast<size_t>(n);
                        dst[static_cast<size_t>(c)] = prow[t * 4 + 0];
                        dst[static_cast<size_t>(n) + static_cast<size_t>(c)] = prow[t * 4 + 1];
                        dst[static_cast<size_t>(2) * static_cast<size_t>(n) + static_cast<size_t>(c)] =
                            prow[t * 4 + 2];
                    }
                }
            }

            const size_t out_row = static_cast<size_t>(py) * static_cast<size_t>(pw) + static_cast<size_t>(px0);
            for (int32_t t = 0; t < tw; ++t) {
                const int32_t c = cnt[t];
                const int32_t cov_u8 = (c > 255) ? 255 : c;
                cov_out[out_row + static_cast<size_t>(t)] = static_cast<uint8_t>(cov_u8);
                if (cov_u8 < min_obs) continue;

                uint8_t* out_px = med_out + (out_row + static_cast<size_t>(t)) * 3u;
                const int32_t mid = c >> 1;
                for (int ch = 0; ch < 3; ++ch) {
                    uint8_t* v = buf + (static_cast<size_t>(t) * 3u + static_cast<size_t>(ch)) * static_cast<size_t>(n);
                    std::nth_element(v, v + mid, v + c);
                    if (c & 1) {
                        out_px[ch] = v[mid];
                    } else {
                        const uint8_t hi = v[mid];
                        const uint8_t lo = *std::max_element(v, v + mid);
                        const uint32_t s = static_cast<uint32_t>(lo) + static_cast<uint32_t>(hi);
                        // Round-half-to-even matching np.round(np.float32(s) * 0.5f).
                        const uint32_t r = (s >> 1) + ((s & 1u) & (s >> 1));
                        out_px[ch] = static_cast<uint8_t>(r);
                    }
                }
            }
        }
    }

    std::free(buf);
    return 0;
}

// Fast exact SSD template matcher for gui_assets.match_glyph.
DSFF_API int32_t dsff_match_glyph(
    const uint8_t* picture,
    int32_t pic_h,
    int32_t pic_w,
    const uint8_t* glyph,
    int32_t gh,
    int32_t gw,
    int32_t x0,
    int32_t y0,
    int32_t x1,
    int32_t y1,
    double* err_out,
    int32_t* x_out,
    int32_t* y_out
) {
    if (picture == nullptr || glyph == nullptr || err_out == nullptr || x_out == nullptr || y_out == nullptr) {
        return -2;
    }
    if (pic_h <= 0 || pic_w <= 0 || gh <= 0 || gw <= 0 || x0 < 0 || y0 < 0 || x1 > pic_w || y1 > pic_h) {
        return -2;
    }
    const int32_t ny = (y1 - y0) - gh + 1;
    const int32_t nx = (x1 - x0) - gw + 1;
    if (ny <= 0 || nx <= 0) {
        return -2;
    }

    PodBuf<GlyphPx> pts;
    for (int32_t gy = 0; gy < gh; ++gy) {
        const uint8_t* grow = glyph + static_cast<size_t>(gy) * static_cast<size_t>(gw) * 4u;
        for (int32_t gx = 0; gx < gw; ++gx) {
            if (grow[gx * 4 + 3] > 200u) {
                const int32_t off = (gy * pic_w + gx) * 4;
                if (!pts.push({off, grow[gx * 4 + 0], grow[gx * 4 + 1], grow[gx * 4 + 2]})) {
                    pts.destroy();
                    return -1;
                }
            }
        }
    }
    const int64_t n_pts = pts.len;
    if (n_pts == 0) {
        pts.destroy();
        return -2;
    }
    const GlyphPx* pdata = pts.data;

    auto eval_full = [&](int32_t dy, int32_t dx) -> uint64_t {
        const uint8_t* base = picture + (static_cast<size_t>(y0 + dy) * static_cast<size_t>(pic_w) +
                                         static_cast<size_t>(x0 + dx)) * 4u;
        uint64_t ssd = 0;
        for (int64_t i = 0; i < n_pts; ++i) {
            const uint8_t* px = base + pdata[i].off;
            const int32_t dr = static_cast<int32_t>(px[0]) - pdata[i].r;
            const int32_t dg = static_cast<int32_t>(px[1]) - pdata[i].g;
            const int32_t db = static_cast<int32_t>(px[2]) - pdata[i].b;
            ssd += static_cast<uint64_t>(dr * dr + dg * dg + db * db);
        }
        return ssd;
    };

    // Seed with the center position for immediate branch-and-bound pruning.
    int32_t best_dy = ny / 2;
    int32_t best_dx = nx / 2;
    uint64_t best_ssd = eval_full(best_dy, best_dx);

    for (int32_t dy = 0; dy < ny; ++dy) {
        const uint8_t* row_base = picture + (static_cast<size_t>(y0 + dy) * static_cast<size_t>(pic_w) +
                                             static_cast<size_t>(x0)) * 4u;
        for (int32_t dx = 0; dx < nx; ++dx) {
            const uint8_t* base = row_base + static_cast<size_t>(dx) * 4u;
            uint64_t ssd = 0;
            int64_t i = 0;
            while (i + 16 <= n_pts) {
                for (int k = 0; k < 16; ++k, ++i) {
                    const uint8_t* px = base + pdata[i].off;
                    const int32_t dr = static_cast<int32_t>(px[0]) - pdata[i].r;
                    const int32_t dg = static_cast<int32_t>(px[1]) - pdata[i].g;
                    const int32_t db = static_cast<int32_t>(px[2]) - pdata[i].b;
                    ssd += static_cast<uint64_t>(dr * dr + dg * dg + db * db);
                }
                if (ssd > best_ssd) break;
            }
            if (ssd <= best_ssd) {
                for (; i < n_pts; ++i) {
                    const uint8_t* px = base + pdata[i].off;
                    const int32_t dr = static_cast<int32_t>(px[0]) - pdata[i].r;
                    const int32_t dg = static_cast<int32_t>(px[1]) - pdata[i].g;
                    const int32_t db = static_cast<int32_t>(px[2]) - pdata[i].b;
                    ssd += static_cast<uint64_t>(dr * dr + dg * dg + db * db);
                }
                if (ssd < best_ssd ||
                    (ssd == best_ssd && (dy < best_dy || (dy == best_dy && dx < best_dx)))) {
                    best_ssd = ssd;
                    best_dy = dy;
                    best_dx = dx;
                }
            }
        }
    }

    pts.destroy();
    const float mean_sq = static_cast<float>(best_ssd) / static_cast<float>(n_pts * 3);
    *err_out = static_cast<double>(std::sqrt(mean_sq));
    *x_out = x0 + best_dx;
    *y_out = y0 + best_dy;
    return 0;
}
