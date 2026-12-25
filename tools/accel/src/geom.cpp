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
    if (n > INT32_MAX) return -2;
    const double gap2 = gap * gap;
    const double gap2_tol = 1e-12 * gap2;

    size_t items_bytes = 0, parent_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n), sizeof(GridKey), items_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n), sizeof(int32_t), parent_bytes)) {
        return -1;
    }
    GridKey* items = static_cast<GridKey*>(std::malloc(items_bytes));
    int32_t* parent = static_cast<int32_t*>(std::malloc(parent_bytes));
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
    if (!dsff_pow2_cap(static_cast<uint64_t>(runs.len) * 2u, sizeof(int32_t), cap, 16u)) {
        runs.destroy();
        std::free(items);
        std::free(parent);
        return -1;
    }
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

namespace {

// Exact IEEE-754 binary64 -> binary16 (round-to-nearest-even, zero double-rounding),
// matching NumPy float64.astype('<f2') bit-for-bit.
inline uint16_t f64_to_f16_bits(double v) {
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
    if (exp > 15) {
        return static_cast<uint16_t>(sign | 0x7C00U);
    }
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
        if (rem > half_ulp || (rem == half_ulp && (h_sig & 1ULL))) {
            ++h_sig;
        }
        return static_cast<uint16_t>(sign | h_sig);
    }
    return sign;
}

inline void write_le16(uint8_t* dst, uint16_t v) {
    dst[0] = static_cast<uint8_t>(v & 0xFFU);
    dst[1] = static_cast<uint8_t>((v >> 8) & 0xFFU);
}

inline int16_t clamp_i16_rint(double v) {
    const double r = std::nearbyint(v);
    if (r <= -32768.0) return -32768;
    if (r >= 32767.0) return 32767;
    return static_cast<int16_t>(r);
}

}  // namespace

// Exact batch DSF vertex encoder matching convert/forza2dsf/vertices.py:encode_vertices_batch
// for VDCL strides 32, 28, and 20.
DSFF_API int32_t dsff_encode_vertices(
    int32_t stride,
    const double* pos,
    const double* uv0,
    const double* uv1,
    const double* normal,
    const uint8_t* s9,
    const double* sky,
    int64_t n,
    double position_scale,
    uint8_t* out
) {
    if (stride != 32 && stride != 28 && stride != 20) return -2;
    if (n < 0 || !std::isfinite(position_scale)) return -2;
    if (n == 0) return 0;
    if (!pos || !uv0 || !normal || !s9 || !sky || !out) return -2;
    if (stride == 32 && !uv1) return -2;

    constexpr double PI = 3.141592653589793238462643383279502884;
    constexpr uint16_t F16_ONE = 0x3C00U;

    for (int64_t i = 0; i < n; ++i) {
        uint8_t* dst = out + i * stride;
        const double px = pos[i * 3 + 0];
        const double py = pos[i * 3 + 1];
        const double pz = pos[i * 3 + 2];
        const double sky_v = sky[i];
        const double nx0 = normal[i * 3 + 0];
        const double ny0 = normal[i * 3 + 1];
        const double nz0 = normal[i * 3 + 2];
        const double u0 = uv0[i * 2 + 0];
        const double v0 = uv0[i * 2 + 1];
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz) && std::isfinite(sky_v) &&
              std::isfinite(nx0) && std::isfinite(ny0) && std::isfinite(nz0)) ||
            std::isnan(u0) || std::isnan(v0)) {
            return 1;
        }
        double u1 = 0.0;
        double v1 = 0.0;
        if (stride == 32) {
            u1 = uv1[i * 2 + 0];
            v1 = uv1[i * 2 + 1];
            if (std::isnan(u1) || std::isnan(v1)) return 1;
        }

        const double px_s = px * position_scale;
        const double py_s = py * position_scale;
        const double pz_s = pz * position_scale;
        if (!(std::isfinite(px_s) && std::isfinite(py_s) && std::isfinite(pz_s))) return 1;
        write_le16(dst + 0, static_cast<uint16_t>(clamp_i16_rint(px_s)));
        write_le16(dst + 2, static_cast<uint16_t>(clamp_i16_rint(py_s)));
        write_le16(dst + 4, static_cast<uint16_t>(clamp_i16_rint(pz_s)));
        double sw = std::nearbyint(sky_v * 4096.0);
        if (sw < 0.0) sw = 0.0;
        else if (sw > 4096.0) sw = 4096.0;
        write_le16(dst + 6, static_cast<uint16_t>(static_cast<int16_t>(sw)));

        double len = std::sqrt((nx0 * nx0 + ny0 * ny0) + nz0 * nz0);
        if (!std::isfinite(len)) return 1;
        if (len == 0.0) len = 1.0;
        const double nx = nx0 / len;
        double ny = ny0 / len;
        const double nz = nz0 / len;
        if (ny < -1.0) ny = -1.0;
        else if (ny > 1.0) ny = 1.0;
        const double polar = std::acos(ny);
        const double azimuth = std::atan2(nx, nz);
        double s5_0 = std::nearbyint(128.0 + (polar / PI) * 127.0);
        if (s5_0 < 0.0) s5_0 = 0.0;
        else if (s5_0 > 255.0) s5_0 = 255.0;
        const uint8_t b_pol = static_cast<uint8_t>(s5_0);
        const uint8_t b_azi = static_cast<uint8_t>(
            static_cast<int64_t>(std::nearbyint(128.0 + (azimuth / PI) * 128.0)) & 0xFF
        );

        const uint8_t* s9_i = s9 + i * 4;
        if (stride == 32) {
            write_le16(dst + 8, f64_to_f16_bits(u0));
            write_le16(dst + 10, f64_to_f16_bits(v0));
            write_le16(dst + 12, f64_to_f16_bits(u1));
            write_le16(dst + 14, f64_to_f16_bits(v1));
            std::memcpy(dst + 16, s9_i, 4);
            dst[20] = b_pol;
            dst[21] = b_azi;
            dst[22] = 128;
            dst[23] = 128;
            write_le16(dst + 24, f64_to_f16_bits(px));
            write_le16(dst + 26, f64_to_f16_bits(py));
            write_le16(dst + 28, f64_to_f16_bits(pz));
            write_le16(dst + 30, F16_ONE);
        } else if (stride == 28) {
            write_le16(dst + 8, f64_to_f16_bits(uv0[i * 2 + 0]));
            write_le16(dst + 10, f64_to_f16_bits(uv0[i * 2 + 1]));
            std::memcpy(dst + 12, s9_i, 4);
            dst[16] = b_pol;
            dst[17] = b_azi;
            dst[18] = 128;
            dst[19] = 128;
            write_le16(dst + 20, f64_to_f16_bits(px));
            write_le16(dst + 22, f64_to_f16_bits(py));
            write_le16(dst + 24, f64_to_f16_bits(pz));
            write_le16(dst + 26, F16_ONE);
        } else {
            write_le16(dst + 8, f64_to_f16_bits(uv0[i * 2 + 0]));
            write_le16(dst + 10, f64_to_f16_bits(uv0[i * 2 + 1]));
            std::memcpy(dst + 12, s9_i, 4);
            dst[16] = b_pol;
            dst[17] = b_azi;
            dst[18] = 128;
            dst[19] = 128;
        }
    }
    return 0;
}

// Exact bit-for-bit replacement for convert/paint.py:_solve.
// t_lin: (3,) float64; black: (3,) float64; lut: (lut_n, lut_n, lut_n, 3) float64; out_a: (3,) float64.
DSFF_API int32_t dsff_paint_solve(
    const double* t_lin_in,
    double light,
    double la,
    int32_t iters,
    const double* black,
    const double* lut,
    int32_t lut_n,
    double* out_a
) {
    if (!t_lin_in || !black || !lut || !out_a || lut_n < 2 || iters < 0) return -2;

    double neutral = t_lin_in[0];
    if (t_lin_in[1] < neutral) neutral = t_lin_in[1];
    if (t_lin_in[2] < neutral) neutral = t_lin_in[2];

    const double denom = light > 1e-3 ? light : 1e-3;
    double tl[3], a[3];
    for (int c = 0; c < 3; ++c) {
        const double nb = neutral > black[c] ? neutral : black[c];
        tl[c] = (t_lin_in[c] - neutral) + nb;
        double v = (tl[c] - black[c]) / denom;
        if (v < 1e-4) v = 1e-4;
        else if (v > 1.0) v = 1.0;
        a[c] = v;
    }

    // exposure(la): TONEMAP_OFFSET=2.0, MIDDLE_GREY=1.5, LUMINANCE_W=0.3, WHITE=5.0
    double clamp_la = 1.5 - 0.3 / (2.0 * la);
    if (clamp_la < 0.0) clamp_la = 0.0;
    else if (clamp_la > 1.0) clamp_la = 1.0;
    const double e = 2.0 + (1.5 - 2.0) * clamp_la;
    const double inv_w2 = 1.0 / 25.0;
    const double nm1 = static_cast<double>(lut_n - 1);
    const int32_t max_i = lut_n - 2;
    const int64_t s1 = static_cast<int64_t>(lut_n) * 3;
    const int64_t s0 = static_cast<int64_t>(lut_n) * s1;
    const double inv_24 = 1.0 / 2.4;

    for (int32_t it = 0; it < iters; ++it) {
        const double h0 = light * a[0];
        const double h1 = light * a[1];
        const double h2 = light * a[2];
        // tonemap(hdr, e)
        const double lum = h0 * 0.2125 + h1 * 0.7154 + h2 * 0.0721;
        const double el = e * lum;
        const double tf = e * (1.0 + el * inv_w2) / (1.0 + el);
        double x0 = h0 * tf;
        double x1 = h1 * tf;
        double x2 = h2 * tf;
        if (x0 < 0.0) x0 = 0.0; else if (x0 > 1.0) x0 = 1.0;
        if (x1 < 0.0) x1 = 0.0; else if (x1 > 1.0) x1 = 1.0;
        if (x2 < 0.0) x2 = 0.0; else if (x2 > 1.0) x2 = 1.0;
        x0 *= nm1;
        x1 *= nm1;
        x2 *= nm1;
        int32_t i0 = static_cast<int32_t>(x0); if (i0 > max_i) i0 = max_i;
        int32_t i1 = static_cast<int32_t>(x1); if (i1 > max_i) i1 = max_i;
        int32_t i2 = static_cast<int32_t>(x2); if (i2 > max_i) i2 = max_i;
        const double f0 = x0 - static_cast<double>(i0);
        const double f1 = x1 - static_cast<double>(i1);
        const double f2 = x2 - static_cast<double>(i2);
        const double g0 = 1.0 - f0;
        const double g1 = 1.0 - f1;
        const double g2 = 1.0 - f2;
        const double w000 = g0 * g1 * g2;
        const double w001 = g0 * g1 * f2;
        const double w010 = g0 * f1 * g2;
        const double w011 = g0 * f1 * f2;
        const double w100 = f0 * g1 * g2;
        const double w101 = f0 * g1 * f2;
        const double w110 = f0 * f1 * g2;
        const double w111 = f0 * f1 * f2;
        const double* base = lut + static_cast<int64_t>(i0) * s0 + static_cast<int64_t>(i1) * s1 + static_cast<int64_t>(i2) * 3;
        const double* p000 = base;
        const double* p001 = base + 3;
        const double* p010 = base + s1;
        const double* p011 = base + s1 + 3;
        const double* p100 = base + s0;
        const double* p101 = base + s0 + 3;
        const double* p110 = base + s0 + s1;
        const double* p111 = base + s0 + s1 + 3;

        for (int c = 0; c < 3; ++c) {
            double g = ((((((w000 * p000[c] + w001 * p001[c]) + w010 * p010[c]) + w011 * p011[c]) +
                           w100 * p100[c]) + w101 * p101[c]) + w110 * p110[c]) + w111 * p111[c];
            if (g < 0.0) g = 0.0;
            else if (g > 1.0) g = 1.0;
            const double s = (g <= 0.0031308) ? (12.92 * g) : (1.055 * std::pow(g, inv_24) - 0.055);
            const double s_lin = (s <= 0.04045) ? (s / 12.92) : std::pow((s + 0.055) / 1.055, 2.4);
            double na = a[c] * std::pow((tl[c] + 1e-4) / (s_lin + 1e-4), 0.7);
            if (na < 1e-4) na = 1e-4;
            else if (na > 1.0) na = 1.0;
            a[c] = na;
        }
    }
    out_a[0] = a[0];
    out_a[1] = a[1];
    out_a[2] = a[2];
    return 0;
}

namespace {

inline void gr2_sample_curve(
    const double* knots,
    int32_t nk,
    const double* ctrl,
    int32_t dim,
    double time,
    double* out
) {
    if (nk <= 0) {
        std::memset(out, 0, static_cast<size_t>(dim) * sizeof(double));
        return;
    }
    if (nk == 1 || time <= knots[0]) {
        std::memcpy(out, ctrl, static_cast<size_t>(dim) * sizeof(double));
        return;
    }
    if (time >= knots[nk - 1]) {
        std::memcpy(out, ctrl + static_cast<int64_t>(nk - 1) * dim, static_cast<size_t>(dim) * sizeof(double));
        return;
    }
    const int32_t i = static_cast<int32_t>(std::upper_bound(knots, knots + nk, time) - knots);
    const double left = knots[i - 1];
    const double right = knots[i];
    const double prev = (i >= 2) ? knots[i - 2] : knots[0];
    const double following = (i + 1 < nk) ? knots[i + 1] : knots[nk - 1];
    const double* a = (i >= 2) ? (ctrl + static_cast<int64_t>(i - 2) * dim) : ctrl;
    const double* b = ctrl + static_cast<int64_t>(i - 1) * dim;
    const double* c = ctrl + static_cast<int64_t>(i) * dim;
    const double u = (time - left) / (right - left);
    const double w1 = (time - prev) / (right - prev);
    const double w2 = (time - left) / (following - left);
    for (int32_t d = 0; d < dim; ++d) {
        const double f1 = a[d] + (b[d] - a[d]) * w1;
        const double f2 = b[d] + (c[d] - b[d]) * w2;
        out[d] = f1 + (f2 - f1) * u;
    }
}

inline void gr2_mat4_mul(const double* a, const double* b, double* out) {
    for (int r = 0; r < 4; ++r) {
        const double a0 = a[r * 4 + 0];
        const double a1 = a[r * 4 + 1];
        const double a2 = a[r * 4 + 2];
        const double a3 = a[r * 4 + 3];
        for (int c = 0; c < 4; ++c) {
            out[r * 4 + c] =
                ((a0 * b[0 * 4 + c] + a1 * b[1 * 4 + c]) + a2 * b[2 * 4 + c]) + a3 * b[3 * 4 + c];
        }
    }
}

}  // namespace

// Exact replacement for formats/forza_gr2.py:Model.deltas(tracks, time).
// Computes all n_mesh 4x4 deformation matrices (basis @ world[idx] @ iw_inv[m]) in one C++ call.
DSFF_API int32_t dsff_gr2_deltas(
    int32_t n_bones,
    const int32_t* parents,
    const uint8_t* is_const,
    const double* const_mats,
    const int32_t* knot_offs,
    const int32_t* ctrl_offs,
    const double* knots,
    const double* controls,
    const double* basis,
    const double* basis_inv,
    int32_t n_mesh,
    const int32_t* mesh_bone_idx,
    const double* inverse_world,
    double time,
    double* out
) {
    if (n_bones < 0 || n_mesh < 0 || !basis || !basis_inv) return -2;
    if (n_mesh == 0) return 0;
    if (n_bones == 0 || !parents || !is_const || !const_mats || !knot_offs || !ctrl_offs || !mesh_bone_idx ||
        !inverse_world || !out) {
        return -2;
    }

    double world_stk[128 * 16];
    size_t world_bytes = 0;
    if (n_bones > 128 && !dsff_mul_size(static_cast<uint64_t>(n_bones) * 16u, sizeof(double), world_bytes)) {
        return -1;
    }
    double* world = (n_bones <= 128) ? world_stk : static_cast<double*>(std::malloc(world_bytes));
    if (!world) return -1;

    for (int32_t b = 0; b < n_bones; ++b) {
        double local[16];
        if (is_const[b]) {
            std::memcpy(local, const_mats + static_cast<int64_t>(b) * 16, 16u * sizeof(double));
        } else {
            double pos[3], ori[4], scl[9];
            const int32_t c_pos = b * 3 + 0;
            const int32_t c_ori = b * 3 + 1;
            const int32_t c_scl = b * 3 + 2;
            gr2_sample_curve(
                knots + knot_offs[c_pos], knot_offs[c_pos + 1] - knot_offs[c_pos], controls + ctrl_offs[c_pos], 3, time, pos
            );
            gr2_sample_curve(
                knots + knot_offs[c_ori], knot_offs[c_ori + 1] - knot_offs[c_ori], controls + ctrl_offs[c_ori], 4, time, ori
            );
            gr2_sample_curve(
                knots + knot_offs[c_scl], knot_offs[c_scl + 1] - knot_offs[c_scl], controls + ctrl_offs[c_scl], 9, time, scl
            );
            const double n_ori = std::sqrt((ori[0] * ori[0] + ori[1] * ori[1]) + (ori[2] * ori[2] + ori[3] * ori[3]));
            const double x = ori[0] / n_ori, y = ori[1] / n_ori, z = ori[2] / n_ori, w = ori[3] / n_ori;
            const double xx = x * x, yy = y * y, zz = z * z;
            const double xy = x * y, xz = x * z, yz = y * z;
            const double xw = x * w, yw = y * w, zw = z * w;
            const double r00 = 1.0 - 2.0 * (yy + zz), r01 = 2.0 * (xy - zw), r02 = 2.0 * (xz + yw);
            const double r10 = 2.0 * (xy + zw), r11 = 1.0 - 2.0 * (xx + zz), r12 = 2.0 * (yz - xw);
            const double r20 = 2.0 * (xz - yw), r21 = 2.0 * (yz + xw), r22 = 1.0 - 2.0 * (xx + yy);
            local[0] = r00 * scl[0] + r01 * scl[1] + r02 * scl[2];
            local[1] = r00 * scl[3] + r01 * scl[4] + r02 * scl[5];
            local[2] = r00 * scl[6] + r01 * scl[7] + r02 * scl[8];
            local[3] = pos[0];
            local[4] = r10 * scl[0] + r11 * scl[1] + r12 * scl[2];
            local[5] = r10 * scl[3] + r11 * scl[4] + r12 * scl[5];
            local[6] = r10 * scl[6] + r11 * scl[7] + r12 * scl[8];
            local[7] = pos[1];
            local[8] = r20 * scl[0] + r21 * scl[1] + r22 * scl[2];
            local[9] = r20 * scl[3] + r21 * scl[4] + r22 * scl[5];
            local[10] = r20 * scl[6] + r21 * scl[7] + r22 * scl[8];
            local[11] = pos[2];
            local[12] = 0.0;
            local[13] = 0.0;
            local[14] = 0.0;
            local[15] = 1.0;
        }
        const int32_t par = parents[b];
        if (par == -1) {
            std::memcpy(world + static_cast<int64_t>(b) * 16, local, 16u * sizeof(double));
        } else if (par >= 0 && par < b) {
            gr2_mat4_mul(world + static_cast<int64_t>(par) * 16, local, world + static_cast<int64_t>(b) * 16);
        } else {
            if (world != world_stk) std::free(world);
            return -2;
        }
    }

    for (int32_t m = 0; m < n_mesh; ++m) {
        const int32_t bi = mesh_bone_idx[m];
        if (bi < 0 || bi >= n_bones) {
            if (world != world_stk) std::free(world);
            return -2;
        }
        double tmp1[16], tmp2[16];
        gr2_mat4_mul(basis, world + static_cast<int64_t>(bi) * 16, tmp1);
        gr2_mat4_mul(tmp1, inverse_world + static_cast<int64_t>(m) * 16, tmp2);
        gr2_mat4_mul(tmp2, basis_inv, out + static_cast<int64_t>(m) * 16);
    }

    if (world != world_stk) std::free(world);
    return 0;
}

// Single-pass first-occurrence vertex index remapping matching forza2dsf/geometry.py:_remap_uniform_sub.
// Updates `remap` (int32, length n_pool, -1 = unseen) in place; on merge overflow rolls back and returns -3.
// Returns count of newly added vertices (>= 0), or -2 on invalid args.
DSFF_API int64_t dsff_remap_indices_i32(
    int32_t* remap,
    int64_t n_pool,
    const int32_t* flat_i,
    int64_t n_flat,
    int32_t cur_verts,
    int32_t max_verts,
    int32_t* out_idx,
    int32_t* out_new_i,
    int32_t* out_first_pos
) {
    if (n_pool < 0 || n_flat < 0 || cur_verts < 0) return -2;
    if (n_flat == 0) return 0;
    if (!remap || !flat_i || !out_idx || !out_new_i || !out_first_pos) return -2;

    const bool check_max = (max_verts >= 0);
    int64_t n_new = 0;
    for (int64_t p = 0; p < n_flat; ++p) {
        const int32_t vi = flat_i[p];
        if (vi < 0 || vi >= n_pool) {
            for (int64_t r = 0; r < n_new; ++r) remap[out_new_i[r]] = -1;
            return -2;
        }
        int32_t mapped = remap[vi];
        if (mapped < 0) {
            if (check_max && static_cast<int64_t>(cur_verts) + n_new >= static_cast<int64_t>(max_verts)) {
                for (int64_t r = 0; r < n_new; ++r) remap[out_new_i[r]] = -1;
                return -3;
            }
            mapped = static_cast<int32_t>(cur_verts + n_new);
            remap[vi] = mapped;
            out_new_i[n_new] = vi;
            out_first_pos[n_new] = static_cast<int32_t>(p);
            ++n_new;
        }
        out_idx[p] = mapped;
    }
    return n_new;
}

namespace {

inline uint64_t hash_u64(uint64_t x) {
    x ^= x >> 30;
    x *= 0xBF58476D1CE4E5B9ULL;
    x ^= x >> 27;
    x *= 0x94D049BB133111EBULL;
    x ^= x >> 31;
    return x;
}

inline int32_t pack_one_vertex(
    uint8_t* dst,
    int32_t stride,
    double px,
    double py,
    double pz,
    double nx0,
    double ny0,
    double nz0,
    double u0,
    double v0,
    double u1,
    double v1,
    const uint8_t* s9_i,
    double sky_v,
    double position_scale,
    uint16_t f16_w30
) {
    constexpr double PI = 3.141592653589793238462643383279502884;
    constexpr uint16_t F16_ONE = 0x3C00U;

    if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz) && std::isfinite(sky_v) &&
          std::isfinite(nx0) && std::isfinite(ny0) && std::isfinite(nz0)) ||
        std::isnan(u0) || std::isnan(v0)) {
        return 1;
    }
    if (stride == 32 && (std::isnan(u1) || std::isnan(v1))) return 1;

    const double px_s = px * position_scale;
    const double py_s = py * position_scale;
    const double pz_s = pz * position_scale;
    if (!(std::isfinite(px_s) && std::isfinite(py_s) && std::isfinite(pz_s))) return 1;
    write_le16(dst + 0, static_cast<uint16_t>(clamp_i16_rint(px_s)));
    write_le16(dst + 2, static_cast<uint16_t>(clamp_i16_rint(py_s)));
    write_le16(dst + 4, static_cast<uint16_t>(clamp_i16_rint(pz_s)));
    double sw = std::nearbyint(sky_v * 4096.0);
    if (sw < 0.0) sw = 0.0;
    else if (sw > 4096.0) sw = 4096.0;
    write_le16(dst + 6, static_cast<uint16_t>(static_cast<int16_t>(sw)));

    double len = std::sqrt((nx0 * nx0 + ny0 * ny0) + nz0 * nz0);
    if (!std::isfinite(len)) return 1;
    if (len == 0.0) len = 1.0;
    const double nx = nx0 / len;
    double ny = ny0 / len;
    const double nz = nz0 / len;
    if (ny < -1.0) ny = -1.0;
    else if (ny > 1.0) ny = 1.0;
    const double polar = std::acos(ny);
    const double azimuth = std::atan2(nx, nz);
    double s5_0 = std::nearbyint(128.0 + (polar / PI) * 127.0);
    if (s5_0 < 0.0) s5_0 = 0.0;
    else if (s5_0 > 255.0) s5_0 = 255.0;
    const uint8_t b_pol = static_cast<uint8_t>(s5_0);
    const uint8_t b_azi = static_cast<uint8_t>(
        static_cast<int64_t>(std::nearbyint(128.0 + (azimuth / PI) * 128.0)) & 0xFF
    );

    if (stride == 32) {
        write_le16(dst + 8, f64_to_f16_bits(u0));
        write_le16(dst + 10, f64_to_f16_bits(v0));
        write_le16(dst + 12, f64_to_f16_bits(u1));
        write_le16(dst + 14, f64_to_f16_bits(v1));
        std::memcpy(dst + 16, s9_i, 4);
        dst[20] = b_pol;
        dst[21] = b_azi;
        dst[22] = 128;
        dst[23] = 128;
        write_le16(dst + 24, f64_to_f16_bits(px));
        write_le16(dst + 26, f64_to_f16_bits(py));
        write_le16(dst + 28, f64_to_f16_bits(pz));
        write_le16(dst + 30, f16_w30);
    } else if (stride == 28) {
        write_le16(dst + 8, f64_to_f16_bits(u0));
        write_le16(dst + 10, f64_to_f16_bits(v0));
        std::memcpy(dst + 12, s9_i, 4);
        dst[16] = b_pol;
        dst[17] = b_azi;
        dst[18] = 128;
        dst[19] = 128;
        write_le16(dst + 20, f64_to_f16_bits(px));
        write_le16(dst + 22, f64_to_f16_bits(py));
        write_le16(dst + 24, f64_to_f16_bits(pz));
        write_le16(dst + 26, F16_ONE);
    } else {
        write_le16(dst + 8, f64_to_f16_bits(u0));
        write_le16(dst + 10, f64_to_f16_bits(v0));
        std::memcpy(dst + 12, s9_i, 4);
        dst[16] = b_pol;
        dst[17] = b_azi;
        dst[18] = 128;
        dst[19] = 128;
    }
    return 0;
}

}  // namespace

// O(n_flat) single-use first-occurrence remapper without allocating an n_pool array.
// Supports uniform (tri_gid == nullptr), multi-group (tri_gid != nullptr, per triangle),
// or per-corner secondary key (corner_key != nullptr, e.g. quantised tyre UV).
// Returns n_new (>= 0), -3 on merge overflow (when max_verts >= 0), -2 bad args, -1 OOM.
DSFF_API int64_t dsff_remap_sub_local(
    const int32_t* flat_i,
    int64_t n_flat,
    int64_t n_pool,
    const int32_t* tri_gid,
    const int64_t* corner_key,
    int32_t cur_verts,
    int32_t max_verts,
    int32_t* out_idx,
    int32_t* out_new_i,
    int32_t* out_first_pos,
    int32_t* out_new_gid
) {
    if (n_flat < 0 || n_pool < 0 || cur_verts < 0) return -2;
    if (n_flat == 0) return 0;
    if (!flat_i || !out_idx || !out_new_i || !out_first_pos) return -2;

    struct Slot {
        uint64_t k0;
        int64_t k1;
        int32_t val;
    };
    size_t cap = 16;
    if (static_cast<uint64_t>(n_flat) > (UINT64_MAX / 2u) ||
        !dsff_pow2_cap(static_cast<uint64_t>(n_flat) * 2u, sizeof(Slot), cap, 16u)) {
        return -1;
    }
    const size_t mask = cap - 1;
    Slot stk[2048];
    Slot* tab = (cap <= 2048) ? stk : static_cast<Slot*>(std::malloc(cap * sizeof(Slot)));
    if (!tab) return -1;
    for (size_t i = 0; i < cap; ++i) tab[i].val = -1;

    const bool check_max = (max_verts >= 0);
    const bool has_tri_gid = (tri_gid != nullptr);
    const bool has_ckey = (corner_key != nullptr);
    int64_t n_new = 0;

    for (int64_t p = 0; p < n_flat; ++p) {
        const int32_t vi = flat_i[p];
        if (vi < 0 || vi >= n_pool) {
            if (tab != stk) std::free(tab);
            return -2;
        }
        const int32_t gid = has_tri_gid ? tri_gid[p / 3] : 0;
        const uint64_t k0 = (static_cast<uint64_t>(static_cast<uint32_t>(vi)) << 32) |
                            static_cast<uint64_t>(static_cast<uint32_t>(gid));
        const int64_t k1 = has_ckey ? corner_key[p] : 0;
        uint64_t h = hash_u64(k0 ^ (has_ckey ? static_cast<uint64_t>(k1) * 0x9E3779B185EBCA87ULL : 0ULL));
        size_t pos = static_cast<size_t>(h) & mask;
        int32_t mapped = -1;
        while (true) {
            const int32_t v = tab[pos].val;
            if (v < 0) {
                if (check_max && static_cast<int64_t>(cur_verts) + n_new >= static_cast<int64_t>(max_verts)) {
                    if (tab != stk) std::free(tab);
                    return -3;
                }
                mapped = static_cast<int32_t>(cur_verts + n_new);
                tab[pos].k0 = k0;
                tab[pos].k1 = k1;
                tab[pos].val = mapped;
                out_new_i[n_new] = vi;
                out_first_pos[n_new] = static_cast<int32_t>(p);
                if (out_new_gid) out_new_gid[n_new] = gid;
                ++n_new;
                break;
            }
            if (tab[pos].k0 == k0 && (!has_ckey || tab[pos].k1 == k1)) {
                mapped = v;
                break;
            }
            pos = (pos + 1) & mask;
        }
        out_idx[p] = mapped;
    }

    if (tab != stk) std::free(tab);
    return n_new;
}

// Single-pass multi-group remapper updating per-gid int32 remap arrays (length n_pool) in place.
// gid_remaps: array of n_gids pointers (each int32_t[n_pool], -1 = unseen).
// On merge overflow rolls back all new entries and returns -3.
DSFF_API int64_t dsff_remap_sub_multi(
    void* const* gid_remaps,
    int32_t n_gids,
    int64_t n_pool,
    const int32_t* flat_i,
    const int32_t* tri_gid,
    int64_t n_flat,
    int32_t cur_verts,
    int32_t max_verts,
    int32_t* out_idx,
    int32_t* out_new_i,
    int32_t* out_first_pos,
    int32_t* out_new_gid
) {
    if (n_gids <= 0 || n_pool < 0 || n_flat < 0 || cur_verts < 0) return -2;
    if (n_flat == 0) return 0;
    if (!gid_remaps || !flat_i || !tri_gid || !out_idx || !out_new_i || !out_first_pos || !out_new_gid) return -2;

    const bool check_max = (max_verts >= 0);
    int64_t n_new = 0;

    auto rollback = [&]() {
        for (int64_t r = 0; r < n_new; ++r) {
            int32_t* rm = static_cast<int32_t*>(gid_remaps[out_new_gid[r]]);
            rm[out_new_i[r]] = -1;
        }
    };

    for (int64_t p = 0; p < n_flat; ++p) {
        const int32_t vi = flat_i[p];
        const int32_t gid = tri_gid[p / 3];
        if (vi < 0 || vi >= n_pool || gid < 0 || gid >= n_gids) {
            rollback();
            return -2;
        }
        int32_t* rm = static_cast<int32_t*>(gid_remaps[gid]);
        if (!rm) {
            rollback();
            return -2;
        }
        int32_t mapped = rm[vi];
        if (mapped < 0) {
            if (check_max && static_cast<int64_t>(cur_verts) + n_new >= static_cast<int64_t>(max_verts)) {
                rollback();
                return -3;
            }
            mapped = static_cast<int32_t>(cur_verts + n_new);
            rm[vi] = mapped;
            out_new_i[n_new] = vi;
            out_first_pos[n_new] = static_cast<int32_t>(p);
            out_new_gid[n_new] = gid;
            ++n_new;
        }
        out_idx[p] = mapped;
    }
    return n_new;
}

// Fused placement + UV0/UV1 + AO/sky + VDCL vertex packer for geometry.py.
// uv0_mode: 0=affine(p_uv0), 1=const(const_u, const_v), 2=gather(uv0_corners[first_pos[k]]),
//           3=raw p_uv0, 4=copy p_uv1.
// uv1_from_uv0_mode: 0=keep p_uv1, 1=copy uv0 for all, 2=copy uv0 where uv1_from_uv0_mask[k] != 0.
// wheel_mode: 0=body (-x, y+dy, -z+dz), 1=wheel (-(x-cx)*sx, (y-cy)*sr, -(z-cz)*sr; nrm / (sx,sr,sr)).
DSFF_API int32_t dsff_encode_sub_vertices(
    int32_t stride,
    const double* p_pos,
    const double* p_nrm,
    const double* p_uv0,
    const double* p_uv1,
    const uint8_t* p_ao,
    const double* baked_sky,
    int64_t n_pool,
    const int32_t* new_i,
    const int32_t* first_pos,
    int64_t n_new,
    int32_t wheel_mode,
    double dy,
    double dz,
    double w_cx,
    double w_cy,
    double w_cz,
    double w_sx,
    double w_sr,
    int32_t uv0_mode,
    double x_off,
    double x_scale,
    double y_off,
    double y_scale,
    double const_u,
    double const_v,
    const double* uv0_corners,
    int64_t n_uv0_corners,
    int32_t uv1_from_uv0_mode,
    const uint8_t* uv1_from_uv0_mask,
    const uint8_t* s9_table,
    const int32_t* s9_idx,
    int32_t n_s9,
    const double* angles_f64,
    double position_scale,
    double default_ao,
    double forza_ao_full,
    double sky_floor,
    double sky_range,
    uint8_t* out
) {
    if (stride != 32 && stride != 28 && stride != 20) return -2;
    if (n_new < 0 || n_pool < 0 || n_s9 <= 0 || !std::isfinite(position_scale)) return -2;
    if (n_new == 0) return 0;
    if (!p_pos || !p_nrm || !p_uv0 || !p_uv1 || !new_i || !s9_table || !out) return -2;
    if (uv0_mode == 2 && (!first_pos || !uv0_corners)) return -2;
    if (uv1_from_uv0_mode == 2 && !uv1_from_uv0_mask) return -2;

    constexpr uint16_t F16_ONE = 0x3C00U;
    for (int64_t k = 0; k < n_new; ++k) {
        const int32_t vi = new_i[k];
        if (vi < 0 || vi >= n_pool) return -2;

        double px, py, pz, nx0, ny0, nz0;
        const double* pp = p_pos + static_cast<int64_t>(vi) * 3;
        const double* pn = p_nrm + static_cast<int64_t>(vi) * 3;
        if (wheel_mode) {
            px = -(pp[0] - w_cx) * w_sx;
            py = (pp[1] - w_cy) * w_sr;
            pz = -(pp[2] - w_cz) * w_sr;
            nx0 = -pn[0] / w_sx;
            ny0 = pn[1] / w_sr;
            nz0 = -pn[2] / w_sr;
        } else {
            px = -pp[0];
            py = pp[1] + dy;
            pz = -pp[2] + dz;
            nx0 = -pn[0];
            ny0 = pn[1];
            nz0 = -pn[2];
        }

        const double* pu0 = p_uv0 + static_cast<int64_t>(vi) * 2;
        const double* pu1 = p_uv1 + static_cast<int64_t>(vi) * 2;
        double u0, v0;
        if (uv0_mode == 0) {
            u0 = pu0[0] * x_scale + x_off;
            v0 = pu0[1] * y_scale + y_off;
        } else if (uv0_mode == 1) {
            u0 = const_u;
            v0 = const_v;
        } else if (uv0_mode == 2) {
            const int32_t fp = first_pos[k];
            if (fp < 0 || fp >= n_uv0_corners) return -2;
            u0 = uv0_corners[static_cast<int64_t>(fp) * 2 + 0];
            v0 = uv0_corners[static_cast<int64_t>(fp) * 2 + 1];
        } else if (uv0_mode == 3) {
            u0 = pu0[0];
            v0 = pu0[1];
        } else {
            u0 = pu1[0];
            v0 = pu1[1];
        }

        double u1 = pu1[0], v1 = pu1[1];
        if (uv1_from_uv0_mode == 1 || (uv1_from_uv0_mode == 2 && uv1_from_uv0_mask[k] != 0)) {
            u1 = u0;
            v1 = v0;
        }

        double sky_v;
        if (baked_sky) {
            sky_v = baked_sky[vi];
        } else {
            double ao = default_ao;
            if (p_ao) {
                const double aov = static_cast<double>(p_ao[vi]) / forza_ao_full;
                ao = aov < 1.0 ? aov : 1.0;
            }
            const double len = std::sqrt((nx0 * nx0 + ny0 * ny0) + nz0 * nz0);
            const double denom = (len == 0.0) ? 1.0 : len;
            sky_v = ao * (sky_floor + sky_range * ((1.0 + ny0 / denom) / 2.0));
        }

        const int32_t si = s9_idx ? s9_idx[k] : 0;
        if (si < 0 || si >= n_s9) return -2;
        const uint8_t* s9_i = s9_table + static_cast<int64_t>(si) * 4;
        const uint16_t w30 = (stride == 32 && angles_f64)
            ? f64_to_f16_bits(angles_f64[k])
            : F16_ONE;

        const int32_t rc = pack_one_vertex(
            out + k * stride, stride, px, py, pz, nx0, ny0, nz0, u0, v0, u1, v1, s9_i, sky_v, position_scale, w30
        );
        if (rc != 0) return rc;
    }
    return 0;
}

// Exact bit-for-bit replacement for forza2dsf/wheels.py:TyreMap.uvs + round(..., 5).
// tris_pos: (n_tris, 3, 3) float64 in DSF wheel frame.
// Returns 0 on success, -3 if any corner is within 1e-8 of a 5-decimal rounding midpoint (Python fallback).
DSFF_API int32_t dsff_tyre_uvs(
    const double* tris_pos,
    int64_t n_tris,
    double r_in,
    double r_out,
    double x_min,
    double x_max,
    const double* tread_edges,
    int32_t n_tread,
    const double* side_edges,
    int32_t n_side,
    const double* tread_uv,
    const double* ring_uv,
    double* uv_out,
    int64_t* qkey_out
) {
    if (n_tris < 0 || n_tread < 2 || n_side < 2) return -2;
    if (n_tris == 0) return 0;
    if (!tris_pos || !tread_edges || !side_edges || !tread_uv || !ring_uv || !uv_out || !qkey_out) return -2;

    constexpr double PI = 3.141592653589793238462643383279502884;
    constexpr double RAD_TO_DEG = 180.0 / PI;
    const double r_span = r_out - r_in;
    const double x_span = x_max - x_min;
    const double u0 = tread_uv[0], u1 = tread_uv[1], v0 = tread_uv[2], v1 = tread_uv[3];
    const double cu = ring_uv[0], cv = ring_uv[1], ring_in = ring_uv[2], ring_out = ring_uv[3];

    auto round5 = [](double x, int32_t& q_out, double& r_out_v) -> bool {
        const double scaled = x * 100000.0;
        const double frac = scaled - std::floor(scaled);
        if (std::fabs(frac - 0.5) <= 1e-7) return false;
        const double qi = std::nearbyint(scaled);
        if (!(std::fabs(qi) < 2e9)) return false;
        q_out = static_cast<int32_t>(qi);
        r_out_v = qi / 100000.0;
        return true;
    };

    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris_pos + t * 9;
        const double ax = tr[0], ay = tr[1], az = tr[2];
        const double bx = tr[3], by = tr[4], bz = tr[5];
        const double cx = tr[6], cy = tr[7], cz = tr[8];
        const double e1x = bx - ax, e1y = by - ay, e1z = bz - az;
        const double e2x = cx - ax, e2y = cy - ay, e2z = cz - az;
        const double nx = e1y * e2z - e1z * e2y;
        const double ny = e1z * e2x - e1x * e2z;
        const double nz = e1x * e2y - e1y * e2x;
        double len = std::sqrt((nx * nx + ny * ny) + nz * nz);
        if (len == 0.0) len = 1.0;
        const bool side = (std::fabs(nx) / len) > 0.55;
        const double* edges = side ? side_edges : tread_edges;
        const int32_t n_e = side ? n_side : n_tread;

        const double sy = (ay + by) + cy;
        const double sz = (az + bz) + cz;
        double centre = (std::fabs(sy) + std::fabs(sz) > 1e-9) ? (std::atan2(sy, sz) * RAD_TO_DEG) : 0.0;
        double rem = std::fmod(centre - edges[0], 360.0);
        if (rem < 0.0) rem += 360.0;
        if (rem >= 360.0) rem = 0.0;
        centre = edges[0] + rem;

        int32_t j = 0;
        for (int32_t i = n_e - 2; i >= 0; --i) {
            if (edges[i] <= centre + 1e-6) {
                j = i;
                break;
            }
        }
        const double lo = edges[j];
        const double hi = edges[j + 1];
        const double span_lh = hi - lo;

        for (int c = 0; c < 3; ++c) {
            const double px = tr[c * 3 + 0], py = tr[c * 3 + 1], pz = tr[c * 3 + 2];
            double ang = std::atan2(py, pz) * RAD_TO_DEG;
            ang += 360.0 * std::nearbyint((centre - ang) / 360.0);
            double tv = (ang - lo) / span_lh;
            if (tv < 0.0) tv = 0.0;
            else if (tv > 1.0) tv = 1.0;

            double uv_u, uv_v;
            if (side) {
                const double r = std::hypot(py, pz);
                double f = (r - r_in) / r_span;
                if (f < 0.0) f = 0.0;
                else if (f > 1.0) f = 1.0;
                const double radius = ring_in + f * (ring_out - ring_in);
                const double phi = PI * (1.0 - tv);
                uv_u = cu + radius * std::cos(phi);
                uv_v = cv - radius * std::sin(phi);
            } else {
                const double f = (px - x_min) / x_span;
                uv_u = u0 + f * (u1 - u0);
                uv_v = v0 + tv * (v1 - v0);
            }
            int32_t qu = 0, qv = 0;
            double ru = 0.0, rv = 0.0;
            if (!round5(uv_u, qu, ru) || !round5(uv_v, qv, rv)) return -3;
            const int64_t idx = t * 3 + c;
            uv_out[idx * 2 + 0] = ru;
            uv_out[idx * 2 + 1] = rv;
            qkey_out[idx] = static_cast<int64_t>(
                (static_cast<uint64_t>(static_cast<uint32_t>(qu)) << 32) |
                static_cast<uint64_t>(static_cast<uint32_t>(qv))
            );
        }
    }
    return 0;
}
