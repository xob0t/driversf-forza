#include "accel.h"

#include <cmath>
#include <algorithm>

DSFF_API int32_t dsff_accel_abi_version(void) {
    return DSFF_ACCEL_ABI_VERSION;
}

DSFF_API void dsff_accel_free(void* ptr) {
    std::free(ptr);
}

// Exact bit-for-bit implementation of cockpit.visibility._raster:
// parts: (P, 3, 3) float64 [p, q, r] x [x, y, w=1/z]
// owner: (P,) int64
// depth: (resolution*resolution,) float64 in/out
// ids: (resolution*resolution,) int64 in/out or nullptr
// covered: (P,) uint8 out (zero-initialized by caller)
// bbox: (P,) uint8 out (zero-initialized by caller)
DSFF_API void dsff_visibility_raster(
    const double* parts,
    const int64_t* owner,
    int64_t n_parts,
    int32_t resolution,
    double* depth,
    int64_t* ids,
    uint8_t* covered,
    uint8_t* bbox_out
) {
    const double res_d = static_cast<double>(resolution);
    for (int64_t n = 0; n < n_parts; ++n) {
        const double* p = parts + n * 9;
        const double px = p[0], py = p[1], pw = p[2];
        const double qx = p[3], qy = p[4], qw = p[5];
        const double rx = p[6], ry = p[7], rw = p[8];

        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(qx) && std::isfinite(qy) &&
              std::isfinite(rx) && std::isfinite(ry))) {
            bbox_out[n] = 0;
            continue;
        }

        const double min_x = std::min(std::min(px, qx), rx);
        const double max_x = std::max(std::max(px, qx), rx);
        const double min_y = std::min(std::min(py, qy), ry);
        const double max_y = std::max(std::max(py, qy), ry);

        const double x0_d = std::max(std::trunc(min_x), 0.0);
        const double x1_d = std::min(std::trunc(max_x) + 1.0, res_d);
        const double y0_d = std::max(std::trunc(min_y), 0.0);
        const double y1_d = std::min(std::trunc(max_y) + 1.0, res_d);

        if (!(x0_d < x1_d && y0_d < y1_d)) {
            bbox_out[n] = 0;
            continue;
        }
        bbox_out[n] = 1;
        const double area = (qx - px) * (ry - py) - (qy - py) * (rx - px);
        if (std::fabs(area) < 1e-12) {
            continue;
        }

        const int32_t x0 = static_cast<int32_t>(x0_d);
        const int32_t x1 = static_cast<int32_t>(x1_d);
        const int32_t y0 = static_cast<int32_t>(y0_d);
        const int32_t y1 = static_cast<int32_t>(y1_d);
        const int64_t own = ids ? owner[n] : 0;
        uint8_t cov = 0;

        for (int32_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double ry_yc = ry - yc;
            const double qy_yc = qy - yc;
            const double py_yc = py - yc;
            const int64_t row_base = static_cast<int64_t>(y) * resolution;
            for (int32_t x = x0; x < x1; ++x) {
                const double xc = static_cast<double>(x) + 0.5;
                const double qx_xc = qx - xc;
                const double rx_xc = rx - xc;
                const double px_xc = px - xc;
                const double w0 = (qx_xc * ry_yc - qy_yc * rx_xc) / area;
                if (!(w0 >= 0.0)) continue;
                const double w1 = (rx_xc * py_yc - ry_yc * px_xc) / area;
                if (!(w1 >= 0.0)) continue;
                const double w2 = (1.0 - w0) - w1;
                if (!(w2 >= 0.0)) continue;
                cov = 1;
                const double w = (w0 * pw + w1 * qw) + w2 * rw;
                if (w > 0.0) {
                    const int64_t k = row_base + x;
                    if (w > depth[k]) {
                        depth[k] = w;
                        if (ids) ids[k] = own;
                    }
                }
            }
        }
        if (cov) {
            covered[n] = 1;
        }
    }
}
