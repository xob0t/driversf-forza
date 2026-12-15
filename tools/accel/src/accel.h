#pragma once

#include <cstdint>
#include <cstdlib>
#include <cstring>

#ifdef _WIN32
#define DSFF_API extern "C" __declspec(dllexport)
#else
#define DSFF_API extern "C"
#endif

constexpr int32_t DSFF_ACCEL_ABI_VERSION = 1;

DSFF_API int32_t dsff_accel_abi_version(void);
DSFF_API void dsff_accel_free(void* ptr);

template <typename T>
struct PodBuf {
    T* data = nullptr;
    int64_t len = 0;
    int64_t cap = 0;

    bool reserve(int64_t need) {
        if (need <= cap) return true;
        int64_t ncap = cap ? cap : 256;
        while (ncap < need) ncap *= 2;
        T* p = static_cast<T*>(std::realloc(data, static_cast<size_t>(ncap) * sizeof(T)));
        if (!p) return false;
        data = p;
        cap = ncap;
        return true;
    }

    bool push(const T& v) {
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
