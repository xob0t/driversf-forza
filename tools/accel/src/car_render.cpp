#include "accel.h"

#include <algorithm>
#include <cmath>
#include <limits>

// Exact bit-for-bit replacement for game/car_render.py:_fragments.
DSFF_API int64_t dsff_car_render_fragments(
    const double* sx,
    const double* sy,
    const double* sw,
    int64_t n_tris,
    int32_t width,
    int32_t height,
    int64_t** k_out,
    float** w_out,
    int64_t** t_out
) {
    PodBuf<int64_t> ks;
    PodBuf<float> ws;
    PodBuf<int64_t> ts;
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);

    for (int64_t t = 0; t < n_tris; ++t) {
        const double ax = sx[t * 3 + 0], bx = sx[t * 3 + 1], cx = sx[t * 3 + 2];
        const double ay = sy[t * 3 + 0], by = sy[t * 3 + 1], cy = sy[t * 3 + 2];
        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int64_t x0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_x - 0.5), 0.0), wd));
        const int64_t x1 = static_cast<int64_t>(std::min(std::max(std::floor(max_x - 0.5) + 1.0, 0.0), wd));
        const int64_t y0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_y - 0.5), 0.0), hd));
        const int64_t y1 = static_cast<int64_t>(std::min(std::max(std::floor(max_y - 0.5) + 1.0, 0.0), hd));
        if (!(x0 < x1 && y0 < y1)) continue;
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!(std::fabs(area) > 1e-12)) continue;

        const double w0v = sw[t * 3 + 0], w1v = sw[t * 3 + 1], w2v = sw[t * 3 + 2];
        for (int64_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double cy_yc = cy - yc;
            const double by_yc = by - yc;
            const double ay_yc = ay - yc;
            const int64_t row_off = y * width;
            for (int64_t x = x0; x < x1; ++x) {
                const double xc = static_cast<double>(x) + 0.5;
                const double l0 = ((bx - xc) * cy_yc - by_yc * (cx - xc)) / area;
                if (!(l0 >= 0.0)) continue;
                const double l1 = ((cx - xc) * ay_yc - cy_yc * (ax - xc)) / area;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (1.0 - l0) - l1;
                if (!(l2 >= 0.0)) continue;
                const float wf = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                if (!ks.push(row_off + x) || !ws.push(wf) || !ts.push(t)) {
                    ks.destroy();
                    ws.destroy();
                    ts.destroy();
                    return -1;
                }
            }
        }
    }

    const int64_t total = ks.len;
    *k_out = ks.release();
    *w_out = ws.release();
    *t_out = ts.release();
    return total;
}

// Exact bit-for-bit replacement for game/car_render.py:_raster_opaque (non-alpha-tested triangles).
// When glass_w == nullptr: exterior pass (_commit_z_f32 semantics).
// When glass_w != nullptr: interior pass (_commit_z_f64 semantics).
DSFF_API void dsff_car_render_opaque(
    const double* sx,
    const double* sy,
    const double* sw,
    const int64_t* tri_ids,
    int64_t n_tris,
    const uint8_t* back,
    int32_t width,
    int32_t height,
    double back_bias,
    float* depth,
    int64_t* tri_out,
    const float* glass_w,
    const float* lens_w,
    const uint8_t* behind_lamp,
    double int_bias0,
    double int_bias1,
    double lens_bias
) {
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);
    const float back_mul = static_cast<float>(1.0 - back_bias);
    const int64_t max_tri = std::numeric_limits<int64_t>::max();
    const bool has_bias = (glass_w != nullptr);

    for (int64_t idx = 0; idx < n_tris; ++idx) {
        const int64_t tid = tri_ids[idx];
        const double ax = sx[tid * 3 + 0], bx = sx[tid * 3 + 1], cx = sx[tid * 3 + 2];
        const double ay = sy[tid * 3 + 0], by = sy[tid * 3 + 1], cy = sy[tid * 3 + 2];
        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int64_t x0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_x - 0.5), 0.0), wd));
        const int64_t x1 = static_cast<int64_t>(std::min(std::max(std::floor(max_x - 0.5) + 1.0, 0.0), wd));
        const int64_t y0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_y - 0.5), 0.0), hd));
        const int64_t y1 = static_cast<int64_t>(std::min(std::max(std::floor(max_y - 0.5) + 1.0, 0.0), hd));
        if (!(x0 < x1 && y0 < y1)) continue;
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!(std::fabs(area) > 1e-12)) continue;

        const double w0v = sw[tid * 3 + 0], w1v = sw[tid * 3 + 1], w2v = sw[tid * 3 + 2];
        const bool is_back = back[tid] != 0;

        for (int64_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double cy_yc = cy - yc;
            const double by_yc = by - yc;
            const double ay_yc = ay - yc;
            const int64_t row_off = y * width;
            for (int64_t x = x0; x < x1; ++x) {
                const double xc = static_cast<double>(x) + 0.5;
                const double l0 = ((bx - xc) * cy_yc - by_yc * (cx - xc)) / area;
                if (!(l0 >= 0.0)) continue;
                const double l1 = ((cx - xc) * ay_yc - cy_yc * (ax - xc)) / area;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (1.0 - l0) - l1;
                if (!(l2 >= 0.0)) continue;

                const int64_t k = row_off + x;
                const float wf0 = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                const float fw_f = is_back ? (wf0 * back_mul) : wf0;
                if (!has_bias) {
                    const float cur = depth[k];
                    if (fw_f > cur) {
                        depth[k] = fw_f;
                        tri_out[k] = tid;
                    } else if (fw_f == cur && tid < tri_out[k]) {
                        tri_out[k] = tid;
                    }
                } else {
                    const bool behind_g = glass_w[k] > fw_f;
                    const bool behind_l = lens_w[k] > fw_f;
                    double bias = behind_g ? int_bias0 : int_bias1;
                    if (behind_l || (behind_g && behind_lamp[k] != 0)) {
                        bias = lens_bias;
                    }
                    const double fw64 = static_cast<double>(fw_f) * (1.0 - bias);
                    const float fw32 = static_cast<float>(fw64);
                    const float cur = depth[k];
                    if (fw32 > cur) {
                        depth[k] = fw32;
                        tri_out[k] = (fw64 == static_cast<double>(fw32)) ? tid : max_tri;
                    } else if (fw64 == static_cast<double>(cur) && tid < tri_out[k]) {
                        tri_out[k] = tid;
                    }
                }
            }
        }
    }
}

// 3. Fused triangle projection + ok + sw + back-face test for game/car_render.py:rasterize.
// Matches view.project(scene.pos), ok, sw, and back bit-for-bit.
DSFF_API void dsff_car_render_project(
    const float* pos,
    const float* nrm,
    int64_t n_tris,
    const double* eye,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    double* sx_out,
    double* sy_out,
    double* sw_out,
    uint8_t* ok_out,
    uint8_t* back_out
) {
    const double ex = eye[0], ey = eye[1], ez = eye[2];
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double hw = static_cast<double>(width) * 0.5;
    const double hh = static_cast<double>(height) * 0.5;

    for (int64_t t = 0; t < n_tris; ++t) {
        const float* tp = pos + t * 9;
        const float* tn = nrm + t * 9;
        double zs[3];
        for (int c = 0; c < 3; ++c) {
            const double dx = static_cast<double>(tp[c * 3 + 0]) - ex;
            const double dy = static_cast<double>(tp[c * 3 + 1]) - ey;
            const double dz = static_cast<double>(tp[c * 3 + 2]) - ez;
            const double z = (dx * fx + dy * fy) + dz * fz;
            const double xr = (dx * rx + dy * ry) + dz * rz;
            const double yu = (dx * ux + dy * uy) + dz * uz;
            sx_out[t * 3 + c] = hw + focal * xr / z;
            sy_out[t * 3 + c] = hh - focal * yu / z;
            zs[c] = z;
        }
        const bool ok = (zs[0] > 1e-3) && (zs[1] > 1e-3) && (zs[2] > 1e-3);
        ok_out[t] = ok ? 1 : 0;
        if (ok) {
            sw_out[t * 3 + 0] = 1.0 / zs[0];
            sw_out[t * 3 + 1] = 1.0 / zs[1];
            sw_out[t * 3 + 2] = 1.0 / zs[2];
        } else {
            sw_out[t * 3 + 0] = 0.0;
            sw_out[t * 3 + 1] = 0.0;
            sw_out[t * 3 + 2] = 0.0;
        }
        // float32 mean(axis=1) then promote to float64 for (centre - eye) dot nmean.
        const float cx = ((tp[0] + tp[3]) + tp[6]) / 3.0f;
        const float cy = ((tp[1] + tp[4]) + tp[7]) / 3.0f;
        const float cz = ((tp[2] + tp[5]) + tp[8]) / 3.0f;
        const float nx = ((tn[0] + tn[3]) + tn[6]) / 3.0f;
        const float ny = ((tn[1] + tn[4]) + tn[7]) / 3.0f;
        const float nz = ((tn[2] + tn[5]) + tn[8]) / 3.0f;
        const double cdx = static_cast<double>(cx) - ex;
        const double cdy = static_cast<double>(cy) - ey;
        const double cdz = static_cast<double>(cz) - ez;
        const double dot = (static_cast<double>(nx) * cdx + static_cast<double>(ny) * cdy) +
                           static_cast<double>(nz) * cdz;
        back_out[t] = (dot > 0.0) ? 1 : 0;
    }
}

// 4. Fused perspective-correct barycentrics + normal/uv/ao interpolation + unit view rays + double-sided flip.
// Matches game/car_render.py:_surface bit-for-bit.
DSFF_API void dsff_car_render_surface(
    const double* sx,
    const double* sy,
    const double* sw,
    const float* nrm,
    const float* uv,
    const float* ao,
    const int64_t* k,
    const int64_t* tri,
    int64_t n,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    double* n_out,
    double* uv_out,
    double* ao_out,
    double* ray_out
) {
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double hw = static_cast<double>(width) * 0.5;
    const double hh = static_cast<double>(height) * 0.5;

    for (int64_t i = 0; i < n; ++i) {
        const int64_t ki = k[i];
        const int64_t ti = tri[i];
        const double px = static_cast<double>(ki % width) + 0.5;
        const double py = static_cast<double>(ki / width) + 0.5;

        const double ax = sx[ti * 3 + 0], bx = sx[ti * 3 + 1], cx = sx[ti * 3 + 2];
        const double ay = sy[ti * 3 + 0], by = sy[ti * 3 + 1], cy = sy[ti * 3 + 2];
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        const double l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / area;
        const double l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / area;
        const double l2 = (1.0 - l0) - l1;

        const double w0 = l0 * sw[ti * 3 + 0];
        const double w1 = l1 * sw[ti * 3 + 1];
        const double w2 = l2 * sw[ti * 3 + 2];
        const double wsum = (w0 + w1) + w2;
        const double wden = wsum > 1e-12 ? wsum : 1e-12;
        const double b0 = w0 / wden;
        const double b1 = w1 / wden;
        const double b2 = w2 / wden;

        const float* tn = nrm + ti * 9;
        double nx = (b0 * static_cast<double>(tn[0]) + b1 * static_cast<double>(tn[3])) + b2 * static_cast<double>(tn[6]);
        double ny = (b0 * static_cast<double>(tn[1]) + b1 * static_cast<double>(tn[4])) + b2 * static_cast<double>(tn[7]);
        double nz = (b0 * static_cast<double>(tn[2]) + b1 * static_cast<double>(tn[5])) + b2 * static_cast<double>(tn[8]);
        const double nlen = std::sqrt((nx * nx + ny * ny) + nz * nz);
        const double nden = nlen > 1e-9 ? nlen : 1e-9;
        nx /= nden;
        ny /= nden;
        nz /= nden;

        const float* tu = uv + ti * 6;
        uv_out[i * 2 + 0] = (b0 * static_cast<double>(tu[0]) + b1 * static_cast<double>(tu[2])) + b2 * static_cast<double>(tu[4]);
        uv_out[i * 2 + 1] = (b0 * static_cast<double>(tu[1]) + b1 * static_cast<double>(tu[3])) + b2 * static_cast<double>(tu[5]);

        const float* ta = ao + ti * 3;
        ao_out[i] = (b0 * static_cast<double>(ta[0]) + b1 * static_cast<double>(ta[1])) + b2 * static_cast<double>(ta[2]);

        const double rpx = (px - hw) / focal;
        const double rpy = -(py - hh) / focal;
        const double dx = (fx + rpx * rx) + rpy * ux;
        const double dy = (fy + rpx * ry) + rpy * uy;
        const double dz = (fz + rpx * rz) + rpy * uz;
        const double rlen = std::sqrt((dx * dx + dy * dy) + dz * dz);
        const double r0 = dx / rlen;
        const double r1 = dy / rlen;
        const double r2 = dz / rlen;
        ray_out[i * 3 + 0] = r0;
        ray_out[i * 3 + 1] = r1;
        ray_out[i * 3 + 2] = r2;

        if (((nx * r0 + ny * r1) + nz * r2) > 0.0) {
            nx = -nx;
            ny = -ny;
            nz = -nz;
        }
        n_out[i * 3 + 0] = nx;
        n_out[i * 3 + 1] = ny;
        n_out[i * 3 + 2] = nz;
    }
}

// 5. Floor contact shadow alpha for game/car_render.py:_shadow.
DSFF_API void dsff_car_render_shadow(
    const int64_t* k,
    int64_t n,
    const double* eye,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    double ground,
    double cx,
    double cz,
    double hx,
    double hz,
    double soft,
    double shadow_alpha,
    double* out
) {
    const double ex = eye[0], ey = eye[1], ez = eye[2];
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double hw = static_cast<double>(width) * 0.5;
    const double hh = static_cast<double>(height) * 0.5;
    const double gy = ground - ey;

    for (int64_t i = 0; i < n; ++i) {
        const int64_t ki = k[i];
        const double px = (static_cast<double>(ki % width) + 0.5 - hw) / focal;
        const double py = -(static_cast<double>(ki / width) + 0.5 - hh) / focal;
        const double rdx = (fx + px * rx) + py * ux;
        const double rdy = (fy + px * ry) + py * uy;
        const double rdz = (fz + px * rz) + py * uz;
        const double rlen = std::sqrt((rdx * rdx + rdy * rdy) + rdz * rdz);
        const double r0 = rdx / rlen;
        const double r1 = rdy / rlen;
        const double r2 = rdz / rlen;
        const double r1_cl = r1 < -1e-6 ? r1 : -1e-6;
        const double t = gy / r1_cl;
        if (!(t > 0.0)) {
            out[i] = 0.0;
            continue;
        }
        const double hit_x = ex + r0 * t;
        const double hit_z = ez + r2 * t;
        const double dx = std::fabs(hit_x - cx) - hx;
        const double dz = std::fabs(hit_z - cz) - hz;
        const double pdx = dx > 0.0 ? dx : 0.0;
        const double pdz = dz > 0.0 ? dz : 0.0;
        const double m = dx > dz ? dx : dz;
        const double outside = std::hypot(pdx, pdz) + (m < 0.0 ? m : 0.0);
        double a = 0.5 - outside / soft;
        a = a < 0.0 ? 0.0 : (a > 1.0 ? 1.0 : a);
        a = a * a * (3.0 - 2.0 * a);
        out[i] = a * shadow_alpha;
    }
}
