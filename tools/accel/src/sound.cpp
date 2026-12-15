#include "accel.h"

#include <cmath>

static inline double interp_grid(double x, const double* grid, double inv_dx, int32_t grid_n, const double* ys) {
    if (x <= grid[0]) return ys[0];
    if (x >= grid[grid_n - 1]) return ys[grid_n - 1];
    int32_t i = static_cast<int32_t>((x - grid[0]) * inv_dx);
    if (i < 0) i = 0;
    else if (i >= grid_n - 1) i = grid_n - 2;
    while (i + 1 < grid_n - 1 && grid[i + 1] <= x) ++i;
    while (i > 0 && grid[i] > x) --i;
    const double x0 = grid[i];
    const double x1 = grid[i + 1];
    const double slope = (ys[i + 1] - ys[i]) / (x1 - x0);
    return slope * (x - x0) + ys[i];
}

// Single-pass audio loop synthesizer matching engine_sound.render_sweep.
// Returns 0 on success, -2 on invalid inputs (empty src, short grid, non-finite/negative step) without mutating out.
DSFF_API int32_t dsff_sound_sweep_loop(
    const double* bank_rpm,
    int64_t n,
    const double* grid,
    int32_t grid_n,
    const double* xf_grid,
    const double* vol_grid,
    const double* step_grid,
    const double* src,
    int64_t n_src,
    double* out
) {
    if (n <= 0) return 0;
    if (n_src <= 0 || grid_n < 2) return -2;
    for (int32_t i = 0; i < grid_n; ++i) {
        if (!std::isfinite(grid[i]) || !std::isfinite(step_grid[i]) || step_grid[i] < 0.0) return -2;
        if (i > 0 && grid[i] < grid[i - 1]) return -2;
    }
    const double n_src_d = static_cast<double>(n_src);
    const double span = grid[grid_n - 1] - grid[0];
    const double inv_dx = span > 0.0 ? (static_cast<double>(grid_n - 1) / span) : 0.0;
    // Validate phase remains finite before mutating `out`.
    double check_cum = 0.0;
    for (int64_t i = 0; i < n; ++i) {
        if (!std::isfinite(bank_rpm[i])) return -2;
        check_cum += interp_grid(bank_rpm[i], grid, inv_dx, grid_n, step_grid);
    }
    if (!std::isfinite(check_cum)) return -2;

    double cum = 0.0;
    for (int64_t i = 0; i < n; ++i) {
        const double rpm = bank_rpm[i];
        cum += interp_grid(rpm, grid, inv_dx, grid_n, step_grid);
        double xf = 1.0;
        if (xf_grid) {
            xf = interp_grid(rpm, grid, inv_dx, grid_n, xf_grid);
            if (!(xf > 0.0)) continue;
        }
        const double pos = std::fmod(cum, n_src_d);
        if (!(pos >= 0.0 && pos < n_src_d)) continue;
        const int64_t i0 = static_cast<int64_t>(pos);
        const double frac = pos - static_cast<double>(i0);
        const int64_t i1 = (i0 + 1 == n_src) ? 0 : (i0 + 1);
        const double vol = interp_grid(rpm, grid, inv_dx, grid_n, vol_grid);
        const double sample = src[i0] * (1.0 - frac) + src[i1] * frac;
        out[i] += xf_grid ? ((xf * vol) * sample) : (vol * sample);
    }
    return 0;
}

static constexpr int32_t IMA_STEPS[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767
};

static constexpr int32_t IMA_INDEX_ADJ[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

// Exact bit-for-bit replacement for wwise_bank._encode_blocks.
// x: (n_lanes, 64) int32; start: (n_lanes,) int32
// nibs_out: (n_lanes, 64) int32; end_idx_out: (n_lanes,) int64; err_out: (n_lanes,) float64
DSFF_API void dsff_ima_encode_blocks(
    const int32_t* x,
    const int32_t* start,
    int64_t n_lanes,
    int32_t* nibs_out,
    int64_t* end_idx_out,
    double* err_out
) {
    for (int64_t l = 0; l < n_lanes; ++l) {
        const int32_t* row = x + l * 64;
        int32_t* nibs = nibs_out + l * 64;
        int32_t pred = row[0];
        int32_t idx = start[l];
        double err = 0.0;
        for (int i = 1; i < 64; ++i) {
            const int32_t step = IMA_STEPS[idx];
            const int32_t xi = row[i];
            const int32_t d = xi - pred;
            const int32_t ad = d < 0 ? -d : d;
            int32_t mag = (ad * 4) / step;
            if (mag > 7) mag = 7;
            const int32_t diff = ((mag * 2 + 1) * step) >> 3;
            if (d < 0) {
                pred -= diff;
                nibs[i - 1] = 8 | mag;
            } else {
                pred += diff;
                nibs[i - 1] = mag;
            }
            if (pred < -32768) pred = -32768;
            else if (pred > 32767) pred = 32767;
            idx += IMA_INDEX_ADJ[mag];
            if (idx < 0) idx = 0;
            else if (idx > 88) idx = 88;
            const double e = static_cast<double>(xi - pred);
            err += e * e;
        }
        nibs[63] = 0;
        end_idx_out[l] = idx;
        err_out[l] = err;
    }
}

// Exact bit-for-bit replacement for wwise_bank.decode_ima_arrays.
// raw: (n_blocks, 36) uint8; out: (n_blocks, 64) int64
DSFF_API void dsff_ima_decode_blocks(
    const uint8_t* raw,
    int64_t n_blocks,
    int64_t* out
) {
    for (int64_t b = 0; b < n_blocks; ++b) {
        const uint8_t* blk = raw + b * 36;
        int64_t* dst = out + b * 64;
        int32_t pred = static_cast<int16_t>(static_cast<uint16_t>(blk[0]) | (static_cast<uint16_t>(blk[1]) << 8));
        int32_t idx = blk[2] > 88 ? 88 : blk[2];
        dst[0] = pred;
        const uint8_t* body = blk + 4;
        for (int i = 0; i < 63; ++i) {
            const uint8_t byte = body[i >> 1];
            const int32_t nib = (i & 1) ? (byte >> 4) : (byte & 0xF);
            const int32_t m = nib & 7;
            const int32_t d = ((m * 2 + 1) * IMA_STEPS[idx]) >> 3;
            pred = (nib & 8) ? (pred - d) : (pred + d);
            if (pred < -32768) pred = -32768;
            else if (pred > 32767) pred = 32767;
            idx += IMA_INDEX_ADJ[m];
            if (idx < 0) idx = 0;
            else if (idx > 88) idx = 88;
            dst[i + 1] = pred;
        }
    }
}
