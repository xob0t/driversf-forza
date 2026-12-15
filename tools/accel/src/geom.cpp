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

// Fused triangles_cells + image gather: gathers `elem_bytes` per covered texel directly
// into `out_buf` without allocating intermediate row/col index arrays.
DSFF_API int64_t dsff_triangles_texels(
    const uint8_t* img,
    int64_t height,
    int64_t width,
    int64_t elem_bytes,
    const double* pts,
    int64_t n,
    int64_t* offsets_out,
    uint8_t** out_buf
) {
    PodBuf<uint8_t> out;
    offsets_out[0] = 0;

    const double h_d = static_cast<double>(height);
    const double w_d = static_cast<double>(width);
    const int64_t row_stride = width * elem_bytes;
    int64_t total_count = 0;

    auto push_px = [&](int64_t y, int64_t x) -> bool {
        if (out.len + elem_bytes > out.cap && !out.reserve(out.len + elem_bytes)) return false;
        std::memcpy(out.data + out.len, img + y * row_stride + x * elem_bytes, static_cast<size_t>(elem_bytes));
        out.len += elem_bytes;
        ++total_count;
        return true;
    };

    for (int64_t k = 0; k < n; ++k) {
        const double* t = pts + k * 6;
        const double x0v = t[0], y0v = t[1];
        const double x1v = t[2], y1v = t[3];
        const double x2v = t[4], y2v = t[5];

        if (!(std::isfinite(x0v) && std::isfinite(y0v) &&
              std::isfinite(x1v) && std::isfinite(y1v) &&
              std::isfinite(x2v) && std::isfinite(y2v))) {
            offsets_out[k + 1] = total_count;
            continue;
        }

        const int64_t start_count = total_count;
        const double min_x = std::min(std::min(x0v, x1v), x2v);
        const double max_x = std::max(std::max(x0v, x1v), x2v);
        const double min_y = std::min(std::min(y0v, y1v), y2v);
        const double max_y = std::max(std::max(y0v, y1v), y2v);

        const int64_t bx0 = std::max<int64_t>(0, static_cast<int64_t>(std::min(std::max(std::floor(min_x), -1.0), w_d + 1.0)));
        const int64_t bx1 = std::min<int64_t>(width, static_cast<int64_t>(std::min(std::max(std::ceil(max_x), -2.0), w_d)) + 1);
        const int64_t by0 = std::max<int64_t>(0, static_cast<int64_t>(std::min(std::max(std::floor(min_y), -1.0), h_d + 1.0)));
        const int64_t by1 = std::min<int64_t>(height, static_cast<int64_t>(std::min(std::max(std::ceil(max_y), -2.0), h_d)) + 1);

        const double area = (x1v - x0v) * (y2v - y0v) - (y1v - y0v) * (x2v - x0v);
        if (bx0 < bx1 && by0 < by1 && std::fabs(area) > 1e-12) {
            const bool pos_area = area > 0.0;
            for (int64_t y = by0; y < by1; ++y) {
                const double gy = static_cast<double>(y) + 0.5;
                const double y2_gy = y2v - gy;
                const double y1_gy = y1v - gy;
                const double y0_gy = y0v - gy;
                for (int64_t x = bx0; x < bx1; ++x) {
                    const double gx = static_cast<double>(x) + 0.5;
                    const double e0 = (x1v - gx) * y2_gy - y1_gy * (x2v - gx);
                    if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
                    const double e1 = (x2v - gx) * y0_gy - y2_gy * (x0v - gx);
                    if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
                    const double w0 = e0 / area;
                    const double w1 = e1 / area;
                    if (w0 + w1 <= 1.0) {
                        if (!push_px(y, x)) {
                            out.destroy();
                            return -1;
                        }
                    }
                }
            }
        }

        if (total_count == start_count) {
            const double cxs[4] = {x0v, x1v, x2v, ((x0v + x1v) + x2v) / 3.0};
            const double cys[4] = {y0v, y1v, y2v, ((y0v + y1v) + y2v) / 3.0};
            if (!out.reserve(out.len + 4 * elem_bytes)) {
                out.destroy();
                return -1;
            }
            for (int j = 0; j < 4; ++j) {
                const int64_t r = clamp_i64(static_cast<int64_t>(std::trunc(std::min(std::max(cys[j], -1.0), h_d))), 0, height - 1);
                const int64_t c = clamp_i64(static_cast<int64_t>(std::trunc(std::min(std::max(cxs[j], -1.0), w_d))), 0, width - 1);
                std::memcpy(out.data + out.len, img + r * row_stride + c * elem_bytes, static_cast<size_t>(elem_bytes));
                out.len += elem_bytes;
                ++total_count;
            }
        }
        offsets_out[k + 1] = total_count;
    }

    *out_buf = out.release();
    return total_count;
}

// Exact bit-for-bit 3D single-linkage clustering (lights._single_link).
// pts: (n, 3) float64; writes canonical root (minimum index in component) to root_out (n,) int32.
namespace {
struct GridKey {
    int32_t cx, cy, cz;
    int32_t idx;
};

static inline uint64_t hash_cell(int32_t cx, int32_t cy, int32_t cz) {
    uint64_t h = static_cast<uint64_t>(static_cast<uint32_t>(cx)) * 0x9E3779B185EBCA87ULL;
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(cy)) * 0xC2B2AE3D27D4EB4FULL;
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(cz)) * 0x165667B19E3779F9ULL;
    h ^= h >> 33;
    h *= 0xFF51AFD7ED558CCDULL;
    h ^= h >> 33;
    return h;
}
}  // namespace

DSFF_API int32_t dsff_single_link(
    const double* pts,
    int64_t n,
    double gap,
    int32_t* root_out
) {
    if (n <= 0) return 0;
    const double gap2 = gap * gap;
    const double gap2_tol = 1e-12 * gap2;

    GridKey* items = static_cast<GridKey*>(std::malloc(static_cast<size_t>(n) * sizeof(GridKey)));
    int32_t* parent = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n) * sizeof(int32_t)));
    if (!items || !parent) {
        std::free(items);
        std::free(parent);
        return -1;
    }

    for (int64_t i = 0; i < n; ++i) {
        items[i].cx = static_cast<int32_t>(std::floor(pts[i * 3 + 0] / gap));
        items[i].cy = static_cast<int32_t>(std::floor(pts[i * 3 + 1] / gap));
        items[i].cz = static_cast<int32_t>(std::floor(pts[i * 3 + 2] / gap));
        items[i].idx = static_cast<int32_t>(i);
        parent[i] = static_cast<int32_t>(i);
    }

    std::sort(items, items + n, [](const GridKey& a, const GridKey& b) {
        if (a.cx != b.cx) return a.cx < b.cx;
        if (a.cy != b.cy) return a.cy < b.cy;
        if (a.cz != b.cz) return a.cz < b.cz;
        return a.idx < b.idx;
    });

    // Build cell runs + open-addressed hash table for O(1) neighbor lookup.
    struct CellRun {
        int32_t cx, cy, cz;
        int32_t start, end;
    };
    PodBuf<CellRun> runs;
    int64_t pos = 0;
    while (pos < n) {
        int64_t end = pos + 1;
        while (end < n && items[end].cx == items[pos].cx &&
               items[end].cy == items[pos].cy && items[end].cz == items[pos].cz) {
            ++end;
        }
        CellRun r{items[pos].cx, items[pos].cy, items[pos].cz, static_cast<int32_t>(pos), static_cast<int32_t>(end)};
        if (!runs.push(r)) {
            runs.destroy();
            std::free(items);
            std::free(parent);
            return -1;
        }
        pos = end;
    }

    size_t cap = 16;
    while (cap < static_cast<size_t>(runs.len) * 2) cap <<= 1;
    const size_t mask = cap - 1;
    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!htab) {
        runs.destroy();
        std::free(items);
        std::free(parent);
        return -1;
    }
    for (size_t i = 0; i < cap; ++i) htab[i] = -1;
    for (int64_t r = 0; r < runs.len; ++r) {
        size_t slot = static_cast<size_t>(hash_cell(runs.data[r].cx, runs.data[r].cy, runs.data[r].cz)) & mask;
        while (htab[slot] != -1) slot = (slot + 1) & mask;
        htab[slot] = static_cast<int32_t>(r);
    }

    auto find_root = [parent](int32_t x) -> int32_t {
        while (parent[x] != x) {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        return x;
    };

    auto lookup_cell = [&](int32_t cx, int32_t cy, int32_t cz) -> int32_t {
        size_t slot = static_cast<size_t>(hash_cell(cx, cy, cz)) & mask;
        while (htab[slot] != -1) {
            const int32_t r = htab[slot];
            if (runs.data[r].cx == cx && runs.data[r].cy == cy && runs.data[r].cz == cz) return r;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    for (int64_t r = 0; r < runs.len; ++r) {
        const CellRun& cr = runs.data[r];
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                for (int dz = -1; dz <= 1; ++dz) {
                    const int32_t nb = lookup_cell(cr.cx + dx, cr.cy + dy, cr.cz + dz);
                    if (nb < r) continue;  // handle each pair of cells once
                    const CellRun& nr = runs.data[nb];
                    for (int32_t a = cr.start; a < cr.end; ++a) {
                        const int32_t i = items[a].idx;
                        const double xi = pts[i * 3 + 0], yi = pts[i * 3 + 1], zi = pts[i * 3 + 2];
                        const int32_t b_start = (nb == r) ? (a + 1) : nr.start;
                        for (int32_t b = b_start; b < nr.end; ++b) {
                            const int32_t j = items[b].idx;
                            const int32_t ri = find_root(i);
                            const int32_t rj = find_root(j);
                            if (ri == rj) continue;
                            const double ddx = xi - pts[j * 3 + 0];
                            const double ddy = yi - pts[j * 3 + 1];
                            const double ddz = zi - pts[j * 3 + 2];
                            const double d2 = (ddx * ddx + ddy * ddy) + ddz * ddz;
                            bool close = d2 < gap2;
                            if (std::fabs(d2 - gap2) <= gap2_tol) {
                                const double ax = std::fabs(ddx), ay = std::fabs(ddy), az = std::fabs(ddz);
                                const double mx = std::max(std::max(ax, ay), az);
                                double dist = 0.0;
                                if (mx > 0.0) {
                                    const double sx = ax / mx, sy = ay / mx, sz = az / mx;
                                    dist = mx * std::sqrt((sx * sx + sy * sy) + sz * sz);
                                }
                                if (std::fabs(dist - gap) <= 4e-15 * gap) {
                                    std::free(htab);
                                    runs.destroy();
                                    std::free(items);
                                    std::free(parent);
                                    return -2;
                                }
                                close = dist < gap;
                            }
                            if (close) {
                                if (ri < rj) parent[rj] = ri;
                                else parent[ri] = rj;
                            }
                        }
                    }
                }
            }
        }
    }

    for (int64_t i = 0; i < n; ++i) {
        root_out[i] = find_root(static_cast<int32_t>(i));
    }

    std::free(htab);
    runs.destroy();
    std::free(items);
    std::free(parent);
    return 0;
}
