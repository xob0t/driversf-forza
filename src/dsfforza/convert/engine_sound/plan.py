"""Lazy template/loop-length candidate planner and archive VEHC installation."""

from __future__ import annotations

import copy

from .build import Sound, build_sound
from .constants import MAX_SECONDS
from .index import car_namespace


def template_order(index: dict, ranking: list[int], first: list[int] | None = None, limit: int = 3) -> list[int]:
    """Usable templates (vanilla_index "why" empty) in preference order: `first`
    (an explicit sound host), then the sound ranking, at most `limit`, and the
    370Z (227) as the proven fallback."""
    out = []
    for sid in list(first or []) + list(ranking):
        row = index["banks"].get(sid)
        if row and not row["why"] and sid not in out:
            out.append(sid)
        if len(out) >= limit:
            break
    if 227 not in out and 227 in index["banks"] and not index["banks"][227]["why"]:
        out.append(227)
    return out


class Plan:
    """The Forza sound of one car, built lazily per (template, loop length) in
    preference order; port_car.build_car installs candidates until the NONR fits."""

    def __init__(
        self,
        stream,
        entries,
        media: str,
        game: str,
        forza: dict,
        templates: list[int],
        reserved: set[int],
        engine: int | None,
        engine_text: str,
        log=print,
        *,
        namespace: int | None = None,
    ):
        self.stream, self.entries = stream, entries
        self.media, self.game = media, game.lower()
        self.namespace = car_namespace(self.game, self.media) if namespace is None else namespace
        self.forza, self.templates, self.reserved = forza, templates, reserved
        self.engine, self.engine_text, self.log = engine, engine_text, log
        self.engine_rpm: tuple[float, float, float] | None = None  # (p40, p42, p364), see build_sound
        self.built: list[Sound] = []
        self.failures: list[str] = []
        self._order = [(t, s) for t in templates for s in MAX_SECONDS]
        self._next = 0

    def set_engine_rpm(self, engine_rpm: tuple[float, float, float] | None) -> None:
        """The car's (p40, p42, p364); the candidates built for other values are dropped."""
        if engine_rpm != self.engine_rpm:
            self.engine_rpm = engine_rpm
            self.built, self.failures, self._next = [], [], 0
            self._order = [(t, s) for t in self.templates for s in MAX_SECONDS]

    def candidates(self):
        k = 0
        while True:
            if k < len(self.built):
                yield self.built[k]
                k += 1
                continue
            if self._next >= len(self._order):
                return
            template, seconds = self._order[self._next]
            self._next += 1
            try:
                sbak, vsvh = self.template(template)
                sound = build_sound(
                    sbak,
                    vsvh,
                    self.forza,
                    namespace=self.namespace,
                    reserved=self.reserved,
                    tag=f"dsfforza:{template}",
                    max_seconds=seconds,
                    engine=self.engine,
                    bank_name=f"dsfforza_{self.game}_{self.media}",
                    engine_rpm=self.engine_rpm,
                )
            except (ValueError, RuntimeError, LookupError, KeyError) as error:
                self.failures.append(f"template {template}: {error}")
                self.log(f"  forza sound: template {template} failed: {error}")
                # drop the template's other loop lengths; _next counts the entries kept before
                # the failed one, so the next entry tried is the one that followed it (#594)
                self._next = sum(o[0] != template for o in self._order[: self._next - 1])
                self._order = [o for o in self._order if o[0] != template]
                continue
            sound.report.update(template=template, media=self.media, game=self.game, engine=self.engine_text)
            self.built.append(sound)

    def template(self, sid: int) -> tuple[bytes, bytes]:
        from dsfforza.build import clone_vehicle as cv
        from dsfforza.formats.vehicles import find

        for s, index, kind in cv.sslp_records(self.stream, self.entries):
            if s == sid and kind == 0:
                vsrt = find(find(self.entries[index].children, "NONR").children, "VSRT")
                parts = {c.tag: cv.read_leaf(self.stream, c) for c in vsrt.children}
                return parts["SBAK"], parts["VSVH"]
        raise KeyError(f"no vanilla vehicle {sid}")


def install(full, sbak: bytes, vsvh: bytes, stream=None) -> dict:
    """Put a converted sound into a VEHC full entry's NONR/VSRT: new SBAK, the VSVH
    with the entry's own ID at +0, and no GRBK. Returns what was replaced."""
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.formats.vehicles import find

    nonr = find(full.children, "NONR")
    at = next(n for n, c in enumerate(nonr.children) if c.tag == "VSRT")
    vsrt = copy.deepcopy(nonr.children[at])
    old = find(vsrt.children, "VSVH")
    old_vsvh = old.payload if old.payload is not None else cv.read_leaf(stream, old)
    v = bytearray(vsvh)
    v[0:4] = old_vsvh[0:4]
    old.payload = bytes(v)
    find(vsrt.children, "SBAK").payload = sbak
    had_grbk = any(c.tag == "GRBK" for c in vsrt.children)
    vsrt.children = [c for c in vsrt.children if c.tag != "GRBK"]
    nonr.children[at] = vsrt
    return {"dropped_grbk": had_grbk}


def summary(report: dict) -> dict:
    """The batch report's per-car sound line."""
    if not report.get("ok"):
        return {"forza": False, "reason": report.get("reason")}
    return {
        "forza": True,
        "template": report["template"],
        "bank_id": report["bank_id"],
        "sbak_bytes": report["sbak_bytes"],
        "max_seconds": report["max_seconds"],
        "idle_redline": report["vsvh_rpm_range"],
        "vehicle_rpm_span": report.get("vehicle_rpm_span"),
        "pitch_error": report.get("pitch_error"),
        "p596": report.get("p596"),
        "engine_type": report["engine_type"]["state"],
        **({"motor": report["motor"]["bank"]} if "motor" in report else {}),
        **{
            f"set_{k}": {
                "emission": s["emission"],
                "bank": s["bank"],
                "loops_used": len(s["loops"]),
                "loops_available": s["available"],
                "rpms": [row["rpm"] for row in s["loops"]],
                "pitch": report["pitch"][k]["pitch"],
                "pitch_main": report["pitch"][k].get("pitch_main"),
            }
            for k, s in report["sets"].items()
        },
    }
