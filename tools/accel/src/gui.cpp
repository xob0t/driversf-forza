#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_GUI_HAS_SSE2 1
#else
#define DSFF_GUI_HAS_SSE2 0
#endif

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

namespace {

struct PlateSeg {
    double ax;
    double ay;
    double dx;
    double dy;
    double len2;
    double xlo;
    double xhi;
    double ylo;
    double yhi;
};

inline double seg_dist_sq(double fx, double fy, const PlateSeg& s) {
    double t = 0.0;
    if (s.len2 != 0.0) {
        t = ((fx - s.ax) * s.dx + (fy - s.ay) * s.dy) / s.len2;
        if (t < 0.0) t = 0.0;
        else if (t > 1.0) t = 1.0;
    }
    const double ex = fx - (s.ax + t * s.dx);
    const double ey = fy - (s.ay + t * s.dy);
    return ex * ex + ey * ey;
}

}  // namespace

// 4. Exact bit-for-bit replacement for gui_assets._plate_coverage.
// `segs` is (n_segs, 4) float64 [ax, ay, bx, by]; writes (height, width) int64 counts.
// Samples within the near-threshold band of `stroke` or `stroke + outline` are left uncounted
// and recorded as (px, py, sx, sy) quads in `unsure_out` (up to `unsure_cap` entries) so the
// caller resolves them with Python's exact `math.hypot` (guaranteeing 100% platform-independent
// bit-exact parity at floating-point boundaries). Returns -3 if `unsure_cap` is exceeded.
DSFF_API int32_t dsff_plate_coverage(
    const double* segs,
    int32_t n_segs,
    int32_t width,
    int32_t height,
    int32_t ss,
    double stroke,
    double outline,
    double reach,
    int64_t* core_out,
    int64_t* edge_out,
    int32_t* unsure_out,
    int32_t unsure_cap,
    int32_t* unsure_count_out
) {
    if (width < 0 || height < 0 || n_segs < 0 || ss <= 0 || unsure_cap < 0) return -2;
    if (!(std::isfinite(stroke) && std::isfinite(outline) && std::isfinite(reach))) return -2;
    if (stroke < 0.0 || outline < 0.0 || reach < 0.0) return -2;
    if (!unsure_count_out) return -2;
    *unsure_count_out = 0;
    if (width == 0 || height == 0) return 0;

    const size_t w_sz = static_cast<size_t>(width);
    const size_t h_sz = static_cast<size_t>(height);
    const size_t n_sz = static_cast<size_t>(n_segs);
    const size_t ss_sz = static_cast<size_t>(ss);
    const size_t cap_sz = static_cast<size_t>(unsure_cap);
    if (w_sz > SIZE_MAX / h_sz) return -2;
    const size_t npix = w_sz * h_sz;
    if (npix > SIZE_MAX / sizeof(int64_t)) return -2;
    if (n_sz > SIZE_MAX / sizeof(PlateSeg) || n_sz > SIZE_MAX / 4 || n_sz > SIZE_MAX / sizeof(int32_t)) return -2;
    if (ss_sz > SIZE_MAX / sizeof(double)) return -2;
    if (cap_sz > SIZE_MAX / (4 * sizeof(int32_t))) return -2;
    if (!core_out || !edge_out || (n_segs > 0 && !segs) || (unsure_cap > 0 && !unsure_out)) return -2;

    std::memset(core_out, 0, npix * sizeof(int64_t));
    std::memset(edge_out, 0, npix * sizeof(int64_t));
    if (n_segs == 0) return 0;

    PlateSeg* pseg = static_cast<PlateSeg*>(std::malloc(n_sz * sizeof(PlateSeg)));
    int32_t* row_idx = static_cast<int32_t*>(std::malloc(n_sz * sizeof(int32_t)));
    int32_t* tile_idx = static_cast<int32_t*>(std::malloc(n_sz * sizeof(int32_t)));
    int32_t* pix_idx = static_cast<int32_t*>(std::malloc(n_sz * sizeof(int32_t)));
    double* offsets = static_cast<double*>(std::malloc(ss_sz * sizeof(double)));
    if (!pseg || !row_idx || !tile_idx || !pix_idx || !offsets) {
        std::free(pseg);
        std::free(row_idx);
        std::free(tile_idx);
        std::free(pix_idx);
        std::free(offsets);
        return -1;
    }

    for (size_t i = 0; i < n_sz; ++i) {
        const size_t base = i * 4;
        const double ax = segs[base + 0];
        const double ay = segs[base + 1];
        const double bx = segs[base + 2];
        const double by = segs[base + 3];
        if (!(std::isfinite(ax) && std::isfinite(ay) && std::isfinite(bx) && std::isfinite(by))) {
            std::free(pseg);
            std::free(row_idx);
            std::free(tile_idx);
            std::free(pix_idx);
            std::free(offsets);
            return -2;
        }
        const double dx = bx - ax;
        const double dy = by - ay;
        pseg[i] = {
            ax,
            ay,
            dx,
            dy,
            dx * dx + dy * dy,
            std::min(ax, bx) - reach,
            std::max(ax, bx) + reach,
            std::min(ay, by) - reach,
            std::max(ay, by) + reach,
        };
    }
    const double inv_ss = static_cast<double>(ss);
    for (int32_t s = 0; s < ss; ++s) {
        offsets[static_cast<size_t>(s)] = (static_cast<double>(s) + 0.5) / inv_ss;
    }

    const double total = stroke + outline;
    // Wide enough to catch every ULP / sqrt vs hypot rounding difference across libm/MSVC/WASM.
    const double eps = 1e-6;
    const double s_lo = std::max(0.0, stroke - eps);
    const double s_hi = stroke + eps;
    const double t_lo = std::max(0.0, total - eps);
    const double t_hi = total + eps;
    const double s_lo2 = s_lo * s_lo;
    const double s_hi2 = s_hi * s_hi;
    const double t_lo2 = t_lo * t_lo;
    const double t_hi2 = t_hi * t_hi;

    constexpr int32_t TILE_R = 8;
    constexpr int32_t TILE_C = 8;
    int32_t unsure_n = 0;
    int32_t status = 0;

    for (int32_t r0 = 0; r0 < height && status == 0; ) {
        const int32_t r1 = (height - r0 > TILE_R) ? (r0 + TILE_R) : height;
        int32_t n_row = 0;
        for (int32_t i = 0; i < n_segs; ++i) {
            if (pseg[i].ylo <= static_cast<double>(r1) && pseg[i].yhi >= static_cast<double>(r0)) {
                row_idx[n_row++] = i;
            }
        }
        if (n_row == 0) {
            r0 = r1;
            continue;
        }

        for (int32_t c0 = 0; c0 < width && status == 0; ) {
            const int32_t c1 = (width - c0 > TILE_C) ? (c0 + TILE_C) : width;
            int32_t n_tile = 0;
            for (int32_t ri = 0; ri < n_row; ++ri) {
                const int32_t si = row_idx[ri];
                if (pseg[si].xlo <= static_cast<double>(c1) && pseg[si].xhi >= static_cast<double>(c0)) {
                    tile_idx[n_tile++] = si;
                }
            }
            if (n_tile == 0) {
                c0 = c1;
                continue;
            }

            for (int32_t py = r0; py < r1 && status == 0; ++py) {
                const size_t row_off = static_cast<size_t>(py) * w_sz;
                const double pyd = static_cast<double>(py);
                const double pyd1 = pyd + 1.0;
                for (int32_t px = c0; px < c1 && status == 0; ++px) {
                    const double pxd = static_cast<double>(px);
                    const double pxd1 = pxd + 1.0;
                    // Exact match for Python's per-pixel `local` segment filter.
                    int32_t n_pix = 0;
                    for (int32_t ti = 0; ti < n_tile; ++ti) {
                        const int32_t si = tile_idx[ti];
                        const PlateSeg& s = pseg[si];
                        if (s.ylo <= pyd1 && s.yhi >= pyd && s.xlo <= pxd1 && s.xhi >= pxd) {
                            pix_idx[n_pix++] = si;
                        }
                    }
                    if (n_pix == 0) continue;

                    int64_t cc = 0;
                    int64_t ec = 0;
                    for (int32_t sy = 0; sy < ss && status == 0; ++sy) {
                        const double fy = pyd + offsets[static_cast<size_t>(sy)];
                        for (int32_t sx = 0; sx < ss; ++sx) {
                            const double fx = pxd + offsets[static_cast<size_t>(sx)];
                            double min_d2 = 1e300;
                            bool fast_core = false;
                            for (int32_t pi = 0; pi < n_pix; ++pi) {
                                const PlateSeg& s = pseg[pix_idx[pi]];
                                const double d2 = seg_dist_sq(fx, fy, s);
                                if (d2 < min_d2) {
                                    min_d2 = d2;
                                    if (min_d2 < s_lo2) {
                                        fast_core = true;
                                        break;
                                    }
                                }
                            }
                            if (fast_core) {
                                ++cc;
                            } else if (min_d2 > t_hi2) {
                                // Definitively outside.
                            } else if (min_d2 > s_hi2 && min_d2 < t_lo2) {
                                ++ec;
                            } else {
                                if (unsure_n >= unsure_cap) {
                                    status = -3;
                                    break;
                                }
                                const size_t uoff = static_cast<size_t>(unsure_n) * 4;
                                unsure_out[uoff + 0] = px;
                                unsure_out[uoff + 1] = py;
                                unsure_out[uoff + 2] = sx;
                                unsure_out[uoff + 3] = sy;
                                ++unsure_n;
                            }
                        }
                    }
                    core_out[row_off + static_cast<size_t>(px)] = cc;
                    edge_out[row_off + static_cast<size_t>(px)] = ec;
                }
            }
            c0 = c1;
        }
        r0 = r1;
    }

    *unsure_count_out = unsure_n;
    std::free(pseg);
    std::free(row_idx);
    std::free(tile_idx);
    std::free(pix_idx);
    std::free(offsets);
    return status;
}

namespace {

struct EmblemCellItem {
    int64_t gx;
    int64_t gy;
    int64_t gz;
    int32_t tri;
};

struct EmblemCellSlot {
    int64_t gx;
    int64_t gy;
    int64_t gz;
    int32_t start;
    int32_t count;
    uint8_t used;
};

inline uint64_t hash_cell_3i(int64_t x, int64_t y, int64_t z) {
    uint64_t h = static_cast<uint64_t>(x) * 0x9E3779B185EBCA87ULL;
    h ^= static_cast<uint64_t>(y) * 0xC2B2AE3D27D4EB4FULL;
    h ^= static_cast<uint64_t>(z) * 0x165667B19E3779F9ULL;
    h ^= h >> 33;
    h *= 0xFF51AFD7ED558CCDULL;
    h ^= h >> 33;
    return h;
}

inline int32_t uf_find(int32_t* parent, int32_t a) {
    int32_t r = a;
    while (parent[r] != r) {
        r = parent[r];
    }
    while (parent[a] != r) {
        int32_t next = parent[a];
        parent[a] = r;
        a = next;
    }
    return r;
}

inline void uf_union(int32_t* parent, int32_t a, int32_t b) {
    const int32_t ra = uf_find(parent, a);
    const int32_t rb = uf_find(parent, b);
    if (ra != rb) {
        if (ra < rb) parent[rb] = ra;
        else parent[ra] = rb;
    }
}

inline double emblem_py_mod1(double x) {
    double r = std::fmod(x, 1.0);
    if (r < 0.0) r += 1.0;
    else if (r == 0.0) r = 0.0;
    return r;
}

}  // namespace

// 5. Exact replacement for gui_assets._cluster_triangles_3d.
// tri_p: (n_tris, 3, 3) float64; writes canonical root id per triangle into parent_out (n_tris,).
DSFF_API int32_t dsff_emblem_cluster_3d(
    const double* tri_p,
    int64_t n_tris,
    double gap,
    int32_t* parent_out
) {
    if (n_tris < 0 || !std::isfinite(gap) || gap <= 0.0) return -2;
    if (n_tris == 0) return 0;
    if (!tri_p || !parent_out || n_tris > INT32_MAX) return -2;

    const int32_t nt = static_cast<int32_t>(n_tris);
    double* bmin = static_cast<double*>(std::malloc(static_cast<size_t>(nt) * 3u * sizeof(double)));
    double* bmax = static_cast<double*>(std::malloc(static_cast<size_t>(nt) * 3u * sizeof(double)));
    if (!bmin || !bmax) {
        std::free(bmin);
        std::free(bmax);
        return -1;
    }

    for (int32_t i = 0; i < nt; ++i) {
        parent_out[i] = i;
        const double* p = tri_p + static_cast<size_t>(i) * 9u;
        for (int k = 0; k < 3; ++k) {
            const double v0 = p[k], v1 = p[3 + k], v2 = p[6 + k];
            bmin[static_cast<size_t>(i) * 3u + k] = std::min(std::min(v0, v1), v2);
            bmax[static_cast<size_t>(i) * 3u + k] = std::max(std::max(v0, v1), v2);
        }
    }

    PodBuf<EmblemCellItem> items;
    for (int32_t i = 0; i < nt; ++i) {
        const double* lo = bmin + static_cast<size_t>(i) * 3u;
        const double* hi = bmax + static_cast<size_t>(i) * 3u;
        const int64_t x0 = static_cast<int64_t>(std::floor(lo[0] / gap));
        const int64_t y0 = static_cast<int64_t>(std::floor(lo[1] / gap));
        const int64_t z0 = static_cast<int64_t>(std::floor(lo[2] / gap));
        const int64_t x1 = static_cast<int64_t>(std::floor(hi[0] / gap));
        const int64_t y1 = static_cast<int64_t>(std::floor(hi[1] / gap));
        const int64_t z1 = static_cast<int64_t>(std::floor(hi[2] / gap));
        if ((x1 - x0) > 24 || (y1 - y0) > 24 || (z1 - z0) > 24) continue;
        for (int64_t gx = x0; gx <= x1; ++gx) {
            for (int64_t gy = y0; gy <= y1; ++gy) {
                for (int64_t gz = z0; gz <= z1; ++gz) {
                    if (!items.push({gx, gy, gz, i})) {
                        items.destroy();
                        std::free(bmin);
                        std::free(bmax);
                        return -1;
                    }
                }
            }
        }
    }

    if (items.len > 0) {
        std::sort(items.data, items.data + items.len, [](const EmblemCellItem& a, const EmblemCellItem& b) {
            if (a.gx != b.gx) return a.gx < b.gx;
            if (a.gy != b.gy) return a.gy < b.gy;
            if (a.gz != b.gz) return a.gz < b.gz;
            return a.tri < b.tri;
        });

        // Count unique cells and union triangles sharing a cell.
        int64_t n_cells = 0;
        for (int64_t s = 0; s < items.len;) {
            const int64_t gx = items.data[s].gx;
            const int64_t gy = items.data[s].gy;
            const int64_t gz = items.data[s].gz;
            const int32_t first_tri = items.data[s].tri;
            int64_t e = s + 1;
            while (e < items.len && items.data[e].gx == gx && items.data[e].gy == gy && items.data[e].gz == gz) {
                uf_union(parent_out, first_tri, items.data[e].tri);
                ++e;
            }
            ++n_cells;
            s = e;
        }

        size_t cap = 64;
        while (cap < static_cast<size_t>(n_cells) * 2u + 16u) cap <<= 1;
        const size_t mask = cap - 1u;
        EmblemCellSlot* table = static_cast<EmblemCellSlot*>(std::calloc(cap, sizeof(EmblemCellSlot)));
        int32_t* cell_list = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_cells) * sizeof(int32_t)));
        if (!table || !cell_list) {
            std::free(table);
            std::free(cell_list);
            items.destroy();
            std::free(bmin);
            std::free(bmax);
            return -1;
        }

        int64_t ci = 0;
        for (int64_t s = 0; s < items.len;) {
            const int64_t gx = items.data[s].gx;
            const int64_t gy = items.data[s].gy;
            const int64_t gz = items.data[s].gz;
            int64_t e = s + 1;
            while (e < items.len && items.data[e].gx == gx && items.data[e].gy == gy && items.data[e].gz == gz) {
                ++e;
            }
            size_t slot = static_cast<size_t>(hash_cell_3i(gx, gy, gz)) & mask;
            while (table[slot].used) slot = (slot + 1u) & mask;
            table[slot] = {gx, gy, gz, static_cast<int32_t>(s), static_cast<int32_t>(e - s), 1};
            cell_list[ci++] = static_cast<int32_t>(slot);
            s = e;
        }

        constexpr int32_t offsets[13][3] = {
            {0, 0, 1},
            {0, 1, -1}, {0, 1, 0}, {0, 1, 1},
            {1, -1, -1}, {1, -1, 0}, {1, -1, 1},
            {1, 0, -1}, {1, 0, 0}, {1, 0, 1},
            {1, 1, -1}, {1, 1, 0}, {1, 1, 1},
        };

        for (int64_t idx = 0; idx < n_cells; ++idx) {
            const EmblemCellSlot& c = table[cell_list[idx]];
            const int32_t a0 = items.data[c.start].tri;
            for (int oi = 0; oi < 13; ++oi) {
                const int64_t nx = c.gx + offsets[oi][0];
                const int64_t ny = c.gy + offsets[oi][1];
                const int64_t nz = c.gz + offsets[oi][2];
                size_t slot = static_cast<size_t>(hash_cell_3i(nx, ny, nz)) & mask;
                while (table[slot].used) {
                    if (table[slot].gx == nx && table[slot].gy == ny && table[slot].gz == nz) {
                        const EmblemCellSlot& nb = table[slot];
                        const int32_t b0 = items.data[nb.start].tri;
                        // All triangles inside cell c share root(a0) and all in nb share root(b0).
                        if (uf_find(parent_out, a0) != uf_find(parent_out, b0)) {
                            bool merged = false;
                            for (int32_t ia = 0; ia < c.count && !merged; ++ia) {
                                const int32_t ta = items.data[c.start + ia].tri;
                                const double* alo = bmin + static_cast<size_t>(ta) * 3u;
                                const double* ahi = bmax + static_cast<size_t>(ta) * 3u;
                                const double ahi0 = ahi[0] + gap;
                                const double ahi1 = ahi[1] + gap;
                                const double ahi2 = ahi[2] + gap;
                                for (int32_t ib = 0; ib < nb.count; ++ib) {
                                    const int32_t tb = items.data[nb.start + ib].tri;
                                    const double* blo = bmin + static_cast<size_t>(tb) * 3u;
                                    const double* bhi = bmax + static_cast<size_t>(tb) * 3u;
                                    if (alo[0] <= bhi[0] + gap && alo[1] <= bhi[1] + gap && alo[2] <= bhi[2] + gap &&
                                        blo[0] <= ahi0 && blo[1] <= ahi1 && blo[2] <= ahi2) {
                                        uf_union(parent_out, ta, tb);
                                        merged = true;
                                        break;
                                    }
                                }
                            }
                        }
                        break;
                    }
                    slot = (slot + 1u) & mask;
                }
            }
        }

        std::free(table);
        std::free(cell_list);
    }

    for (int32_t i = 0; i < nt; ++i) {
        parent_out[i] = uf_find(parent_out, i);
    }

    items.destroy();
    std::free(bmin);
    std::free(bmax);
    return 0;
}

// 6. Exact bit-for-bit replacement for gui_assets._rasterize_emblem_cluster.
DSFF_API int32_t dsff_emblem_rasterize(
    const double* px_x,
    const double* px_y,
    const double* z2,
    const double* f_uv,
    const double* f_cn,
    const uint8_t* is_chrome,
    int64_t n_tris,
    const double* normal,
    const uint8_t* tex_rgba,
    int32_t th,
    int32_t tw,
    int32_t img_w,
    int32_t img_h,
    int32_t alpha_cut,
    uint8_t* out_rgba,
    float* out_ndot
) {
    if (img_w <= 0 || img_h <= 0 || tw <= 0 || th <= 0 || !tex_rgba || n_tris < 0 || !normal || !out_rgba || !out_ndot) {
        return -2;
    }
    const size_t npix = static_cast<size_t>(img_h) * static_cast<size_t>(img_w);
    std::memset(out_rgba, 0, npix * 4u);
    for (size_t i = 0; i < npix; ++i) out_ndot[i] = 1.0f;
    if (n_tris == 0) return 0;
    if (!px_x || !px_y || !z2 || !f_uv || !f_cn || !is_chrome) return -2;

    float* zbuf = static_cast<float*>(std::malloc(npix * sizeof(float)));
    if (!zbuf) return -1;
    for (size_t i = 0; i < npix; ++i) zbuf[i] = -1e9f;

    const double nx = normal[0], ny = normal[1], nz = normal[2];
    const double tw_d = static_cast<double>(tw);
    const double th_d = static_cast<double>(th);

    for (int64_t ti = 0; ti < n_tris; ++ti) {
        const double* xs = px_x + ti * 3;
        const double* ys = px_y + ti * 3;
        const double* zs = z2 + ti * 3;
        const double x_min = std::min(std::min(xs[0], xs[1]), xs[2]);
        const double x_max = std::max(std::max(xs[0], xs[1]), xs[2]);
        const double y_min = std::min(std::min(ys[0], ys[1]), ys[2]);
        const double y_max = std::max(std::max(ys[0], ys[1]), ys[2]);
        const int32_t bx0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(x_min)));
        const int32_t bx1 = std::min<int32_t>(img_w, static_cast<int32_t>(std::ceil(x_max)) + 1);
        const int32_t by0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(y_min)));
        const int32_t by1 = std::min<int32_t>(img_h, static_cast<int32_t>(std::ceil(y_max)) + 1);
        const double area2d = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0]);
        if (bx0 >= bx1 || by0 >= by1 || std::fabs(area2d) < 1e-9) continue;

        const double* cn = f_cn + ti * 3;
        double tri_ndot = (cn[0] * nx + cn[1] * ny) + cn[2] * nz;
        if (tri_ndot < 0.0) tri_ndot = 0.0;
        else if (tri_ndot > 1.0) tri_ndot = 1.0;
        const float tri_ndot_f = static_cast<float>(tri_ndot);
        const bool chrome = is_chrome[ti] != 0;
        const uint8_t chrome_shade = chrome
            ? static_cast<uint8_t>(std::nearbyint(170.0 + 55.0 * tri_ndot))
            : 0u;
        const double* uv = f_uv + ti * 6;
        const double u0 = uv[0], v0 = uv[1];
        const double u1 = uv[2], v1 = uv[3];
        const double u2 = uv[4], v2 = uv[5];

        for (int32_t py = by0; py < by1; ++py) {
            const double gy = static_cast<double>(py) + 0.5;
            const double y2_gy = ys[2] - gy;
            const double y1_gy = ys[1] - gy;
            const double y0_gy = ys[0] - gy;
            const size_t row_off = static_cast<size_t>(py) * static_cast<size_t>(img_w);
            for (int32_t px = bx0; px < bx1; ++px) {
                const double gx = static_cast<double>(px) + 0.5;
                const double w0 = ((xs[1] - gx) * y2_gy - y1_gy * (xs[2] - gx)) / area2d;
                if (!(w0 >= -1e-4)) continue;
                const double w1 = ((xs[2] - gx) * y0_gy - y2_gy * (xs[0] - gx)) / area2d;
                if (!(w1 >= -1e-4)) continue;
                const double w2 = (1.0 - w0) - w1;
                if (!(w2 >= -1e-4)) continue;

                const double z = (w0 * zs[0] + w1 * zs[1]) + w2 * zs[2];
                const size_t idx = row_off + static_cast<size_t>(px);
                if (!(z >= static_cast<double>(zbuf[idx]) - 1e-4)) continue;

                uint8_t sr, sg, sb, sa;
                if (chrome) {
                    sr = sg = sb = chrome_shade;
                    sa = 255u;
                } else {
                    const double u = (w0 * u0 + w1 * u1) + w2 * u2;
                    const double v = (w0 * v0 + w1 * v1) + w2 * v2;
                    const double fx = emblem_py_mod1(u) * tw_d - 0.5;
                    const double fy = emblem_py_mod1(v) * th_d - 0.5;
                    const double fx_fl = std::floor(fx);
                    const double fy_fl = std::floor(fy);
                    const int32_t ix0 = static_cast<int32_t>(fx_fl);
                    const int32_t iy0 = static_cast<int32_t>(fy_fl);
                    const double dx = fx - static_cast<double>(ix0);
                    const double dy = fy - static_cast<double>(iy0);
                    const int32_t ix0c = ix0 < 0 ? 0 : (ix0 >= tw ? tw - 1 : ix0);
                    const int32_t ix1c = (ix0 + 1) < 0 ? 0 : ((ix0 + 1) >= tw ? tw - 1 : (ix0 + 1));
                    const int32_t iy0c = iy0 < 0 ? 0 : (iy0 >= th ? th - 1 : iy0);
                    const int32_t iy1c = (iy0 + 1) < 0 ? 0 : ((iy0 + 1) >= th ? th - 1 : (iy0 + 1));
                    const uint8_t* p00 = tex_rgba + (static_cast<size_t>(iy0c) * tw + ix0c) * 4u;
                    const uint8_t* p10 = tex_rgba + (static_cast<size_t>(iy0c) * tw + ix1c) * 4u;
                    const uint8_t* p01 = tex_rgba + (static_cast<size_t>(iy1c) * tw + ix0c) * 4u;
                    const uint8_t* p11 = tex_rgba + (static_cast<size_t>(iy1c) * tw + ix1c) * 4u;
                    const double b00 = (1.0 - dx) * (1.0 - dy);
                    const double b10 = dx * (1.0 - dy);
                    const double b01 = (1.0 - dx) * dy;
                    const double b11 = dx * dy;
                    const double a00 = static_cast<double>(static_cast<float>(p00[3]));
                    const double a10 = static_cast<double>(static_cast<float>(p10[3]));
                    const double a01 = static_cast<double>(static_cast<float>(p01[3]));
                    const double a11 = static_cast<double>(static_cast<float>(p11[3]));
                    const double w00 = b00 * a00;
                    const double w10 = b10 * a10;
                    const double w01 = b01 * a01;
                    const double w11 = b11 * a11;
                    const double a_out = ((w00 + w10) + w01) + w11;
                    double a_r = std::nearbyint(a_out);
                    if (a_r < 0.0) a_r = 0.0;
                    else if (a_r > 255.0) a_r = 255.0;
                    sa = static_cast<uint8_t>(a_r);
                    if (static_cast<int32_t>(sa) < alpha_cut) continue;
                    const double wsum = a_out > 1e-6 ? a_out : 1e-6;
                    auto mix_ch = [&](int ch) -> uint8_t {
                        const double num =
                            ((w00 * static_cast<double>(static_cast<float>(p00[ch])) +
                              w10 * static_cast<double>(static_cast<float>(p10[ch]))) +
                             w01 * static_cast<double>(static_cast<float>(p01[ch]))) +
                            w11 * static_cast<double>(static_cast<float>(p11[ch]));
                        double r = std::nearbyint(num / wsum);
                        if (r < 0.0) r = 0.0;
                        else if (r > 255.0) r = 255.0;
                        return static_cast<uint8_t>(r);
                    };
                    sr = mix_ch(0);
                    sg = mix_ch(1);
                    sb = mix_ch(2);
                }

                if (static_cast<int32_t>(sa) >= alpha_cut) {
                    zbuf[idx] = static_cast<float>(z);
                    out_rgba[idx * 4u + 0] = sr;
                    out_rgba[idx * 4u + 1] = sg;
                    out_rgba[idx * 4u + 2] = sb;
                    out_rgba[idx * 4u + 3] = sa;
                    out_ndot[idx] = tri_ndot_f;
                }
            }
        }
    }

    std::free(zbuf);
    return 0;
}

// 6. Exact bit-for-bit replacement for gui_assets.Image.resize(width, height).
// Evaluates (wy @ (src * a)) @ wx.T in exact sparse separable float64 order, one output row at a time.
DSFF_API int32_t dsff_image_resize(
    const uint8_t* src,
    int32_t in_h,
    int32_t in_w,
    int32_t out_h,
    int32_t out_w,
    uint8_t* dst
) {
    if (!src || !dst || in_h <= 0 || in_w <= 0 || out_h <= 0 || out_w <= 0) {
        return -2;
    }

    auto build_axis = [](int32_t size, int32_t out,
                         PodBuf<int32_t>& offs, PodBuf<int32_t>& cnts,
                         PodBuf<int32_t>& idxs, PodBuf<double>& wts,
                         PodBuf<double>& sums) -> bool {
        if (!offs.reserve(out) || !cnts.reserve(out) || !sums.reserve(out)) return false;
        const double scale = static_cast<double>(size) / static_cast<double>(out);
        for (int32_t i = 0; i < out; ++i) {
            const double lo = static_cast<double>(i) * scale;
            const double hi = static_cast<double>(i + 1) * scale;
            int32_t j0 = static_cast<int32_t>(std::floor(lo));
            if (j0 < 0) j0 = 0;
            int32_t j1 = static_cast<int32_t>(std::ceil(hi)) + 1;
            if (j1 > size) j1 = size;
            const int32_t start = static_cast<int32_t>(idxs.len);
            double wsum = 0.0;
            for (int32_t j = j0; j < j1; ++j) {
                const double jd = static_cast<double>(j);
                const double mn = hi < (jd + 1.0) ? hi : (jd + 1.0);
                const double mx = lo > jd ? lo : jd;
                const double w = mn - mx;
                if (w > 0.0) {
                    if (!idxs.push(j) || !wts.push(w)) return false;
                    wsum += w;
                }
            }
            offs.data[i] = start;
            cnts.data[i] = static_cast<int32_t>(idxs.len) - start;
            sums.data[i] = wsum;
        }
        offs.len = out;
        cnts.len = out;
        sums.len = out;
        return true;
    };

    PodBuf<int32_t> y_off, y_cnt, y_idx;
    PodBuf<double> y_wt, y_sum;
    PodBuf<int32_t> x_off, x_cnt, x_idx;
    PodBuf<double> x_wt, x_sum;

    bool ok = build_axis(in_h, out_h, y_off, y_cnt, y_idx, y_wt, y_sum) &&
              build_axis(in_w, out_w, x_off, x_cnt, x_idx, x_wt, x_sum);

    double* row_buf = ok ? static_cast<double*>(std::malloc(static_cast<size_t>(in_w) * 4u * sizeof(double))) : nullptr;
    if (!ok || !row_buf) {
        std::free(row_buf);
        y_off.destroy(); y_cnt.destroy(); y_idx.destroy(); y_wt.destroy(); y_sum.destroy();
        x_off.destroy(); x_cnt.destroy(); x_idx.destroy(); x_wt.destroy(); x_sum.destroy();
        return -1;
    }

    const size_t row_bytes = static_cast<size_t>(in_w) * 4u * sizeof(double);
    const size_t src_row_stride = static_cast<size_t>(in_w) * 4u;
    const size_t dst_row_stride = static_cast<size_t>(out_w) * 4u;

    for (int32_t oy = 0; oy < out_h; ++oy) {
        std::memset(row_buf, 0, row_bytes);
        const int32_t ys = y_off.data[oy];
        const int32_t ye = ys + y_cnt.data[oy];
        for (int32_t t = ys; t < ye; ++t) {
            const double wy = y_wt.data[t];
            const uint8_t* srow = src + static_cast<size_t>(y_idx.data[t]) * src_row_stride;
#if DSFF_GUI_HAS_SSE2
            const __m128d vwy = _mm_set1_pd(wy);
            for (int32_t ix = 0; ix < in_w; ++ix) {
                const uint8_t a_u8 = srow[ix * 4 + 3];
                if (a_u8 == 0u) continue;
                const double a = static_cast<double>(a_u8);
                const __m128d va = _mm_set1_pd(a);
                const __m128d rg = _mm_set_pd(static_cast<double>(srow[ix * 4 + 1]), static_cast<double>(srow[ix * 4 + 0]));
                const __m128d b1 = _mm_set_pd(1.0, static_cast<double>(srow[ix * 4 + 2]));
                double* rb = row_buf + static_cast<size_t>(ix) * 4u;
                __m128d acc01 = _mm_loadu_pd(rb);
                __m128d acc2a = _mm_loadu_pd(rb + 2);
                acc01 = _mm_add_pd(acc01, _mm_mul_pd(vwy, _mm_mul_pd(rg, va)));
                acc2a = _mm_add_pd(acc2a, _mm_mul_pd(vwy, _mm_mul_pd(b1, va)));
                _mm_storeu_pd(rb, acc01);
                _mm_storeu_pd(rb + 2, acc2a);
            }
#else
            for (int32_t ix = 0; ix < in_w; ++ix) {
                const uint8_t a_u8 = srow[ix * 4 + 3];
                if (a_u8 == 0u) continue;
                const double a = static_cast<double>(a_u8);
                double* rb = row_buf + static_cast<size_t>(ix) * 4u;
                rb[0] += wy * (static_cast<double>(srow[ix * 4 + 0]) * a);
                rb[1] += wy * (static_cast<double>(srow[ix * 4 + 1]) * a);
                rb[2] += wy * (static_cast<double>(srow[ix * 4 + 2]) * a);
                rb[3] += wy * a;
            }
#endif
        }

        const double wys = y_sum.data[oy];
        uint8_t* drow = dst + static_cast<size_t>(oy) * dst_row_stride;
        for (int32_t ox = 0; ox < out_w; ++ox) {
            const int32_t xs = x_off.data[ox];
            const int32_t xe = xs + x_cnt.data[ox];
#if DSFF_GUI_HAS_SSE2
            __m128d acc01 = _mm_setzero_pd();
            __m128d acc2a = _mm_setzero_pd();
            for (int32_t t = xs; t < xe; ++t) {
                const __m128d vwx = _mm_set1_pd(x_wt.data[t]);
                const double* rb = row_buf + static_cast<size_t>(x_idx.data[t]) * 4u;
                acc01 = _mm_add_pd(acc01, _mm_mul_pd(_mm_loadu_pd(rb), vwx));
                acc2a = _mm_add_pd(acc2a, _mm_mul_pd(_mm_loadu_pd(rb + 2), vwx));
            }
            alignas(16) double tmp[4];
            _mm_store_pd(tmp, acc01);
            _mm_store_pd(tmp + 2, acc2a);
            const double acc0 = tmp[0], acc1 = tmp[1], acc2 = tmp[2], acc_a = tmp[3];
#else
            double acc0 = 0.0, acc1 = 0.0, acc2 = 0.0, acc_a = 0.0;
            for (int32_t t = xs; t < xe; ++t) {
                const double wx = x_wt.data[t];
                const double* rb = row_buf + static_cast<size_t>(x_idx.data[t]) * 4u;
                acc0 += rb[0] * wx;
                acc1 += rb[1] * wx;
                acc2 += rb[2] * wx;
                acc_a += rb[3] * wx;
            }
#endif
            double total = wys * x_sum.data[ox];
            if (total < 1e-9) total = 1e-9;
            uint8_t* out_px = drow + static_cast<size_t>(ox) * 4u;
            if (acc_a > 0.0) {
                double r = std::floor(acc0 / acc_a + 0.5);
                double g = std::floor(acc1 / acc_a + 0.5);
                double b = std::floor(acc2 / acc_a + 0.5);
                if (r > 255.0) r = 255.0;
                if (g > 255.0) g = 255.0;
                if (b > 255.0) b = 255.0;
                out_px[0] = static_cast<uint8_t>(r);
                out_px[1] = static_cast<uint8_t>(g);
                out_px[2] = static_cast<uint8_t>(b);
            } else {
                out_px[0] = 0u;
                out_px[1] = 0u;
                out_px[2] = 0u;
            }
            double oa = std::floor(acc_a / total + 0.5);
            if (oa > 255.0) oa = 255.0;
            out_px[3] = static_cast<uint8_t>(oa);
        }
    }

    std::free(row_buf);
    y_off.destroy(); y_cnt.destroy(); y_idx.destroy(); y_wt.destroy(); y_sum.destroy();
    x_off.destroy(); x_cnt.destroy(); x_idx.destroy(); x_wt.destroy(); x_sum.destroy();
    return 0;
}
