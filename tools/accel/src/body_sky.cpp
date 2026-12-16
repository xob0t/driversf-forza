#include "accel.h"

#include <algorithm>
#include <cmath>

// Single-sided cosine-weighted sky visibility for vehicle bodies (#597).
// For each vertex (p, n), traces cosine-weighted hemisphere rays `hemi` (n_rays, 3)
// from origin `p + normal_eps * unit(n)`. Rays with d.y <= 0 hit the ground plane (0);
// rays with d.y > 0 score 1 iff they clear every front-facing opaque triangle (det > 1e-12).
// Exact bit-for-bit parity with forza2dsf.vertices._body_sky_py.

namespace {

struct Vec3 {
    double x, y, z;
};

inline Vec3 sub3(Vec3 a, Vec3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }

inline Vec3 cross3(Vec3 a, Vec3 b) {
    return {
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    };
}

inline double dot3(Vec3 a, Vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }

struct Aabb {
    double lo[3], hi[3];

    static Aabb empty() { return {{1e300, 1e300, 1e300}, {-1e300, -1e300, -1e300}}; }

    void grow(Vec3 p) {
        if (p.x < lo[0]) lo[0] = p.x;
        if (p.y < lo[1]) lo[1] = p.y;
        if (p.z < lo[2]) lo[2] = p.z;
        if (p.x > hi[0]) hi[0] = p.x;
        if (p.y > hi[1]) hi[1] = p.y;
        if (p.z > hi[2]) hi[2] = p.z;
    }

    void grow(const Aabb& b) {
        for (int a = 0; a < 3; ++a) {
            if (b.lo[a] < lo[a]) lo[a] = b.lo[a];
            if (b.hi[a] > hi[a]) hi[a] = b.hi[a];
        }
    }

    double half_area() const {
        const double dx = hi[0] - lo[0];
        const double dy = hi[1] - lo[1];
        const double dz = hi[2] - lo[2];
        if (dx < 0.0 || dy < 0.0 || dz < 0.0) return 0.0;
        return dx * dy + dy * dz + dz * dx;
    }
};

struct BuildTri {
    Vec3 a, e1, e2;
    double c[3];
    Aabb box;
};

struct CompactTri {
    Vec3 a, e1, e2;
};

struct BvhNode {
    Aabb box;
    int32_t left;   // >= 0: left child index (right = left + 1); < 0: leaf
    int32_t start;  // leaf range start in compact_tris[]
    int32_t count;  // leaf triangle count
};

struct SkyBvh {
    PodBuf<CompactTri> tris;
    PodBuf<BvhNode> nodes;

    void destroy() {
        tris.destroy();
        nodes.destroy();
    }

    bool build(const double* raw_tris, int64_t n_tris) {
        if (n_tris <= 0) return true;
        PodBuf<BuildTri> btris;
        PodBuf<int32_t> order;
        if (!btris.reserve(n_tris) || !order.reserve(n_tris)) {
            btris.destroy();
            order.destroy();
            return false;
        }
        for (int64_t i = 0; i < n_tris; ++i) {
            const double* p = raw_tris + i * 9;
            bool ok = true;
            for (int k = 0; k < 9; ++k) {
                if (!std::isfinite(p[k])) {
                    ok = false;
                    break;
                }
            }
            if (!ok) continue;
            const Vec3 a{p[0], p[1], p[2]};
            const Vec3 b{p[3], p[4], p[5]};
            const Vec3 c{p[6], p[7], p[8]};
            Aabb box = Aabb::empty();
            box.grow(a);
            box.grow(b);
            box.grow(c);
            const int32_t idx = static_cast<int32_t>(btris.len);
            if (!btris.push({
                    a,
                    sub3(b, a),
                    sub3(c, a),
                    {(a.x + b.x + c.x) / 3.0, (a.y + b.y + c.y) / 3.0, (a.z + b.z + c.z) / 3.0},
                    box,
                }) ||
                !order.push(idx)) {
                btris.destroy();
                order.destroy();
                return false;
            }
        }
        const int32_t count = static_cast<int32_t>(btris.len);
        if (count == 0) {
            btris.destroy();
            order.destroy();
            return true;
        }
        if (!nodes.reserve(static_cast<int64_t>(count) * 2) || !nodes.push({})) {
            btris.destroy();
            order.destroy();
            return false;
        }
        const bool ok = build_node(btris.data, order.data, 0, 0, count, 0);
        if (ok) {
            if (!tris.reserve(count)) {
                btris.destroy();
                order.destroy();
                return false;
            }
            for (int32_t i = 0; i < count; ++i) {
                const BuildTri& bt = btris.data[order.data[i]];
                tris.push({bt.a, bt.e1, bt.e2});
            }
        }
        btris.destroy();
        order.destroy();
        return ok;
    }

    bool build_node(const BuildTri* btris, int32_t* order, int32_t ni, int32_t start, int32_t count, int depth) {
        Aabb box = Aabb::empty();
        Aabb cbox = Aabb::empty();
        for (int32_t i = start; i < start + count; ++i) {
            const BuildTri& t = btris[order[i]];
            box.grow(t.box);
            cbox.grow(Vec3{t.c[0], t.c[1], t.c[2]});
        }
        nodes.data[ni].box = box;
        if (count <= 4 || depth >= 56) {
            nodes.data[ni].left = -1;
            nodes.data[ni].start = start;
            nodes.data[ni].count = count;
            return true;
        }

        // Binned SAH across all 3 axes (8 bins).
        constexpr int BINS = 8;
        int best_axis = -1;
        double best_split = 0.0;
        double best_cost = 1e300;
        for (int axis = 0; axis < 3; ++axis) {
            const double lo = cbox.lo[axis];
            const double span = cbox.hi[axis] - lo;
            if (!(span > 1e-12)) continue;
            Aabb bin_box[BINS];
            int32_t bin_cnt[BINS];
            for (int b = 0; b < BINS; ++b) {
                bin_box[b] = Aabb::empty();
                bin_cnt[b] = 0;
            }
            const double scale = static_cast<double>(BINS) / span;
            for (int32_t i = start; i < start + count; ++i) {
                const BuildTri& t = btris[order[i]];
                int b = static_cast<int>((t.c[axis] - lo) * scale);
                if (b < 0) b = 0;
                if (b >= BINS) b = BINS - 1;
                bin_box[b].grow(t.box);
                bin_cnt[b]++;
            }
            Aabb rbox[BINS - 1];
            int32_t rcnt[BINS - 1];
            Aabb acc = Aabb::empty();
            int32_t ac = 0;
            for (int b = BINS - 1; b >= 1; --b) {
                acc.grow(bin_box[b]);
                ac += bin_cnt[b];
                rbox[b - 1] = acc;
                rcnt[b - 1] = ac;
            }
            acc = Aabb::empty();
            ac = 0;
            for (int b = 0; b < BINS - 1; ++b) {
                acc.grow(bin_box[b]);
                ac += bin_cnt[b];
                if (ac == 0 || rcnt[b] == 0) continue;
                const double cost = acc.half_area() * static_cast<double>(ac) +
                                    rbox[b].half_area() * static_cast<double>(rcnt[b]);
                if (cost < best_cost) {
                    best_cost = cost;
                    best_axis = axis;
                    best_split = lo + span * (static_cast<double>(b + 1) / static_cast<double>(BINS));
                }
            }
        }

        int32_t mid = start;
        if (best_axis >= 0) {
            int32_t* p = std::partition(
                order + start,
                order + start + count,
                [btris, best_axis, best_split](int32_t idx) { return btris[idx].c[best_axis] < best_split; }
            );
            mid = static_cast<int32_t>(p - order);
        }
        if (mid == start || mid == start + count) {
            // Fallback to midpoint split on widest centroid axis.
            int axis = 0;
            double best_span = cbox.hi[0] - cbox.lo[0];
            for (int a = 1; a < 3; ++a) {
                const double span = cbox.hi[a] - cbox.lo[a];
                if (span > best_span) {
                    best_span = span;
                    axis = a;
                }
            }
            if (!(best_span > 1e-12)) {
                nodes.data[ni].left = -1;
                nodes.data[ni].start = start;
                nodes.data[ni].count = count;
                return true;
            }
            mid = start + count / 2;
            std::nth_element(
                order + start,
                order + mid,
                order + start + count,
                [btris, axis](int32_t ia, int32_t ib) { return btris[ia].c[axis] < btris[ib].c[axis]; }
            );
        }

        const int32_t left = static_cast<int32_t>(nodes.len);
        nodes.data[ni].left = left;
        nodes.data[ni].start = 0;
        nodes.data[ni].count = 0;
        if (!nodes.push({}) || !nodes.push({})) return false;
        return build_node(btris, order, left, start, mid - start, depth + 1) &&
               build_node(btris, order, left + 1, mid, start + count - mid, depth + 1);
    }

    static inline double hit_aabb(const Aabb& b, const double orig[3], const double invd[3], double t_min) {
        double t0 = (b.lo[0] - orig[0]) * invd[0];
        double t1 = (b.hi[0] - orig[0]) * invd[0];
        double tmin = t0 < t1 ? t0 : t1;
        double tmax = t0 > t1 ? t0 : t1;
        if (tmin < t_min) tmin = t_min;

        t0 = (b.lo[1] - orig[1]) * invd[1];
        t1 = (b.hi[1] - orig[1]) * invd[1];
        const double tymin = t0 < t1 ? t0 : t1;
        const double tymax = t0 > t1 ? t0 : t1;
        if (tymin > tmin) tmin = tymin;
        if (tymax < tmax) tmax = tymax;

        t0 = (b.lo[2] - orig[2]) * invd[2];
        t1 = (b.hi[2] - orig[2]) * invd[2];
        const double tzmin = t0 < t1 ? t0 : t1;
        const double tzmax = t0 > t1 ? t0 : t1;
        if (tzmin > tmin) tmin = tzmin;
        if (tzmax < tmax) tmax = tzmax;

        return tmax * (1.0 + 1e-12) >= tmin ? tmin : -1.0;
    }

    bool any_hit(Vec3 orig, Vec3 dir, double t_min) const {
        if (nodes.len == 0) return false;
        const double o[3] = {orig.x, orig.y, orig.z};
        const double invd[3] = {
            std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18),
            std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18),
            std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18),
        };
        if (hit_aabb(nodes.data[0].box, o, invd, t_min) < 0.0) return false;
        int32_t stack[64];
        int sp = 0;
        stack[sp++] = 0;
        const BvhNode* ndata = nodes.data;
        const CompactTri* tdata = tris.data;
        while (sp > 0) {
            const BvhNode& nd = ndata[stack[--sp]];
            if (nd.left < 0) {
                const int32_t end = nd.start + nd.count;
                for (int32_t i = nd.start; i < end; ++i) {
                    const CompactTri& t = tdata[i];
                    const Vec3 pvec = cross3(dir, t.e2);
                    const double det = dot3(t.e1, pvec);
                    if (!(det > 1e-12)) continue;
                    const double inv_det = 1.0 / det;
                    const Vec3 tvec = sub3(orig, t.a);
                    const double u = dot3(tvec, pvec) * inv_det;
                    if (u < 0.0 || u > 1.0) continue;
                    const Vec3 qvec = cross3(tvec, t.e1);
                    const double v = dot3(dir, qvec) * inv_det;
                    if (v < 0.0 || u + v > 1.0) continue;
                    const double dist = dot3(t.e2, qvec) * inv_det;
                    if (dist >= t_min) return true;
                }
            } else {
                const int32_t l = nd.left;
                const int32_t r = l + 1;
                const double dl = hit_aabb(ndata[l].box, o, invd, t_min);
                const double dr = hit_aabb(ndata[r].box, o, invd, t_min);
                if (dl >= 0.0 && dr >= 0.0) {
                    // Visit nearer child first to find early occlusion hits sooner.
                    if (dl <= dr) {
                        stack[sp++] = r;
                        stack[sp++] = l;
                    } else {
                        stack[sp++] = l;
                        stack[sp++] = r;
                    }
                } else if (dl >= 0.0) {
                    stack[sp++] = l;
                } else if (dr >= 0.0) {
                    stack[sp++] = r;
                }
            }
        }
        return false;
    }
};

}  // namespace

DSFF_API int32_t dsff_body_sky(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tris,
    int64_t n_tris,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    if (n_rays <= 0 || n_rays > (INT32_MAX / 3) || n_tris < 0 || n_tris > (INT32_MAX / 2) ||
        !(std::isfinite(normal_eps) && normal_eps >= 0.0) || hemi == nullptr) {
        return -2;
    }
    for (int64_t i = 0; i < static_cast<int64_t>(n_rays) * 3; ++i) {
        if (!std::isfinite(hemi[i])) return -2;
    }
    if (n_pts <= 0) return 0;
    if (pts == nullptr || nrm == nullptr || sky_out == nullptr || (n_tris > 0 && tris == nullptr)) return -2;

    SkyBvh bvh;
    if (!bvh.build(tris, n_tris)) {
        bvh.destroy();
        return -1;
    }

    const double inv_rays = 1.0 / static_cast<double>(n_rays);
    constexpr double T_MIN = 1e-6;

    for (int64_t v = 0; v < n_pts; ++v) {
        const double px = pts[v * 3 + 0];
        const double py = pts[v * 3 + 1];
        const double pz = pts[v * 3 + 2];
        double nx = nrm[v * 3 + 0];
        double ny = nrm[v * 3 + 1];
        double nz = nrm[v * 3 + 2];
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz) &&
              std::isfinite(nx) && std::isfinite(ny) && std::isfinite(nz))) {
            sky_out[v] = 0.0;
            continue;
        }
        const double nl = std::sqrt(nx * nx + ny * ny + nz * nz);
        if (!(nl > 0.0)) {
            sky_out[v] = 0.0;
            continue;
        }
        nx /= nl;
        ny /= nl;
        nz /= nl;

        const Vec3 orig{px + nx * normal_eps, py + ny * normal_eps, pz + nz * normal_eps};
        const double hx = std::fabs(nx) < 0.9 ? 1.0 : 0.0;
        const double hy = std::fabs(nx) < 0.9 ? 0.0 : 1.0;
        double tx = -nz * hy;
        double ty = nz * hx;
        double tz = nx * hy - ny * hx;
        const double tl = std::sqrt(tx * tx + ty * ty + tz * tz);
        tx /= tl;
        ty /= tl;
        tz /= tl;
        const double btx = ny * tz - nz * ty;
        const double bty = nz * tx - nx * tz;
        const double btz = nx * ty - ny * tx;

        int32_t open_sky = 0;
        for (int32_t r = 0; r < n_rays; ++r) {
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dy = (hu * ty + hv * bty) + hw * ny;
            if (!(dy > 0.0)) continue;
            const Vec3 dir{
                (hu * tx + hv * btx) + hw * nx,
                dy,
                (hu * tz + hv * btz) + hw * nz,
            };
            if (!bvh.any_hit(orig, dir, T_MIN)) {
                ++open_sky;
            }
        }
        sky_out[v] = static_cast<double>(open_sky) * inv_rays;
    }

    bvh.destroy();
    return 0;
}
