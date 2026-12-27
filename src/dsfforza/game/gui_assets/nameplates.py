"""Resolve and snapshot each car's final nameplate artwork."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from dataclasses import dataclass

from dsfforza.formats import xds
from dsfforza.game import plate_fonts

from .badge_match import EMBLEM_PLATE_BOX
from .emblem_jobs import _collect_emblem_plates
from .font import glyph_images
from .image import Image
from .lettering import nameplate
from .picture import vanilla_glyph
from .strings import VEHICLE_STATS_LUA, dsf_make, normalized_models, read_strings, stock_model, vanilla_codes


@dataclass(frozen=True)
class Nameplate:
    """The selected HUD artwork, before the font atlas's lossy DXT5 encoding."""

    source: str
    image: Image

    def cache_key(self) -> tuple:
        img = self.image
        return self.source, img.w, img.h, hashlib.sha256(img.px).hexdigest()


def _plate_artwork(texts, models, font, emblems) -> dict[str, Nameplate]:
    """Stock art keeps its FNTD offsets. Only the full model can match here."""
    norm = normalized_models(models)
    resolved = {}
    for media, t in texts.items():
        maker = t.get("dsf_make") or dsf_make(t["make"], t["model"])
        stock = stock_model(models, maker, t["model"], norm)
        vanilla = vanilla_glyph(*font, stock[0], "plate") if stock and font else None
        if vanilla is not None:
            resolved[media] = Nameplate("vanilla", vanilla)
        elif media in emblems:
            resolved[media] = Nameplate("emblem", emblems[media])
    return resolved


def _source_plates(cars, texts, resolved, isos):
    """Resolve UI lettering before PictureCache lookup. Leave only stroke work for prefetch."""
    faces = {}
    rendered = {}
    for car in cars:
        media = car["media"]
        if media in resolved:
            continue
        game = (car.get("game") or "").upper()
        if game not in faces:
            faces[game] = plate_fonts.xbox_face(game, isos)
        face = faces[game]
        if face is None:
            continue
        model = texts[media]["model"]
        key = game, model
        if key not in rendered:
            rgba = face.render(model, EMBLEM_PLATE_BOX)
            if rgba is None:
                continue
            image = Image.from_array(rgba)
            image.kind = "plate"
            rendered[key] = Nameplate("text", image)
        resolved[media] = rendered[key]
    return faces


def _fill_text_plates(texts, resolved, *, pool=None):
    """Render once per missing name, after the GUI workers have prefetched text."""
    fallback = {}
    for media, t in texts.items():
        if media not in resolved:
            fallback.setdefault(t["model"], []).append(media)
    images = pool.map(nameplate, fallback) if pool else map(nameplate, fallback)
    for medias, image in zip(fallback.values(), images, strict=True):
        image.kind = "plate"
        for media in medias:
            resolved[media] = Nameplate("text", image)


def resolve_nameplates(texts, models, font, emblems, *, cars=(), isos=None, pool=None) -> dict[str, Nameplate]:
    resolved = _plate_artwork(texts, models, font, emblems)
    _source_plates(cars, texts, resolved, isos)
    _fill_text_plates(texts, resolved, pool=pool)
    return resolved


def standalone_nameplates(cars, texts, overrides, logos, *, isos=None, pool=None) -> dict[str, Nameplate]:
    """Package an old or GUI-less build. Source files are optional offline."""
    models, font = {}, None
    if os.environ.get("DSF_GAME_DIR") and VEHICLE_STATS_LUA.is_file():
        try:
            _, models = vanilla_codes(read_strings())
            font = glyph_images()
        except FileNotFoundError:
            pass
    subset = {car["media"]: texts[car["media"]] for car in cars}
    emblems = _collect_emblem_plates(cars, subset, models, normalized_models(models), overrides, logos)
    return resolve_nameplates(subset, models, font, emblems, cars=cars, isos=isos, pool=pool)


def plate_car_key(car: dict) -> str:
    """Bind each snapshot entry to the car from dngvehicles.json, independently of build order."""
    # port_batch writes the lint result after an overlapping GUI build, but
    # before a serial one. It has no bearing on the car's names or artwork.
    inputs = {k: v for k, v in car.items() if k != "lint"}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def write_nameplates(out_dir, cars, texts, resolved, overrides):
    """One deterministic snapshot of the final PNGs for dsfcar.pack, including
    --no-pack-reuse builds. Write before the pipelined packer starts. Neither
    the lossy font atlas nor earlier builds' text caches can supply these."""
    from dsfforza.build import _fs

    index = {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for car in cars:
            m = car["media"]
            plate = resolved[m]
            img = plate.image
            png = xds.png_bytes(img.w, img.h, img.px)
            index[m] = {
                "car": plate_car_key(car),
                "names": texts[m],
                "override": m in overrides,
                "source": plate.source,
                "sha256": hashlib.sha256(png).hexdigest(),
            }
            # ZipInfo's fixed timestamp keeps --verify-pack reproducible.
            archive.writestr(zipfile.ZipInfo(f"{m}.png"), png)
        archive.writestr(zipfile.ZipInfo("index.json"), json.dumps(index))
    _fs.write_atomic(out_dir / "nameplates.zip", buf.getvalue())
