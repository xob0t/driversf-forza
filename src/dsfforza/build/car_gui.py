"""The car packages' garage pictures, HUD badges and plates, and names in game: generated
copies of gui.sp, Fonts.fchunk and each language's global.fchunk, which dsfcars.asi opens
in place of the game's ([archive] redirect_list; research/car-packages.md, "Manager, part 2").

The car manager (car_manager.py) calls generate() with the enabled packages. Each copy is
the game's current file (vanilla, or a merged install's) with the packages' parts appended
by gui_assets' own writers (add_pictures, add_glyphs, add_strings), so the game's files are
never written. What a car gets is what gui_assets.build gives a ported car with
--wide-glyphs, from the package's images instead of the discs:

- a maker DSF has (gui_assets.vanilla_codes on the vanilla vehicleStats): its vanilla badge
  (Manufacturer, ManufacturerName); else a 16-bit badge glyph from badge.png
  (ManufacturerGlyph, one per maker group) and a ManufacturerName string;
- a model DSF has under that maker: its vanilla plate (Model, ModelName); else a 16-bit
  plate glyph from plate.png (ModelGlyph, one per text) and a ModelName string;
- the garage picture from picture.dds (Picture1 "dsfforza_<media>", the name register.lua
  checks a hud entry against);
- GarageEmblem = 1 when the car's package carries the garage card emblem (emblem.dds,
  dsfcar.EMBLEM) and the generated Fonts.fchunk holds that texture (gui_assets.FORZA_LOGO_UID):
  the game's font already has it (a merged install's), or the packages' emblem goes into the
  copy as gui_assets.build puts it there. dsfcars.asi [hud] card_emblem binds one texture for
  that UID, so one emblem goes in: the one most enabled packages carry (every package of this
  pipeline carries the same, the Forza logo from the discs); a car whose package carries another keeps
  the SF disc. dsfcars.asi then shows the emblem on the car's garage card instead of the SF disc
  (research/gui-assets.md, "Garage card emblem").

Codes and string IDs are taken where the game's current files have none: 16-bit codes from
WIDE_FIRST (256) up past every code the vehicles_font has; strings from FIRST_STRING_ID
(700000) up, reusing an ID that already has the same text (so cars of one maker share the
ManufacturerName a merged install gave it, and with it the garage group); the maker list's
one-character badge strings at GLYPH_STRING_BASE + code (mod_hud.cpp kGlyphStringBase).
"""

from __future__ import annotations

import os
from pathlib import Path

from dsfforza.build import _fs
from dsfforza.formats import chnk

GENERATED = Path("dsfcars") / "generated"
REDIRECT = "redirect.txt"
PICTURES_LIST = Path("dsfcars") / "cars" / "pictures.txt"
STRINGS_LIST = Path("dsfcars") / "cars" / "strings.txt"
GLYPHS_LIST = Path("dsfcars") / "cars" / "glyphs.txt"
HUD_LUA = Path("Common") / "UserLuaScripts" / "dsfcars" / "packages_hud.lua"
GUI = Path("Install") / "gui.sp"
FONTS = Path("media") / "Fonts.fchunk"
LOCALE = Path("Locale")

CAP_GUI_PICTURES = "archive.gui_pictures"
CAP_LOCALE_STRINGS = "locale.strings"
CAP_HUD_FONTS = "hud.fonts"
# The generated gui.sp is only ever read through dsfcars.asi ([archive] redirect_list), whose CHNK
# reader takes up to [archive] max_entries root entries (tools/asi/dsfcars.ini; mod_archive.cpp
# g_max_entries), so there is room for a SPOI per picture, as in the vanilla gui.sp. With the
# vanilla reader's 1100, 721 pictures went 5 to a SPOI and 360 went 3 to a SPOI, and both crashed
# the garage (gui_assets.add_pictures, issue #540).
GUI_ROOT_LIMIT = 16384


def _gui():
    from dsfforza.game import gui_assets

    return gui_assets


def languages(game: Path) -> list[str]:
    root = game / LOCALE
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir() if (p / "global.fchunk").exists())


_STRINGS_CACHE: dict[tuple[str, int, int], dict[int, str]] = {}
_FONT_STATE_CACHE: dict[tuple[str, int, int], tuple[frozenset[int], bool]] = {}


def _stat_key(path: Path) -> tuple[str, int, int]:
    st = path.stat()
    return (os.path.normcase(str(path.resolve())), st.st_size, st.st_mtime_ns)


def _read_strings_cached(path: Path) -> dict[int, str]:
    key = _stat_key(path)
    hit = _STRINGS_CACHE.get(key)
    if hit is not None:
        return hit
    data = _gui().read_strings(path)
    if len(_STRINGS_CACHE) >= 64:
        _STRINGS_CACHE.clear()
    _STRINGS_CACHE[key] = data
    return data


def font_state(fonts: Path) -> tuple[set[int], bool]:
    """(the vehicles_font's glyph codes, whether the font holds an emblem texture: the
    texture UID dsfcars.asi [hud] card_emblem binds, gui_assets.FORZA_LOGO_UID)."""
    g = _gui()
    from dsfforza.formats.vehicle_mesh import child, payload

    key = _stat_key(fonts)
    hit = _FONT_STATE_CACHE.get(key)
    if hit is not None:
        return set(hit[0]), hit[1]
    with fonts.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        _, pk = g.font_package(root)
        codes = frozenset(g.read_glyphs(payload(stream, child(child(pk, "NONR"), "FNTD"))))
        drsp = child(child(pk, "MDXN"), "DRSP")
        uids = {payload(stream, child(t, "UIDC"))[:8] for t in drsp.children if t.tag == "TEXC"}
    has_emblem = g.FORZA_LOGO_UID in uids
    if len(_FONT_STATE_CACHE) >= 16:
        _FONT_STATE_CACHE.clear()
    _FONT_STATE_CACHE[key] = (codes, has_emblem)
    return set(codes), has_emblem


class Strings:
    """New string IDs, reusing one that already has the same text in our range."""

    def __init__(self, existing: dict[int, str], used: set[int]):
        g = _gui()
        self.first, self.limit = g.FIRST_STRING_ID, g.GLYPH_STRING_BASE
        self.by_text = {t: i for i, t in sorted(existing.items(), reverse=True) if self.first <= i < self.limit}
        self.used = set(used)
        self.new: dict[int, str] = {}
        self.next = self.first

    def id_of(self, text: str) -> str:
        if text not in self.by_text:
            while self.next in self.used:
                self.next += 1
            if self.next >= self.limit:
                raise SystemExit(f"no free string ID below {self.limit}")
            self.by_text[text] = self.next
            self.used.add(self.next)
            self.new[self.next] = text
        return f"ID:{self.by_text[text]}"


def _image(data: bytes, kind: str):
    """A glyph image; `kind` places it in the cell as gui_assets.glyph_y does (a badge on
    the cell's bottom, a plate centred on PLATE_CENTRE_Y)."""
    from dsfforza.formats import xds

    w, h, px = xds.png_rgba(data)
    image = _gui().Image(w, h, px)
    image.kind = kind
    return image


def _plan_entries(
    cars: list[dict], strings: dict[int, str], used_codes: set[int], used_strings: set[int], *, emblem: set[int]
):
    """Plan HUD entries, glyph paths, new strings and picture paths without decoding images."""
    g = _gui()
    makes, models = g.vanilla_codes(strings)
    norm_models = g.normalized_models(models)
    names = Strings(strings, used_strings)
    code = max([g.WIDE_FIRST - 1, *(c for c in used_codes if c >= g.WIDE_FIRST)]) + 1
    badge_codes: dict[str, int] = {}
    plate_codes: dict[str, int] = {}
    glyph_paths: dict[int, tuple[str, Path]] = {}
    picture_paths: dict[str, Path] = {}
    hud: dict[int, dict] = {}
    for car in sorted(cars, key=lambda c: c["id"]):
        n, folder = car["manifest"]["names"], Path(car["folder"])
        media = car["manifest"].get("source", {}).get("media") or car["key"].rsplit(".", 1)[-1]
        group, model = n["maker_group"].upper(), n["model"].upper()
        entry: dict = {}
        if group in makes:
            entry["Manufacturer"], entry["ManufacturerName"] = makes[group]
        else:
            entry["ManufacturerName"] = names.id_of(group)
            if group not in badge_codes and (folder / "badge.png").exists():
                badge_codes[group], code = code, code + 1
                glyph_paths[badge_codes[group]] = ("badge", folder / "badge.png")
            if group in badge_codes:
                entry["ManufacturerGlyph"] = badge_codes[group]
        family = (n.get("family") or "").upper()
        vanilla = next(
            (hit for t in (model, family) if (hit := g.stock_model(models, group, t, norm_models)) is not None),
            None,
        )
        if vanilla:
            entry["Model"], entry["ModelName"] = vanilla
        else:
            entry["ModelName"] = names.id_of(model)
            if model not in plate_codes and (folder / "plate.png").exists():
                plate_codes[model], code = code, code + 1
                glyph_paths[plate_codes[model]] = ("plate", folder / "plate.png")
            if model in plate_codes:
                entry["ModelGlyph"] = plate_codes[model]
        if (folder / "picture.dds").exists():
            name = f"dsfforza_{media.lower()}"
            picture_paths[name] = folder / "picture.dds"
            entry["Picture1"] = name
        if car["id"] in emblem:
            entry[g.EMBLEM_FIELD] = 1
        hud[car["id"]] = entry
    if code > 0xD800:
        raise SystemExit(f"16-bit glyph codes run into the UTF-16 surrogate range ({code:#x})")
    new_strings = dict(names.new)
    new_strings.update(g.glyph_strings(badge_codes.values()))  # the maker list's badges (mod_hud)
    return hud, glyph_paths, new_strings, picture_paths


def plan(cars: list[dict], strings: dict[int, str], used_codes: set[int], used_strings: set[int], *, emblem: set[int]):
    """({id: hud.lua entry}, {code: glyph Image}, {string ID: text}, {picture name: DDS}).
    `emblem`: the IDs whose garage card shows the emblem (GarageEmblem)."""
    hud, glyph_paths, new_strings, picture_paths = _plan_entries(cars, strings, used_codes, used_strings, emblem=emblem)
    glyphs = {code: _image(path.read_bytes(), kind) for code, (kind, path) in glyph_paths.items()}
    pictures = {name: path.read_bytes() for name, path in picture_paths.items()}
    return hud, glyphs, new_strings, pictures


def format_hud_lua(header: list[str], hud: dict[int, dict]) -> str:
    lines = [*header, "return {"]
    for i, entry in sorted(hud.items()):
        fields = ", ".join(f"{k} = {v!r}" if isinstance(v, int) else f'{k} = "{v}"' for k, v in entry.items())
        lines.append(f"\t[{i}] = {{ {fields} }},")
    lines += ["}", ""]
    return "\n".join(lines)


def write_hud_lua(path: Path, hud: dict[int, dict]) -> None:
    text = format_hud_lua(
        [
            "-- Written by dsff car_manager (src/dsfforza/build/car_gui.py); do not edit.",
            "-- vehicleStats overrides of the enabled car packages, as hud.lua's: pictures, badges and",
            "-- plates from dsfcars\\generated\\ (opened in place of the game's by dsfcars.asi).",
        ],
        hud,
    )
    _fs.write_atomic(path, text.encode("utf-8"))


REDIRECT_HEADER = "# written by dsff car_manager: game file|replacement (game folder relative)"


def _traffic_redirects(game: Path) -> list[tuple[Path, Path]]:
    """The traffic settings' copy of the AI file (build/traffic.py), when there is one: it lives
    outside GENERATED, so a GUI generation keeps it, and goes in the same redirect list."""
    from dsfforza.build import traffic

    return [(traffic.AI_FILE, traffic.AI_COPY)] if (Path(game) / traffic.AI_COPY).exists() else []


def set_redirect(game: Path, game_file: Path, replacement: Path | None) -> None:
    """One line of the redirect list: `game_file` opened as `replacement` (None: the line goes).
    The list is removed when nothing is left in it and no GUI copy needs it."""
    path = Path(game) / GENERATED / REDIRECT
    key = str(game_file).replace("/", "\\").lower()
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else [REDIRECT_HEADER]
    kept = [line for line in lines if line.split("|", 1)[0].strip().lower() != key]
    if replacement is not None:
        kept.append(f"{game_file}|{replacement}".replace("/", "\\"))
    if not [line for line in kept if line.strip() and not line.startswith("#")]:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")


def _rel_to_game(game: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(game.resolve())).replace("/", "\\")
    except ValueError:
        return str(path).replace("/", "\\")


def _escape_runtime_string(text: str) -> str:
    out = []
    for ch in text:
        cp = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif cp < 0x20 or cp == 0x7F or 0x100 <= cp <= 0xFFFF:
            out.append(f"\\u{cp:04X}")
        else:
            out.append(ch)
    return "".join(out)


def _write_pictures_list(game: Path, picture_paths: dict[str, Path]) -> None:
    path = game / PICTURES_LIST
    if not picture_paths:
        path.unlink(missing_ok=True)
        return
    lines = ["# written by dsff car_manager: <picture_name> <dds_path> (game folder relative)"]
    lines += [f"{name} {_rel_to_game(game, dds)}" for name, dds in sorted(picture_paths.items())]
    _fs.write_atomic(path, "\n".join(lines) + "\n")


def _write_strings_list(game: Path, new_strings: dict[int, str]) -> None:
    path = game / STRINGS_LIST
    if not new_strings:
        path.unlink(missing_ok=True)
        return
    lines = ["# written by dsff car_manager: <string_id> <utf8_text> (\\uXXXX escapes supported)"]
    lines += [f"{sid} {_escape_runtime_string(text)}" for sid, text in sorted(new_strings.items())]
    _fs.write_atomic(path, "\n".join(lines) + "\n")


def _write_glyphs_list(game: Path, glyph_paths: dict[int, tuple[str, Path]], emblem_path: Path | None) -> None:
    path = game / GLYPHS_LIST
    if not glyph_paths and emblem_path is None:
        path.unlink(missing_ok=True)
        return
    lines = ["# written by dsff car_manager: glyph <code> <badge|plate> <png_path> / emblem <dds_path>"]
    for code, (kind, png) in sorted(glyph_paths.items()):
        lines.append(f"glyph {code} {kind} {_rel_to_game(game, png)}")
    if emblem_path is not None:
        lines.append(f"emblem {_rel_to_game(game, emblem_path)}")
    _fs.write_atomic(path, "\n".join(lines) + "\n")


def clear(game: Path) -> None:
    """No generated files or runtime GUI lists: the redirect list, the copies, the runtime lists
    and packages_hud.lua go (the traffic copy's line stays, when there is one)."""
    import shutil

    game = Path(game)
    shutil.rmtree(game / GENERATED, ignore_errors=True)
    for rel in (HUD_LUA, PICTURES_LIST, STRINGS_LIST, GLYPHS_LIST):
        (game / rel).unlink(missing_ok=True)
    for a, b in _traffic_redirects(game):
        set_redirect(game, a, b)


def emblems(cars: list[dict]) -> dict[int, bytes]:
    """{car ID: its package's garage card emblem texture}, for the cars whose package carries a
    good one (dsfcar.EMBLEM in the car's folder, as the manager installed it)."""
    from dsfforza.build import dsfcar

    out = {}
    for car in cars:
        try:
            data = (Path(car["folder"]) / dsfcar.EMBLEM).read_bytes()
        except OSError:
            continue
        if not dsfcar.emblem_problems(data):
            out[car["id"]] = data
    return out


def _select_emblem(cars: list[dict], *, has_emblem: bool, log) -> tuple[set[int], dict[bytes, bytes], Path | None]:
    from dsfforza.build import dsfcar

    g = _gui()
    own = emblems(cars)
    if has_emblem:
        return set(own), {}, None
    if not own:
        return set(), {}, None
    common = max(set(own.values()), key=list(own.values()).count)
    shown = {i for i, data in own.items() if data == common}
    emblem_car = next(c for c in sorted(cars, key=lambda x: x["id"]) if c["id"] in shown)
    if len(shown) < len(own):
        log(f"{len(own) - len(shown)} cars carry another garage card emblem: they keep the SF disc")
    return shown, {g.FORZA_LOGO_UID: common}, Path(emblem_car["folder"]) / dsfcar.EMBLEM


def _commit_generated_dir(game: Path, staged: Path | None) -> None:
    import shutil

    out = game / GENERATED
    if staged is None:
        shutil.rmtree(out, ignore_errors=True)
        return
    old = out.with_name(out.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if out.exists():
        out.replace(old)
    staged.replace(out)
    shutil.rmtree(old, ignore_errors=True)


def _write_runtime_lists(
    game: Path,
    *,
    rt_pictures: bool,
    rt_strings: bool,
    rt_fonts: bool,
    picture_paths: dict[str, Path],
    new_strings: dict[int, str],
    glyph_paths: dict[int, tuple[str, Path]],
    emblem_path: Path | None,
) -> list[str]:
    runtime_parts: list[str] = []
    if rt_pictures:
        _write_pictures_list(game, picture_paths)
        runtime_parts.append("gui.sp")
    else:
        (game / PICTURES_LIST).unlink(missing_ok=True)
    if rt_strings:
        _write_strings_list(game, new_strings)
        runtime_parts.append("strings")
    else:
        (game / STRINGS_LIST).unlink(missing_ok=True)
    if rt_fonts:
        _write_glyphs_list(game, glyph_paths, emblem_path)
        runtime_parts.append("Fonts.fchunk")
    else:
        (game / GLYPHS_LIST).unlink(missing_ok=True)
    return runtime_parts


def _stage_legacy_files(
    game: Path,
    base: Path,
    langs: list[str],
    *,
    pictures: dict[str, bytes],
    glyphs: dict,
    textures: dict[bytes, bytes],
    new_strings: dict[int, str],
    report: dict,
) -> tuple[Path | None, list[tuple[Path, Path]]]:
    import shutil

    g = _gui()
    traffic = _traffic_redirects(game)
    if not (pictures or glyphs or textures or new_strings or traffic):
        return None, []
    out = game / GENERATED
    staged = out.with_name(out.name + ".new")
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True)
    redirects: list[tuple[Path, Path]] = []
    try:
        if pictures:
            report["gui"] = g.add_pictures(base / GUI, staged / "gui.sp", pictures, root_limit=GUI_ROOT_LIMIT)
            redirects.append((GUI, GENERATED / "gui.sp"))
        if glyphs or textures:
            report["fonts"] = g.add_glyphs(base / FONTS, staged / "Fonts.fchunk", glyphs, textures)
            redirects.append((FONTS, GENERATED / "Fonts.fchunk"))
        if new_strings:
            for lang in langs:
                rel = LOCALE / lang / "global.fchunk"
                (staged / rel).parent.mkdir(parents=True, exist_ok=True)
                g.add_strings(base / rel, staged / rel, new_strings)
                redirects.append((rel, GENERATED / rel))
        lines = [REDIRECT_HEADER]
        lines += [f"{a}|{b}".replace("/", "\\") for a, b in redirects + traffic]
        (staged / REDIRECT).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged, redirects


def generate(
    game: Path,
    cars: list[dict],
    base: Path | None = None,
    log=print,
    *,
    capabilities: set[str] | None = None,
) -> dict:
    """Write GUI data for `cars` ([{id, key, manifest, folder}], the enabled packages) and
    packages_hud.lua. Returns a report.

    When `capabilities` advertises `archive.gui_pictures`, `locale.strings` and/or `hud.fonts`,
    the matching assets are written as lightweight runtime lists under `dsfcars\\cars\\` for
    `dsfcars.asi` instead of copying `gui.sp`, `Locale\\*\\global.fchunk` or `Fonts.fchunk`
    under `dsfcars\\generated\\`. Missing capabilities fall back cleanly to legacy generated
    copies and `redirect.txt`."""
    g = _gui()
    game = Path(game)
    base = Path(base) if base else game
    if not cars:
        clear(game)
        return {"cars": 0}
    g.require_vanilla_stats()  # before anything is written (issue #544)
    caps = capabilities or set()
    rt_pictures = CAP_GUI_PICTURES in caps
    rt_strings = CAP_LOCALE_STRINGS in caps
    rt_fonts = CAP_HUD_FONTS in caps

    langs = languages(base)
    strings_by_lang = {lang: _read_strings_cached(base / LOCALE / lang / "global.fchunk") for lang in langs}
    base_lang = ("English" if "English" in langs else langs[0]) if langs else None
    strings = strings_by_lang[base_lang] if base_lang is not None else {}
    used_strings: set[int] = set()
    for lang_strings in strings_by_lang.values():
        used_strings |= lang_strings.keys()
    codes, has_emblem = font_state(base / FONTS)
    shown, textures, emblem_path = _select_emblem(cars, has_emblem=has_emblem, log=log)

    if rt_pictures or rt_fonts:
        hud, glyph_paths, new_strings, picture_paths = _plan_entries(cars, strings, codes, used_strings, emblem=shown)
        glyphs = {} if rt_fonts else {c: _image(p.read_bytes(), k) for c, (k, p) in glyph_paths.items()}
        pictures = {} if rt_pictures else {n: p.read_bytes() for n, p in picture_paths.items()}
    else:
        hud, glyphs, new_strings, pictures = plan(cars, strings, codes, used_strings, emblem=shown)
        glyph_paths, picture_paths = {}, {}

    n_pictures = len(picture_paths) if rt_pictures else len(pictures)
    n_glyphs = len(glyph_paths) if rt_fonts else len(glyphs)
    report: dict = {"cars": len(cars), "glyphs": n_glyphs, "strings": len(new_strings), "emblem": bool(textures)}

    runtime_parts = _write_runtime_lists(
        game,
        rt_pictures=rt_pictures,
        rt_strings=rt_strings,
        rt_fonts=rt_fonts,
        picture_paths=picture_paths,
        new_strings=new_strings,
        glyph_paths=glyph_paths,
        emblem_path=emblem_path,
    )
    staged, redirects = _stage_legacy_files(
        game,
        base,
        langs,
        pictures={} if rt_pictures else pictures,
        glyphs={} if rt_fonts else glyphs,
        textures={} if rt_fonts else textures,
        new_strings={} if rt_strings else new_strings,
        report=report,
    )
    _commit_generated_dir(game, staged)
    write_hud_lua(game / HUD_LUA, hud)
    report["redirects"] = [str(a) for a, _ in redirects]
    if runtime_parts:
        report["runtime"] = runtime_parts
    via = f" (runtime: {', '.join(runtime_parts)})" if runtime_parts else ""
    log(
        f"generated: {n_pictures} pictures, {n_glyphs} glyphs, {len(new_strings)} strings "
        f"({len(langs)} languages){', the garage card emblem' if textures else ''} for {len(cars)} cars{via}"
    )
    return report
