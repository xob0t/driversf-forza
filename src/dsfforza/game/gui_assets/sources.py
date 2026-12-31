"""Forza UI archives, XDS decoding, thumbnails and maker logos."""

from __future__ import annotations

import json
import zipfile
import zlib
from pathlib import Path

from dsfforza import _accel
from dsfforza.game.game_data import (
    EMBLEM_SOURCES,
    XBOX_LOGO_DLC_KEYS,
    XBOX_LOGO_FOLDERS,
    emblem_cache_path,
    xbox_logos_cache_path,
)

from .image import Image


def _file_stat_key(path: Path | None) -> tuple[str, int, int, int, int] | None:
    import os

    if path is None:
        return None
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
        return (os.path.normcase(str(resolved)), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _forza_ui_cache_key(iso: Path | None, fallback: Path | None, packs: list) -> tuple | None:
    from dsfforza.build import fm4_dlc

    k_iso = _file_stat_key(iso) if iso is not None else None
    k_fb = _file_stat_key(fallback) if fallback is not None else None
    if (iso is not None and k_iso is None) or (fallback is not None and k_fb is None):
        return None
    k_packs = fm4_dlc._pack_ui_key(packs) if packs else ()
    if k_packs is None:
        return None
    k_cache = _file_stat_key(xbox_logos_cache_path())
    return (k_iso, k_fb, k_packs, k_cache, fm4_dlc.enabled())


# --- Forza images -------------------------------------------------------------------


def _cached_emblem(game: str, name: str) -> tuple[int, int, bytearray] | None:
    if name.lower() != EMBLEM_SOURCES[game][1].lower():
        return None
    path = emblem_cache_path(game)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    return read_xds_rgba(data)


def untile32(data: bytes) -> tuple[int, int, bytearray]:
    """An Xbox 360 32-bit (k_8_8_8_8, format 6) .xds as RGBA8."""
    from dsfforza.formats import xds

    fmt, width, height = xds.parse_header(data)
    if fmt not in (6, 50):  # k_8_8_8_8 and its _AS_16_16_16_16 alias
        raise ValueError(f"format {fmt}, not 32-bit")
    import numpy as np

    fast = _accel.xds_untile(memoryview(data)[xds.HEADER_SIZE :], width, height, 4)
    if fast is not None:
        # dsff_xds_untile swaps each 16-bit pair: big-endian (A, R, G, B) -> (R, A, B, G).
        rgba = np.frombuffer(fast, dtype=np.uint8).reshape(width * height, 4)[:, [0, 3, 2, 1]]
        return width, height, bytearray(rgba.tobytes())

    src = data[xds.HEADER_SIZE :]
    aligned_w, aligned_h = (width + 31) & ~31, (height + 31) & ~31
    out = np.zeros((width * height, 4), dtype=np.uint8)
    # Every whole texel of the data, up to the aligned surface, as the texel loop read them.
    count = min(aligned_w * aligned_h, len(src) // 4)
    n = np.arange(count, dtype=np.int64)
    x, y = xds.tiled_x(n, width, 4), xds.tiled_y(n, width, 4)
    inside = (x < width) & (y < height)
    argb = np.frombuffer(src, dtype=np.uint8, count=count * 4).reshape(count, 4)[inside]  # big-endian ARGB
    dst = (y * width + x)[inside]
    _, last = np.unique(dst[::-1], return_index=True)  # where two land on one texel, the later wins
    keep = len(dst) - 1 - last
    out[dst[keep]] = argb[keep][:, [1, 2, 3, 0]]
    return width, height, bytearray(out.tobytes())


def read_xds_rgba(data: bytes) -> tuple[int, int, bytearray]:
    from dsfforza.formats import xds

    fmt, _, _ = xds.parse_header(data)
    if fmt in (6, 50):
        return untile32(data)
    blocks, w, h, fourcc = xds.untile(data)
    return w, h, xds.decode_rgba(blocks, w, h, fourcc)


LOGO_FOLDERS = XBOX_LOGO_FOLDERS
LOGO_ALIASES = {
    "mercedes-benz": "Mercedes",
    "srt": "VIP",
    "hennessey": "HEN",
    "spada vetture sport": "Spada",
    "citroën": "Citroen",
    "citroen": "Citroen",
}


class ForzaUI:
    """FH1's media/ui/Textures.zip on the disc image; maker logos FH1 lacks
    (Renault) come from FM4's (DVD 1, Media/UI/Textures.zip, same layout),
    opened on first need, then from the FM4 DLC `packs` (the build's: `of`). Without the FH1 image FM4's alone (no thumbnails),
    without either only the prepared game emblems are available. `of`
    finds the images by their content (forza_roster.game_discs)."""

    def __init__(self, iso: Path | None = None, fallback: Path | None = None, packs: list | None = None):
        self.image = self.zip = None
        self.names = {}
        self.horizon = None
        if iso and Path(iso).exists():
            self.image, self.zip, self.names = self._open(iso, "media/ui/Textures.zip")
        self.fallback_path, self.fallback = fallback, None
        # The FM4 DLC packs' UI textures (fm4_dlc.PackUI), indexed on first need; none when not given
        self.pack_list, self.packs = list(packs or []), None
        # Cached Xbox maker logos archive (out/db/xbox_logos.zip), opened lazily on first fallback
        self._logo_cache = None
        self._cache_key = _forza_ui_cache_key(iso, fallback, self.pack_list)

    @classmethod
    def of(cls, isos: list[Path] | None) -> ForzaUI:
        """From the build's disc images (port_batch --iso; None: assets/*.iso), found by
        their title whatever they are called."""
        from dsfforza.build import fm4_dlc
        from dsfforza.build.forza_roster import game_discs

        discs = game_discs(isos)
        return cls(discs.get("FH1"), discs.get("FM4"), fm4_dlc.packages())

    @staticmethod
    def _open(iso: Path, name: str):
        from dsfforza.formats.forzazip import ForzaZip
        from dsfforza.formats.xiso import XIso

        image = XIso(iso)
        z = ForzaZip(image.open(image.find(name)))
        return image, z, {i.filename.lower(): i for i in z.entries()}

    def read(self, name: str) -> tuple[int, int, bytearray] | None:
        info = self.names.get(name.lower())
        return read_xds_rgba(self.zip.read(info)) if info else None

    def read_horizon(self, name: str) -> tuple[int, int, bytearray] | None:
        """Read an XDS from FH1's Horizon.zip or the prepared title mark without the disc."""
        if self.image is None:
            return _cached_emblem("FH1", name)
        if self.horizon is None:
            from dsfforza.formats.forzazip import ForzaZip

            try:
                entry = self.image.find(EMBLEM_SOURCES["FH1"][0])
                hz = ForzaZip(self.image.open(entry))
                self.horizon = (hz, {i.filename.lower(): i for i in hz.entries()})
            except (KeyError, OSError, ValueError):
                self.horizon = False
        if not self.horizon:
            return None
        hz, names = self.horizon
        info = names.get(name.lower())
        return read_xds_rgba(hz.read(info)) if info else None

    def _read_fallback(self, name: str):
        if self.fallback is None:
            if not self.fallback_path or not Path(self.fallback_path).exists():
                return _cached_emblem("FM4", name)
            self.fallback = self._open(Path(self.fallback_path), EMBLEM_SOURCES["FM4"][0])
        _, z, names = self.fallback
        info = names.get(name.lower())
        return read_xds_rgba(z.read(info)) if info else None

    def thumbnail(self, car_id: int):
        return self.read(f"Thumbnails/Thumbnail_{car_id}.xds")

    def _read_pack(self, name: str):
        if self.packs is None:
            from dsfforza.build import fm4_dlc

            self.packs = fm4_dlc.PackUI.cached(self.pack_list) if self.pack_list else False
        data = self.packs.read(name) if self.packs else None
        return read_xds_rgba(data) if data else None

    def _open_logo_cache(self):
        if self._logo_cache is None:
            path = xbox_logos_cache_path()
            if not path.is_file():
                self._logo_cache = False
            else:
                z = None
                try:
                    z = zipfile.ZipFile(path, "r")
                    names = {info.filename.replace("\\", "/").lower(): info for info in z.infolist()}
                    dlc_keys: dict[str, str] = {}
                    if XBOX_LOGO_DLC_KEYS in names:
                        raw = json.loads(z.read(names[XBOX_LOGO_DLC_KEYS]).decode("utf-8"))
                        if isinstance(raw, dict):
                            dlc_keys = {str(k).lower(): str(v) for k, v in raw.items() if k and v}
                    self._logo_cache = (z, names, dlc_keys)
                except (OSError, ValueError, zipfile.BadZipFile, zlib.error):
                    if z is not None:
                        z.close()
                    self._logo_cache = False
        return self._logo_cache or None

    @staticmethod
    def _read_cached_member(z: zipfile.ZipFile, info: zipfile.ZipInfo) -> tuple[int, int, bytearray] | None:
        try:
            return read_xds_rgba(z.read(info))
        except (KeyError, OSError, ValueError, zipfile.BadZipFile, zlib.error):
            return None

    def _read_cached_logo(self, make: str, key: str) -> tuple[int, int, bytearray] | None:
        from dsfforza.build import fm4_dlc

        cache = self._open_logo_cache()
        if cache is None:
            return None
        z, names, dlc_keys = cache
        key_low = key.lower()
        for tier in ("fh1", "fm4"):
            for folder in LOGO_FOLDERS:
                info = names.get(f"{tier}/ui4/logos/{folder.lower()}/l_man_{key_low}_logo.xds")
                if info is not None and (found := self._read_cached_member(z, info)) is not None:
                    return found
        if not fm4_dlc.enabled():
            return None
        icon = dlc_keys.get(make.lower())
        keys = [key_low] + ([icon.lower()] if icon and icon.lower() != key_low else [])
        for k in keys:
            for folder in LOGO_FOLDERS:
                info = names.get(f"dlc/ui4/logos/{folder.lower()}/l_man_{k}_logo.xds")
                if info is not None and (found := self._read_cached_member(z, info)) is not None:
                    return found
        return None

    def logo(self, make: str):
        key = LOGO_ALIASES.get(make.lower(), make).replace(" ", "").replace("-", "")
        names = [f"UI4/Logos/{f}/L_MAN_{key}_Logo.xds" for f in LOGO_FOLDERS]
        for read in (self.read, self._read_fallback):
            for name in names:
                found = read(name)
                if found:
                    return found
        # A maker only the FM4 DLC packs have: its logo in the packs' UI textures, under its
        # name or under its List_CarMake.IconPathBase there (Austin-Healey's is L_MAN_AUS_Logo).
        self._read_pack("")  # opens the packs' index
        if self.packs:
            icon = self.packs.keys.get(make.lower())
            keys = [key] + ([icon] if icon and icon != key else [])
            for name in (f"UI4/Logos/{f}/L_MAN_{k}_Logo.xds" for k in keys for f in LOGO_FOLDERS):
                found = self._read_pack(name)
                if found:
                    return found
        return self._read_cached_logo(make, key)

    def close(self) -> None:
        image, self.image = self.image, None
        fallback, self.fallback = self.fallback, None
        logo_cache, self._logo_cache = self._logo_cache, None
        try:
            if image is not None:
                image.close()
        finally:
            try:
                if fallback is not None:
                    fallback[0].close()
            finally:
                if logo_cache:
                    logo_cache[0].close()


def forza_car_image(ui: ForzaUI, car_id: int) -> Image | None:
    """The car from FH1's thumbnail (left two thirds; the right third is a
    top view), cropped and mirrored to face right like DSF's pictures."""
    found = ui.thumbnail(car_id)
    if found is None:
        return None
    img = Image(*found)
    box = img.bbox(12, (0, 0, img.w * 2 // 3, img.h))
    return img.crop(*box).flip_h() if box else None


_LOGO_IMAGE_CACHE: dict[tuple, Image | None] = {}
_LOGO_IMAGE_CACHE_MAX = 256


def cached_logo_image(isos: list[Path] | None, make: str) -> tuple[bool, Image | None]:
    """Lookup a previously decoded maker logo without opening ForzaUI; returns `(hit, image_or_none)`."""
    from dsfforza.build import fm4_dlc
    from dsfforza.build.forza_roster import game_discs

    discs = game_discs(isos)
    ukey = _forza_ui_cache_key(discs.get("FH1"), discs.get("FM4"), fm4_dlc.packages())
    if ukey is None:
        return False, None
    key = (ukey, make.lower())
    if key in _LOGO_IMAGE_CACHE:
        return True, _LOGO_IMAGE_CACHE[key]
    return False, None


def trim_logo(img: Image) -> Image | None:
    """Discard transparent padding and compression noise, as for Xbox maker logos."""
    box = img.bbox(12)
    return img.crop(*box) if box else None


def logo_image(ui: ForzaUI, make: str) -> Image | None:
    ukey = getattr(ui, "_cache_key", None) if isinstance(ui, ForzaUI) else None
    ckey = (ukey, make.lower()) if ukey is not None else None
    if ckey is not None and ckey in _LOGO_IMAGE_CACHE:
        return _LOGO_IMAGE_CACHE[ckey]
    found = ui.logo(make)
    res = trim_logo(Image(*found)) if found is not None else None
    if ckey is not None:
        if len(_LOGO_IMAGE_CACHE) >= _LOGO_IMAGE_CACHE_MAX:
            _LOGO_IMAGE_CACHE.clear()
        _LOGO_IMAGE_CACHE[ckey] = res
    return res
