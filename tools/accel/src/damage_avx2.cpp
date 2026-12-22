#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <cstdint>
#include <immintrin.h>

namespace dsff_damage {

// Exact IEEE-754 non-FMA 4-wide AVX2 squared distance evaluation for GridHandle leaf/array scans.
// Compiled with /fp:precise /arch:AVX2 (zero FMA instructions; matches scalar (dx*dx + dy*dy) + dz*dz bit-for-bit).
void leaf_d2_avx2(
    double qx,
    double qy,
    double qz,
    const double* px,
    const double* py,
    const double* pz,
    int64_t n,
    double* out_d2
) {
    const __m256d vqx = _mm256_set1_pd(qx);
    const __m256d vqy = _mm256_set1_pd(qy);
    const __m256d vqz = _mm256_set1_pd(qz);
    int64_t i = 0;
    for (; i + 3 < n; i += 4) {
        const __m256d dx = _mm256_sub_pd(vqx, _mm256_loadu_pd(px + i));
        const __m256d dy = _mm256_sub_pd(vqy, _mm256_loadu_pd(py + i));
        const __m256d dz = _mm256_sub_pd(vqz, _mm256_loadu_pd(pz + i));
        const __m256d d2 = _mm256_add_pd(
            _mm256_add_pd(_mm256_mul_pd(dx, dx), _mm256_mul_pd(dy, dy)),
            _mm256_mul_pd(dz, dz)
        );
        _mm256_storeu_pd(out_d2 + i, d2);
    }
    for (; i < n; ++i) {
        const double dx = qx - px[i];
        const double dy = qy - py[i];
        const double dz = qz - pz[i];
        out_d2[i] = (dx * dx + dy * dy) + dz * dz;
    }
}

}  // namespace dsff_damage

#endif
