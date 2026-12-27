"""Build the garage pictures, HUD glyphs, strings and vehicle overrides."""

from __future__ import annotations

from pathlib import Path

from dsfforza.formats import chnk, xds
from dsfforza.formats import dds as dds_fmt
from dsfforza.game import game_paths

from .backdrop import vanilla_backdrop
from .card import EMBLEM_FIELD, FORZA_LOGO_UID, MAX_EMBLEMS, emblem_dds, pack_emblem_atlas
from .emblem_jobs import _collect_emblem_plates
from .font import FREE_CODES, HUD_SLOT_CODES, SPARE_CODES, UNTESTED_CODES, WIDE_FIRST, add_glyphs, glyph_images
from .glyphs import CONTROL_CODES, plan_glyphs, plan_wide_glyphs
from .image import Image
from .jobs import _Renders, finish_picture, one_blas_thread, picture_plate_keys
from .layout import BADGE_BOX
from .lettering import _TEXT_PLATES, badge_glyph, maker_badge, missing_glyphs, text_plate
from .nameplates import _fill_text_plates, _plate_artwork, _source_plates, write_nameplates
from .picture import render_car, vanilla_glyph
from .sources import ForzaUI, forza_car_image, logo_image
from .strings import (
    FIRST_STRING_ID,
    add_strings,
    car_texts,
    dsf_make,
    forza_car_id,
    glyph_strings,
    normalized_models,
    read_strings,
    vanilla_codes,
    vanilla_stats,
)
from .tables import add_pictures, find_picture, vanilla_file


def build(*args, **kwargs) -> dict:
    """_build at Idle priority with numpy's BLAS on one thread in this process and the render processes
    (one_blas_thread)."""
    from dsfforza.build import gentle

    gentle.set_idle()
    gentle.apply()
    limits = one_blas_thread()
    try:
        return _build(*args, **kwargs)
    finally:
        limits.restore_original_limits()


def _build(
    manifest: Path,
    out_dir: Path,
    names: dict[str, str] | None = None,
    archive=None,
    gui: Path | None = None,
    fonts: Path | None = None,
    log=print,
    control_codes: bool = False,
    wide_glyphs: bool = False,
    root_limit: int = chnk.ENTRY_LIMIT,
    jobs: int = 1,
    thumbnails: bool = False,
    isos: list[Path] | None = None,
    cache=None,
    on_pictures_ready=None,
) -> dict:
    """Garage pictures, HUD glyphs and dsfcars\\hud.lua for the cars of a
    src/dsfforza/build/port_car.py manifest. Writes out_dir/gui.sp, out_dir/Fonts.fchunk,
    out_dir/hud.lua and a PNG preview per picture. `wide_glyphs` also gives
    every car without a vanilla badge/plate its own 16-bit glyph
    (ManufacturerGlyph/ModelGlyph, drawn by dsfcars.asi [hud]; the one-byte
    Manufacturer/Model plan stays as the fallback). Every car also gets
    GarageEmblem = 1 and Fonts.fchunk the Forza emblem texture: with
    dsfcars.asi the garage card shows the Forza logo instead of the SF disc.
    Every picture is a render of the converted car from the vanilla pictures'
    camera (render_car); `thumbnails` takes FH1's own thumbnail where there is one
    instead (sharper, but at eye level and mirrored: gui-assets.md, "Camera").
    `jobs` > 1 renders in that many processes (render_car is the slow step; each
    render is the same either way). `isos`: the build's Forza disc images (logos,
    names; found by title), default assets/'s; FH1's missing is not an error.
    `archive`: the ported archive the renders read (default: the manifest's name with .sp),
    or a function of the cars it will render that returns {spool ID: archive}
    (port_batch.Shards, when the cars don't fit in one archive).
    `cache` (src/dsfforza/build/pack_reuse.py's PictureCache): a car's picture and
    preview from an earlier build when its inputs are the same (get), else made and
    handed to it (put)."""
    import json

    data = json.loads(Path(manifest).read_text())
    if not callable(archive):
        archive = Path(archive or Path(manifest).with_suffix(".sp"))
    names = names or {}
    strings = read_strings()
    makes, models = vanilla_codes(strings)
    used_codes = set()
    for fields in vanilla_stats().values():
        for key in ("Manufacturer", "Model"):
            if fields.get(key, "").isdigit():
                used_codes.add(int(fields[key]))
    pool = FREE_CODES + SPARE_CODES + UNTESTED_CODES + (CONTROL_CODES if control_codes else ())
    if wide_glyphs:  # the plugin's slot codes must stay free
        pool = tuple(c for c in pool if c not in HUD_SLOT_CODES)
    free = [c for c in pool if c not in used_codes]
    ui = ForzaUI.of(isos)
    gui = gui or vanilla_file("Install/gui.sp")
    fonts = fonts or vanilla_file("media/Fonts.fchunk")
    backdrop = vanilla_backdrop(gui, jobs=jobs)
    with gui.open("rb") as stream:
        template = find_picture(stream, chnk.read_chunk(stream, 0, depth=0), "nissan_370z")
    texts = car_texts(data["cars"], isos)
    for media, text in names.items():
        if media in texts:
            texts[media]["model"] = text.upper()
    logo_cache: dict = {}
    if cache is not None:  # nameplates and logos an earlier build made (pack_reuse.PictureCache.images)
        for key, image in cache.images().items():
            kind, *rest = json.loads(key)
            if kind == "plate":
                _TEXT_PLATES[tuple(rest)] = image
            elif kind == "logo":
                logo_cache[rest[0]] = image

    def logos(make: str):
        if make not in logo_cache:
            logo_cache[make] = logo_image(ui, make.title()) or logo_image(ui, make)
        return logo_cache[make]

    for t in texts.values():  # plan_glyphs sets the same; the pictures' logos need it first
        t["dsf_make"] = dsf_make(t["make"], t["model"])
    font_sheet, font_records = glyph_images(fonts)
    norm_models = normalized_models(models)
    emblem_plates = _collect_emblem_plates(data["cars"], texts, models, norm_models, names, logos, jobs=jobs)
    resolved = _plate_artwork(texts, models, (font_sheet, font_records), emblem_plates)
    faces = _source_plates(data["cars"], texts, resolved, isos)
    plate_digests = {m: plate.cache_key() for m, plate in resolved.items()}

    def _cache_inputs(media: str) -> dict:
        return {"text": texts[media], "thumbnails": thumbnails, "plate": plate_digests.get(media, "text")}

    cached = {}
    if cache is not None:
        for car in data["cars"]:
            hit = cache.get(car, _cache_inputs(car["media"]))
            if hit is not None:
                cached[car["spool_id"]] = hit

    def parts(car: dict):
        """The picture's badge and plate: the glyphs the HUD shows with dsfcars.asi
        (compose_picture), the vanilla badge of a maker DSF has, else badge_glyph of the Forza
        logo (plan_wide_glyphs); the vanilla plate of a model DSF has, else the Forza emblem
        script when available, else nameplate()."""
        media = car["media"]
        t = texts[media]
        key = t["dsf_make"]
        badge = vanilla_glyph(font_sheet, font_records, makes[key][0], "badge") if key in makes else None
        if badge is None:
            badge = badge_glyph(logos(key) or logos(t["make"]) or maker_badge(key))
        return badge, resolved[media].image

    def preview_path(car: dict) -> Path:
        return out_dir / f"dsfforza_{car['media'].lower()}.png"

    if callable(archive):  # {spool ID: archive} of the cars it will render (port_batch.Shards)
        where = archive([c for c in data["cars"] if c["spool_id"] not in cached])
        archive_of = where.__getitem__
    else:
        archive_of = lambda _sid: archive  # noqa: E731 - the one archive of every car
    with _Renders(archive_of, data["cars"], ui, jobs, thumbnails, set(cached), backdrop, template) as renders:
        # The pictures' nameplates and the logos, drawn in the render processes first.
        wanted = [
            k
            for media, t in texts.items()
            if media not in resolved
            for k in picture_plate_keys(t["model"])
            if k not in _TEXT_PLATES
        ]
        logo_makes = [m for t in texts.values() for m in (t["dsf_make"], t["make"]) if m not in logo_cache]
        plates, found = renders.prefetch(wanted, logo_makes, isos)
        _TEXT_PLATES.update(plates)
        logo_cache.update(found)
        _fill_text_plates(texts, resolved)
        out_dir.mkdir(parents=True, exist_ok=True)
        renders.submit(parts, preview_path)  # they render while the plates below are drawn
        planned, glyphs, notes = plan_glyphs(
            data["cars"], texts, makes, models, free, logos, resolved=resolved, faces=faces
        )
        pictures, hud, report = {}, {}, {"_codes": notes}
        # Names whose nameplate would lose characters (glyph_strokes has no strokes for them).
        undrawn = {
            text: missing
            for t in texts.values()
            for text in (t["model"], t.get("family") or "", t.get("dsf_make") or "")
            if (missing := missing_glyphs(text))
        }
        if undrawn:
            report["_undrawn_characters"] = undrawn
            log(f"warning: the nameplate font has no strokes for {''.join(sorted(set(''.join(undrawn.values()))))!r}")
        if wide_glyphs:
            wide, wide_glyph_images, report["_wide_codes"] = plan_wide_glyphs(
                data["cars"], texts, makes, models, logos, resolved=resolved
            )
            for media, fields in wide.items():
                planned[media].update(fields)
            glyphs.update(wide_glyph_images)
        game_counts: dict[str, int] = {}
        for car in data["cars"]:
            gname = (car.get("game") or "FM4").upper()
            game_counts[gname] = game_counts.get(gname, 0) + 1
        emblem_games = sorted(game_counts, key=lambda gname: (-game_counts[gname], gname))[:MAX_EMBLEMS]
        emblem_slots = {gname: idx + 1 for idx, gname in enumerate(emblem_games)}
        for car in data["cars"]:
            media, sid = car["media"], car["spool_id"]
            car_emblem_slot = emblem_slots.get((car.get("game") or "FM4").upper(), 1)
            t = texts[media]
            model_text = t["model"]
            entry = dict(planned[media])
            name = f"dsfforza_{media.lower()}"
            plate_source = resolved[media].source
            if sid in cached:  # the same picture as an earlier build's (pack_reuse.PictureCache)
                dds, preview, source = cached[sid]
                pictures[name] = dds
                entry["Picture1"] = name
                entry[EMBLEM_FIELD] = car_emblem_slot
                hud[sid] = entry
                out_dir.mkdir(parents=True, exist_ok=True)
                target = out_dir / f"{name}.png"
                target.unlink(missing_ok=True)  # maybe a hard link to an earlier build's
                target.write_bytes(preview)
                report[media] = {
                    "spool_id": sid,
                    "picture": name,
                    "picture_source": source,
                    "plate_source": plate_source,
                    **entry,
                }
                wide_text = "".join(f", {k} {entry[k]:#x}" for k in ("ManufacturerGlyph", "ModelGlyph") if k in entry)
                log(
                    f"{sid} {media}: picture {name} ({source}, unchanged), Manufacturer {entry.get('Manufacturer')}, "
                    f"Model {entry.get('Model')} ({model_text}){wide_text}"
                )
                continue
            # Picture: a render of the converted car (or, with thumbnails, Forza's own).
            dds, source = renders.picture(sid), "render"
            if dds is None:
                car_id = forza_car_id(media) if thumbnails else None
                image = forza_car_image(ui, car_id) if car_id else None
                source = "FH1 thumbnail"
                if image is None:
                    image, source = render_car(archive_of(sid), sid), "render"
                dds = finish_picture(image, *parts(car), backdrop, template, preview_path(car))
            pictures[name] = dds
            entry["Picture1"] = name
            entry[EMBLEM_FIELD] = car_emblem_slot  # Forza/Horizon logo on the garage card (dsfcars.asi)
            hud[sid] = entry
            if cache is not None:
                cache.put(car, _cache_inputs(media), pictures[name], source)
            report[media] = {
                "spool_id": sid,
                "picture": name,
                "picture_source": source,
                "plate_source": plate_source,
                **entry,
            }
            wide_text = "".join(f", {k} {entry[k]:#x}" for k in ("ManufacturerGlyph", "ModelGlyph") if k in entry)
            log(
                f"{sid} {media}: picture {name} ({source}), Manufacturer {entry.get('Manufacturer')}, "
                f"Model {entry.get('Model')} ({model_text}){wide_text}"
            )
    write_nameplates(out_dir, data["cars"], texts, resolved, names)
    images: dict[str, object] | None = None
    if cache is not None or on_pictures_ready is not None:
        images = {json.dumps(["plate", *key]): image for key, image in _TEXT_PLATES.items()}
        images.update({json.dumps(["logo", make]): image for make, image in logo_cache.items()})
        if cache is not None:
            cache.keep_images(images)
    if on_pictures_ready is not None:
        import inspect

        params = inspect.signature(on_pictures_ready).parameters
        accepts_arg = any(
            p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            for p in params.values()
        )
        if accepts_arg:
            on_pictures_ready(dict(images or {}))
        else:
            on_pictures_ready()
    emblem_parts = [emblem_dds(ui, template, game=gname, hires=True) for gname in (emblem_games or ["FM4"])]
    emblem = pack_emblem_atlas([part[0] for part in emblem_parts], hires=True)
    w_emb, h_emb, px_emb = dds_fmt.decode_dds(emblem)
    ui.close()
    out_dir.mkdir(parents=True, exist_ok=True)
    xds.write_png(out_dir / "garage_emblem.png", w_emb, h_emb, px_emb)
    report["_gui"] = add_pictures(gui, out_dir / "gui.sp", pictures, root_limit=root_limit)
    # Fonts.fchunk: new glyphs, plus the garage card emblem texture (always).
    font_sheets: list[Image] = []
    report["_fonts"] = add_glyphs(
        fonts, out_dir / "Fonts.fchunk", glyphs, {FORZA_LOGO_UID: emblem}, sheet_out=font_sheets
    )
    sheet = font_sheets[0] if font_sheets else glyph_images(out_dir / "Fonts.fchunk")[0]
    xds.write_png(out_dir / "vehicles_font.png", sheet.w, sheet.h, sheet.px)
    # Plain-text maker and model names don't show in the garage: give them new
    # string IDs in copies of every installed language's global.fchunk (the
    # English text for all of them).
    plain = sorted(
        {
            v
            for e in hud.values()
            for k, v in e.items()
            if k in ("ManufacturerName", "ModelName") and isinstance(v, str) and not v.startswith("ID:")
        }
    )
    string_ids = {text: FIRST_STRING_ID + n for n, text in enumerate(plain)}
    for e in hud.values():
        for k in ("ManufacturerName", "ModelName"):
            if e.get(k) in string_ids:
                e[k] = f"ID:{string_ids[e[k]]}"
    new_strings = {sid: text for text, sid in string_ids.items()}
    if wide_glyphs:  # the maker list's badges (dsfcars.asi): one string per 16-bit badge
        new_strings.update(glyph_strings(report["_wide_codes"]["badges"].values()))
    report["_strings"] = write_locales(out_dir, new_strings)
    write_hud_lua(out_dir / "hud.lua", hud)
    (out_dir / "gui-assets.json").write_text(json.dumps(report, indent=1, default=str))
    return report


def write_locales(out_dir: Path, texts: dict[int, str]) -> dict:
    """Copies of every installed language's global.fchunk with `texts` added
    (the same text in all of them)."""
    report = {}
    if not texts:
        return report
    locale = game_paths.game_dir() / "Locale"
    languages = sorted(p.name for p in locale.iterdir() if (p / "global.fchunk").exists()) if locale.exists() else []
    for lang in languages:
        report[lang] = add_strings(
            vanilla_file(f"Locale/{lang}/global.fchunk"), out_dir / "Locale" / lang / "global.fchunk", texts
        )
    return report


def write_hud_lua(path: Path, hud: dict[int, dict]) -> None:
    from dsfforza.build import car_gui

    text = car_gui.format_hud_lua(
        [
            "-- Generated by tools/gui_assets.py; vehicleStats overrides per ported car.",
            "-- Picture1 needs the gui.sp copy, new Manufacturer/Model codes the Fonts.fchunk copy;",
            "-- ManufacturerGlyph/ModelGlyph (16-bit codes) also need dsfcars.asi [hud];",
            "-- GarageEmblem = 1 (Forza logo on the garage card) needs it and the Fonts.fchunk copy.",
        ],
        hud,
    )
    path.write_text(text, encoding="utf-8", newline="\n")


def glyph_test(out_dir: Path, ids: list[int], plates: int = 400, badges: int = 40, fonts: Path | None = None) -> dict:
    fonts = fonts or vanilla_file("media/Fonts.fchunk")
    """A stress test for 16-bit codes: a Fonts.fchunk copy with `badges`
    numbered badges ("B1".."Bn") and `plates` numbered nameplates ("P1"
    ..) on extra pages, and a hud.lua giving the cars `ids` codes spread over
    them, last ones first (so the farthest pages are used)."""

    def label(text: str, height: int) -> Image:
        # Per-character renders pasted side by side: hundreds of labels in seconds.
        chars = [text_plate(ch, height) if ch != " " else Image(height // 3, height) for ch in text]
        out = Image(sum(c.w for c in chars) - 8 * (len(chars) - 1), height)
        x = 0
        for c in chars:
            out.paste(c, x, 0)
            x += c.w - 8
        return out

    glyphs: dict[int, Image] = {}
    for n in range(badges):
        g = label(f"B{n + 1}", 40).fit(*BADGE_BOX)
        g.kind = "badge"
        glyphs[WIDE_FIRST + n] = g
    for n in range(plates):
        g = label(f"P{n + 1}", 40).fit(98, 34)
        g.kind = "plate"
        glyphs[WIDE_FIRST + badges + n] = g
    out_dir.mkdir(parents=True, exist_ok=True)
    report = add_glyphs(fonts, out_dir / "Fonts.fchunk", glyphs)
    sheet, records = glyph_images(out_dir / "Fonts.fchunk")
    xds.write_png(out_dir / "vehicles_font.png", sheet.w, sheet.h, sheet.px)
    hud = {}
    for i, sid in enumerate(ids):
        b, p = badges - 1 - (i % badges), plates - 1 - i * max(1, plates // max(1, len(ids)))
        hud[sid] = {"ManufacturerGlyph": WIDE_FIRST + b, "ModelGlyph": WIDE_FIRST + badges + p % plates}
        report.setdefault("cars", {})[str(sid)] = {
            "badge": f"B{b + 1}",
            "plate": f"P{p % plates + 1}",
            "plate_page": records[WIDE_FIRST + badges + p % plates][9],
        }
    write_hud_lua(out_dir / "hud.lua", hud)
    report.pop("glyphs", None)
    (out_dir / "glyph-test.json").write_text(__import__("json").dumps(report, indent=1))
    return report
