#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <cstring>

// Exact bit-for-bit native accelerators for:
//   - formats/carbin.py (_decode_pool, SubSection._decode_triangles_array)
//   - formats/oodle1.py (decompress)
// Portable C++17 (MSVC x64 /fp:precise and Emscripten wasm32 -fno-fast-math -ffp-contract=off).

namespace {

inline int16_t read_be_i16(const uint8_t* p) {
    const uint16_t u = (static_cast<uint16_t>(p[0]) << 8) | static_cast<uint16_t>(p[1]);
    return static_cast<int16_t>(u);
}

inline uint16_t read_be_u16(const uint8_t* p) {
    return (static_cast<uint16_t>(p[0]) << 8) | static_cast<uint16_t>(p[1]);
}

inline uint32_t read_be_u32(const uint8_t* p) {
    return (static_cast<uint32_t>(p[0]) << 24) |
           (static_cast<uint32_t>(p[1]) << 16) |
           (static_cast<uint32_t>(p[2]) << 8) |
           static_cast<uint32_t>(p[3]);
}

inline uint32_t read_le_u32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) |
           (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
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

}  // namespace

// Single-pass exact Forza carbin vertex pool decoder matching formats/carbin.py:_decode_pool.
DSFF_API int32_t dsff_carbin_decode_pool(
    const uint8_t* raw,
    int64_t count,
    int32_t size,
    const double* target_min,
    const double* target_max,
    const double* offset,
    double* pos_out,
    double* nrm_out,
    double* uv0_out,
    double* uv1_out,
    uint8_t* ao_out,
    uint8_t* extra_out,
    int16_t* quat_out,
    double* pos_step_out
) {
    if (count < 0 || (size != 28 && size != 32)) return -2;
    if (count == 0) {
        if (pos_step_out) {
            pos_step_out[0] = 0.0;
            pos_step_out[1] = 0.0;
            pos_step_out[2] = 0.0;
        }
        return 0;
    }
    if (!raw || !target_min || !target_max || !offset || !pos_out || !nrm_out ||
        !uv0_out || !uv1_out || !ao_out || !extra_out || !quat_out || !pos_step_out) {
        return -2;
    }

    const int32_t extra_len = size - 24;
    double lo[3] = {0.0, 0.0, 0.0};
    double hi[3] = {0.0, 0.0, 0.0};
    double max_abs_scale = 0.0;

    for (int64_t i = 0; i < count; ++i) {
        const uint8_t* v = raw + i * size;
        const int16_t x = read_be_i16(v + 0);
        const int16_t y = read_be_i16(v + 2);
        const int16_t z = read_be_i16(v + 4);
        const int16_t s = read_be_i16(v + 6);

        const double scale = static_cast<double>(s) / 32767.0;
        const double abs_s = std::fabs(scale);
        if (abs_s > max_abs_scale) max_abs_scale = abs_s;

        const double sx = (static_cast<double>(x) / 32767.0) * scale;
        const double sy = (static_cast<double>(y) / 32767.0) * scale;
        const double sz = (static_cast<double>(z) / 32767.0) * scale;

        pos_out[i * 3 + 0] = sx;
        pos_out[i * 3 + 1] = sy;
        pos_out[i * 3 + 2] = sz;
        if (i == 0) {
            lo[0] = hi[0] = sx;
            lo[1] = hi[1] = sy;
            lo[2] = hi[2] = sz;
        } else {
            if (sx < lo[0]) lo[0] = sx;
            if (sx > hi[0]) hi[0] = sx;
            if (sy < lo[1]) lo[1] = sy;
            if (sy > hi[1]) hi[1] = sy;
            if (sz < lo[2]) lo[2] = sz;
            if (sz > hi[2]) hi[2] = sz;
        }

        uv0_out[i * 2 + 0] = static_cast<double>(read_be_u16(v + 8)) / 65535.0;
        uv0_out[i * 2 + 1] = static_cast<double>(read_be_u16(v + 10)) / 65535.0;
        uv1_out[i * 2 + 0] = static_cast<double>(read_be_u16(v + 12)) / 65535.0;
        uv1_out[i * 2 + 1] = static_cast<double>(read_be_u16(v + 14)) / 65535.0;

        const int16_t q0 = read_be_i16(v + 16);
        const int16_t q1 = read_be_i16(v + 18);
        const int16_t q2 = read_be_i16(v + 20);
        const int16_t q3 = read_be_i16(v + 22);
        quat_out[i * 4 + 0] = q0;
        quat_out[i * 4 + 1] = q1;
        quat_out[i * 4 + 2] = q2;
        quat_out[i * 4 + 3] = q3;

        double qx = static_cast<double>(q0) / 32767.0;
        double qy = static_cast<double>(q1) / 32767.0;
        double qz = static_cast<double>(q2) / 32767.0;
        double qw = static_cast<double>(q3) / 32767.0;
        if (qw < 0.0) {
            qx = -qx;
            qy = -qy;
            qz = -qz;
            qw = -qw;
        }
        const double n0 = 1.0 - 2.0 * (qy * qy + qz * qz);
        const double n1 = 2.0 * (qx * qy + qw * qz);
        const double n2 = 2.0 * (qx * qz - qw * qy);
        double length = std::sqrt(neumaier3(n0 * n0, n1 * n1, n2 * n2));
        if (length == 0.0) length = 1.0;
        nrm_out[i * 3 + 0] = n0 / length;
        nrm_out[i * 3 + 1] = n1 / length;
        nrm_out[i * 3 + 2] = n2 / length;

        ao_out[i] = v[24];
        std::memcpy(extra_out + i * extra_len, v + 24, static_cast<size_t>(extra_len));
    }

    for (int a = 0; a < 3; ++a) {
        const double span = hi[a] - lo[a];
        const double tmin = target_min[a];
        const double tmax = target_max[a];
        const double off = offset[a];
        const double dt = tmax - tmin;
        if (std::fabs(span) > 1e-12) {
            const double lo_a = lo[a];
            for (int64_t i = 0; i < count; ++i) {
                const double t = (pos_out[i * 3 + a] - lo_a) / span;
                pos_out[i * 3 + a] = (tmin + t * dt) + off;
            }
            pos_step_out[a] = (std::fabs(dt) / std::fabs(span)) * (max_abs_scale / 32767.0);
        } else {
            const double val = (tmin + 0.0 * dt) + off;
            for (int64_t i = 0; i < count; ++i) {
                pos_out[i * 3 + a] = val;
            }
            pos_step_out[a] = 0.0;
        }
    }
    return 0;
}

// Direct big-endian raw index buffer -> (T, 3) int32 triangles matching SubSection._decode_triangles_array.
// Returns emitted triangle count (>= 0), or -2 on invalid arguments.
DSFF_API int64_t dsff_carbin_decode_indices(
    const uint8_t* raw,
    int64_t count,
    int32_t elem_size,
    int32_t index_type,
    int32_t* out_tris
) {
    if (count < 0 || (elem_size != 2 && elem_size != 4) || (index_type != 4 && index_type != 6)) {
        return -2;
    }
    if (count == 0) return 0;
    if (!raw || !out_tris) return -2;

    if (index_type == 4) {
        const int64_t n_tris = count / 3;
        const int64_t n_idx = n_tris * 3;
        if (elem_size == 2) {
            for (int64_t i = 0; i < n_idx; ++i) {
                out_tris[i] = static_cast<int32_t>(read_be_u16(raw + i * 2));
            }
        } else {
            for (int64_t i = 0; i < n_idx; ++i) {
                out_tris[i] = static_cast<int32_t>(read_be_u32(raw + i * 4));
            }
        }
        return n_tris;
    }

    if (count < 3) return 0;

    if (elem_size == 2) {
        int64_t out_n = 0;
        int64_t last_rst = -1;
        uint32_t v0 = read_be_u16(raw + 0);
        uint32_t v1 = read_be_u16(raw + 2);
        if (v0 == 0xFFFFu) last_rst = 0;
        if (v1 == 0xFFFFu) last_rst = 1;
        for (int64_t pos = 0; pos < count - 2; ++pos) {
            const uint32_t v2 = read_be_u16(raw + (pos + 2) * 2);
            if (v0 != 0xFFFFu && v1 != 0xFFFFu && v2 != 0xFFFFu && v0 != v1 && v0 != v2 && v1 != v2) {
                const bool odd = ((pos - (last_rst + 1)) & 1) != 0;
                int32_t* dst = out_tris + out_n * 3;
                dst[0] = static_cast<int32_t>(odd ? v1 : v0);
                dst[1] = static_cast<int32_t>(odd ? v0 : v1);
                dst[2] = static_cast<int32_t>(v2);
                ++out_n;
            }
            if (v2 == 0xFFFFu) last_rst = pos + 2;
            v0 = v1;
            v1 = v2;
        }
        return out_n;
    }

    // 32-bit indices: check whether 0xFFFF should also be treated as restart (matches Python).
    bool rst_u16 = true;
    for (int64_t i = 0; i < count; ++i) {
        const uint32_t v = read_be_u32(raw + i * 4);
        if (v != 0xFFFFFFu && v != 0xFFFFFFFFu && v > 0xFFFFu) {
            rst_u16 = false;
            break;
        }
    }
    auto is_rst = [rst_u16](uint32_t v) -> bool {
        return v == 0xFFFFFFu || v == 0xFFFFFFFFu || (rst_u16 && v == 0xFFFFu);
    };
    int64_t out_n = 0;
    int64_t last_rst = -1;
    uint32_t v0 = read_be_u32(raw + 0);
    uint32_t v1 = read_be_u32(raw + 4);
    bool r0 = is_rst(v0);
    bool r1 = is_rst(v1);
    if (r0) last_rst = 0;
    if (r1) last_rst = 1;
    for (int64_t pos = 0; pos < count - 2; ++pos) {
        const uint32_t v2 = read_be_u32(raw + (pos + 2) * 4);
        const bool r2 = is_rst(v2);
        if (!r0 && !r1 && !r2 && v0 != v1 && v0 != v2 && v1 != v2) {
            const bool odd = ((pos - (last_rst + 1)) & 1) != 0;
            int32_t* dst = out_tris + out_n * 3;
            dst[0] = static_cast<int32_t>(odd ? v1 : v0);
            dst[1] = static_cast<int32_t>(odd ? v0 : v1);
            dst[2] = static_cast<int32_t>(v2);
            ++out_n;
        }
        if (r2) last_rst = pos + 2;
        v0 = v1;
        v1 = v2;
        r0 = r1;
        r1 = r2;
    }
    return out_n;
}

// ============================================================================
// Exact C++ translation of formats/oodle1.py (Granny Oodle1 decompression).
// ============================================================================
namespace {

struct OodleDecoder {
    const uint8_t* data;
    int64_t data_len;
    int64_t pos;
    uint64_t value;
    uint64_t width;

    bool init(const uint8_t* d, int64_t n) {
        if (n <= 36) return false;
        data = d;
        data_len = n;
        pos = 36;
        value = static_cast<uint64_t>(d[36] >> 1);
        width = 128;
        return true;
    }

    inline int32_t read_raw(uint64_t count, const int32_t* ranges, int32_t ranges_len, int32_t& out_idx) {
        while (width <= 0x800000ULL) {
            if (pos + 1 >= data_len + 4) return -3;
            const uint64_t b0 = (pos < data_len) ? static_cast<uint64_t>(data[pos]) : 0ULL;
            const uint64_t b1 = (pos + 1 < data_len) ? static_cast<uint64_t>(data[pos + 1]) : 0ULL;
            value = (value << 8) | ((b0 & 1ULL) << 7) | (b1 >> 1);
            width <<= 8;
            ++pos;
        }
        if (count == 0 || count > width) return -2;
        const uint64_t unit = width / count;
        uint64_t symbol = value / unit;
        if (symbol >= count) symbol = count - 1;
        uint64_t start, end;
        if (!ranges) {
            out_idx = static_cast<int32_t>(symbol);
            start = symbol;
            end = symbol + 1;
        } else {
            // bisect_right(ranges, symbol) - 1
            int32_t lo = 0;
            int32_t hi = ranges_len;
            const int32_t sym32 = static_cast<int32_t>(symbol);
            while (lo < hi) {
                const int32_t mid = lo + ((hi - lo) >> 1);
                if (sym32 < ranges[mid]) hi = mid;
                else lo = mid + 1;
            }
            const int32_t idx = lo - 1;
            if (idx < 0 || idx + 1 >= ranges_len) return -2;
            out_idx = idx;
            start = static_cast<uint64_t>(ranges[idx]);
            end = static_cast<uint64_t>(ranges[idx + 1]);
        }
        value -= unit * start;
        width = (end == count) ? (width - unit * start) : (unit * (end - start));
        return 0;
    }
};

struct OodleWindow {
    int32_t capacity = 0;
    int32_t total = 4;
    int32_t interval = 4;
    int32_t next_update = 8;
    int32_t rescale = 256;
    int32_t limit = 128;
    PodBuf<int32_t> values;
    PodBuf<int32_t> weights;
    PodBuf<int32_t> ranges;

    bool init(int32_t maximum, int32_t cap) {
        capacity = cap + 1;
        total = 4;
        interval = 4;
        next_update = 8;
        int32_t r = 32 * maximum;
        if (r > 15160) r = 15160;
        if (r < 256) r = 256;
        rescale = r;
        if (maximum > 64) {
            const int32_t a = 2 * maximum;
            const int32_t b = rescale / 2 - 32;
            limit = (a < b) ? a : b;
        } else {
            limit = 128;
        }
        const int32_t init_cap = (capacity > 8 && capacity < 600) ? capacity : 16;
        if (!values.reserve(init_cap) || !weights.reserve(init_cap) || !ranges.reserve(init_cap + 1)) {
            return false;
        }
        values.len = 1;
        values.data[0] = 0;
        weights.len = 1;
        weights.data[0] = 4;
        ranges.len = 2;
        ranges.data[0] = 0;
        ranges.data[1] = 16384;
        return true;
    }

    void destroy() {
        values.destroy();
        weights.destroy();
        ranges.destroy();
    }

    void halve() {
        for (int64_t k = 0; k < weights.len; ++k) {
            weights.data[k] >>= 1;
        }
        int64_t i = 1;
        while (i < weights.len) {
            if (weights.data[i]) {
                ++i;
            } else {
                const int64_t last = weights.len - 1;
                values.data[i] = values.data[last];
                weights.data[i] = weights.data[last];
                --values.len;
                --weights.len;
            }
        }
        if (weights.len > 1) {
            int64_t best = 1;
            int32_t best_w = weights.data[1];
            for (int64_t k = 2; k < weights.len; ++k) {
                if (weights.data[k] > best_w) {
                    best_w = weights.data[k];
                    best = k;
                }
            }
            const int64_t last = weights.len - 1;
            std::swap(values.data[best], values.data[last]);
            std::swap(weights.data[best], weights.data[last]);
        }
        if (weights.len < capacity && weights.data[0] == 0) {
            weights.data[0] = 1;
        }
        int32_t s = 0;
        for (int64_t k = 0; k < weights.len; ++k) s += weights.data[k];
        total = s;
    }

    bool update() {
        if (next_update >= rescale) halve();
        if (total <= 0) return false;
        const int32_t scale = (8 * 16384) / total;
        if (!ranges.reserve(weights.len + 1)) return false;
        ranges.len = 0;
        int32_t acc = 0;
        ranges.data[ranges.len++] = 0;
        for (int64_t k = 0; k + 1 < weights.len; ++k) {
            acc += (weights.data[k] * scale) / 8;
            ranges.data[ranges.len++] = acc;
        }
        ranges.data[ranges.len++] = 16384;
        const int32_t doubled = interval * 2;
        interval = (doubled < limit) ? doubled : limit;
        next_update = total + interval;
        return true;
    }

    inline int32_t read(OodleDecoder& dec, int32_t count, int32_t& out_sym) {
        if (total >= next_update) {
            if (!update()) return -1;
        }
        int32_t i = 0;
        int32_t rc = dec.read_raw(16384, ranges.data, static_cast<int32_t>(ranges.len), i);
        if (rc != 0) return rc;
        weights.data[i] += 1;
        total += 1;
        if (i != 0) {
            out_sym = values.data[i];
            return 0;
        }
        const int64_t pending = ranges.len - 1;
        total += 2;
        if (weights.len > pending) {
            int32_t flag = 0;
            rc = dec.read_raw(2, nullptr, 0, flag);
            if (rc != 0) return rc;
            if (flag != 0) {
                int32_t rel = 0;
                rc = dec.read_raw(static_cast<uint64_t>(weights.len - pending), nullptr, 0, rel);
                if (rc != 0) return rc;
                const int64_t idx = pending + rel;
                weights.data[idx] += 2;
                out_sym = values.data[idx];
                return 0;
            }
        }
        int32_t sym = 0;
        rc = dec.read_raw(static_cast<uint64_t>(count), nullptr, 0, sym);
        if (rc != 0) return rc;
        if (!values.push(sym) || !weights.push(2)) return -1;
        if (weights.len == capacity) {
            total -= weights.data[0];
            weights.data[0] = 0;
        }
        out_sym = sym;
        return 0;
    }
};

static int32_t oodle_block(
    OodleDecoder& dec,
    uint8_t* output,
    int64_t& out_len,
    int64_t end,
    const uint8_t* param_bytes
) {
    const uint32_t limits = read_le_u32(param_bytes + 0);
    const uint32_t counts = read_le_u32(param_bytes + 4);
    const uint8_t sizes[4] = {param_bytes[8], param_bytes[9], param_bytes[10], param_bytes[11]};

    const int32_t alphabet = static_cast<int32_t>(limits & 511u);
    const uint32_t distance = limits >> 9;
    const int32_t low = static_cast<int32_t>((distance + 1u < 4u) ? (distance + 1u) : 4u);
    const int32_t mid = static_cast<int32_t>((distance / 4u + 1u < 256u) ? (distance / 4u + 1u) : 256u);
    const int32_t upper_max = static_cast<int32_t>(distance / 1024u);
    const int32_t upper_cap = static_cast<int32_t>((counts >> 19) + 1u);
    const int32_t lit_cap = static_cast<int32_t>(counts & 511u);

    OodleWindow lower;
    OodleWindow upper;
    OodleWindow literals[4];
    OodleWindow lengths[65];

    const int64_t n_mid_slots = static_cast<int64_t>(upper_max) + 2;
    OodleWindow** middle = static_cast<OodleWindow**>(std::calloc(static_cast<size_t>(n_mid_slots), sizeof(OodleWindow*)));

    auto cleanup = [&]() {
        lower.destroy();
        upper.destroy();
        for (int k = 0; k < 4; ++k) literals[k].destroy();
        for (int k = 0; k < 65; ++k) lengths[k].destroy();
        if (middle) {
            for (int64_t k = 0; k < n_mid_slots; ++k) {
                if (middle[k]) {
                    middle[k]->destroy();
                    std::free(middle[k]);
                }
            }
            std::free(middle);
        }
    };

    if (!middle || !lower.init(low - 1, low) || !upper.init(upper_max, upper_cap)) {
        cleanup();
        return -1;
    }
    for (int k = 0; k < 4; ++k) {
        if (!literals[k].init(alphabet - 1, lit_cap)) {
            cleanup();
            return -1;
        }
    }
    for (int k = 0; k < 65; ++k) {
        const int sidx = (3 - k / 16 > 0) ? (3 - k / 16) : 0;
        if (!lengths[k].init(64, static_cast<int32_t>(sizes[sidx]))) {
            cleanup();
            return -1;
        }
    }

    static constexpr int32_t LONG_LEN[4] = {128, 192, 256, 512};
    int32_t previous = 0;
    const int64_t start = out_len;
    while (out_len < end) {
        int32_t rc = lengths[previous].read(dec, 65, previous);
        if (rc != 0) {
            cleanup();
            return rc;
        }
        if (previous < 0 || previous >= 65) {
            cleanup();
            return -2;
        }
        if (previous == 0) {
            int32_t lit = 0;
            rc = literals[out_len & 3].read(dec, alphabet, lit);
            if (rc != 0) {
                cleanup();
                return rc;
            }
            if (lit < 0 || lit > 255) {
                cleanup();
                return -2;
            }
            output[out_len++] = static_cast<uint8_t>(lit);
            continue;
        }
        const int64_t length = (previous < 61) ? static_cast<int64_t>(previous + 1) : static_cast<int64_t>(LONG_LEN[previous - 61]);
        const int64_t written = out_len - start;
        const int64_t available = (static_cast<int64_t>(distance) < written) ? static_cast<int64_t>(distance) : written;
        int32_t a = 0, c = 0, b = 0;
        rc = lower.read(dec, low, a);
        if (rc != 0) {
            cleanup();
            return rc;
        }
        rc = upper.read(dec, static_cast<int32_t>(available / 1024 + 1), c);
        if (rc != 0) {
            cleanup();
            return rc;
        }
        if (c < 0 || c >= n_mid_slots) {
            cleanup();
            return -2;
        }
        if (!middle[c]) {
            OodleWindow* mw = static_cast<OodleWindow*>(std::calloc(1, sizeof(OodleWindow)));
            if (!mw || !mw->init(mid - 1, mid)) {
                if (mw) {
                    mw->destroy();
                    std::free(mw);
                }
                cleanup();
                return -1;
            }
            middle[c] = mw;
        }
        const int32_t b_cnt = static_cast<int32_t>((available / 4 + 1 < 256) ? (available / 4 + 1) : 256);
        rc = middle[c]->read(dec, b_cnt, b);
        if (rc != 0) {
            cleanup();
            return rc;
        }
        const int64_t offset = 1 + static_cast<int64_t>(a) + (static_cast<int64_t>(b) << 2) + (static_cast<int64_t>(c) << 10);
        if (offset <= 0 || offset > written || out_len + length > end) {
            cleanup();
            return -2;
        }
        uint8_t* dst = output + out_len;
        const uint8_t* src = dst - offset;
        for (int64_t k = 0; k < length; ++k) {
            dst[k] = src[k];
        }
        out_len += length;
    }

    cleanup();
    return 0;
}

}  // namespace

// Exact Oodle1 decompression matching formats/oodle1.py:decompress.
// Returns 0 on success, -1 on OOM, -2 on invalid stream/header, -3 on truncated stream.
DSFF_API int32_t dsff_oodle1_decompress(
    const uint8_t* data,
    int64_t data_len,
    int64_t stop16,
    int64_t stop8,
    int64_t size,
    uint8_t* out
) {
    if (!data || data_len <= 36 || stop16 < 0 || stop8 < stop16 || size < stop8) return -2;
    if (size > 0 && !out) return -2;
    OodleDecoder dec;
    if (!dec.init(data, data_len)) return -2;

    const int64_t ends[3] = {stop16, stop8, size};
    int64_t out_len = 0;
    for (int i = 0; i < 3; ++i) {
        if (out_len < ends[i]) {
            const int32_t rc = oodle_block(dec, out, out_len, ends[i], data + 12 * i);
            if (rc != 0) return rc;
        }
    }
    return 0;
}
