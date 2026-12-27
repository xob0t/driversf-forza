"""Build a complete DigitalPlan from an Anark dash scene and its display patches."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import dash_shader
from dsfforza.convert.digital_dash.geometry import _is_convex
from dsfforza.convert.digital_dash.model import (
    BAR_LIT_FROM,
    CELL_MARGIN,
    CHANGES,
    COLUMN,
    DIGIT_PITCH,
    GEAR,
    GEAR_CHARS,
    GEAR_PITCH,
    KMH_DIGITS,
    MAX_BAR_COLUMNS,
    MIN_ARTWORK,
    PALETTE,
    PIECE_SIZE,
    RPM_METERS,
    RPM_STEPS,
    RT_H,
    RT_W,
    SCALE,
    SPEED_DIGITS,
    SPEED_SLOTS,
    STATIC,
    TACH_DIGITS,
    TACH_PITCH,
    DigitalPlan,
    bar_v,
    coverage,
    pixel_size,
)
from dsfforza.convert.digital_dash.needles import _needles, gauge_scale
from dsfforza.convert.digital_dash.partition import _bar_layer_overlaps, _emit_partitioned_quads
from dsfforza.convert.digital_dash.rpm_cells import (
    _accumulate_rpm_events,
    bar_cells,
    cell_runs,
    static_detail,
)
from dsfforza.convert.digital_dash.scene import (
    _blit_meter_gear,
    _layer_cropped,
    _meter_gear_strips,
    _pack_cell_crops,
    _pack_meter_gear,
    _palette,
    _rest_state,
    _rgba,
    _shown_spans,
    _supports_tach_digits,
    speed_units,
)
from dsfforza.convert.digital_dash.segments import bar_segments, edge_pieces


def build_plan(dash, patches: list, redline: float, *, hd_dash: bool = False) -> DigitalPlan | None:
    """Build native needles, glyph strips and live opacity layers for a scene.
    Partition all of them against the display geometry in render-target space."""
    from PIL import Image

    from dsfforza.convert import dash_scene as ds

    if not patches:
        return None
    tach_max = dash.number("TACH_MAX") or redline
    units = speed_units(dash)
    report: dict = {"tach_max": tach_max, "patches": len(patches), "units": units}
    # The part of the scene the displays show (render-target pixels, whole).
    wins = [p.window() for p in patches]
    ux0, ux1 = max(0, math.floor(min(w[0] for w in wins))), min(RT_W, math.ceil(max(w[1] for w in wins)))
    uy0, uy1 = max(0, math.floor(min(w[2] for w in wins))), min(RT_H, math.ceil(max(w[3] for w in wins)))
    if ux1 - ux0 < 4 or uy1 - uy0 < 4:
        return None
    view = (ux0, ux1, uy0, uy1)
    # Needles become DSF needles and leave the artwork.
    found, needles = _needles(dash, view, patches, tach_max, min(tach_max, redline))
    for n in found:  # from the scene's speed units into the gauge's mph (#593)
        n["per_unit"], n["top"] = gauge_scale(n["family"], n["per_unit"], n["top"], units)
    report["needles"] = [n["family"] for n in found]

    from dsfforza.convert import dash_tracks

    _rest_state(dash, tach_max)
    shown = coverage(patches, view, ux1 - ux0, uy1 - uy0)
    layers = dash_tracks.collect(dash, view, tach_max, shown, exclude=needles)

    def keep_static(i):
        return i not in needles and i not in layers.elements

    # 1. The scene at rest.
    _rest_state(dash, tach_max)
    base_img = np.asarray(ds.render(dash, RT_W * SCALE, keep=keep_static, view=view), np.uint8)
    W = H = dash_shader.HD_SIZE if hd_dash else dash_shader.SIZE
    plan = DigitalPlan(W, H, bytearray(W * H * 4))

    # 2. Speed digits and gear: cells of the text element's glyphs (cropped tightly on render).
    columns = []  # (kind, cell images cropped to cell (None = blank), cell box, slot rects in render-scale px)
    for kind, key, count in (("speed", "TEXT_SPEED", SPEED_SLOTS), ("tach", "TEXT_TACH", len(TACH_DIGITS))):
        speed = dash.bound(key)
        if speed is None or (kind == "tach" and not _supports_tach_digits(dash, speed)):
            continue
        tmpl = "8" * count
        raw_cells: list = [None]
        for d in range(10):
            dash.text_override[speed] = tmpl[:-1] + str(d)
            raw_cells.append(_layer_cropped(dash, speed, view, {speed: {count - 1}}))
        dash.text_override[speed] = tmpl
        rects = [_layer_cropped(dash, speed, view, {speed: {count - 1 - j}})[0] for j in range(count)]
        boxes = [b for b, _ in raw_cells[1:] if b]
        _rest_state(dash, tach_max)
        if all(rects) and boxes:
            cell = (
                min(b[0] for b in boxes),
                max(b[1] for b in boxes),
                min(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
            # each slot: the '8' rect's offset applied to the cell box of slot 0
            slots = [(cell[0] + r[0] - rects[0][0], cell[1] + r[0] - rects[0][0], cell[2], cell[3]) for r in rects]
            columns.append((kind, _pack_cell_crops(raw_cells, cell), cell, slots))
    gear = dash.bound("TEXT_GEAR")
    if gear is not None:
        raw_cells = []
        for ch in GEAR_CHARS:
            dash.text_override[gear] = ch
            raw_cells.append(_layer_cropped(dash, gear, view))
        _rest_state(dash, tach_max)
        boxes = [b for b, _ in raw_cells if b]
        if boxes:
            cell = (
                min(b[0] for b in boxes),
                max(b[1] for b in boxes),
                min(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
            columns.append(("gear", _pack_cell_crops(raw_cells, cell), cell, [cell]))
    mg_strips = _meter_gear_strips(dash, view, shown, keep_static, tach_max)

    # 3. What the rpm changes: per pixel up to two changes (white -> green -> orange on
    # the LFA's ring), the step each happens at and the colour it brings. A pixel that
    # goes back to its rest colour (a needle sweeping past) stays at rest.
    # Text is handled by the separate digit strips above.
    def keep_rpm(i):
        return keep_static(i) and dash.E[i].type != 4

    # Up to the Forza redline, which the bar reaches at DSF's (the engine feeds
    # rpm / p42 x 0.5: the bar shows the rpm as a share of the redline).
    top = min(tach_max, redline)
    steps = [top * (k + 1) / RPM_STEPS for k in range(RPM_STEPS)]
    meters = [k for k in RPM_METERS if dash.bound(k) is not None and k not in layers.meters]
    frame_drawables = [[d for d in dash.drawables() if keep_rpm(d[-2])]]
    if meters:
        shift_ref = ds.SHIFT_LIGHTS_REDLINE_FRAC * max(1.0, redline)
        for rpm in steps:
            _rest_state(dash, tach_max)
            for key in meters:
                # Confirmed-static (FM4 0x82369a38, FH1 0x826ae994): SHIFT_LIGHTS uses rpm / (0.9 * redline),
                # scrubbing PROGRESS for <= 1.0 and playing looping FLASH for > 1.0.
                # TODO(fit, #506): only mixed/unsupported tracks reach this sampled
                # fallback. Opacity-only components use the live slides instead.
                dash.progress(key, rpm / shift_ref if key == "METER_SHIFT_LIGHTS" else rpm / tach_max)
            frame_drawables.append([d for d in dash.drawables() if keep_rpm(d[-2])])
        _rest_state(dash, tach_max)
    # Free ss=2 layers cached during base/needle renders before the ss=1 RPM sweep.
    if getattr(dash, "quad_cache", None) is not None:
        dash.quad_cache.layers.clear()
        dash.quad_cache.size = 0
    frames_iter = ds.iter_frame_diffs_rgb(dash, frame_drawables, RT_W, view=view)
    _, base_u8 = next(frames_iter)
    base1 = base_u8.astype(np.float32) * np.float32(1.0 / 255.0)
    hgt, wid = base1.shape[:2]
    if meters:
        ev_step, ev_col, flicker = _accumulate_rpm_events(frames_iter, base_u8)
    else:
        ev_step = np.full((CHANGES, hgt, wid), -1, np.int32)
        ev_col = np.zeros((CHANGES, hgt, wid, 3), np.float32)
        flicker = np.zeros((hgt, wid), bool)
    del frames_iter, frame_drawables
    if getattr(dash, "quad_cache", None) is not None:
        dash.quad_cache.layers.clear()
        dash.quad_cache.size = 0
    ev_step[:, flicker] = -1
    # Only what the displays' triangles show: Forza draws nothing of the scene off them.
    report["rpm_pixels_off_display"] = int(((ev_step[0] >= 0) & ~shown).sum())
    ev_step[:, ~shown] = -1
    report["rpm_pixels"] = int((ev_step[0] >= 0).sum())
    report["flicker_pixels"] = int(flicker.sum())
    # The bar pieces are drawn from cells no finer than PIECE_SIZE, box-filtered.
    size = pixel_size(patches)
    cell_px = max(1, math.ceil(PIECE_SIZE / size - 1e-6)) if size else 1
    detail = static_detail(base1, ev_step, shown, cell_px)
    segments, covered = bar_segments(base1, ev_step, ev_col, shown, detail, cell_px)
    rest_step = ev_step.copy()  # what the segments leave to the cells
    rest_step[:, covered] = -1
    rest_detail = (
        static_detail(base1, rest_step, shown, cell_px) if covered.any() else detail
    )  # for bar_cells and edge_pieces
    g_rest, g_col, g_step, lit = bar_cells(base1, rest_step, ev_col, shown, cell_px, covered, rest_detail)
    # lit pixels in no drawn cell (cells mostly off the display, or hardly changing)
    in_cell = np.repeat(np.repeat(lit, cell_px, 0), cell_px, 1)[:hgt, :wid] | covered
    edges = segments + edge_pieces(base1, rest_step, ev_col, shown, in_cell, cell_px, rest_detail)
    for outline, *_ in edges[len(segments) :]:
        (x0, y1), (x1, _), _, (_, y0) = outline
        in_cell[y0:y1, x0:x1] = True
    report["rpm_pixels_left_out"] = int(((ev_step[0] >= 0) & ~in_cell).sum())

    # Texture: columns on the right, the artwork on the left. The digital dials draw
    # opaque (no alpha test), so every cell carries the artwork under it.
    x = W
    cols = []  # (kind, slot index, x, width, strip y)
    pitches = {"speed": DIGIT_PITCH, "tach": TACH_PITCH, "gear": GEAR_PITCH}
    for kind, _, cell, slots in columns:
        pitch = int(pitches[kind] * H)
        aspect = (cell[1] - cell[0]) / max(1, cell[3] - cell[2])
        w = max(4, int(math.ceil((pitch - 2 * CELL_MARGIN) * aspect / 4.0)) * 4) + 2 * CELL_MARGIN
        for j in range(len(slots)):
            start = H // 2 if kind == "tach" and j % 2 else 0
            if start == 0:
                x -= w
            cols.append((kind, j, x, w, start))
    mg_cols, x = _pack_meter_gear(mg_strips, x, H)
    # Bar columns: one per (rest, first, second colour, steps between the changes).
    signatures, sig_img = {}, None
    if lit.any() or edges:
        # cells first, then the edge pieces
        e_rest = np.array([e[1] for e in edges], np.float32).reshape(-1, 3)
        e_col = np.array([e[2] for e in edges], np.float32).reshape(-1, CHANGES, 3)
        e_step = np.array([e[3] for e in edges], np.int32).reshape(-1, CHANGES)
        st = [np.concatenate([g_step[level][lit], e_step[:, level]]) for level in range(CHANGES)]
        states = [np.concatenate([g_rest[lit], e_rest])]
        states += [np.concatenate([g_col[level][lit], e_col[:, level]]) for level in range(CHANGES)]
        palette, labels = _palette(np.concatenate(states), PALETTE)
        n = len(states[0])
        lab = [labels[i * n : (i + 1) * n] for i in range(CHANGES + 1)]
        later = [np.where(st[level] >= 0, lab[level + 1], -1) for level in range(1, CHANGES)]
        gaps = [np.where(st[level] >= 0, st[level] - st[0], -1) for level in range(1, CHANGES)]
        keys = np.stack([lab[0], lab[1], *later, *gaps], 1)
        uniq, inverse, freq = np.unique(keys, axis=0, return_counts=True, return_inverse=True)
        # Preserve the legacy bar budget when adding a tachometer. The extra
        # digits share the artwork reserve, never the last 64 pixels of artwork.
        tach_width = sum(w for kind, _, _, w, start in cols if kind == "tach" and not start)
        room = max(0, min(MAX_BAR_COLUMNS, (x + tach_width - 256) // COLUMN, (x - MIN_ARTWORK) // COLUMN))
        order = np.argsort(-freq)
        keep = set(order[:room].tolist())
        # signatures that don't fit fold onto their first change only
        for s_idx in range(len(uniq)):
            if s_idx in keep:
                signatures[s_idx] = tuple(int(v) for v in uniq[s_idx])
        fold = {}
        for s_idx in range(len(uniq)):
            if s_idx not in keep:  # the most common kept column with the same first change,
                same = [k for k in order[:room] if tuple(uniq[k][:2]) == tuple(uniq[s_idx][:2])]
                if not same and room:  # else the nearest in rest and lit colour (a hole otherwise)
                    near = [((palette[uniq[k][:2]] - palette[uniq[s_idx][:2]]) ** 2).sum() for k in order[:room]]
                    same = [order[int(np.argmin(near))]]
                fold[s_idx] = int(same[0]) if same else -1
        if fold:
            lut = np.arange(len(uniq), dtype=np.intp)
            for k, v in fold.items():
                lut[k] = v
            inverse = lut[inverse.ravel()]
        else:
            inverse = inverse.ravel()
        sig_img = np.full(lit.shape, -1, np.int32)
        sig_img[lit] = inverse[: int(lit.sum())]
        edge_sig = inverse[int(lit.sum()) :]
        x -= COLUMN * len(signatures)
        bar_x = x
        report["bar_columns"] = len(signatures)
        report["bar_signatures"] = int(len(uniq))
    bg_w = (x // 4) * 4
    if bg_w < MIN_ARTWORK:
        return None
    # The artwork: the union of the displays' windows.
    k_bg = min(bg_w / max(1e-6, ux1 - ux0), H / max(1e-6, uy1 - uy0))
    if layers.boxes:
        k_bg, tiles = layers.layout(bg_w, H, view)
    bw, bh = max(1, int((ux1 - ux0) * k_bg)), max(1, int((uy1 - uy0) * k_bg))
    full = Image.fromarray(base_img)
    plan.blit(0, 0, full.convert("RGBA").resize((bw, bh), Image.LANCZOS))
    report["artwork"] = [bw, bh]

    def art_uv(px, py):
        return ((px - ux0) * k_bg / W, (py - uy0) * k_bg / H)

    # Digit and gear cells: cell 0 at the top (blank: the artwork), the engine adds the
    # offset. Each slot has its own column: the artwork under it differs.
    digs: list = []  # (x0, x1, y0, y1, uvbox, slot)
    digits = KMH_DIGITS if units == "kmh" else SPEED_DIGITS
    shown_x = {kind: _shown_spans(slots) for kind, _, _, slots in columns}
    for kind, j, cx, cw, start in cols:
        _, cells, cell, slots = next(c for c in columns if c[0] == kind)
        r = slots[j]
        pitch = pitches[kind] * H
        ch = int(pitch) - 2 * CELL_MARGIN
        x0, x1 = max(0, r[0]), min(base_img.shape[1], r[1])
        y0, y1 = max(0, r[2]), min(base_img.shape[0], r[3])
        if x1 <= x0 or y1 <= y0:
            continue
        under_e = ds.srgb_u8_to_edram(base_img[y0:y1, x0:x1, :3])
        for n, img in enumerate(cells):
            if img is None:
                tile = Image.fromarray(base_img[y0:y1, x0:x1, :3]).convert("RGBA")
            else:
                out_e = under_e.copy()
                g = img[y0 - r[2] : y1 - r[2], x0 - r[0] : x1 - r[0]].astype(np.float32) * np.float32(1.0 / 255.0)
                a = g[..., 3:4]
                out_e[: g.shape[0], : g.shape[1]] = out_e[: g.shape[0], : g.shape[1]] * (1 - a) + g[..., :3] * a
                tile = Image.fromarray(ds.edram_to_srgb_u8(out_e)).convert("RGBA")
            tile = tile.resize((cw - 2 * CELL_MARGIN, ch), Image.LANCZOS)
            y = start + int(round(n * pitch)) + CELL_MARGIN
            plan.blit(cx + CELL_MARGIN, y, tile)
            # the margins repeat the cell's edge texels: filtering at its border stays inside it
            t = np.asarray(tile)
            for m in range(CELL_MARGIN):
                plan.blit(cx + CELL_MARGIN, y - 1 - m, Image.fromarray(t[:1]))
                plan.blit(cx + CELL_MARGIN, y + ch + m, Image.fromarray(t[-1:]))
        # Neighbouring slots whose cells overlap (wide glyphs, tight tracking) meet half way:
        # two quads in one plane z-fight where they overlap.
        a, b = shown_x[kind][j]
        # The partition clips against the actual UV triangles, including slanted
        # edges. Only restrict the tile to the rendered part of the viewport here.
        a, b = max(a, x0), min(b, x1)
        row0, row1 = y0, y1
        if b - a < 1 or row1 - row0 < 1:
            continue
        u0, u1 = (cx + CELL_MARGIN) / W, (cx + cw - CELL_MARGIN) / W
        v0, v1 = (start + CELL_MARGIN) / H, (start + CELL_MARGIN + ch) / H
        uvbox = (
            u0 + (u1 - u0) * (a - x0) / (x1 - x0),
            v0,
            u0 + (u1 - u0) * (b - x0) / (x1 - x0),
            v1,
        )
        slot = {"speed": digits, "tach": TACH_DIGITS, "gear": [GEAR]}[kind][j]
        rr = (ux0 + a / SCALE, ux0 + b / SCALE, uy0 + row0 / SCALE, uy0 + row1 / SCALE)
        digs.append((*rr, uvbox, slot))
    _blit_meter_gear(plan, mg_cols, view, W, H, digs)
    if mg_cols:
        report["meter_gear"] = len(mg_cols)

    # Bar pieces: runs of cells along a row with one step and one column. A piece's v puts
    # its first change at its rpm (share of the redline), the column the later one the
    # same number of steps on.
    run_rows: dict[tuple[float, float], list] = {}
    seg_cuts: list = []
    if signatures:
        step_v = 0.5 * top / RPM_STEPS / max(1.0, redline)
        for col, sig in enumerate(signatures.values()):
            cx0 = bar_x + col * COLUMN
            c0, c1 = palette[sig[0]], palette[sig[1]]
            rows = [(0, BAR_LIT_FROM, c0), (BAR_LIT_FROM, 1.0, c1)]
            later, gaps = sig[2 : 2 + CHANGES - 1], sig[2 + CHANGES - 1 :]
            for lab_, gap in zip(later, gaps, strict=True):
                if lab_ >= 0 and gap > 0:
                    rows.append((BAR_LIT_FROM + gap * step_v, 1.0, palette[lab_]))
            for v0, v1, c in rows:
                plan.fill(cx0, int(math.ceil(v0 * H)), cx0 + COLUMN, int(math.ceil(v1 * H)), _rgba(c))
        col_of = {s_idx: k for k, s_idx in enumerate(signatures)}
        runs = cell_runs(g_step[0], sig_img, lit)
        pieces = 0
        for i, row in enumerate(runs):
            y0, y1 = float(uy0 + i * cell_px), float(uy0 + (i + 1) * cell_px)
            for run in row:
                j0, j1, k, s_idx = run
                if s_idx not in col_of:
                    continue
                x0, x1 = float(ux0 + j0 * cell_px), float(ux0 + j1 * cell_px)
                v = bar_v(0.5 * steps[k] / max(1.0, redline), H)
                u = (bar_x + col_of[s_idx] * COLUMN + COLUMN / 2) / W
                run_rows.setdefault((y0, y1), []).append((x0, x1, u, v))
                pieces += 1
        for (outline, _, _, e_steps), s_idx in zip(edges, edge_sig, strict=True):
            if int(s_idx) not in col_of:
                continue
            rt = [(float(ux0 + x), float(uy0 + y)) for x, y in outline]
            v = bar_v(0.5 * steps[e_steps[0]] / max(1.0, redline), H)
            u = (bar_x + col_of[int(s_idx)] * COLUMN + COLUMN / 2) / W
            scuts = [rt] if _is_convex(rt) else [[rt[0], rt[m], rt[m + 1]] for m in range(1, len(rt) - 1)]
            seg_cuts.append((scuts, u, v))
            pieces += 1
        report["bar_pieces"] = pieces
        report["bar_segments"] = len(segments)
        report["bar_edge_pieces"] = len(edges) - len(segments)
        report["bar_cell_mm"] = round(cell_px * size * 1000, 2)
    if layers.boxes:
        layers.encode(plan, tiles, digs, coverage=hd_dash and not (seg_cuts or run_rows))
        report["live_layers"] = len(plan.layers)
        report["live_tracks"] = len(plan.tracks)
        report["live_meters"] = sorted(layers.meters)
        if conflicts := _bar_layer_overlaps(plan.layers, seg_cuts, run_rows):
            report["bar_layer_overlaps"] = conflicts
    _emit_partitioned_quads(plan, patches, digs, seg_cuts, run_rows, cell_px, art_uv)
    drawn = {q.slot for q in plan.quads}
    for kind, slots in (("speed", SPEED_DIGITS + KMH_DIGITS), ("tach", TACH_DIGITS), ("gear", [GEAR])):
        if count := len(drawn.intersection(slots)):
            report[kind] = count
    if hd_dash and (plan.tracks or report.get("tach")):
        # Only FORZA_Dashboard2K reads these bounds. Static artwork starts
        # at (0,0), with zero encoding the full height. Integer-pitch strips
        # start at cx and derive their row from the live offset in the VS.
        plan.filter_cells[STATIC] = (bw, bh % H)
        for kind, j, cx, cw, _ in cols:
            if kind in ("speed", "tach"):
                slot = TACH_DIGITS[j] if kind == "tach" else digits[j]
                plan.filter_cells[slot] = (cw, cx)
    # Diagnostic luminance stats (no artificial dimming: dxt5_dds sets dwCaps | DDS_CAPS_SRGB
    # so Driver.exe enables D3DSAMP_SRGBTEXTURE = 1, matching all 14 vanilla *_Digital_Dials).
    big = np.repeat(np.repeat(shown, SCALE, 0), SCALE, 1)[: base_img.shape[0], : base_img.shape[1]]
    if big.any():
        lum = (
            base_img[: big.shape[0], : big.shape[1], :3][big].astype(np.float32)
            * np.float32(1.0 / 255.0)
            @ np.array([0.299, 0.587, 0.114], np.float32)
            * 255
        )
        report["luminance"] = [round(float(lum.mean()), 1), round(float(np.percentile(lum, 95)), 1)]
    plan.report = report
    plan.needles = found
    plan.patches = patches
    return plan
