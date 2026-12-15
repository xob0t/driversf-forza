#include "accel.h"

#include <algorithm>
#include <cmath>

namespace {

struct Pt {
    double x, y;
};

struct Tri2 {
    Pt a, b, c;
};

struct Poly {
    PodBuf<Pt> pts;
    void destroy() { pts.destroy(); }
};

static inline double cross2(const Pt& o, const Pt& a, const Pt& b) {
    return (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
}

static inline bool pt_eq(const Pt& a, const Pt& b) {
    return a.x == b.x && a.y == b.y;
}

static double poly_area(const Pt* p, int64_t n) {
    double acc = 0.0;
    for (int64_t i = 0; i < n; ++i) {
        const Pt& prev = p[i == 0 ? (n - 1) : (i - 1)];
        const Pt& cur = p[i];
        acc += prev.x * cur.y - cur.x * prev.y;
    }
    return 0.5 * acc;
}

static bool dp_recurse(const Pt* pts, int64_t s, int64_t e, double tol, PodBuf<Pt>& out) {
    const int64_t n = e - s;
    if (n < 3) {
        for (int64_t i = s; i < e; ++i) {
            if (!out.push(pts[i])) return false;
        }
        return true;
    }
    const Pt& a = pts[s];
    const Pt& b = pts[e - 1];
    const double dx = b.x - a.x;
    const double dy = b.y - a.y;
    const double length = std::hypot(dx, dy);
    double best = -1.0;
    int64_t k = 0;
    for (int64_t j = 1; j < n - 1; ++j) {
        const Pt& p = pts[s + j];
        const double d = (length > 1e-12)
            ? (std::fabs(dx * (a.y - p.y) - dy * (a.x - p.x)) / length)
            : std::hypot(p.x - a.x, p.y - a.y);
        if (d > best) {
            best = d;
            k = j;
        }
    }
    if (best <= tol) {
        return out.push(a) && out.push(b);
    }
    if (!dp_recurse(pts, s, s + k + 1, tol, out)) return false;
    out.len -= 1;  // drop duplicate midpoint
    return dp_recurse(pts, s + k, e, tol, out);
}

static bool simplify_poly(const Pt* poly, int64_t n, double tol, PodBuf<Pt>& out) {
    out.len = 0;
    if (n <= 4 || tol == 0.0) {
        if (!out.reserve(n)) return false;
        for (int64_t i = 0; i < n; ++i) out.data[out.len++] = poly[i];
        return true;
    }
    int64_t i1 = 0;
    double best_d2 = -1.0;
    for (int64_t i = 0; i < n; ++i) {
        const double dx = poly[i].x - poly[0].x;
        const double dy = poly[i].y - poly[0].y;
        const double d2 = dx * dx + dy * dy;
        if (d2 > best_d2) {
            best_d2 = d2;
            i1 = i;
        }
    }
    PodBuf<Pt> first, second_in, second;
    if (!dp_recurse(poly, 0, i1 + 1, tol, first)) {
        first.destroy();
        return false;
    }
    if (!second_in.reserve(n - i1 + 1)) {
        first.destroy();
        second_in.destroy();
        return false;
    }
    for (int64_t i = i1; i < n; ++i) second_in.data[second_in.len++] = poly[i];
    second_in.data[second_in.len++] = poly[0];
    if (!dp_recurse(second_in.data, 0, second_in.len, tol, second)) {
        first.destroy();
        second_in.destroy();
        second.destroy();
        return false;
    }
    second_in.destroy();

    const int64_t fl = first.len > 0 ? first.len - 1 : 0;
    const int64_t sl = second.len > 0 ? second.len - 1 : 0;
    if (!out.reserve(fl + sl)) {
        first.destroy();
        second.destroy();
        return false;
    }
    for (int64_t i = 0; i < fl; ++i) out.data[out.len++] = first.data[i];
    for (int64_t i = 0; i < sl; ++i) out.data[out.len++] = second.data[i];
    first.destroy();
    second.destroy();

    if (!(out.len >= 3 && std::fabs(poly_area(out.data, out.len)) > 1e-9)) {
        out.len = 0;
        if (!out.reserve(n)) return false;
        for (int64_t i = 0; i < n; ++i) out.data[out.len++] = poly[i];
    }
    return true;
}

static void drop_collinear(PodBuf<Pt>& poly) {
    bool changed = true;
    while (changed && poly.len > 3) {
        changed = false;
        const int64_t n = poly.len;
        for (int64_t k = 0; k < n; ++k) {
            const Pt& prev = poly.data[k == 0 ? (n - 1) : (k - 1)];
            const Pt& cur = poly.data[k];
            const Pt& nxt = poly.data[(k + 1 == n) ? 0 : (k + 1)];
            if (std::fabs(cross2(prev, cur, nxt)) <= 1e-12) {
                for (int64_t j = k + 1; j < n; ++j) poly.data[j - 1] = poly.data[j];
                poly.len -= 1;
                changed = true;
                break;
            }
        }
    }
}

static bool point_inside_poly(const Pt& pt, const Pt* poly, int64_t n) {
    bool hit = false;
    for (int64_t i = 0; i < n; ++i) {
        const Pt& p0 = poly[i == 0 ? (n - 1) : (i - 1)];
        const Pt& p1 = poly[i];
        if ((p0.y > pt.y) != (p1.y > pt.y) && pt.x < p0.x + (pt.y - p0.y) * (p1.x - p0.x) / (p1.y - p0.y)) {
            hit = !hit;
        }
    }
    return hit;
}

static inline bool segments_cross(const Pt& p1, const Pt& p2, const Pt& q1, const Pt& q2) {
    const double d1 = cross2(q1, q2, p1);
    const double d2 = cross2(q1, q2, p2);
    const double d3 = cross2(p1, p2, q1);
    const double d4 = cross2(p1, p2, q2);
    return ((d1 > 1e-12 && d2 < -1e-12) || (d1 < -1e-12 && d2 > 1e-12)) &&
           ((d3 > 1e-12 && d4 < -1e-12) || (d3 < -1e-12 && d4 > 1e-12));
}

static bool bridge_hole(
    const PodBuf<Pt>& outer,
    const PodBuf<Pt>& hole,
    const PodBuf<Pt>* const* others,
    int64_t n_others,
    PodBuf<Pt>& out
) {
    const int64_t hn = hole.len;
    const int64_t on = outer.len;
    int64_t hi = 0;
    for (int64_t i = 1; i < hn; ++i) {
        if (hole.data[i].x > hole.data[hi].x ||
            (hole.data[i].x == hole.data[hi].x && hole.data[i].y < hole.data[hi].y)) {
            hi = i;
        }
    }
    const Pt m = hole.data[hi];

    struct OrdItem {
        double d2;
        int64_t idx;
    };
    PodBuf<OrdItem> ord;
    if (!ord.reserve(on)) return false;
    for (int64_t i = 0; i < on; ++i) {
        const double dx = outer.data[i].x - m.x;
        const double dy = outer.data[i].y - m.y;
        ord.data[ord.len++] = {dx * dx + dy * dy, i};
    }
    std::stable_sort(ord.data, ord.data + on, [](const OrdItem& a, const OrdItem& b) {
        return a.d2 < b.d2;
    });

    auto crosses_poly = [&](const Pt& p, const PodBuf<Pt>& q) -> bool {
        const int64_t qn = q.len;
        for (int64_t i = 0; i < qn; ++i) {
            const Pt& a = q.data[i == 0 ? (qn - 1) : (i - 1)];
            const Pt& b = q.data[i];
            if (pt_eq(p, a) || pt_eq(p, b) || pt_eq(m, a) || pt_eq(m, b)) continue;
            if (segments_cross(m, p, a, b)) return true;
        }
        return false;
    };

    for (int64_t k = 0; k < on; ++k) {
        const int64_t oi = ord.data[k].idx;
        const Pt p = outer.data[oi];
        if (crosses_poly(p, outer) || crosses_poly(p, hole)) continue;
        bool bad = false;
        for (int64_t oi_o = 0; oi_o < n_others; ++oi_o) {
            if (crosses_poly(p, *others[oi_o])) {
                bad = true;
                break;
            }
        }
        if (!bad) {
            out.len = 0;
            if (!out.reserve(on + hn + 2)) {
                ord.destroy();
                return false;
            }
            for (int64_t i = 0; i <= oi; ++i) out.data[out.len++] = outer.data[i];
            for (int64_t i = hi; i < hn; ++i) out.data[out.len++] = hole.data[i];
            for (int64_t i = 0; i <= hi; ++i) out.data[out.len++] = hole.data[i];
            for (int64_t i = oi; i < on; ++i) out.data[out.len++] = outer.data[i];
            ord.destroy();
            return true;
        }
    }
    ord.destroy();
    return false;
}

static int64_t blocks_ear(
    const Pt* poly,
    const int32_t* idx,
    int64_t n,
    int32_t i0,
    int32_t i1,
    int32_t i2,
    const Pt& a,
    const Pt& b,
    const Pt& c
) {
    const double minx = std::min(std::min(a.x, b.x), c.x) - 1e-9;
    const double maxx = std::max(std::max(a.x, b.x), c.x) + 1e-9;
    const double miny = std::min(std::min(a.y, b.y), c.y) - 1e-9;
    const double maxy = std::max(std::max(a.y, b.y), c.y) + 1e-9;
    const double abx = b.x - a.x, aby = b.y - a.y;
    const double bcx = c.x - b.x, bcy = c.y - b.y;
    const double cax = a.x - c.x, cay = a.y - c.y;
    for (int64_t m = 0; m < n; ++m) {
        const int32_t j = idx[m];
        if (j == i0 || j == i1 || j == i2) continue;
        const Pt& p = poly[j];
        if (p.x < minx || p.x > maxx || p.y < miny || p.y > maxy) continue;
        if (abx * (p.y - a.y) - aby * (p.x - a.x) >= -1e-12 &&
            bcx * (p.y - b.y) - bcy * (p.x - b.x) >= -1e-12 &&
            cax * (p.y - c.y) - cay * (p.x - c.x) >= -1e-12 &&
            !pt_eq(p, a) && !pt_eq(p, b) && !pt_eq(p, c)) {
            return j;
        }
    }
    return -1;
}

static bool ear_clip(const Pt* poly, int64_t orig_n, PodBuf<Tri2>& tris_out) {
    if (orig_n < 3) return true;
    int32_t* idx = static_cast<int32_t*>(std::malloc(static_cast<size_t>(orig_n) * sizeof(int32_t)));
    uint8_t* left = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(orig_n)));
    int32_t* blk_v = static_cast<int32_t*>(std::malloc(static_cast<size_t>(orig_n) * sizeof(int32_t)));
    int32_t* blk_prev = static_cast<int32_t*>(std::malloc(static_cast<size_t>(orig_n) * sizeof(int32_t)));
    int32_t* blk_next = static_cast<int32_t*>(std::malloc(static_cast<size_t>(orig_n) * sizeof(int32_t)));
    if (!idx || !left || !blk_v || !blk_prev || !blk_next) {
        std::free(idx);
        std::free(left);
        std::free(blk_v);
        std::free(blk_prev);
        std::free(blk_next);
        return false;
    }
    for (int64_t i = 0; i < orig_n; ++i) {
        idx[i] = static_cast<int32_t>(i);
        left[i] = 1;
        blk_v[i] = -1;
        blk_prev[i] = -1;
        blk_next[i] = -1;
    }

    int64_t n = orig_n;
    int64_t guard = 0;
    const int64_t max_guard = 4 * orig_n * orig_n;
    bool ok = true;

    while (n > 3) {
        ++guard;
        if (guard > max_guard) {
            ok = false;
            break;
        }
        bool found = false;
        for (int64_t k = 0; k < n; ++k) {
            const int32_t i0 = idx[k == 0 ? (n - 1) : (k - 1)];
            const int32_t i1 = idx[k];
            const int32_t i2 = idx[(k + 1 == n) ? 0 : (k + 1)];
            const Pt& a = poly[i0];
            const Pt& b = poly[i1];
            const Pt& c = poly[i2];
            if (cross2(a, b, c) <= 1e-12) continue;
            if (blk_prev[i1] == i0 && blk_next[i1] == i2 && blk_v[i1] >= 0 && left[blk_v[i1]]) {
                continue;
            }
            const int64_t j = blocks_ear(poly, idx, n, i0, i1, i2, a, b, c);
            if (j >= 0) {
                blk_prev[i1] = i0;
                blk_next[i1] = i2;
                blk_v[i1] = static_cast<int32_t>(j);
                continue;
            }
            if (!tris_out.push({a, b, c})) {
                ok = false;
                break;
            }
            left[i1] = 0;
            for (int64_t m = k + 1; m < n; ++m) idx[m - 1] = idx[m];
            --n;
            found = true;
            break;
        }
        if (!ok) break;
        if (!found) {
            int64_t flat_k = -1;
            for (int64_t k = 0; k < n; ++k) {
                const int32_t i0 = idx[k == 0 ? (n - 1) : (k - 1)];
                const int32_t i1 = idx[k];
                const int32_t i2 = idx[(k + 1 == n) ? 0 : (k + 1)];
                if (std::fabs(cross2(poly[i0], poly[i1], poly[i2])) <= 1e-12) {
                    flat_k = k;
                    break;
                }
            }
            if (flat_k < 0) {
                ok = false;
                break;
            }
            left[idx[flat_k]] = 0;
            for (int64_t m = flat_k + 1; m < n; ++m) idx[m - 1] = idx[m];
            --n;
        }
    }
    if (ok && n == 3 && cross2(poly[idx[0]], poly[idx[1]], poly[idx[2]]) > 1e-12) {
        if (!tris_out.push({poly[idx[0]], poly[idx[1]], poly[idx[2]]})) ok = false;
    }

    std::free(idx);
    std::free(left);
    std::free(blk_v);
    std::free(blk_prev);
    std::free(blk_next);
    return ok;
}

static bool triangulate_loops(const PodBuf<Pt>* simple, int64_t n_loops, PodBuf<Tri2>& tris_out) {
    tris_out.len = 0;
    PodBuf<int64_t> outers, holes;
    PodBuf<double> areas;
    if (!areas.reserve(n_loops)) return false;
    for (int64_t i = 0; i < n_loops; ++i) {
        const double a = poly_area(simple[i].data, simple[i].len);
        areas.data[areas.len++] = a;
        if (a > 0.0) {
            if (!outers.push(i)) { outers.destroy(); holes.destroy(); areas.destroy(); return false; }
        } else if (a < 0.0) {
            if (!holes.push(i)) { outers.destroy(); holes.destroy(); areas.destroy(); return false; }
        }
    }

    const int64_t n_out = outers.len;
    PodBuf<int64_t>* groups = n_out > 0
        ? static_cast<PodBuf<int64_t>*>(std::calloc(static_cast<size_t>(n_out), sizeof(PodBuf<int64_t>)))
        : nullptr;
    if (n_out > 0 && !groups) {
        outers.destroy();
        holes.destroy();
        areas.destroy();
        return false;
    }

    bool ok = true;
    for (int64_t hi = 0; hi < holes.len && ok; ++hi) {
        const int64_t h_idx = holes.data[hi];
        const Pt probe = {simple[h_idx].data[0].x + 1e-4, simple[h_idx].data[0].y + 1e-4};
        int64_t best_o = -1;
        double best_a = HUGE_VAL;
        for (int64_t oi = 0; oi < n_out; ++oi) {
            const int64_t o_idx = outers.data[oi];
            if (point_inside_poly(probe, simple[o_idx].data, simple[o_idx].len)) {
                const double aa = std::fabs(areas.data[o_idx]);
                if (aa < best_a) {
                    best_a = aa;
                    best_o = oi;
                }
            }
        }
        if (best_o >= 0) {
            if (!groups[best_o].push(h_idx)) ok = false;
        }
    }

    for (int64_t oi = 0; oi < n_out && ok; ++oi) {
        const int64_t o_idx = outers.data[oi];
        PodBuf<Pt> poly;
        if (!poly.reserve(simple[o_idx].len)) {
            ok = false;
            break;
        }
        for (int64_t i = 0; i < simple[o_idx].len; ++i) poly.data[poly.len++] = simple[o_idx].data[i];

        PodBuf<int64_t>& grp = groups[oi];
        struct HoleKey {
            double neg_max_x;
            int64_t h_idx;
        };
        PodBuf<HoleKey> hkeys;
        if (!hkeys.reserve(grp.len)) {
            poly.destroy();
            ok = false;
            break;
        }
        double want = areas.data[o_idx];
        for (int64_t g = 0; g < grp.len; ++g) {
            const int64_t h_idx = grp.data[g];
            want += areas.data[h_idx];
            double mx = -HUGE_VAL;
            for (int64_t i = 0; i < simple[h_idx].len; ++i) {
                if (simple[h_idx].data[i].x > mx) mx = simple[h_idx].data[i].x;
            }
            hkeys.data[hkeys.len++] = {-mx, h_idx};
        }
        std::stable_sort(hkeys.data, hkeys.data + hkeys.len, [](const HoleKey& a, const HoleKey& b) {
            return a.neg_max_x < b.neg_max_x;
        });

        PodBuf<const PodBuf<Pt>*> other_ptrs;
        for (int64_t n = 0; n < hkeys.len && ok; ++n) {
            other_ptrs.len = 0;
            for (int64_t m = n + 1; m < hkeys.len; ++m) {
                if (!other_ptrs.push(&simple[hkeys.data[m].h_idx])) {
                    ok = false;
                    break;
                }
            }
            if (!ok) break;
            PodBuf<Pt> next_poly;
            if (!bridge_hole(poly, simple[hkeys.data[n].h_idx], other_ptrs.data, other_ptrs.len, next_poly)) {
                next_poly.destroy();
                ok = false;
                break;
            }
            poly.destroy();
            poly = next_poly;
        }
        other_ptrs.destroy();
        hkeys.destroy();

        const int64_t t_start = tris_out.len;
        if (ok) {
            ok = ear_clip(poly.data, poly.len, tris_out);
        }
        poly.destroy();
        if (ok) {
            double got_cross = 0.0;
            for (int64_t ti = t_start; ti < tris_out.len; ++ti) {
                got_cross += cross2(tris_out.data[ti].a, tris_out.data[ti].b, tris_out.data[ti].c);
            }
            if (std::fabs(got_cross * 0.5 - want) > 0.01 * std::fabs(want) + 0.5) {
                ok = false;
            }
        }
    }

    if (groups) {
        for (int64_t oi = 0; oi < n_out; ++oi) groups[oi].destroy();
        std::free(groups);
    }
    outers.destroy();
    holes.destroy();
    areas.destroy();
    return ok;
}

static bool extract_loops(const uint8_t* mask, int32_t h, int32_t w, PodBuf<Poly>& loops_out) {
    const int32_t ph = h + 2;
    const int32_t pw = w + 2;
    uint8_t* pad = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(ph) * pw, 1));
    if (!pad) return false;
    for (int32_t y = 0; y < h; ++y) {
        std::memcpy(pad + static_cast<size_t>(y + 1) * pw + 1, mask + static_cast<size_t>(y) * w, static_cast<size_t>(w));
    }

    // Marching-squares crossings table: count + up to 2 (from, to) pairs.
    static constexpr int8_t CROSS_CNT[16] = {0, 1, 1, 1, 1, 2, 1, 1, 1, 1, 2, 1, 1, 1, 1, 0};
    static constexpr int8_t CROSS_F[16][2] = {
        {0,0},{3,0},{2,0},{3,0},{1,0},{3,1},{2,0},{3,0},
        {0,0},{0,0},{0,2},{0,0},{1,0},{1,0},{2,0},{0,0}
    };
    static constexpr int8_t CROSS_T[16][2] = {
        {0,0},{2,0},{1,0},{1,0},{0,0},{0,2},{0,0},{0,0},
        {3,0},{2,0},{1,3},{1,0},{3,0},{2,0},{3,0},{0,0}
    };

    PodBuf<uint64_t> keys;
    PodBuf<uint64_t> vals;
    for (int32_t ry = 0; ry < ph - 1; ++ry) {
        const uint8_t* r0 = pad + static_cast<size_t>(ry) * pw;
        const uint8_t* r1 = r0 + pw;
        const int64_t y2 = static_cast<int64_t>(ry - 1) * 2 + 4;
        for (int32_t cx = 0; cx < pw - 1; ++cx) {
            const int code = (r0[cx] << 3) | (r0[cx + 1] << 2) | (r1[cx + 1] << 1) | r1[cx];
            const int cnt = CROSS_CNT[code];
            if (!cnt) continue;
            const int64_t x2 = static_cast<int64_t>(cx - 1) * 2 + 4;
            const uint64_t edges[4] = {
                (static_cast<uint64_t>(x2 + 1) << 20) | static_cast<uint64_t>(y2),
                (static_cast<uint64_t>(x2 + 2) << 20) | static_cast<uint64_t>(y2 + 1),
                (static_cast<uint64_t>(x2 + 1) << 20) | static_cast<uint64_t>(y2 + 2),
                (static_cast<uint64_t>(x2) << 20) | static_cast<uint64_t>(y2 + 1),
            };
            for (int c = 0; c < cnt; ++c) {
                if (!keys.push(edges[CROSS_F[code][c]]) || !vals.push(edges[CROSS_T[code][c]])) {
                    std::free(pad);
                    keys.destroy();
                    vals.destroy();
                    return false;
                }
            }
        }
    }
    std::free(pad);
    if (keys.len == 0) {
        keys.destroy();
        vals.destroy();
        return true;
    }

    size_t cap = 16;
    while (cap < static_cast<size_t>(keys.len) * 2) cap <<= 1;
    const size_t hmask = cap - 1;
    uint64_t* hkey = static_cast<uint64_t*>(std::malloc(cap * sizeof(uint64_t)));
    uint64_t* hval = static_cast<uint64_t*>(std::malloc(cap * sizeof(uint64_t)));
    uint8_t* hstate = static_cast<uint8_t*>(std::calloc(cap, 1));  // 0=empty, 1=live, 2=deleted
    if (!hkey || !hval || !hstate) {
        std::free(hkey);
        std::free(hval);
        std::free(hstate);
        keys.destroy();
        vals.destroy();
        return false;
    }

    auto hash64 = [](uint64_t k) -> size_t {
        k ^= k >> 33;
        k *= 0xFF51AFD7ED558CCDULL;
        k ^= k >> 33;
        return static_cast<size_t>(k);
    };

    for (int64_t i = 0; i < keys.len; ++i) {
        size_t slot = hash64(keys.data[i]) & hmask;
        while (hstate[slot] == 1 && hkey[slot] != keys.data[i]) slot = (slot + 1) & hmask;
        hkey[slot] = keys.data[i];
        hval[slot] = vals.data[i];
        hstate[slot] = 1;
    }

    auto pop_key = [&](uint64_t k, uint64_t& out_v) -> bool {
        size_t slot = hash64(k) & hmask;
        while (hstate[slot] != 0) {
            if (hstate[slot] == 1 && hkey[slot] == k) {
                out_v = hval[slot];
                hstate[slot] = 2;
                return true;
            }
            slot = (slot + 1) & hmask;
        }
        return false;
    };

    PodBuf<uint64_t> chain;
    bool ok = true;
    constexpr uint64_t MASK20 = (1ULL << 20) - 1;
    for (int64_t i = 0; i < keys.len && ok; ++i) {
        const uint64_t start = keys.data[i];
        uint64_t cur = 0;
        if (!pop_key(start, cur)) continue;
        chain.len = 0;
        if (!chain.push(start)) {
            ok = false;
            break;
        }
        while (cur != start) {
            if (!chain.push(cur)) {
                ok = false;
                break;
            }
            uint64_t nxt = 0;
            if (!pop_key(cur, nxt)) {
                chain.len = 0;
                break;
            }
            cur = nxt;
        }
        if (!ok) break;
        if (chain.len >= 3) {
            Poly poly;
            if (!poly.pts.reserve(chain.len)) {
                ok = false;
                break;
            }
            for (int64_t j = chain.len - 1; j >= 0; --j) {
                const uint64_t k = chain.data[j];
                const double x = static_cast<double>(static_cast<int64_t>(k >> 20) - 4) * 0.5 + 0.5;
                const double y = static_cast<double>(static_cast<int64_t>(k & MASK20) - 4) * 0.5 + 0.5;
                poly.pts.data[poly.pts.len++] = {x, -y};  // y-up
            }
            if (!loops_out.push(poly)) {
                poly.destroy();
                ok = false;
                break;
            }
        }
    }

    chain.destroy();
    std::free(hkey);
    std::free(hval);
    std::free(hstate);
    keys.destroy();
    vals.destroy();
    return ok;
}

static bool rectangles_fallback(const uint8_t* mask, int32_t h, int32_t w, double x_off, double y_off, PodBuf<Tri2>& tris_out) {
    struct Run {
        int32_t a, b, y0;
        bool active;
    };
    PodBuf<Run> open_runs;
    PodBuf<Run> cur_runs;
    tris_out.len = 0;

    for (int32_t y = 0; y <= h; ++y) {
        cur_runs.len = 0;
        if (y < h) {
            const uint8_t* row = mask + static_cast<size_t>(y) * w;
            int32_t x = 0;
            while (x < w) {
                if (row[x]) {
                    int32_t x1 = x;
                    while (x1 < w && row[x1]) ++x1;
                    if (!cur_runs.push({x, x1, y, true})) {
                        open_runs.destroy();
                        cur_runs.destroy();
                        return false;
                    }
                    x = x1;
                } else {
                    ++x;
                }
            }
        }
        // Close open runs not in cur_runs.
        int64_t write_i = 0;
        for (int64_t oi = 0; oi < open_runs.len; ++oi) {
            const Run r = open_runs.data[oi];
            bool found = false;
            for (int64_t ci = 0; ci < cur_runs.len; ++ci) {
                if (cur_runs.data[ci].a == r.a && cur_runs.data[ci].b == r.b) {
                    found = true;
                    cur_runs.data[ci].active = false;  // already open
                    break;
                }
            }
            if (!found) {
                const Pt p0 = {r.a + x_off, r.y0 + y_off};
                const Pt p1 = {r.b + x_off, r.y0 + y_off};
                const Pt p2 = {r.b + x_off, y + y_off};
                const Pt p3 = {r.a + x_off, y + y_off};
                if (!tris_out.push({p0, p1, p2}) || !tris_out.push({p0, p2, p3})) {
                    open_runs.destroy();
                    cur_runs.destroy();
                    return false;
                }
            } else {
                open_runs.data[write_i++] = r;
            }
        }
        open_runs.len = write_i;
        for (int64_t ci = 0; ci < cur_runs.len; ++ci) {
            if (cur_runs.data[ci].active) {
                if (!open_runs.push(cur_runs.data[ci])) {
                    open_runs.destroy();
                    cur_runs.destroy();
                    return false;
                }
            }
        }
    }
    open_runs.destroy();
    cur_runs.destroy();
    return true;
}

static int clip_to_triangle(const Tri2& piece, const Pt tri[3], double sign, Pt out_poly[16]) {
    Pt buf_a[16], buf_b[16];
    buf_a[0] = piece.a;
    buf_a[1] = piece.b;
    buf_a[2] = piece.c;
    int n = 3;
    Pt* src = buf_a;
    Pt* dst = buf_b;
    for (int k = 0; k < 3; ++k) {
        const Pt& a = tri[k];
        const Pt& b = tri[(k + 1) % 3];
        int m = 0;
        for (int i = 0; i < n; ++i) {
            const Pt& p = src[i == 0 ? (n - 1) : (i - 1)];
            const Pt& q = src[i];
            const double dp = sign * cross2(a, b, p);
            const double dq = sign * cross2(a, b, q);
            if (dq >= 0.0) {
                if (dp < 0.0) {
                    const double t = dp / (dp - dq);
                    dst[m++] = {p.x + t * (q.x - p.x), p.y + t * (q.y - p.y)};
                }
                dst[m++] = q;
            } else if (dp >= 0.0) {
                const double t = dp / (dp - dq);
                dst[m++] = {p.x + t * (q.x - p.x), p.y + t * (q.y - p.y)};
            }
        }
        n = m;
        if (n < 3) return 0;
        Pt* tmp = src;
        src = dst;
        dst = tmp;
    }
    for (int i = 0; i < n; ++i) out_poly[i] = src[i];
    return n;
}

}  // namespace

// Fused _tri_mask + mask_triangles + clip_to_triangle + sliver/winding filter.
// Returns count of emitted clipped triangles (>= 0), or -1 on allocation failure.
// If the triangle is skipped by _tri_mask, sets *inside_out = 0 and returns 0.
DSFF_API int64_t dsff_cutout_tri(
    const uint8_t* alpha_pass,
    int32_t width,
    int32_t height,
    const double* pts6,
    double tolerance,
    double cut_min_hidden,
    int32_t cut_min_texels,
    double mask_margin,
    int32_t* inside_out,
    int32_t* passed_out,
    int32_t* fallback_out,
    double** tris_out
) {
    *inside_out = 0;
    *passed_out = 0;
    *fallback_out = 0;
    *tris_out = nullptr;

    const double ax = pts6[0], ay = pts6[1];
    const double bx = pts6[2], by = pts6[3];
    const double cx = pts6[4], cy = pts6[5];
    const double min_x = std::min(std::min(ax, bx), cx);
    const double max_x = std::max(std::max(ax, bx), cx);
    const double min_y = std::min(std::min(ay, by), cy);
    const double max_y = std::max(std::max(ay, by), cy);
    const double m = mask_margin + 1.0;
    const int32_t x0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(min_x - m)));
    const int32_t x1 = std::min<int32_t>(width, static_cast<int32_t>(std::ceil(max_x + m)) + 1);
    const int32_t y0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(min_y - m)));
    const int32_t y1 = std::min<int32_t>(height, static_cast<int32_t>(std::ceil(max_y + m)) + 1);
    const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    if (x0 >= x1 || y0 >= y1 || std::fabs(area) < 1e-9) return 0;

    bool any_p = false, all_p = true;
    for (int32_t y = y0; y < y1; ++y) {
        const uint8_t* row = alpha_pass + static_cast<size_t>(y) * width;
        for (int32_t x = x0; x < x1; ++x) {
            if (row[x]) any_p = true;
            else all_p = false;
        }
        if (any_p && !all_p) break;
    }
    if (!any_p || all_p) return 0;

    const int32_t bw = x1 - x0;
    const int32_t bh = y1 - y0;
    const int32_t pw = bw + 2;
    const int32_t ph = bh + 2;
    uint8_t* padded = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(ph) * pw, 1));
    if (!padded) return -1;

    const double abs_area = std::fabs(area);
    const double l0 = std::max(std::hypot(bx - cx, by - cy), 1e-9);
    const double l1 = std::max(std::hypot(cx - ax, cy - ay), 1e-9);
    const double l2 = std::max(std::hypot(ax - bx, ay - by), 1e-9);
    int32_t inside_n = 0;
    int32_t passed_n = 0;

    for (int32_t py = 0; py < bh; ++py) {
        const double gy = static_cast<double>(y0 + py) + 0.5;
        const double cy_gy = cy - gy;
        const double by_gy = by - gy;
        const double ay_gy = ay - gy;
        const uint8_t* arow = alpha_pass + static_cast<size_t>(y0 + py) * width + x0;
        uint8_t* prowl = padded + static_cast<size_t>(py + 1) * pw + 1;
        for (int32_t px = 0; px < bw; ++px) {
            const double gx = static_cast<double>(x0 + px) + 0.5;
            const double w0 = ((bx - gx) * cy_gy - by_gy * (cx - gx)) / area;
            const double w1 = ((cx - gx) * ay_gy - cy_gy * (ax - gx)) / area;
            const double w2 = (1.0 - w0) - w1;
            const uint8_t pass = arow[px];
            if (w0 >= 0.0 && w1 >= 0.0 && w2 >= 0.0) {
                ++inside_n;
                if (pass) ++passed_n;
            }
            if (pass &&
                (w0 * abs_area / l0 >= -mask_margin) &&
                (w1 * abs_area / l1 >= -mask_margin) &&
                (w2 * abs_area / l2 >= -mask_margin)) {
                prowl[px] = 1;
            }
        }
    }

    if (inside_n < cut_min_texels || passed_n == 0 ||
        static_cast<double>(inside_n - passed_n) < cut_min_hidden * static_cast<double>(inside_n)) {
        std::free(padded);
        return 0;
    }

    *inside_out = inside_n;
    *passed_out = passed_n;

    const double x_off = static_cast<double>(x0 - 1);
    const double y_off = static_cast<double>(y0 - 1);

    PodBuf<Poly> flipped;
    if (!extract_loops(padded, ph, pw, flipped)) {
        std::free(padded);
        for (int64_t i = 0; i < flipped.len; ++i) flipped.data[i].destroy();
        flipped.destroy();
        return -1;
    }

    PodBuf<Tri2> pieces;
    bool got_tris = false;
    const double tols[3] = {tolerance, tolerance * 0.5, 0.0};
    PodBuf<Pt>* simple = flipped.len > 0
        ? static_cast<PodBuf<Pt>*>(std::calloc(static_cast<size_t>(flipped.len), sizeof(PodBuf<Pt>)))
        : nullptr;
    if (flipped.len > 0 && !simple) {
        std::free(padded);
        for (int64_t i = 0; i < flipped.len; ++i) flipped.data[i].destroy();
        flipped.destroy();
        return -1;
    }

    for (int ti = 0; ti < 3; ++ti) {
        const double tol = tols[ti];
        bool ok_s = true;
        for (int64_t li = 0; li < flipped.len; ++li) {
            if (!simplify_poly(flipped.data[li].pts.data, flipped.data[li].pts.len, tol, simple[li])) {
                ok_s = false;
                break;
            }
            drop_collinear(simple[li]);
        }
        if (ok_s && triangulate_loops(simple, flipped.len, pieces)) {
            for (int64_t pi = 0; pi < pieces.len; ++pi) {
                pieces.data[pi].a = {pieces.data[pi].a.x + x_off, -pieces.data[pi].a.y + y_off};
                pieces.data[pi].b = {pieces.data[pi].b.x + x_off, -pieces.data[pi].b.y + y_off};
                pieces.data[pi].c = {pieces.data[pi].c.x + x_off, -pieces.data[pi].c.y + y_off};
            }
            got_tris = true;
            break;
        }
    }

    if (simple) {
        for (int64_t li = 0; li < flipped.len; ++li) simple[li].destroy();
        std::free(simple);
    }
    for (int64_t i = 0; i < flipped.len; ++i) flipped.data[i].destroy();
    flipped.destroy();

    if (!got_tris) {
        *fallback_out = 1;
        if (!rectangles_fallback(padded, ph, pw, x_off, y_off, pieces)) {
            std::free(padded);
            pieces.destroy();
            return -1;
        }
    }
    std::free(padded);

    const Pt src_tri[3] = {{ax, ay}, {bx, by}, {cx, cy}};
    const double src_cross = cross2(src_tri[0], src_tri[1], src_tri[2]);
    const double clip_sign = src_cross > 0.0 ? 1.0 : -1.0;
    const bool flip_src = src_cross < 0.0;

    PodBuf<double> out_d;
    int64_t n_emit = 0;
    Pt clipped_poly[16];
    for (int64_t pi = 0; pi < pieces.len; ++pi) {
        const int nv = clip_to_triangle(pieces.data[pi], src_tri, clip_sign, clipped_poly);
        for (int k = 1; k < nv - 1; ++k) {
            const Pt& p0 = clipped_poly[0];
            const Pt& p1 = clipped_poly[k];
            const Pt& p2 = clipped_poly[k + 1];
            const double cr = (p1.x - p0.x) * (p2.y - p0.y) - (p1.y - p0.y) * (p2.x - p0.x);
            if (std::fabs(cr) < 1e-9) continue;
            const bool flip = cr < 0.0;
            if (!out_d.reserve(out_d.len + 6)) {
                pieces.destroy();
                out_d.destroy();
                return -1;
            }
            out_d.data[out_d.len++] = p0.x;
            out_d.data[out_d.len++] = p0.y;
            if (flip == flip_src) {
                out_d.data[out_d.len++] = p1.x;
                out_d.data[out_d.len++] = p1.y;
                out_d.data[out_d.len++] = p2.x;
                out_d.data[out_d.len++] = p2.y;
            } else {
                out_d.data[out_d.len++] = p2.x;
                out_d.data[out_d.len++] = p2.y;
                out_d.data[out_d.len++] = p1.x;
                out_d.data[out_d.len++] = p1.y;
            }
            ++n_emit;
        }
    }
    pieces.destroy();
    *tris_out = out_d.release();
    return n_emit;
}
