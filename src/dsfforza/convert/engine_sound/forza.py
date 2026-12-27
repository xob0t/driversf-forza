"""Forza audio disc/DLC tuning lookup, FSB decoding, and loop selection."""

from __future__ import annotations

import contextlib
import itertools
import math
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .audio import periodic_resample, read_wav
from .constants import CACHE, EMISSION_GROUP, EMISSION_LEVEL, SET_EMISSIONS, write_atomic


@dataclass
class ForzaLoop:
    name: str
    rpm: int
    rpm_min: int
    rpm_max: int
    volume: float
    rate: int
    pcm: np.ndarray | None  # float, channel 0, -1..1 (or lazily loaded from _wav_path)
    ht_order: int | None = None  # position in the HT group before dropping muted/missing loops
    _wav_path: Path | None = field(default=None, repr=False, compare=False)

    def __getattribute__(self, item: str):
        val = super().__getattribute__(item)
        if item in ("pcm", "rate") and super().__getattribute__("pcm") is None:
            path = super().__getattribute__("_wav_path")
            if path is not None:
                pcm, rate = read_wav(path)
                object.__setattr__(self, "pcm", pcm)
                object.__setattr__(self, "rate", rate)
                object.__setattr__(self, "_wav_path", None)
                return pcm if item == "pcm" else rate
        return val


def isos_for(game: str, isos: list[Path]) -> list[Path]:
    """The given disc images that belong to game ("fh1"/"fm4"), disc 1 first: by each
    image's default.xex (forza_roster.discs_of), never by its file name."""
    from dsfforza.build.forza_roster import discs_of

    return discs_of(isos, game)


def _decoded(fsb_path: Path, fsb, folder: Path, vgmstream: str | Path | None) -> list[Path]:
    """The FSB's subsongs as WAVs in folder (decoded once; workers racing on the
    same bank each decode to their own folder and the first rename wins). Resolves
    `vgmstream` only when decoding is needed and no in-process decoder hook is
    registered, so complete cached WAVs and WASM builds work without
    vgmstream-cli on disk."""
    from dsfforza.formats import forza_audio as fa

    wavs = sorted(folder.glob("*.wav")) if folder.is_dir() else []
    if len(wavs) == len(fsb.subsongs):
        return wavs
    vgm: Path | None = None
    if fa.get_bank_decoder() is None:
        try:
            vgm = fa.vgmstream_path(str(vgmstream) if vgmstream is not None else None)
        except SystemExit as error:
            raise LookupError(str(error)) from None
    temp = folder.with_name(f"{folder.name}.{os.getpid()}.tmp")
    shutil.rmtree(temp, ignore_errors=True)
    fa.decode_bank(fsb_path, fsb, temp, vgm)
    if folder.is_dir() and len(list(folder.glob("*.wav"))) != len(fsb.subsongs):
        shutil.rmtree(folder, ignore_errors=True)  # a broken earlier decode
    try:
        Path(temp).replace(folder)
    except OSError:
        shutil.rmtree(temp, ignore_errors=True)
    wavs = sorted(folder.glob("*.wav"))
    if len(wavs) != len(fsb.subsongs):
        raise RuntimeError(f"decoding {fsb_path.name}: {len(wavs)} of {len(fsb.subsongs)} WAVs")
    return wavs


def _media_parts(name: str) -> tuple[str, str, int | None]:
    """(make, model, two-digit year) of a media name, lower case: CHE_Corvette_60 ->
    ("che", "corvette", 60), MAZ_16_B09_09 -> ("maz", "16_b09", 9)."""
    parts = name.lower().split("_")
    year = int(parts[-1]) if len(parts) > 2 and parts[-1].isdigit() and len(parts[-1]) == 2 else None
    return parts[0], "_".join(parts[1:-1] if year is not None else parts[1:]), year


def nearest_tuning(car: str, names: list[str]) -> str | None:
    """The EngineTuning car name (from `names`, the <car>_ET.xml stems) closest to
    `car` when it has none of its own: the same make and model with the nearest
    year, else the same make and a model that contains the other (IECorrado and
    Corrado, Q7 and Q7V12TDI) with the nearest year. None if neither exists."""
    make, model, year = _media_parts(car)

    def gap(other_year):
        if year is None or other_year is None:
            return 50
        return min(abs(year - other_year), 100 - abs(year - other_year))  # 99 and 01 are close

    best = None
    for name in names:
        m, mod, y = _media_parts(name)
        if m != make or not mod or name.lower() == car.lower():
            continue
        if mod == model:
            rank = 0
        elif len(min(mod, model, key=len)) >= 4 and (mod in model or model in mod):
            rank = 1
        else:
            continue
        key = (rank, gap(y), name.lower())
        if best is None or key < best[0]:
            best = (key, name)
    return best[1] if best else None


def _disc_folder(root: Path, iso: Path) -> Path:
    from dsfforza.build.forza_roster import identify

    return root / "tuning" if identify(iso).disc == 1 else root / "tuning" / "disc2"


def _cached_pack(root: Path, package: Path, car: str) -> Path:
    """source.json records a possibly foreign path. Match the original basename
    in the pack inventory, disambiguating duplicate names by the pack's Data_Car."""
    from dsfforza.build import _fs

    name = str(package).replace("\\", "/").rsplit("/", 1)[-1].lower()
    matches = {}
    for index in (root / "dlc").glob("*/tuning/index.json"):
        data = _fs.read_json(index, {})
        folder = index.parent.parent
        if name in (data.get("source", [""])[0].lower(), folder.name.lower()):
            matches[folder] = data.get("configs", {})
    if len(matches) > 1:
        matches = {p: cfg for p, cfg in matches.items() if car.lower() in cfg}
    if len(matches) != 1:
        raise LookupError(f"no unique cached DLC tuning for {car} ({name}) in {root}")
    return next(iter(matches))


def _audio_sources(
    car: str, game: str, isos: list[Path], package: Path | None, cache: Path, stack: contextlib.ExitStack
):
    from dsfforza.formats import forza_audio as fa

    root = cache / game
    if not isos:
        tuning = root / "tuning"
        if not tuning.exists():
            return []
        sources = [fa.DirSource(tuning, root)]
        if package:
            pack = _cached_pack(root, package, car)
            sources.append(fa.DirSource(pack / "tuning", pack))
        if (tuning / "disc2").exists():
            sources.append(fa.DirSource(tuning / "disc2", root))
        return sources

    mounts = [(iso, _disc_folder(root, iso)) for iso in isos_for(game, isos)]
    if package and mounts:
        pack = root / "dlc" / package_content_id(package)
        insert_at = 1 if mounts[0][1] == root / "tuning" else 0
        mounts.insert(insert_at, (package, pack / "tuning"))
    sources = []
    for path, folder in mounts:
        source = stack.enter_context(contextlib.closing(fa.Source(str(path))))
        fa.cache_tuning(source, folder, dlc=path == package)
        source.bank_dir = folder.parent if path == package else root
        sources.append(source)
    return sources


def _engine_tuning(car: str, game: str, isos: list[Path], package: Path | None = None, *, cache: Path = CACHE):
    """(game, sources, Tuning, EngineTuning, substitute note) for a car: its own ET
    file on its game's discs, else on the other game's (CHE_Corvette_60 is an FM4
    car whose ET is on the FH1 disc), else the nearest_tuning of the same make and
    model on its game's, then the other game's discs. The sources of the chosen
    game stay open (the caller closes them). Raises LookupError.

    package: a DLC car's own pack file. Inserted after disc 1 and before disc 2 to
    match FM4 default.xex VFS priority (0x82960b00 descending uint32, 0x82968318
    first-match): disc 1 tuning zips mount at 95 + zipprioritybias(50) = 145
    (0x824253f0, 0x823e7db4) and disc 1 loose game:\\ files at 100 (0x8240bee4),
    both shadowing DLC <N>_pri_65.zip / <N>_pri_65/ at priority 65 (0x8242ef30).
    Disc 2 packages also mount at priority 65, so the car's own pack precedes disc 2
    (research/engine-sound.md, "FM4 DLC cars")."""
    from dsfforza.formats import forza_audio as fa

    order = [game] + [g for g in ("fh1", "fm4") if g != game]
    loaded = {}

    def load(g):
        if g not in loaded:
            with contextlib.ExitStack() as stack:
                sources = _audio_sources(car, g, isos, package if g == game else None, cache, stack)
                if g == game and not sources:
                    raise LookupError(f"no {game.upper()} disc images or cached tuning in {cache / game}")
                loaded[g] = (sources, fa.Tuning(sources) if sources else None)
                stack.pop_all()
        return loaded[g]

    choice = None
    try:
        for g in order:
            _, tuning = load(g)
            if tuning is not None and f"{car}_et.xml".lower() in tuning.et:
                choice = (g, car, None if g == game else f"{car}_ET.xml from the {g.upper()} discs")
                break
        else:
            for g in order:
                _, tuning = load(g)
                if tuning is None:
                    continue
                stems = [k[: -len("_et.xml")] for k in tuning.et if k.endswith("_et.xml")]
                other = nearest_tuning(car, stems)
                if other is not None:
                    where = "" if g == game else f" from the {g.upper()} discs"
                    choice = (g, other, f"no {car}_ET.xml: the same model's {{file}}{where}")
                    break
        if choice is None:
            raise LookupError(f"no {car}_ET.xml in any EngineTuning zip")
        g, name, note = choice
        sources, tuning = loaded[g]
        et = tuning.engine(name)
        return g, sources, tuning, et, note and note.replace("{file}", et.file.rsplit("/", 1)[-1])
    finally:
        for g, (sources, _) in loaded.items():
            if choice is None or g != choice[0]:
                for s in sources:
                    s.close()


def package_content_id(package: Path) -> str:
    """A pack's STFS content ID: the header's SHA-1 at 0x32C, in hex. It changes with the
    pack's content, and the Xbox names the pack file by it (all 16 of the user's FM4 DLC
    packs are named <content ID>4D), so it tells two packs apart whatever their file names."""
    with package.open("rb") as stream:
        stream.seek(0x32C)
        return stream.read(20).hex().upper()


def _resolve_upgrade_ht(et, emission: str) -> tuple[str, str | None]:
    """(level_key, ht_name) for `emission` per FH1/FM4 XEX (EngineAmbient=L0, Exhaust/Intake=L3)."""
    em_upgrades = et.upgrades.get(emission, {})
    level_key = EMISSION_LEVEL.get(emission, "L0")
    if level_key not in em_upgrades:
        level_key = "L0"
    return level_key, em_upgrades.get(level_key)


def _dsp_volume_for(et, ht, emission: str) -> tuple:
    """(VolumeCurve, source label) for `emission` (FH1 default.xex 0x82bcd048 / 0x82bc97ec / 0x82bbe9b0)."""
    from dsfforza.formats import forza_audio as fa

    group_idx = fa.EMISSION_GROUP_INDEX.get(emission)
    if group_idx is not None and group_idx in et.harmonic_volume:
        return et.harmonic_volume[group_idx], f"ET:EmissionGroup{group_idx}"
    if ht.dsp_volume is not None:
        return ht.dsp_volume, "HT:DSP"
    return fa.IDENTITY_VOLUME_CURVE, "identity"


def _engine_bank(sources, name, car, *, cache_only: bool):
    """Resolve ownership before checking disk. A cache miss on a higher mount
    must not silently select another mount's recording or a different emission."""
    from dsfforza.formats import forza_audio as fa

    for source in sources:
        for bank in source.find_name(name):
            if fa.BANK_DIR not in bank.path.lower():
                continue
            path = source.bank_dir / name
            if path.is_file():
                return path
            if cache_only:
                # Xbox and Windows names are case-insensitive. The same bank can
                # be referenced with different case by two HTs on a Linux worker.
                match = next(source.bank_dir.glob(name, case_sensitive=False), None)
                if match and match.is_file() and match.name.lower() == name.lower():
                    return match
                raise LookupError(f"missing cached bank for {car}: {path}")
            write_atomic(path, bank.read())
            return path
    if cache_only:
        raise LookupError(f"no cached bank {name} for {car}")
    return None


def forza_engine(
    car: str,
    game: str,
    isos: list[Path],
    cache: Path,
    emissions: list[str] | None = None,
    vgmstream: str | None = None,
    package: Path | str | None = None,
) -> dict:
    """Idle, redline and the decoded audible (volume > 0) loops of a Forza car's emissions
    (default: every emission its ET file names; EngineAmbient=L0, EngineIntake/Exhaust=L3 per
    FH1 0x824d688c/0x82bcb180 and FM4 0x823d388c/0x82a801f0). `package`: a DLC car's own pack
    file (its forza_roster.Source.package), ordered after disc 1 and before disc 2 per FM4's
    VFS mount priority (145/100 > 65); banks taken from the pack are cached apart, under
    <cache>/<game>/dlc/<pack content ID>/. Raises LookupError when the car's audio can't be
    resolved. With no images, use only cached mounts and treat package as the
    identity saved by scan_cache, never as a local file to open."""
    from dsfforza.formats import forza_audio as fa

    game = game.lower()
    isos = [Path(p) for p in isos]
    package = Path(package) if package else None
    game, sources, tuning, et, substitute = _engine_tuning(car, game, isos, package, cache=cache)
    pack = next((s for s in sources if package is not None and s.spec == str(package)), None)
    try:
        out = {
            "idle": float(et.settings.get("audio_rpm_idle", 0)),
            "redline": float(et.settings.get("audio_rpm_redline", 0)),
            "et": et.file,
            "global_volume": et.global_volume,
            "emissions": {},
            "missing": {},
        }
        if substitute:
            out["et_substitute"] = substitute
        disabled = set()
        for emission in emissions or list(EMISSION_GROUP):
            level_key, ht_name = _resolve_upgrade_ht(et, emission)
            if not ht_name or ht_name.lower() in ("na.xml", "na"):
                out["missing"][emission] = f"no {emission} {level_key} in {et.file}" + (
                    f" ({ht_name})" if ht_name else ""
                )
                continue
            try:
                ht, _ = tuning.harmonic(ht_name)
            except KeyError as error:
                if not isos:
                    raise LookupError(f"missing cached harmonic tuning {ht_name} for {car}") from error
                out["missing"][emission] = str(error).strip("'\"")
                continue
            if ht.bank == "NA.fsb":  # FM4 0x82a793dc..0x82a79410 clears this group's loop count
                disabled.add(emission)
                out["missing"][emission] = f"{ht_name}: NA.fsb (disabled)"
                continue
            fsb_path = _engine_bank(sources, ht.bank, car, cache_only=not isos)
            if fsb_path is None:
                where = "in its pack or " if pack is not None else ""
                out["missing"][emission] = f"bank {ht.bank} not {where}on the {game.upper()} discs"
                continue
            fsb = fa.parse_fsb(fsb_path.read_bytes())
            wavs = _decoded(fsb_path, fsb, fsb_path.with_suffix(""), vgmstream)
            by_index = {int(w.name.split("_", 1)[0]): w for w in wavs}
            group = EMISSION_GROUP[emission]
            group_loops = (lp for lp in ht.loops if lp.group == group)
            matched = [(order, lp) for order, lp in enumerate(group_loops) if lp.index in by_index]
            loops = [
                ForzaLoop(
                    fsb.subsongs[lp.index].name,
                    lp.rpm_sample,
                    lp.rpm_min,
                    lp.rpm_max,
                    lp.volume,
                    0,
                    None,
                    ht_order=order,
                    _wav_path=by_index[lp.index],
                )
                for order, lp in matched
                if lp.volume > 0
            ]
            if not loops:
                why = f"all {len(matched)} {group} loops muted (volume <= 0)" if matched else f"no {group} loops"
                out["missing"][emission] = f"{ht_name}: {why}"
                continue
            dsp_volume, dsp_source = _dsp_volume_for(et, ht, emission)
            out["emissions"][emission] = {
                "ht": ht_name,
                "upgrade_level": level_key,
                "bank": ht.bank,
                "loops": sorted(loops, key=lambda l: l.rpm),
                "dsp_volume": dsp_volume,
                "dsp_source": dsp_source,
            }
        from dsfforza.convert import electric_sound

        motor = electric_sound.read_motor(car, game, isos, package, sources, et, out, disabled, cache, vgmstream)
        if motor:
            out["motor"] = motor
        return out
    finally:
        for s in sources:
            s.close()


def pick_emissions(forza: dict, wanted: dict[str, str] | None = None) -> dict[str, str]:
    """Set -> emission: the wanted one, else the first of SET_EMISSIONS the car has;
    the two sets get different emissions when the car has two."""
    if (motor := forza.get("motor")) and motor.alone:
        return {"A": "ElectricWet", "B": "ElectricDirect"}
    have = forza["emissions"]
    out = {}
    for name in "AB":
        order = ([wanted[name]] if wanted and wanted.get(name) else []) + list(SET_EMISSIONS[name])
        choice = next((e for e in order if e in have and e not in out.values()), None) or next(
            (e for e in order if e in have), None
        )
        if choice is None:
            raise LookupError("no usable emission: " + "; ".join(forza["missing"].values()))
        out[name] = choice
    return out


def pick_loops(loops: list[ForzaLoop], n: int, redline: float) -> list[ForzaLoop]:
    """n audible (volume > 0) loops from the lowest to the highest at or below the
    redline (+10%), chosen to minimise the largest rpm ratio between neighbours (then
    the sum of squared log gaps): each loop is pitched as little as possible before the
    crossfade hands over. Muted loops (volume <= 0) are ignored unless every input loop
    is muted (forza_engine already drops them so an all-muted emission falls back via
    pick_emissions). With fewer than n loops, the largest rpm gap is split in turn by a
    copy of its lower loop pitched to the gap's geometric middle (periodic resample: the
    loop plays faster, as the game would pitch it)."""
    from itertools import combinations

    active = [l for l in loops if l.volume > 0] or loops
    usable = [l for l in active if l.rpm <= redline * 1.1] or active
    if len(usable) < n:
        out = sorted(usable, key=lambda l: l.rpm)
        while len(out) < n:
            if len(out) == 1:
                low, rpm = out[0], out[0].rpm * 1.25
            else:
                k = max(range(len(out) - 1), key=lambda j: out[j + 1].rpm / out[j].rpm)
                low, rpm = out[k], math.sqrt(out[k].rpm * out[k + 1].rpm)
            pcm = periodic_resample(low.pcm, max(64, round(len(low.pcm) * low.rpm / rpm)))
            out.append(
                ForzaLoop(f"{low.name}@{round(rpm)}", round(rpm), low.rpm_min, low.rpm_max, low.volume, low.rate, pcm)
            )
            out.sort(key=lambda l: l.rpm)
        return out
    if len(usable) == n:
        return usable
    logs = [math.log(l.rpm) for l in usable]
    best, pick = None, None
    for mid in combinations(range(1, len(usable) - 1), n - 2):
        idx = (0, *mid, len(usable) - 1)
        gaps = [logs[b] - logs[a] for a, b in itertools.pairwise(idx)]
        key = (round(max(gaps), 6), sum(g * g for g in gaps))
        if best is None or key < best:
            best, pick = key, idx
    return [usable[i] for i in pick]
