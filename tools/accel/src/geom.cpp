#include "accel.h"

#include <algorithm>
#include <cmath>

static inline int64_t clamp_i64(int64_t v, int64_t lo, int64_t hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

// Exact bit-for-bit implementation of _geom.triangles_cells.
// pts: (n, 3, 2) float64; offsets_out: (n + 1,) int64.
// Allocates rows/cols buffers owned by caller (free via dsff_accel_free).
// Returns total count (>= 0), or -1 on allocation failure.
DSFF_API int64_t dsff_triangles_cells(
    int64_t height,
    int64_t width,
    const double* pts,
    int64_t n,
    int64_t* offsets_out,
    int64_t** rows_out,
    int64_t** cols_out
) {
    PodBuf<int64_t> rows;
    PodBuf<int64_t> cols;
    offsets_out[0] = 0;

    const double h_d = static_cast<double>(height);
    const double w_d = static_cast<double>(width);

    for (int64_t k = 0; k < n; ++k) {
        const double* t = pts + k * 6;
        const double x0v = t[0], y0v = t[1];
        const double x1v = t[2], y1v = t[3];
        const double x2v = t[4], y2v = t[5];

        if (!(std::isfinite(x0v) && std::isfinite(y0v) &&
              std::isfinite(x1v) && std::isfinite(y1v) &&
              std::isfinite(x2v) && std::isfinite(y2v))) {
            offsets_out[k + 1] = rows.len;
            continue;
        }

        const int64_t start_len = rows.len;
        const double min_x = std::min(std::min(x0v, x1v), x2v);
        const double max_x = std::max(std::max(x0v, x1v), x2v);
        const double min_y = std::min(std::min(y0v, y1v), y2v);
        const double max_y = std::max(std::max(y0v, y1v), y2v);

        const double fx0 = std::floor(min_x);
        const double cx1 = std::ceil(max_x);
        const double fy0 = std::floor(min_y);
        const double cy1 = std::ceil(max_y);

        const int64_t bx0 = std::max<int64_t>(0, static_cast<int64_t>(std::min(std::max(fx0, -1.0), w_d + 1.0)));
        const int64_t bx1 = std::min<int64_t>(width, static_cast<int64_t>(std::min(std::max(cx1, -2.0), w_d)) + 1);
        const int64_t by0 = std::max<int64_t>(0, static_cast<int64_t>(std::min(std::max(fy0, -1.0), h_d + 1.0)));
        const int64_t by1 = std::min<int64_t>(height, static_cast<int64_t>(std::min(std::max(cy1, -2.0), h_d)) + 1);

        const double area = (x1v - x0v) * (y2v - y0v) - (y1v - y0v) * (x2v - x0v);
        if (bx0 < bx1 && by0 < by1 && std::fabs(area) > 1e-12) {
            for (int64_t y = by0; y < by1; ++y) {
                const double gy = static_cast<double>(y) + 0.5;
                const double y2_gy = y2v - gy;
                const double y1_gy = y1v - gy;
                const double y0_gy = y0v - gy;
                for (int64_t x = bx0; x < bx1; ++x) {
                    const double gx = static_cast<double>(x) + 0.5;
                    const double w0 = ((x1v - gx) * y2_gy - y1_gy * (x2v - gx)) / area;
                    if (!(w0 >= 0.0)) continue;
                    const double w1 = ((x2v - gx) * y0_gy - y2_gy * (x0v - gx)) / area;
                    if (!(w1 >= 0.0)) continue;
                    if (w0 + w1 <= 1.0) {
                        if (!rows.push(y) || !cols.push(x)) {
                            rows.destroy();
                            cols.destroy();
                            return -1;
                        }
                    }
                }
            }
        }

        if (rows.len == start_len) {
            // No texel centre inside: 3 corners + centroid, matching triangles_cells exactly.
            const double cxs[4] = {x0v, x1v, x2v, ((x0v + x1v) + x2v) / 3.0};
            const double cys[4] = {y0v, y1v, y2v, ((y0v + y1v) + y2v) / 3.0};
            if (!rows.reserve(rows.len + 4) || !cols.reserve(cols.len + 4)) {
                rows.destroy();
                cols.destroy();
                return -1;
            }
            for (int j = 0; j < 4; ++j) {
                const double cy_cl = std::min(std::max(cys[j], -1.0), h_d);
                const double cx_cl = std::min(std::max(cxs[j], -1.0), w_d);
                const int64_t r = clamp_i64(static_cast<int64_t>(std::trunc(cy_cl)), 0, height - 1);
                const int64_t c = clamp_i64(static_cast<int64_t>(std::trunc(cx_cl)), 0, width - 1);
                rows.data[rows.len++] = r;
                cols.data[cols.len++] = c;
            }
        }
        offsets_out[k + 1] = rows.len;
    }

    const int64_t total = rows.len;
    *rows_out = rows.release();
    *cols_out = cols.release();
    return total;
}

// Exact bit-for-bit implementation of _geom.texels_many (finite inputs only; caller checks finite).
// uv_px: (n, 3, 2) float64; offsets_out: (n + 1,) int64.
// Returns total count (>= 0), or -1 on allocation failure.
DSFF_API int64_t dsff_texels_many(
    const double* uv_px,
    int64_t n,
    int64_t* offsets_out,
    int64_t** ix_out,
    int64_t** iy_out,
    double** bary_out
) {
    PodBuf<int64_t> ix;
    PodBuf<int64_t> iy;
    PodBuf<double> bary;
    offsets_out[0] = 0;

    constexpr double LIM = 4611686018427387904.0; // 2^62

    for (int64_t k = 0; k < n; ++k) {
        const double* t = uv_px + k * 6;
        const double x0v = t[0], y0v = t[1];
        const double x1v = t[2], y1v = t[3];
        const double x2v = t[4], y2v = t[5];

        const int64_t start_len = ix.len;
        const double area = (x1v - x0v) * (y2v - y0v) - (y1v - y0v) * (x2v - x0v);
        const double bx0_d = std::floor(std::min(std::min(x0v, x1v), x2v));
        const double bx1_d = std::ceil(std::max(std::max(x0v, x1v), x2v));
        const double by0_d = std::floor(std::min(std::min(y0v, y1v), y2v));
        const double by1_d = std::ceil(std::max(std::max(y0v, y1v), y2v));

        if (std::fabs(area) > 1e-9 && bx1_d > bx0_d && by1_d > by0_d) {
            constexpr double MAX_COORD = 1e15;
            if (!(std::isfinite(bx0_d) && std::isfinite(bx1_d) && std::isfinite(by0_d) && std::isfinite(by1_d) &&
                  std::fabs(bx0_d) <= MAX_COORD && std::fabs(bx1_d) <= MAX_COORD &&
                  std::fabs(by0_d) <= MAX_COORD && std::fabs(by1_d) <= MAX_COORD)) {
                ix.destroy();
                iy.destroy();
                bary.destroy();
                return -2;
            }
            const int64_t bx0 = static_cast<int64_t>(bx0_d);
            const int64_t bx1 = static_cast<int64_t>(bx1_d);
            const int64_t by0 = static_cast<int64_t>(by0_d);
            const int64_t by1 = static_cast<int64_t>(by1_d);
            for (int64_t y = by0; y < by1; ++y) {
                const double gy = static_cast<double>(y) + 0.5;
                const double y2_gy = y2v - gy;
                const double y1_gy = y1v - gy;
                const double y0_gy = y0v - gy;
                for (int64_t x = bx0; x < bx1; ++x) {
                    const double gx = static_cast<double>(x) + 0.5;
                    const double w0 = ((x1v - gx) * y2_gy - y1_gy * (x2v - gx)) / area;
                    if (!(w0 >= 0.0)) continue;
                    const double w1 = ((x2v - gx) * y0_gy - y2_gy * (x0v - gx)) / area;
                    if (!(w1 >= 0.0)) continue;
                    const double w2 = (1.0 - w0) - w1;
                    if (!(w2 >= 0.0)) continue;
                    if (!ix.push(x) || !iy.push(y) || !bary.reserve(bary.len + 3)) {
                        ix.destroy();
                        iy.destroy();
                        bary.destroy();
                        return -1;
                    }
                    bary.data[bary.len++] = w0;
                    bary.data[bary.len++] = w1;
                    bary.data[bary.len++] = w2;
                }
            }
        }

        if (ix.len == start_len) {
            const double cx = ((x0v + x1v) + x2v) / 3.0;
            const double cy = ((y0v + y1v) + y2v) / 3.0;
            const int64_t cx_i = static_cast<int64_t>(std::trunc(std::min(std::max(cx, -LIM), LIM)));
            const int64_t cy_i = static_cast<int64_t>(std::trunc(std::min(std::max(cy, -LIM), LIM)));
            if (!ix.push(cx_i) || !iy.push(cy_i) || !bary.reserve(bary.len + 3)) {
                ix.destroy();
                iy.destroy();
                bary.destroy();
                return -1;
            }
            const double third = 1.0 / 3.0;
            bary.data[bary.len++] = third;
            bary.data[bary.len++] = third;
            bary.data[bary.len++] = third;
        }
        offsets_out[k + 1] = ix.len;
    }

    const int64_t total = ix.len;
    *ix_out = ix.release();
    *iy_out = iy.release();
    *bary_out = bary.release();
    return total;
}
