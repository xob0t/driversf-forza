"""Allocate single-byte and wide HUD glyphs for a batch."""

from __future__ import annotations

from .font import BLANK_CODE, WIDE_FIRST
from .image import Image
from .lettering import badge_glyph, maker_badge, nameplate
from .nameplates import Nameplate
from .strings import dsf_make, normalized_models, stock_model

# --- names and glyph codes for a batch -----------------------------------------------------
#
# vehicleStats Manufacturer and Model are single characters ("%c") of
# vehicles_font, so the code space is one byte: 186 vanilla glyphs, 44 more codes
# used so far (FREE, SPARE, 128..159), at most about 28 more among the control
# codes 1..31 (CONTROL_CODES, untested: the text path may act on them). That
# is about 70 new glyphs per install however the font grows, so badges are
# shared per maker, nameplates per name (all the Mustangs' "MUSTANG" family
# plate when needed), vanilla badges and plates are reused when DSF has the same
# maker or model, and whatever still does not fit gets one shared blank plate
# (the HUD shows the badge alone, not the host's name).

CONTROL_CODES = tuple(c for c in range(1, 32) if c not in (9, 10, 13))


def _plate_keys(plates, resolved):
    """A model string can have different artwork, including different games' text faces."""
    emblems = {m: p.image for m, p in resolved.items() if p.source == "emblem"} if resolved else (plates or {})
    images = {m: p.image for m, p in resolved.items()} if resolved else emblems
    return emblems, {m: (img.w, img.h, bytes(img.px)) for m, img in images.items()}


def plan_glyphs(
    cars: list[dict],
    texts: dict[str, dict],
    makes: dict,
    models: dict,
    free: list[int],
    logos,
    *,
    plates: dict[str, Image] | None = None,
    resolved: dict[str, Nameplate] | None = None,
    faces: dict | None = None,
) -> tuple[dict, dict, dict]:
    """Assign Manufacturer/Model codes. Returns ({media: entry fields},
    {code: Image}, notes). `logos(make)` gives the Forza logo Image or None.
    `plates`, when given, maps `media -> Image` for Forza emblem nameplates
    (cars without an entry fall back to `nameplate()`).

    Vanilla badges and plates are reused where DSF has the maker or the model
    under that maker. New badges are one per maker, new plates one per
    name and image. When the codes don't cover every new badge and
    plate: plates fall back to family names (Forza List_FamilyModel) where
    that merges cars, then badges and plates are chosen by the number of cars
    they cover, and two codes become a blank badge and a blank plate for the
    rest (the HUD then shows nothing there, rather than the host's)."""
    entries: dict[str, dict] = {car["media"]: {} for car in cars}
    glyphs: dict[int, Image] = {}
    notes = {
        "badges": {},
        "plates": {},
        "emblem_plates": [],
        "family_plates": [],
        "blank_plate": [],
        "blank_badge": [],
        "no_logo": [],
    }
    emblem_map, signatures = _plate_keys(plates, resolved)
    free = list(free)
    new_makes: dict[str, list[str]] = {}
    for car in cars:
        media, t = car["media"], texts[car["media"]]
        t["dsf_make"] = key = dsf_make(t["make"], t["model"])
        if key in makes:
            entries[media]["Manufacturer"], entries[media]["ManufacturerName"] = makes[key]
        else:
            entries[media]["ManufacturerName"] = key
            new_makes.setdefault(key, []).append(media)
    badge_logos = {}
    for key, media in new_makes.items():
        logo = logos(key) or logos(texts[media[0]]["make"])
        if logo is None:
            notes["no_logo"].append(key)  # a text badge of the name
            logo = maker_badge(key)
        badge_logos[key] = logo
    norm_models = normalized_models(models)
    want: dict[str, str] = {}
    for car in cars:
        media, t = car["media"], texts[car["media"]]
        entries[media]["ModelName"] = t["model"]
        hit = stock_model(models, t["dsf_make"], t["model"], norm_models)
        if hit is not None:
            entries[media]["Model"], entries[media]["ModelName"] = hit
        else:
            want[media] = t["model"]

    def plate_key(media, text):
        # The same model can have several scripts, even under the same maker.
        return text, signatures.get(media, ()) if text == texts[media]["model"] else ()

    def need():
        return len(badge_logos) + len({plate_key(m, text) for m, text in want.items()})

    if need() > len(free):
        # Only the one-byte fallback has a code budget. Keep the full ModelName
        # for the wide HUD even if its one-byte Model must use a family code.
        for media in list(want):
            t = texts[media]
            hit = stock_model(models, t["dsf_make"], t["family"], norm_models)
            if hit is not None:
                entries[media]["Model"] = hit[0]
                del want[media]
                notes["family_plates"].append(media)
        # Family names where several cars share one (most shared first).
        fam_count: dict[str, int] = {}
        for media in want:
            fam = texts[media]["family"]
            if fam:
                fam_count[fam] = fam_count.get(fam, 0) + 1
        for media in sorted(want, key=lambda m: -fam_count.get(texts[m]["family"] or "", 0)):
            if need() <= len(free):
                break
            fam = texts[media]["family"]
            if fam and fam_count.get(fam, 0) > 1 and want[media] != fam:
                want[media] = fam
                notes["family_plates"].append(media)
    plate_cars: dict[tuple, list[str]] = {}
    for media, text in want.items():
        plate_cars.setdefault(plate_key(media, text), []).append(media)
    items = [(len(new_makes[k]), "badge", k) for k in badge_logos] + [
        (len(m), "plate", t) for t, m in plate_cars.items()
    ]
    items.sort(key=lambda i: (-i[0], i[1], i[2]))
    room = len(free)
    if len(items) > room:  # keep a code for each kind of blank that is needed
        room = max(0, len(free) - 1)
        if len({kind for _, kind, _ in items[room:]}) > 1:
            room = max(0, len(free) - 2)
    chosen, rest = items[:room], items[room:]
    games = {c["media"]: (c.get("game") or "").upper() for c in cars}
    for _, kind, key in chosen:
        code = free.pop(0)
        if kind == "badge":
            glyphs[code] = badge_glyph(badge_logos[key])
            notes["badges"][key] = code
            for media in new_makes[key]:
                entries[media]["Manufacturer"] = code
        else:
            text, signature = key
            media = plate_cars[key][0]
            if resolved and text == texts[media]["model"]:
                glyphs[code] = resolved[media].image
            else:
                glyphs[code] = emblem_map[media] if signature else nameplate(text, face=(faces or {}).get(games[media]))
            glyphs[code].kind = "plate"
            notes["plates"][text if text not in notes["plates"] else f"{text} ({media})"] = code
            if signature and media in emblem_map:
                notes["emblem_plates"].extend(plate_cars[key])
            for media in plate_cars[key]:
                entries[media]["Model"] = code
    blanks = {}
    for _, kind, key in rest:
        if kind not in blanks:
            if free:
                blanks[kind] = free.pop(0)
                glyphs[blanks[kind]] = Image(1, 1)
                glyphs[blanks[kind]].kind = kind
            else:  # without a field register.lua would fill in a vanilla one: say blank
                blanks[kind] = BLANK_CODE
            notes[f"blank_{kind}_code"] = blanks[kind]
        for media in new_makes[key] if kind == "badge" else plate_cars[key]:
            entries[media]["Manufacturer" if kind == "badge" else "Model"] = blanks[kind]
            notes[f"blank_{kind}"].append(media)
    notes["codes_left"] = len(free)
    return entries, glyphs, notes


def plan_wide_glyphs(
    cars: list[dict],
    texts: dict[str, dict],
    makes: dict,
    models: dict,
    logos,
    first: int = WIDE_FIRST,
    *,
    plates: dict[str, Image] | None = None,
    resolved: dict[str, Nameplate] | None = None,
) -> tuple[dict, dict, dict]:
    """16-bit codes for dsfcars.asi [hud]: {media: {ManufacturerGlyph,
    ModelGlyph}}, {code: Image}, notes. Run after plan_glyphs (which sets
    texts[media]["dsf_make"]). A car whose maker DSF has keeps the vanilla badge
    (no ManufacturerGlyph), else one new badge per maker from the Forza logo;
    a car whose exact model DSF has keeps the vanilla plate, else its Forza
    emblem script from `plates` (when present) or a typeset plate per name
    (its full name, no family fallback). No budget: codes from `first`
    up, badges then plates, each sorted by name. Manufacturer/Model from
    plan_glyphs stay as the fallback for a game without the plugin."""
    entries: dict[str, dict] = {car["media"]: {} for car in cars}
    glyphs: dict[int, Image] = {}
    notes = {"badges": {}, "plates": {}, "emblem_plates": [], "no_logo": [], "first": first}
    emblem_map, signatures = _plate_keys(plates, resolved)
    badge_cars: dict[str, list[str]] = {}
    plate_groups: dict[tuple, tuple[Image | None, list[str]]] = {}
    norm_models = normalized_models(models)
    for car in cars:
        media, t = car["media"], texts[car["media"]]
        key = t.get("dsf_make") or dsf_make(t["make"], t["model"])
        if key not in makes:
            badge_cars.setdefault(key, []).append(media)
        if stock_model(models, key, t["model"], norm_models) is None:
            emblem = emblem_map.get(media)
            pkey = (t["model"], signatures.get(media, ()))
            if pkey not in plate_groups:
                plate_groups[pkey] = (emblem, [])
            plate_groups[pkey][1].append(media)
    code = first
    for key in sorted(badge_cars):
        logo = logos(key) or logos(texts[badge_cars[key][0]]["make"])
        if logo is None:
            notes["no_logo"].append(key)  # a text badge of the name
            logo = maker_badge(key)
        glyphs[code] = badge_glyph(logo)
        notes["badges"][key] = code
        for media in badge_cars[key]:
            entries[media]["ManufacturerGlyph"] = code
        code += 1
    for (text, _sig), (emblem, medias) in sorted(plate_groups.items(), key=lambda kv: (kv[0][0], kv[1][1][0])):
        glyphs[code] = resolved[medias[0]].image if resolved else (emblem or nameplate(text))
        glyphs[code].kind = "plate"
        note_key = text if text not in notes["plates"] else f"{text} ({medias[0]})"
        notes["plates"][note_key] = code
        if emblem is not None:
            notes["emblem_plates"].extend(medias)
        for media in medias:
            entries[media]["ModelGlyph"] = code
        code += 1
    if code > 0xD800:
        raise ValueError(f"{code - first} wide glyphs run into the UTF-16 surrogate range")
    notes["count"] = code - first
    return entries, glyphs, notes
