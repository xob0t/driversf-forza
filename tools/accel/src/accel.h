#pragma once

#include <cstdint>
#include <cstdlib>
#include <cstring>

#ifdef _WIN32
#define DSFF_API extern "C" __declspec(dllexport)
#else
#define DSFF_API extern "C" __attribute__((visibility("default")))
#endif

constexpr int32_t DSFF_ACCEL_ABI_VERSION = 12;

DSFF_API int32_t dsff_accel_abi_version(void);
DSFF_API void dsff_accel_free(void* ptr);

template <typename T>
struct PodBuf {
    T* data = nullptr;
    int64_t len = 0;
    int64_t cap = 0;

    bool reserve(int64_t need) {
        if (need < 0) return false;
        if (need <= cap) return true;
        constexpr size_t max_elems = SIZE_MAX / sizeof(T);
        if (static_cast<size_t>(need) > max_elems) return false;
        int64_t ncap = cap ? cap : 256;
        while (ncap < need) {
            if (static_cast<size_t>(ncap) > max_elems / 2) {
                ncap = need;
                break;
            }
            ncap *= 2;
        }
        T* p = static_cast<T*>(std::realloc(data, static_cast<size_t>(ncap) * sizeof(T)));
        if (!p) return false;
        data = p;
        cap = ncap;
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
