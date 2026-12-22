#pragma once

#include <cstdint>
#include <cstdlib>
#include <cstring>

#ifdef _WIN32
#define DSFF_API extern "C" __declspec(dllexport)
#else
#define DSFF_API extern "C" __attribute__((visibility("default")))
#endif

constexpr int32_t DSFF_ACCEL_ABI_VERSION = 16;

DSFF_API int32_t dsff_accel_abi_version(void);
DSFF_API void dsff_accel_free(void* ptr);

inline bool dsff_mul_size(uint64_t count, size_t elem_size, size_t& bytes_out) {
    if (elem_size == 0) {
        bytes_out = 0;
        return true;
    }
    if (count > static_cast<uint64_t>(SIZE_MAX / elem_size)) return false;
    bytes_out = static_cast<size_t>(count) * elem_size;
    return true;
}

inline bool dsff_pow2_cap(uint64_t min_cap, size_t elem_size, size_t& cap_out, uint64_t start_cap = 16u) {
    if (elem_size == 0) return false;
    const uint64_t max_elems = static_cast<uint64_t>(SIZE_MAX / elem_size);
    if (min_cap > max_elems || start_cap > max_elems) return false;
    uint64_t cap = start_cap;
    while (cap < min_cap) {
        if (cap > max_elems / 2u) return false;
        cap <<= 1;
    }
    cap_out = static_cast<size_t>(cap);
    return true;
}

template <typename T>
struct PodBuf {
    T* data = nullptr;
    int64_t len = 0;
    int64_t cap = 0;

    bool reserve(int64_t need) {
        if (need < 0) return false;
        if (need <= cap) return true;
        constexpr uint64_t max_elems = static_cast<uint64_t>(SIZE_MAX / sizeof(T));
        const uint64_t uneed = static_cast<uint64_t>(need);
        if (uneed > max_elems) return false;
        uint64_t ncap = cap > 0 ? static_cast<uint64_t>(cap) : 256u;
        while (ncap < uneed) {
            if (ncap > max_elems / 2u) {
                ncap = uneed;
                break;
            }
            ncap *= 2u;
        }
        if (ncap > static_cast<uint64_t>(INT64_MAX)) return false;
        T* p = static_cast<T*>(std::realloc(data, static_cast<size_t>(ncap) * sizeof(T)));
        if (!p) return false;
        data = p;
        cap = static_cast<int64_t>(ncap);
        return true;
    }

    bool push(const T& v) {
        if (len < 0 || len == INT64_MAX) return false;
        if (len >= cap && !reserve(len + 1)) return false;
        data[len++] = v;
        return true;
    }

    T* release() {
        T* p = data;
        data = nullptr;
        len = 0;
        cap = 0;
        return p;
    }

    void destroy() {
        std::free(data);
        data = nullptr;
        len = 0;
        cap = 0;
    }
};
