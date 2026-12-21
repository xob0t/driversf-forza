"""Held-out validation of the fitted handling rules (issues #516, #517, #518, #519, #520, #522;
research/handling.md, "Held-out validation of the handling fits").

Handling values are an authored domain (AGENTS.md, "Authored domains"): a rule fitted to
Reflections' cars ships once its error is measured on cars it was not fitted on. Every
figure here is leave-one-model-out:

- over the 48 vanilla/Forza pairs (`handling_dsf.PAIRS`): a fold takes out the pair's
  vanilla model, which is its host_select same-model IDs (identity >= 60) and every
  variant of the same vehicle (civ, cop, taxi, drift, rally, ...: `model_key`). The model
  leaves the fitted constant, the host ranking, the set donors, the fleet regressions and
  the error scales together;
- over the vanilla fleet (rule W's regressions): a fold takes out one `model_key`.

Selections (the rule table, the feel-set donor count and year window, the F limit) are
repeated inside each fold on the other pairs alone (nested leave-one-out): the held-out
pair takes no part in choosing what it is scored on, and the inner folds don't see its
model either.

Errors are as `handling_dsf loo` scores them: |value - Reflections'| / the fleet's MAD of
the parameter, clipped at 10 (weights `handling_dsf.WEIGHT`), with |log ratio| and plain
units where those say more.

    uv run python tools/re/handling_heldout.py [--only inertia,cog,weight,split,torque,p355,p358,drag,rules] [--json out.json]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import pickle
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.build import handling as H
from dsfforza.build import handling_dsf as D
from dsfforza.build import handling_sim as S
from dsfforza.build import host_select as HS

VARIANTS = ("civ", "cop", "taxi", "drift", "rally", "towtruck", "jackedup", "ambulance", "fast")
INERTIA = (15, 16, 17)
# Retired --handling forza torque-only fit (14.735 * Nm^0.621, replaced by TORQUE_POWER_FIT
# in #516); kept here solely to reproduce the historical held-out ablation table.
LEGACY_TORQUE_FIT = (14.735, 0.621)
# Parameters outside the rule-table selection: Forza fields (mass, redline, top speed, lock,
# tyre radius, shift time, wheelbase), the joint rules (gearing, CoG, drive split), the
# torque curve (#516: p522..p524 use fleet-fitted clamps/scales in handling.py), and the
# fits validated on their own (inertia #518, CoG height #520, torque #516).
NOT_SELECTED = {0, 15, 16, 17, 18, 30, 32, 42, 160, 298, 360, 371, 392, 516, 522, 523, 524, *D.GEAR_PIDS}
# Rule pools the table is chosen from. RULES' comment names the host-relative rules (M, F)
# and the Forza-derived ones (Z); rule W (#519) is added, and A (the fleet model's own
# prediction, which the table uses for p366 and p367) in the second pool. N (a
# per-parameter blend of hosts) and R / TP (#516) are not table rules.
POOLS = {"M, F, Z, W": ("M", "F", "Z", "W"), "M, F, A, Z, W": ("M", "F", "A", "Z", "W")}
POOL = POOLS["M, F, A, Z, W"]
F_LIMITS = (0.1, 0.15, 0.22, 0.3, 0.5, math.inf)
FEEL_CONFIGS = (("host", 1, None),) + tuple(
    (f"{n} hosts, {'any' if y is None else y} years", n, y) for n in (3, 4, 5) for y in (5, 10, 15, 20, None)
)
SHIPPED_FEEL = "5 hosts, 20 years"
MARGIN = (0.05, 0.10)  # RULES: a rule other than H where it beats the host by 0.05 and 10%


def model_key(name: str) -> str:
    parts = name.split("_")
    while len(parts) > 1 and parts[-1].lower() in VARIANTS:
        parts.pop()
    return "_".join(parts).lower()


@dataclass
class Pair:
    sid: int
    media: str
    car: H.ForzaCar
    group: frozenset[int]  # the pair's vanilla model: out of every fit in its fold
    order: list[int]  # host ranking without the group


def load() -> tuple[dict[int, dict], list[Path], list[Pair]]:
    fleet, dbs = D.load_fleet(), D.default_dbs()
    keys = {i: model_key(c["model"]) for i, c in fleet.items()}
    pairs = []
    for sid, media in D.PAIRS.items():
        car = H.load_forza(media, dbs)
        order, same = D.ranked_hosts(media, sid)
        group = frozenset(set(same) | {i for i in fleet if keys[i] == keys[sid]})
        pairs.append(Pair(sid, media, car, group, [i for i in order if i not in group]))
    return fleet, dbs, pairs


def loo_pids(fleet: dict[int, dict]) -> list[int]:
    """The parameters `handling_dsf loo` scores."""
    pids = sorted({pid for car in fleet.values() for pid in car["params"]} - D.NOT_HANDLING)
    return [p for p in pids if sum(1 for c in fleet.values() if p in c["params"]) >= 10 or p in H.PARAMS]


def weight(pid: int) -> float:
    return D.WEIGHT.get(pid, D.MISC_WEIGHT)


def summary(xs: list[float]) -> dict:
    a = np.array(xs, dtype=float)
    q = np.percentile(a, [25, 50, 75])
    return {"n": len(a), "mean": float(a.mean()), "median": float(q[1]), "p25": float(q[0]), "p75": float(q[2])}


def fmt(s: dict, digits: int = 3) -> str:
    return f"mean {s['mean']:.{digits}f}, median {s['median']:.{digits}f} (IQR {s['p25']:.{digits}f}..{s['p75']:.{digits}f})"


class Study:
    def __init__(self, reuse: bool = False) -> None:
        self.reuse = reuse
        self.fleet, self.dbs, self.pairs = load()
        self.pids = loo_pids(self.fleet)
        self._ctx: dict[tuple, D.Context] = {}
        self._fleets: dict[frozenset, dict] = {}
        self._scales: dict[frozenset, dict[int, float]] = {}
        self._tp_rows: list[tuple[Pair, float, float, float, float]] | None = None
        self._truth_sims: list[dict[str, float | None]] | None = None
        self._nested_sim: dict[int, tuple[float, dict[int, str], tuple[str, int, int | None]]] | None = None
        self._base_ports: list[dict[int, float]] | None = None
        self._fold_p18: dict[str, list[float]] = {}
        self.out: dict = {"pairs": len(self.pairs)}

    def truth(self, p: Pair) -> dict[int, float]:
        return self.fleet[p.sid]["params"]

    def fold_fleet(self, excl: frozenset[int]) -> dict[int, dict]:
        if excl not in self._fleets:
            self._fleets[excl] = {k: v for k, v in self.fleet.items() if k not in excl}
        return self._fleets[excl]

    def fold_scales(self, excl: frozenset[int]) -> dict[int, float]:
        if excl not in self._scales:
            rows = D.fit_set(self.fold_fleet(excl))
            self._scales[excl] = {pid: D._scale(rows, pid) for pid in self.pids}
        return self._scales[excl]

    def context(self, p: Pair, excl: frozenset[int] = frozenset()) -> D.Context:
        """The leave-one-out context of pair p with both `p.group` and `excl` (an outer
        fold's model) removed from the fleet, so regressions and donor-distance scales never
        see either held-out model."""
        hide = excl | p.group
        key = (p.sid, hide)
        if key not in self._ctx:
            fleet = self.fold_fleet(hide)
            order = [i for i in p.order if i in fleet]
            self._ctx[key] = D.context(order[0], p.media, fleet, order, exclude=hide, car=p.car, dbs=self.dbs)
        return self._ctx[key]

    def host(self, p: Pair) -> dict:
        return self.fleet[p.order[0]]

    def err(self, pid: int, val: float, truth: dict[int, float], scales: dict[int, float]) -> float:
        return min(abs(val - D.value(truth, pid)) / scales[pid], 10.0)

    # --- #518: inertia multipliers ------------------------------------------------------

    def inertia(self) -> None:
        print("\n## #518 inertia multipliers (p15..p17 = k x box inertia of Forza's BlockDim and mass)")
        boxes, truths = [], []
        for p in self.pairs:
            w, h, length = p.car.block
            m = p.car.mass
            boxes.append(
                (m * (h * h + length * length) / 12, m * (w * w + length * length) / 12, m * (w * w + h * h) / 12)
            )
            truths.append([D.value(self.truth(p), pid) for pid in INERTIA])
        res: dict = {}
        for j, pid in enumerate(INERTIA):
            ratios = [t[j] / b[j] for t, b in zip(truths, boxes)]
            full = statistics.median(ratios)
            held, ks = [], []
            for i in range(len(self.pairs)):
                k = statistics.median(r for n, r in enumerate(ratios) if n != i)
                ks.append(k)
                held.append(k * boxes[i][j])
            rows = {
                "held-out median ratio": held,
                f"shipped {H.INERTIA_K[j]} (in-sample)": [H.INERTIA_K[j] * b[j] for b in boxes],
                "box, k = 1 (Forza)": [b[j] for b in boxes],
                "host (H)": [D.value(self.host(p)["params"], pid) for p in self.pairs],
                "host x mass ratio (M)": [
                    D.value(self.host(p)["params"], pid) * p.car.mass / D.value(self.host(p)["params"], 0)
                    for p in self.pairs
                ],
            }
            truth = [t[j] for t in truths]
            print(
                f"p{pid}: full-sample median ratio {full:.3f}; fold medians {min(ks):.3f}..{max(ks):.3f}; "
                f"shipped {H.INERTIA_K[j]}"
            )
            res[pid] = {"full": full, "fold_min": min(ks), "fold_max": max(ks)}
            for name, vals in rows.items():
                logs = [abs(math.log(v / t)) for v, t in zip(vals, truth)]
                mad = [
                    min(abs(v - t) / self.fold_scales(p.group)[pid], 10.0) for p, v, t in zip(self.pairs, vals, truth)
                ]
                beats = sum(1 for v, t, h in zip(vals, truth, rows["host (H)"]) if abs(v - t) < abs(h - t))
                print(
                    f"  {name:32s} |log ratio| {fmt(summary(logs))}; MAD error {statistics.mean(mad):.3f}; nearer than host on {beats}/{len(vals)}"
                )
                res[pid][name] = {"log": summary(logs), "mad": statistics.mean(mad), "beats_host": beats}
        self.out["inertia"] = res

    # --- #520: CoG height offset ----------------------------------------------------------

    def cog(self) -> None:
        print("\n## #520 CoG height offset (p30 = hub + CMHeight - drive tyre radius + offset)")
        res_ = [
            D.value(self.truth(p), 30) - (self.fleet[p.sid]["hub_y"] + p.car.cm_height - p.car.drive_radius)
            for p in self.pairs
        ]
        print(
            f"residual p30 - physical part over {len(res_)} pairs: mean {statistics.mean(res_):.4f}, "
            f"median {statistics.median(res_):.4f}, sd {statistics.stdev(res_):.4f}"
        )
        out: dict = {"residual": summary(res_), "residual_sd": statistics.stdev(res_)}
        folds = [statistics.median(r for n, r in enumerate(res_) if n != i) for i in range(len(res_))]
        print(f"fold median offsets {min(folds):.4f}..{max(folds):.4f}")
        out["fold_offsets"] = (min(folds), max(folds))
        held_med = [res_[i] - folds[i] for i in range(len(res_))]
        held_mean = [res_[i] - statistics.mean(r for n, r in enumerate(res_) if n != i) for i in range(len(res_))]
        hosts = []
        for p in self.pairs:
            h = self.host(p)
            hosts.append(
                D.value(h["params"], 30) - h["hub_y"] + self.fleet[p.sid]["hub_y"] - D.value(self.truth(p), 30)
            )
        raw_host = [D.value(self.host(p)["params"], 30) - D.value(self.truth(p), 30) for p in self.pairs]
        rows = {
            "held-out median offset": held_med,
            "held-out mean offset": held_mean,
            f"shipped {D.COG_HEIGHT_OFFSET} (in-sample)": [r - D.COG_HEIGHT_OFFSET for r in res_],
            "no offset": res_,
            "host's CoG over its hubs": hosts,
            "host's p30 as it is": raw_host,
        }
        for name, e in rows.items():
            a = [abs(x) for x in e]
            mad = statistics.mean(min(x / self.fold_scales(p.group)[30], 10.0) for p, x in zip(self.pairs, a))
            beats = sum(1 for x, h in zip(a, hosts) if x < abs(h) - 1e-12)
            print(
                f"  {name:30s} |error| m: mean {statistics.mean(a):.4f}, median {statistics.median(a):.4f}, "
                f"sd {statistics.stdev(e):.4f}, bias {statistics.mean(e):+.4f}; MAD error {mad:.3f}; nearer than the host's on {beats}"
            )
            out[name] = {
                "mae": statistics.mean(a),
                "median": statistics.median(a),
                "sd": statistics.stdev(e),
                "bias": statistics.mean(e),
                "mad": mad,
                "beats_host": beats,
            }
        self.out["cog"] = out

    # --- #519: rule W and the front weight clamp ---------------------------------------------

    def w_rows(self, excl: frozenset[int] = frozenset()) -> list[tuple[int, float, dict]]:
        """(id, front weight, params) of the fleet cars rule W learns from: four wheels,
        specs known, hubs read."""
        out = []
        for r in D.fit_set(self.fleet):
            c = self.fleet[r["id"]]
            if r["id"] in excl or c["wheelbase"] <= 0:
                continue
            out.append((r["id"], 0.5 + (D.value(c["params"], 32) - c["axle_mid"]) / c["wheelbase"], c["params"]))
        return out

    @staticmethod
    def line(rows: list[tuple[int, float, dict]], pid: int) -> tuple[float, float]:
        a, b = D.ridge_fit([[1.0, fw] for _, fw, _ in rows], [D.value(p, pid) for _, _, p in rows], 0.0)
        return a, b

    @staticmethod
    def bounds(rows: list[tuple[int, float, dict]]) -> tuple[float, float]:
        lo, hi = np.percentile([fw for _, fw, _ in rows], [5, 95])
        return float(lo), float(hi)

    def balance(self) -> None:
        print("\n## #519 rule W (p345, p505 lines on the front weight) and the 0.42..0.58 clamp")
        rows = self.w_rows()
        keys = {i: model_key(self.fleet[i]["model"]) for i, _, _ in rows}
        out: dict = {"fleet_rows": len(rows), "bounds_full": self.bounds(rows)}
        print(f"fleet rows {len(rows)}; front weight 5..95% {out['bounds_full'][0]:.4f}..{out['bounds_full'][1]:.4f}")
        for pid in (345, 505):
            a, b = self.line(rows, pid)
            ys = [D.value(p, pid) for _, _, p in rows]
            fit_res = [y - (a + b * fw) for (_, fw, _), y in zip(rows, ys)]
            held = []
            for i, fw, p in rows:
                a_, b_ = self.line([r for r in rows if keys[r[0]] != keys[i]], pid)
                held.append(D.value(p, pid) - (a_ + b_ * fw))
            const = [
                y - statistics.median(y2 for (j, _, _), y2 in zip(rows, ys) if keys[j] != keys[i])
                for (i, _, _), y in zip(rows, ys)
            ]
            r = float(np.corrcoef([fw for _, fw, _ in rows], ys)[0, 1])
            print(
                f"p{pid}: full fit {a:.4f} {b:+.4f} fw (shipped {D.WEIGHT_BALANCE[pid][0]} {D.WEIGHT_BALANCE[pid][1]:+.4f}), r {r:.3f}; "
                f"residual sd in-sample {statistics.pstdev(fit_res):.4f}, held-out {statistics.pstdev(held):.4f} "
                f"(mean |e| {statistics.mean(abs(x) for x in held):.4f}); held-out fleet median: sd {statistics.pstdev(const):.4f}"
            )
            out[f"fleet_{pid}"] = {
                "fit": (a, b),
                "r": r,
                "sd_in": statistics.pstdev(fit_res),
                "sd_held": statistics.pstdev(held),
                "mae_held": statistics.mean(abs(x) for x in held),
                "sd_median": statistics.pstdev(const),
            }
        # On the pairs, as ports use it: Forza's front weight, the line fitted without the model.
        clamps = {
            "shipped 0.42..0.58": lambda _r: H.FRONT_WEIGHT_CLAMP,
            "fold 5..95%": self.bounds,
            "no clamp": lambda _r: (-1.0, 2.0),
        }
        outside = sum(
            1 for p in self.pairs if not H.FRONT_WEIGHT_CLAMP[0] <= p.car.front_weight <= H.FRONT_WEIGHT_CLAMP[1]
        )
        fb = [self.bounds(self.w_rows(p.group)) for p in self.pairs]
        print(
            f"pairs with Forza front weight outside 0.42..0.58: {outside}/{len(self.pairs)}; fold 5..95% bounds "
            f"{min(b[0] for b in fb):.4f}..{max(b[0] for b in fb):.4f} / {min(b[1] for b in fb):.4f}..{max(b[1] for b in fb):.4f}"
        )
        out["fold_bounds"] = (
            (min(b[0] for b in fb), max(b[0] for b in fb)),
            (min(b[1] for b in fb), max(b[1] for b in fb)),
        )
        out["pairs_outside"] = outside
        for pid in (345, 505, 32):
            print(f"p{pid} on the pairs (MAD error mean; |error| mean in the parameter's units):")
            cells: dict[str, list[float]] = {}
            for p in self.pairs:
                fold = self.w_rows(p.group)
                truth = self.truth(p)
                for name, clamp in clamps.items():
                    lo, hi = clamp(fold)
                    fw = min(max(p.car.front_weight, lo), hi)
                    if pid == 32:
                        val = self.fleet[p.sid]["axle_mid"] + (fw - 0.5) * p.car.wheelbase
                    else:
                        a_, b_ = self.line(fold, pid)
                        val = a_ + b_ * fw
                    cells.setdefault(f"held-out, {name}", []).append(val - D.value(truth, pid))
                if pid != 32:
                    a, b = D.WEIGHT_BALANCE[pid]
                    fw = min(max(p.car.front_weight, H.FRONT_WEIGHT_CLAMP[0]), H.FRONT_WEIGHT_CLAMP[1])
                    cells.setdefault("shipped line and clamp (in-sample)", []).append(a + b * fw - D.value(truth, pid))
                    ctx = self.context(p)
                    donor = D.feel_donor(ctx, D.FEEL_GROUPS["assists" if pid == 345 else "suspension"])
                    cells.setdefault("set donor (no rule W)", []).append(
                        D.value(donor["params"], pid) - D.value(truth, pid)
                    )
                    cells.setdefault("host (H)", []).append(D.value(self.host(p)["params"], pid) - D.value(truth, pid))
                else:
                    h = self.host(p)
                    hw = D.value(h["params"], 392) or h["wheelbase"]
                    off = (D.value(h["params"], 32) - h["axle_mid"]) * p.car.wheelbase / hw
                    cells.setdefault("host offset scaled (CH)", []).append(
                        off + self.fleet[p.sid]["axle_mid"] - D.value(truth, pid)
                    )
            res = {}
            for name, e in cells.items():
                mad = statistics.mean(min(abs(x) / self.fold_scales(p.group)[pid], 10.0) for p, x in zip(self.pairs, e))
                print(
                    f"  {name:36s} MAD error {mad:.3f}; |error| mean {statistics.mean(abs(x) for x in e):.4f}, median {statistics.median(abs(x) for x in e):.4f}"
                )
                res[name] = {
                    "mad": mad,
                    "mae": statistics.mean(abs(x) for x in e),
                    "median": statistics.median(abs(x) for x in e),
                }
            # The clamp on its own: report shipped clamp and fold 5..95% clamp separately on
            # the exact pairs each one binds on.
            for label, key, binding in (
                (
                    "shipped 0.42..0.58",
                    "held-out, shipped 0.42..0.58",
                    [
                        n
                        for n, p in enumerate(self.pairs)
                        if not H.FRONT_WEIGHT_CLAMP[0] <= p.car.front_weight <= H.FRONT_WEIGHT_CLAMP[1]
                    ],
                ),
                (
                    "fold 5..95%",
                    "held-out, fold 5..95%",
                    [n for n, p in enumerate(self.pairs) if not fb[n][0] <= p.car.front_weight <= fb[n][1]],
                ),
            ):
                if binding:
                    c = [abs(cells[key][n]) for n in binding]
                    u = [abs(cells["held-out, no clamp"][n]) for n in binding]
                    print(
                        f"  {label} binds on {len(binding)} pairs: |error| clamped {statistics.mean(c):.4f}, "
                        f"unclamped {statistics.mean(u):.4f}; clamp nearer on {sum(1 for x, y in zip(c, u) if x < y)}"
                    )
                    res[f"binding_{label}"] = {
                        "n": len(binding),
                        "clamped": statistics.mean(c),
                        "unclamped": statistics.mean(u),
                        "clamp_nearer": sum(1 for x, y in zip(c, u) if x < y),
                    }
            out[f"pairs_{pid}"] = res
        self.out["weight"] = out

    # --- #517 and #522: the rule table, the F limit, the feel sets ----------------------------

    def w_value(self, pid: int, p: Pair, excl: frozenset[int]) -> float:
        fold = self.w_rows(excl | p.group)
        lo, hi = self.bounds(fold)
        a, b = self.line(fold, pid)
        return a + b * min(max(p.car.front_weight, lo), hi)

    def f_values(self, ctx: D.Context, pid: int, hv: float) -> dict[float, float]:
        log, beta = ctx.model.coefficients(pid)
        d = sum(b * (xn - xh) for b, xn, xh in zip(beta, ctx.specs.x(), ctx.host_specs.x()))
        if log and hv > 0:
            return {lim: hv * math.exp(max(-lim, min(lim, d))) for lim in F_LIMITS}
        return dict.fromkeys(F_LIMITS, hv + d if not log else hv)

    def rule_values(self, p: Pair, excl: frozenset[int], scope: list[int]) -> dict[int, dict[str, float]]:
        """Each table rule's value for each parameter in scope, on pair p in the fold
        without `excl`: H, M, F (shipped limit), A, Z, W (refitted without the fold), N
        (for reference), and F at each limit ("F@0.3")."""
        ctx = self.context(p, excl)
        z = D.forza_values(ctx)
        new0 = {0: z.get(0, D.value(ctx.base, 0)), 18: D.torque_power_rule(p.car)}
        out = {}
        for pid in scope:
            c = D.candidates(ctx, pid, new0)
            vals = {k: v for k, v in c.items() if k in ("H", "M", "F", "A", "N")}
            for k in ("M", "F", "A"):
                vals.setdefault(k, vals["H"])  # build() keeps the host's value where a rule gives none
            if pid in z:
                vals["Z"] = z[pid]
            if pid in D.WEIGHT_BALANCE:
                vals["W"] = self.w_value(pid, p, excl)
                a, b = D.WEIGHT_BALANCE[pid]
                vals["W shipped"] = a + b * min(
                    max(p.car.front_weight, H.FRONT_WEIGHT_CLAMP[0]), H.FRONT_WEIGHT_CLAMP[1]
                )
            for lim, v in self.f_values(ctx, pid, vals["H"]).items():
                vals[f"F@{lim}"] = v
            out[pid] = vals
        return out

    def feel_errors(self, p: Pair, excl: frozenset[int], scales: dict[int, float]) -> dict[str, float]:
        """Weighted feel-set error of pair p for each donor configuration (host, or the
        medoid of n hosts of the car's drivetrain within y years)."""
        ctx = self.context(p, excl)
        fleet = self.fold_fleet(excl | p.group)
        truth = self.truth(p)
        order = [i for i in p.order if i in fleet]
        groups = {
            g: [pid for pid in pids if pid in self.pids and D.RULES.get(pid, "H") == "H" and pid not in (355, 358)]
            for g, pids in D.FEEL_GROUPS.items()
        }
        total_w = sum(weight(pid) for pids in groups.values() for pid in pids)
        out = {}
        for name, n, years in FEEL_CONFIGS:
            if name == "host" or ctx.family:
                donors = dict.fromkeys(groups, ctx.host)
            else:

                def fits(i: int, years=years) -> bool:
                    st = D.specs_from_stats(fleet[i]["stats"])
                    return (
                        st is not None
                        and st.drive == ctx.specs.drive
                        and (years is None or abs(st.year - ctx.specs.year) <= years)
                    )

                neighbors = [ctx.host] + [fleet[i] for i in order if i != ctx.host["id"] and fits(i)][: n - 1]
                c2 = dataclasses.replace(ctx, neighbors=neighbors)
                donors = {g: D.feel_donor(c2, tuple(D.FEEL_GROUPS[g])) for g in groups}
            s = sum(
                weight(pid) * self.err(pid, D.value(donors[g]["params"], pid), truth, scales)
                for g, pids in groups.items()
                for pid in pids
            )
            out[name] = s / total_w
        return out

    def selection(self) -> None:
        scope = [pid for pid in self.pids if pid not in NOT_SELECTED]
        print(
            f"\n## #517 / #522 rule table, F limit and feel sets (nested leave-one-out, {len(scope)} parameters in the table's scope)"
        )
        t0 = time.time()
        cache = REPO / "out" / "handling-heldout.pickle"
        fp = self._cache_fingerprint(scope)
        loaded = None
        if self.reuse and cache.exists():
            try:
                raw = pickle.loads(cache.read_bytes())
                if isinstance(raw, tuple) and len(raw) == 2 and raw[0] == fp:
                    loaded = raw[1]
            except (OSError, pickle.UnpicklingError, ValueError):
                loaded = None
        if loaded is not None:
            outer_vals, outer_feel, inner = loaded
        else:
            outer_vals, outer_feel, inner = self._folds(scope, t0)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(pickle.dumps((fp, (outer_vals, outer_feel, inner))))
        self._report(scope, outer_vals, outer_feel, inner)

    def _cache_fingerprint(self, scope: list[int], pairs: list[tuple[int, str]] | None = None) -> dict:
        """Invalidate out/handling-heldout.pickle whenever active rules, F_LIMIT, feel donor
        counts, active pair subset, or scored parameter scope change."""
        active_pairs = [(p.sid, p.media) for p in self.pairs] if pairs is None else list(pairs)
        return {
            "version": 4,
            "scope": scope,
            "f_limit": D.F_LIMIT,
            "feel_donor_count": D.FEEL_DONOR_COUNT,
            "feel_year_window": D.FEEL_YEAR_WINDOW,
            "drag_donor_count": D.DRAG_DONOR_COUNT,
            "feel_groups": sorted(D.FEEL_GROUPS.keys()),
            "rules": sorted(D.RULES.items()),
            "pairs": sorted(active_pairs),
        }

    def _folds(self, scope: list[int], t0: float) -> tuple[dict, dict, dict]:
        outer_vals = {p.sid: self.rule_values(p, frozenset(), scope) for p in self.pairs}
        outer_feel = {p.sid: self.feel_errors(p, frozenset(), self.fold_scales(p.group)) for p in self.pairs}
        # Inner folds: for each held-out pair o, every other pair p is scored with both
        # o.group and p.group excluded from contexts and MAD scales.
        inner: dict[int, dict[int, tuple[dict, dict]]] = {}
        for n, o in enumerate(self.pairs):
            inner[o.sid] = {}
            for p in self.pairs:
                if p.sid == o.sid or p.sid in o.group:
                    continue
                scales = self.fold_scales(o.group | p.group)
                vals = self.rule_values(p, o.group, scope)
                truth = self.truth(p)
                errs = {pid: {r: self.err(pid, v, truth, scales) for r, v in rv.items()} for pid, rv in vals.items()}
                inner[o.sid][p.sid] = (errs, self.feel_errors(p, o.group, scales))
            self._ctx = {k: v for k, v in self._ctx.items() if k[1] in {q.group for q in self.pairs}}
            print(f"  fold {n + 1}/{len(self.pairs)} ({o.media}) {time.time() - t0:.0f} s", file=sys.stderr)
        return outer_vals, outer_feel, inner

    def _report(self, scope: list[int], outer_vals: dict, outer_feel: dict, inner: dict) -> None:
        def choose(errs: list[dict], pid: int, pool=POOL) -> str:
            means = {}
            for r in ("H", *pool):
                e = [x[pid][r] for x in errs if r in x[pid]]
                if len(e) == len(errs):
                    means[r] = statistics.mean(e)
            best = min((r for r in means if r != "H"), key=means.get, default="H")
            if (
                best != "H"
                and means["H"] - means[best] >= MARGIN[0]
                and means["H"] - means[best] >= MARGIN[1] * means["H"]
            ):
                return best
            return "H"

        def shipped(pid: int) -> str:
            r = D.RULES.get(pid, "H")
            return "W shipped" if r == "W" else r

        for label, pool in POOLS.items():
            # Rule table.
            picks: dict[int, dict[str, int]] = {pid: {} for pid in scope}
            nested, table, host = [], [], []
            per_pid: dict[int, dict[str, list[float]]] = {pid: {} for pid in scope}
            for o in self.pairs:
                errs = [e for e, _ in inner[o.sid].values()]
                truth = self.truth(o)
                oscales = self.fold_scales(o.group)
                wsum = {"nested": 0.0, "table": 0.0, "host": 0.0}
                for pid in scope:
                    r = choose(errs, pid, pool)
                    picks[pid][r] = picks[pid].get(r, 0) + 1
                    vals = outer_vals[o.sid][pid]
                    e = {k: self.err(pid, v, truth, oscales) for k, v in vals.items()}
                    for k, v in e.items():
                        per_pid[pid].setdefault(k, []).append(v)
                    per_pid[pid].setdefault("nested", []).append(e.get(r, e["H"]))
                    wsum["nested"] += weight(pid) * e.get(r, e["H"])
                    wsum["table"] += weight(pid) * e.get(shipped(pid), e["H"])
                    wsum["host"] += weight(pid) * e["H"]
                wt = sum(weight(pid) for pid in scope)
                nested.append(wsum["nested"] / wt)
                table.append(wsum["table"] / wt)
                host.append(wsum["host"] / wt)
            all_errs = [
                self._outer_errs(outer_vals[p.sid], self.truth(p), self.fold_scales(p.group)) for p in self.pairs
            ]
            full_pick = {pid: choose(all_errs, pid, pool) for pid in scope}
            print(f"rule table, pool {label}: weighted mean error per held-out pair over the scope:")
            for name, xs in (
                ("nested selection", nested),
                ("shipped table (selected in-sample)", table),
                ("host values", host),
            ):
                print(f"  {name:36s} {fmt(summary(xs))}")
            print(
                f"  nested beats host on {sum(1 for a, b in zip(nested, host) if a < b - 1e-9)}/{len(nested)} pairs; shipped table on {sum(1 for a, b in zip(table, host) if a < b - 1e-9)}"
            )
            changed = [pid for pid in scope if full_pick[pid] != (D.RULES.get(pid, "H"))]
            print("  parameters where the selection on all 48 pairs differs from the shipped table:")
            for pid in changed:
                print(
                    f"    p{pid} {H.name(pid)}: shipped {D.RULES.get(pid, 'H')}, selection {full_pick[pid]}, folds {picks[pid]}"
                )
            print("  parameters with a rule other than H (shipped or picked in any fold):")
            rows = {}
            for pid in scope:
                if D.RULES.get(pid, "H") == "H" and full_pick[pid] == "H":
                    continue
                m = {k: statistics.mean(v) for k, v in per_pid[pid].items()}
                print(
                    f"    p{pid} {H.name(pid):24s} shipped {D.RULES.get(pid, 'H')}: {m[shipped(pid)]:.3f}; nested {m['nested']:.3f}; H {m['H']:.3f}; "
                    + ", ".join(f"{k} {m[k]:.3f}" for k in ("M", "F", "A", "Z", "W", "N") if k in m)
                    + f"; folds {picks[pid]}"
                )
                rows[pid] = {
                    "shipped": D.RULES.get(pid, "H"),
                    "means": m,
                    "folds": picks[pid],
                    "full_pick": full_pick[pid],
                }
            self.out[f"rules {label}"] = {
                "scope": len(scope),
                "nested": summary(nested),
                "table": summary(table),
                "host": summary(host),
                "nested_beats_host": sum(1 for a, b in zip(nested, host) if a < b - 1e-9),
                "table_beats_host": sum(1 for a, b in zip(table, host) if a < b - 1e-9),
                "changed": {pid: (D.RULES.get(pid, "H"), full_pick[pid], picks[pid]) for pid in changed},
                "params": rows,
            }

        # #517: rules F and A, and the F limit chosen inside each fold.
        print(
            "\n#517 rules F and A (held-out: fleet fits without the pair's model; MAD error mean, |log ratio| median):"
        )
        res517: dict = {}
        for pid in (13, 366, 367, 369):
            truth = [D.value(self.truth(p), pid) for p in self.pairs]
            cells = {}
            for r in ("H", "M", "F", "A", "N", *(f"F@{lim}" for lim in F_LIMITS)):
                vals = [outer_vals[p.sid][pid][r] for p in self.pairs]
                mad = statistics.mean(
                    min(abs(v - t) / self.fold_scales(p.group)[pid], 10.0) for p, v, t in zip(self.pairs, vals, truth)
                )
                logs = statistics.median(abs(math.log(v / t)) for v, t in zip(vals, truth))
                beats = sum(
                    1
                    for p, v, t in zip(self.pairs, vals, truth)
                    if abs(v - t) < abs(outer_vals[p.sid][pid]["H"] - t) - 1e-12
                )
                cells[r] = {"mad": mad, "log_median": logs, "beats_host": beats}
            print(
                f"  p{pid} {H.name(pid)} (shipped {D.RULES[pid]}): "
                + "; ".join(f"{r} {c['mad']:.3f} / {c['log_median']:.3f} ({c['beats_host']})" for r, c in cells.items())
            )
            res517[pid] = cells
        lim_picks: dict[float, int] = {}
        lim_nested = {13: [], 369: []}
        for o in self.pairs:
            errs = [e for e, _ in inner[o.sid].values()]
            best = min(
                F_LIMITS, key=lambda lim: sum(statistics.mean(x[pid][f"F@{lim}"] for x in errs) for pid in (13, 369))
            )
            lim_picks[best] = lim_picks.get(best, 0) + 1
            oscales = self.fold_scales(o.group)
            for pid in (13, 369):
                lim_nested[pid].append(self.err(pid, outer_vals[o.sid][pid][f"F@{best}"], self.truth(o), oscales))
        print(
            f"  F limit chosen inside each fold: {lim_picks}; held-out MAD error p13 {statistics.mean(lim_nested[13]):.3f}, p369 {statistics.mean(lim_nested[369]):.3f}"
        )
        res517["limit_folds"] = {str(k): v for k, v in lim_picks.items()}
        res517["limit_nested"] = {pid: statistics.mean(v) for pid, v in lim_nested.items()}
        self.out["f_and_a"] = res517

        # #522: feel-set donors.
        print("\n#522 feel-set donors (weighted feel-set error per held-out pair):")
        cfg_picks: dict[str, int] = {}
        nested_feel = []
        for o in self.pairs:
            errs = [f for _, f in inner[o.sid].values()]
            best = min((c[0] for c in FEEL_CONFIGS), key=lambda c: statistics.mean(f[c] for f in errs))
            cfg_picks[best] = cfg_picks.get(best, 0) + 1
            nested_feel.append(outer_feel[o.sid][best])
        res522 = {"nested": summary(nested_feel), "folds": cfg_picks}
        print(f"  nested selection: {fmt(summary(nested_feel))}; chosen {cfg_picks}")
        for name, _, _ in FEEL_CONFIGS:
            xs = [outer_feel[p.sid][name] for p in self.pairs]
            res522[name] = summary(xs)
            mark = "  <- shipped" if name == SHIPPED_FEEL else ""
            print(f"  {name:22s} {fmt(summary(xs))}{mark}")
        host_x = [outer_feel[p.sid]["host"] for p in self.pairs]
        res522["nested_beats_host"] = sum(1 for a, b in zip(nested_feel, host_x) if a < b - 1e-9)
        res522["shipped_beats_host"] = sum(
            1 for p in self.pairs if outer_feel[p.sid][SHIPPED_FEEL] < outer_feel[p.sid]["host"] - 1e-9
        )
        res522["family_pairs"] = sum(1 for p in self.pairs if self.context(p).family)
        print(
            f"  nested beats host sets on {res522['nested_beats_host']}/{len(self.pairs)}, shipped on {res522['shipped_beats_host']}; family hosts (host sets kept) {res522['family_pairs']}"
        )
        self.out["feel"] = res522

    def _outer_errs(
        self, vals: dict[int, dict[str, float]], truth: dict[int, float], scales: dict[int, float]
    ) -> dict[int, dict[str, float]]:
        return {pid: {r: self.err(pid, v, truth, scales) for r, v in rv.items()} for pid, rv in vals.items()}

    # --- #522: the AWD split default ---------------------------------------------------------

    def split(self) -> None:
        print("\n## #522 AWD drive split (p371 front share)")
        awd_ids = [
            r["id"]
            for r in D.fit_set(self.fleet)
            if (D.specs_from_stats(self.fleet[r["id"]]["stats"]) or D.Specs(1, 1, 1, "RWD", 0)).drive == "AWD"
        ]
        hosts = HS.survey()
        info = HS.forza_info(self.pairs[0].media)
        usable = [r.id for r in HS.rank(info, hosts) if not r.excluded and r.id in awd_ids]
        print(
            f"AWD vanilla cars with specs {len(awd_ids)}; of them usable hosts (host_select excludes none by car) {len(usable)}"
        )
        cells: dict[str, list[float]] = {}
        fallback = 0
        n = 0
        medians = []
        for p in self.pairs:
            if p.car.drive != "AWD":
                continue
            n += 1
            ctx = self.context(p)
            truth = D.value(self.truth(p), 371)
            donor = ctx.drive_donor
            if donor is None or (D.specs_from_stats(donor["stats"]) or ctx.specs).drive != "AWD":
                fallback += 1
            fold = [D.value(self.fleet[i]["params"], 371) for i in awd_ids if i not in p.group]
            medians.append(statistics.median(fold))
            for name, v in (
                ("drivetrain donor (the rule)", D.value(donor["params"], 371) if donor else 0.3),
                ("default 0.3", 0.3),
                ("held-out AWD fleet median", statistics.median(fold)),
                ("host", D.value(ctx.host["params"], 371)),
                ("Forza 1 - RearToqueSplit", 1 - p.car.rear_split),
            ):
                cells.setdefault(name, []).append(v - truth)
        out = {
            "awd_pairs": n,
            "fallback": fallback,
            "usable_awd_hosts": len(usable),
            "fleet_median": statistics.median(D.value(self.fleet[i]["params"], 371) for i in awd_ids),
        }
        out["fold_medians"] = (min(medians), max(medians))
        print(
            f"AWD pairs {n}; the 0.3 branch is reached on {fallback}; AWD fleet median {out['fleet_median']:.3f} "
            f"(folds {min(medians):.3f}..{max(medians):.3f})"
        )
        for name, e in cells.items():
            a = [abs(x) for x in e]
            print(
                f"  {name:30s} |error| mean {statistics.mean(a):.4f}, median {statistics.median(a):.4f}, bias {statistics.mean(e):+.4f}"
            )
            out[name] = {"mae": statistics.mean(a), "median": statistics.median(a), "bias": statistics.mean(e)}
        self.out["split"] = out

    # --- #516: torque TP, engine inertia R, engine friction p358, aero drag M ---------------

    def _tp_data(self) -> list[tuple[Pair, float, float, float, float]]:
        if self._tp_rows is None:
            self._tp_rows = [
                (
                    p,
                    math.log(p.car.peak_torque[0]),
                    math.log(p.car.peak_power[0]),
                    math.log(D.value(self.truth(p), 18)),
                    D.value(self.truth(p), 18),
                )
                for p in self.pairs
            ]
        return self._tp_rows

    @staticmethod
    def _ols_tp(rows: list[tuple[Pair, float, float, float, float]]) -> list[float]:
        return D.ridge_fit([[1.0, x1, x2] for _, x1, x2, _, _ in rows], [y for _, _, _, y, _ in rows], 0.0)

    @staticmethod
    def _ols_t(rows: list[tuple[Pair, float, float, float, float]]) -> list[float]:
        return D.ridge_fit([[1.0, x1] for _, x1, _, _, _ in rows], [y for _, _, _, y, _ in rows], 0.0)

    def _fold_tp(self, mode: str) -> tuple[list[float], list[list[float]]]:
        """Zero-leakage grouped LOO predictions of p18 under OLS on (ln Nm, ln kW) or (ln Nm)."""
        rows = self._tp_data()
        preds, coefs = [], []
        for p, x1, x2, _, _ in rows:
            train = [r for r in rows if r[0].sid not in p.group]
            if mode.endswith("47"):
                train = [r for r in train if D.value(self.truth(r[0]), 282) > 1.5]
            elif mode.endswith("45"):
                train = [r for r in train if r[0].sid not in (250, 252, 138)]
            if mode.startswith("TP"):
                c = self._ols_tp(train)
                preds.append(math.exp(c[0] + c[1] * x1 + c[2] * x2))
            else:
                c = self._ols_t(train)
                preds.append(math.exp(c[0] + c[1] * x1))
            coefs.append(c)
        self._fold_p18[mode] = preds
        return preds, coefs

    def _truth_sim(self) -> list[dict[str, float | None]]:
        if self._truth_sims is None:
            self._truth_sims = [S.metrics(S.accessor(self.truth(p))) for p in self.pairs]
        return self._truth_sims

    def _feel_neighbors(
        self,
        ctx: D.Context,
        p: Pair,
        excl: frozenset[int],
        n: int,
        years: int | None,
        *,
        keep_family: bool = True,
    ) -> list[dict]:
        if n <= 1 or (keep_family and ctx.family):
            return [ctx.host]
        fleet = self.fold_fleet(excl | p.group)
        order = [i for i in p.order if i in fleet]

        def fits(i: int) -> bool:
            st = D.specs_from_stats(fleet[i]["stats"])
            return (
                st is not None
                and st.drive == ctx.specs.drive
                and (years is None or abs(st.year - ctx.specs.year) <= years)
            )

        return [ctx.host] + [fleet[i] for i in order if i != ctx.host["id"] and fits(i)][: n - 1]

    def _nested_sim_choices(self) -> dict[int, tuple[float, dict[int, str], tuple[str, int, int | None]]]:
        """Strictly out-of-fold nested selection for every non-derived simulator base choice:
        F_LIMIT, the table rules for (p13, p369, p509) from pool (H, M, F@lim), and the
        feel-set donor config (n, years) from FEEL_CONFIGS."""
        if self._nested_sim is not None:
            return self._nested_sim
        sim_pids = (13, 369, 509)
        cfg_by_name = {c[0]: c for c in FEEL_CONFIGS}
        choices: dict[int, tuple[float, dict[int, str], tuple[str, int, int | None]]] = {}
        lim_counts: dict[float, int] = {}
        rule_counts: dict[int, dict[str, int]] = {pid: {} for pid in sim_pids}
        feel_counts: dict[str, int] = {}
        for o in self.pairs:
            lim_errs: dict[float, list[float]] = {lim: [] for lim in F_LIMITS}
            pid_errs: dict[int, dict[str, list[float]]] = {pid: {} for pid in sim_pids}
            feel_errs: dict[str, list[float]] = {c[0]: [] for c in FEEL_CONFIGS}
            for p in self.pairs:
                if p.sid == o.sid or p.sid in o.group:
                    continue
                ctx = self.context(p, o.group)
                scales = self.fold_scales(o.group | p.group)
                truth = self.truth(p)
                mass_ratio = p.car.mass / D.value(ctx.base, 0)
                for pid in sim_pids:
                    hv = D.value(ctx.base, pid)
                    fv = self.f_values(ctx, pid, hv)
                    pid_errs[pid].setdefault("H", []).append(self.err(pid, hv, truth, scales))
                    mv = hv * mass_ratio if hv > 0 else hv
                    pid_errs[pid].setdefault("M", []).append(self.err(pid, mv, truth, scales))
                    for lim, val in fv.items():
                        e = self.err(pid, val, truth, scales)
                        pid_errs[pid].setdefault(f"F@{lim}", []).append(e)
                        if pid in (13, 369):
                            lim_errs[lim].append(e)
                for cname, fe in self.feel_errors(p, o.group, scales).items():
                    feel_errs[cname].append(fe)
            best_lim = min(F_LIMITS, key=lambda lim: statistics.mean(lim_errs[lim]))
            lim_counts[best_lim] = lim_counts.get(best_lim, 0) + 1
            rules: dict[int, str] = {}
            for pid in sim_pids:
                mh = statistics.mean(pid_errs[pid]["H"])
                cands = {"M": statistics.mean(pid_errs[pid]["M"]), "F": statistics.mean(pid_errs[pid][f"F@{best_lim}"])}
                best_r = min(cands, key=cands.get)
                pick = best_r if (mh - cands[best_r] >= MARGIN[0] and mh - cands[best_r] >= MARGIN[1] * mh) else "H"
                rules[pid] = pick
                rule_counts[pid][pick] = rule_counts[pid].get(pick, 0) + 1
            best_feel_name = min(feel_errs, key=lambda c: statistics.mean(feel_errs[c]))
            feel_counts[best_feel_name] = feel_counts.get(best_feel_name, 0) + 1
            choices[o.sid] = (best_lim, rules, cfg_by_name[best_feel_name])
            self._ctx = {k: v for k, v in self._ctx.items() if k[1] in {q.group for q in self.pairs}}
        print(
            f"# nested simulator base choices (48 folds): F_LIMIT {lim_counts}; "
            f"rules {rule_counts}; feel {feel_counts}",
            file=sys.stderr,
        )
        self.out["nested_sim_base"] = {
            "f_limit": {str(k): v for k, v in lim_counts.items()},
            "rules": rule_counts,
            "feel": feel_counts,
        }
        self._nested_sim = choices
        return choices

    def _clean_bases(self) -> list[dict[int, float]]:
        """Strictly zero-leakage simulator base VO3Ds for each pair: assembled directly from
        decoded Forza/DSF values, drivetrain donor (outside p.group), fold-refitted rule W
        (p345 line + 5..95% clamp), nested per-fold F_LIMIT / (p13, p369, p509) rules /
        feel-donor config, and fold-refitted TP47 / R / donor-scaled p358."""
        if self._base_ports is None:
            tp47 = self._fold_p18.get("TP47") or self._fold_tp("TP47")[0]
            nested = self._nested_sim_choices()
            bases = []
            for p, p18 in zip(self.pairs, tp47):
                ctx = self.context(p)
                best_lim, rules, (_, fn, fyears) = nested[p.sid]
                merged = dict(ctx.base)
                # Purely derived Forza / decoded DSF values.
                merged[0] = p.car.mass
                merged[42] = p.car.redline
                merged[160] = H.dsf_top_speed(p.car)
                merged[360] = p.car.drive_radius
                merged[516] = p.car.shift_time
                rels, reverse, p361 = H.dsf_gearbox(p.car)
                merged[361], merged[275], merged[282] = p361, reverse, float(len(rels))
                for i, r in enumerate(rels):
                    merged[276 + i] = r
                # Nested feel-set donors for the simulator's feel groups.
                neighbors = self._feel_neighbors(ctx, p, frozenset(), fn, fyears)
                c2 = dataclasses.replace(ctx, neighbors=neighbors)
                for group in ("assists", "tyre_falloff", "engine"):
                    donor = D.feel_donor(c2, D.FEEL_GROUPS[group])
                    if donor["id"] != ctx.host["id"]:
                        for pid in D.FEEL_GROUPS[group]:
                            merged[pid] = D.value(donor["params"], pid)
                # Drivetrain set (derived: host/donor outside p.group).
                drv = ctx.drive_donor
                if drv is not None and drv["id"] != ctx.host["id"]:
                    for pid in D.DRIVE_GROUP:
                        merged[pid] = D.value(drv["params"], pid)
                elif p.car.drive == "FWD":
                    merged[371] = 1.0
                elif p.car.drive == "RWD":
                    merged[371] = 0.0
                # Fold-refitted rule W for p345 (line + 5..95% clamp without p.group).
                merged[345] = self.w_value(345, p, frozenset())
                # Nested-selected rules for (p13, p369, p509) with nested F_LIMIT.
                mass_ratio = p.car.mass / D.value(ctx.base, 0)
                for pid in (13, 369, 509):
                    hv = D.value(ctx.base, pid)
                    rule = rules[pid]
                    if rule == "M" and hv > 0:
                        merged[pid] = hv * mass_ratio
                    elif rule == "F":
                        merged[pid] = self.f_values(ctx, pid, hv)[best_lim]
                    else:
                        merged[pid] = hv
                # Fold-refitted TP47, R (p355), and donor-scaled p358.
                merged[18] = p18
                ratios = [
                    D.value(r["params"], 355) / D.value(r["params"], 18)
                    for r in ctx.model.rows
                    if D.value(r["params"], 18) > 0
                ]
                merged[355] = statistics.median(ratios) * p18
                donor = ctx.drive_donor or ctx.host
                p18_d = D.value(donor["params"], 18)
                if p18_d > 0:
                    merged[358] = D.value(donor["params"], 358) * p18 / p18_d
                bases.append(merged)
            self._base_ports = bases
        return self._base_ports

    def _sim_metrics_for(self, pid: int, vals: list[float]) -> list[dict[str, float | None]]:
        return [S.metrics(S.accessor({**base, pid: v})) for base, v in zip(self._clean_bases(), vals)]

    def _beh_compare(
        self,
        sims_by: dict[str, list[dict[str, float | None]]],
        baseline: str,
    ) -> dict[str, dict]:
        ref = self._truth_sim()
        base_sims = sims_by[baseline]
        out: dict[str, dict] = {}
        for name, sims in sims_by.items():
            rec: dict = {}
            parts = []
            for key, is_log in (("60-100", True), ("60-150", True), ("v20", False), ("v60", False)):
                errs, m_errs, b_errs = [], [], []
                n_truth = better = worse = 0
                for m, bm, r in zip(sims, base_sims, ref):
                    rv = r.get(key)
                    if rv is None or (is_log and rv <= 0):
                        continue
                    n_truth += 1
                    mv = m.get(key)
                    if mv is None or (is_log and mv <= 0):
                        continue
                    e = abs(math.log(mv / rv)) if is_log else abs(mv - rv)
                    errs.append(e)
                    bv = bm.get(key)
                    if bv is not None and (not is_log or bv > 0):
                        be = abs(math.log(bv / rv)) if is_log else abs(bv - rv)
                        m_errs.append(e)
                        b_errs.append(be)
                        if e < be - 1e-9:
                            better += 1
                        elif e > be + 1e-9:
                            worse += 1
                if not errs:
                    rec[key] = {"n": 0, "n_truth": n_truth}
                    parts.append(f"{key}: 0/{n_truth}")
                    continue
                med, mn = statistics.median(errs), statistics.mean(errs)
                entry = {
                    "n": len(errs),
                    "n_truth": n_truth,
                    "median": med,
                    "mean": mn,
                    "matched_n": len(m_errs),
                    "matched_median": statistics.median(m_errs) if m_errs else None,
                    "matched_mean": statistics.mean(m_errs) if m_errs else None,
                    "base_matched_median": statistics.median(b_errs) if b_errs else None,
                    "base_matched_mean": statistics.mean(b_errs) if b_errs else None,
                    "better": better,
                    "worse": worse,
                }
                rec[key] = entry
                if is_log:
                    m_s = (
                        f" m={entry['matched_mean']:.3f}/{entry['base_matched_mean']:.3f}"
                        if (m_errs and len(errs) != len(m_errs)) or (m_errs and entry["n"] != n_truth)
                        else ""
                    )
                    parts.append(f"{key} {med:.3f}/{mn:.3f}[{len(errs)}/{n_truth}]({better}+/{worse}-){m_s}")
                else:
                    parts.append(f"{key} {med:.1f}/{mn:.1f}({better}+/{worse}-)")
            print(f"  {name:24s} (vs {baseline}): " + " | ".join(parts))
            out[name] = rec
        return out

    def _param_report(
        self,
        pid: int,
        preds: dict[str, list[float]],
        idxs: list[int],
        ref_keys: tuple[str, ...],
        *,
        use_log: bool = True,
    ) -> dict[str, dict]:
        truths = [D.value(self.truth(self.pairs[i]), pid) for i in idxs]
        refs = {rk: [preds[rk][i] for i in idxs] for rk in ref_keys}
        out: dict[str, dict] = {}
        for name, vals in preds.items():
            sub = [vals[i] for i in idxs]
            mads = [
                min(abs(v - t) / self.fold_scales(self.pairs[i].group)[pid], 10.0) for i, v, t in zip(idxs, sub, truths)
            ]
            beats = {
                rk: sum(1 for v, t, r in zip(sub, truths, rv) if abs(v - t) < abs(r - t) - 1e-12)
                for rk, rv in refs.items()
            }
            beats_s = " ".join(f">{rk} {c}/{len(idxs)}" for rk, c in beats.items())
            if use_log:
                logs = [abs(math.log(v / t)) for v, t in zip(sub, truths) if v > 0 and t > 0]
                s = summary(logs)
                print(
                    f"  {name:20s} |log| med {s['median']:.4f} (IQR {s['p25']:.4f}..{s['p75']:.4f}) "
                    f"mean {s['mean']:.4f} | MAD {statistics.mean(mads):.3f} | {beats_s}"
                )
                out[name] = {"log": s, "mad": statistics.mean(mads), "beats": beats}
            else:
                ae = [abs(v - t) for v, t in zip(sub, truths)]
                logs = [abs(math.log(v / t)) for v, t in zip(sub, truths) if v > 0 and t > 0]
                s_ae = summary(ae)
                print(
                    f"  {name:20s} MAE {s_ae['mean']:.5f} med {s_ae['median']:.5f} | "
                    f"|log|({len(logs)}) {statistics.median(logs) if logs else 0.0:.3f} | "
                    f"MAD {statistics.mean(mads):.3f} | {beats_s}"
                )
                out[name] = {
                    "ae": s_ae,
                    "log_median": statistics.median(logs) if logs else None,
                    "log_n": len(logs),
                    "mad": statistics.mean(mads),
                    "beats": beats,
                }
        return out

    def torque(self) -> None:
        print("\n## #516 peak torque p18 (rule TP and legacy TORQUE_FIT)")
        rows = self._tp_data()
        tp48, c48 = self._fold_tp("TP48")
        tp47, c47 = self._fold_tp("TP47")
        tp45, c45 = self._fold_tp("TP45")
        t48, _ = self._fold_tp("T48")
        t47, ct47 = self._fold_tp("T47")
        bases = self._clean_bases()
        nested = self._nested_sim_choices()
        preds: dict[str, list[float]] = {
            "TP held-out (48)": tp48,
            "TP held-out (47)": tp47,
            "TP held-out (45)": tp45,
            "TP shipped (in)": [D.torque_power_rule(p.car) for p in self.pairs],
            "T held-out (48)": t48,
            "T held-out (47)": t47,
            "T legacy (in)": [LEGACY_TORQUE_FIT[0] * p.car.peak_torque[0] ** LEGACY_TORQUE_FIT[1] for p in self.pairs],
            "host (H)": [],
            "host x mass (M)": [],
            "fleet shift (F)": [],
            "fleet pred (A)": [],
            "Forza derived": [],
            "pace": [],
        }
        for p, base in zip(self.pairs, bases):
            ctx = self.context(p)
            best_lim = nested[p.sid][0]
            cand = D.candidates(ctx, 18, {0: p.car.mass})
            preds["host (H)"].append(cand["H"])
            preds["host x mass (M)"].append(cand["M"])
            preds["fleet shift (F)"].append(self.f_values(ctx, 18, cand["H"])[best_lim])
            preds["fleet pred (A)"].append(cand["A"])
            preds["Forza derived"].append(S.derived_torque(p.car, S.accessor(base))[18])
            ft = S.forza_times(p.media, self.dbs)
            pair_obj = S.Pair(p.sid, p.media, p.order[0], self.truth(p), base, p.car, None, ft)
            preds["pace"].append(S.pace_torque(pair_obj, base).get(18, cand["H"]))

        b48 = self._ols_tp(rows)
        b47 = self._ols_tp([r for r in rows if D.value(self.truth(r[0]), 282) > 1.5])
        b45 = self._ols_tp([r for r in rows if r[0].sid not in (250, 252, 138)])
        print(
            f"full OLS 48: {tuple(round(x, 4) for x in b48)}; 47 (gears>1): {tuple(round(x, 4) for x in b47)}; "
            f"45 (cur): {tuple(round(x, 4) for x in b45)}; shipped {D.TORQUE_POWER_FIT}"
        )
        print(
            "fold range TP47: "
            + ", ".join(f"{min(c[j] for c in c47):.4f}..{max(c[j] for c in c47):.4f}" for j in range(3))
            + "; TP48: "
            + ", ".join(f"{min(c[j] for c in c48):.4f}..{max(c[j] for c in c48):.4f}" for j in range(3))
            + "; TP45: "
            + ", ".join(f"{min(c[j] for c in c45):.4f}..{max(c[j] for c in c45):.4f}" for j in range(3))
        )
        print("parameter error (all 48 pairs):")
        p48 = self._param_report(18, preds, list(range(len(self.pairs))), ("host (H)",))
        idx47 = [i for i, p in enumerate(self.pairs) if D.value(self.truth(p), 282) > 1.5]
        print(f"parameter error ({len(idx47)} multi-gear pairs, p282 > 1):")
        p47 = self._param_report(18, preds, idx47, ("host (H)",))
        print("handling_sim behaviour (48 pairs, varying p18 on zero-leakage nested base):")
        sim_keys = (
            "TP held-out (48)",
            "TP held-out (47)",
            "TP held-out (45)",
            "TP shipped (in)",
            "T held-out (48)",
            "T held-out (47)",
            "T legacy (in)",
            "host (H)",
            "host x mass (M)",
            "fleet shift (F)",
            "fleet pred (A)",
            "Forza derived",
            "pace",
        )
        sims = {k: self._sim_metrics_for(18, preds[k]) for k in sim_keys}
        beh = self._beh_compare(sims, "host (H)")
        self.out["torque"] = {
            "full_48": b48,
            "full_47": b47,
            "full_45": b45,
            "fold_tp48": [(min(c[j] for c in c48), max(c[j] for c in c48)) for j in range(3)],
            "fold_tp47": [(min(c[j] for c in c47), max(c[j] for c in c47)) for j in range(3)],
            "fold_tp45": [(min(c[j] for c in c45), max(c[j] for c in c45)) for j in range(3)],
            "fold_t47": [(min(c[j] for c in ct47), max(c[j] for c in ct47)) for j in range(2)],
            "params_48": p48,
            "params_47": p47,
            "sim": beh,
        }

    def p355(self) -> None:
        print("\n## #516 engine inertia p355 (rule R)")
        tp47 = self._fold_p18.get("TP47") or self._fold_tp("TP47")[0]
        nested = self._nested_sim_choices()
        preds: dict[str, list[float]] = {
            "R (fold TP47)": [],
            "host (H)": [],
            "engine medoid (nested)": [],
            "engine medoid (3h,10y)": [],
            "drive donor": [],
            "drive donor x p18": [],
            "host x mass (M)": [],
            "fleet shift (F)": [],
            "fleet pred (A)": [],
            "fleet median": [],
            "Forza inertia": [],
        }
        ratios_med = []
        for p, p18 in zip(self.pairs, tp47):
            ctx = self.context(p)
            best_lim, _, (_, fn, fyears) = nested[p.sid]
            rows = [r for r in ctx.model.rows if D.value(r["params"], 18) > 0]
            mr = statistics.median(D.value(r["params"], 355) / D.value(r["params"], 18) for r in rows)
            ratios_med.append(mr)
            # Explicit legacy 3h/10y neighbors (independent of handling_dsf.FEEL_DONOR_COUNT/FEEL_YEAR_WINDOW;
            # family hosts keep ctx.host, matching build()).
            eng_ship = (
                ctx.host
                if ctx.family
                else D.feel_donor(
                    dataclasses.replace(ctx, neighbors=self._feel_neighbors(ctx, p, frozenset(), 3, 10)),
                    D.FEEL_GROUPS["engine"],
                )
            )
            eng_nest = (
                ctx.host
                if ctx.family
                else D.feel_donor(
                    dataclasses.replace(ctx, neighbors=self._feel_neighbors(ctx, p, frozenset(), fn, fyears)),
                    D.FEEL_GROUPS["engine"],
                )
            )
            drv = ctx.drive_donor or ctx.host
            cand = D.candidates(ctx, 355, {0: p.car.mass, 18: p18})
            p18_d = D.value(drv["params"], 18)
            fi = S.forza_engine_inertia(p.media, self.dbs)
            preds["R (fold TP47)"].append(mr * p18)
            preds["host (H)"].append(cand["H"])
            preds["engine medoid (nested)"].append(D.value(eng_nest["params"], 355))
            preds["engine medoid (3h,10y)"].append(D.value(eng_ship["params"], 355))
            preds["drive donor"].append(D.value(drv["params"], 355))
            preds["drive donor x p18"].append(D.value(drv["params"], 355) * p18 / p18_d if p18_d > 0 else cand["H"])
            preds["host x mass (M)"].append(cand["M"])
            preds["fleet shift (F)"].append(self.f_values(ctx, 355, cand["H"])[best_lim])
            preds["fleet pred (A)"].append(cand["A"])
            preds["fleet median"].append(statistics.median(D.value(r["params"], 355) for r in rows))
            preds["Forza inertia"].append(fi * S.RPM / (S.IMPULSE * p.car.drive_radius) if fi else cand["H"])

        print(f"fold median p355/p18 ratio: {min(ratios_med):.6e}..{max(ratios_med):.6e}")
        print("parameter error (all 48 pairs):")
        p48 = self._param_report(
            355, preds, list(range(len(self.pairs))), ("host (H)", "engine medoid (nested)", "engine medoid (3h,10y)")
        )
        idx47 = [i for i, p in enumerate(self.pairs) if D.value(self.truth(p), 282) > 1.5]
        print(f"parameter error ({len(idx47)} multi-gear pairs):")
        p47 = self._param_report(355, preds, idx47, ("host (H)", "engine medoid (nested)", "engine medoid (3h,10y)"))
        print("handling_sim behaviour (48 pairs, varying p355 on zero-leakage nested base):")
        sims = {k: self._sim_metrics_for(355, vals) for k, vals in preds.items()}
        beh = self._beh_compare(sims, "engine medoid (nested)")
        self.out["p355"] = {
            "ratio_range": (min(ratios_med), max(ratios_med)),
            "params_48": p48,
            "params_47": p47,
            "sim": beh,
        }

    def p358(self) -> None:
        print("\n## #516 engine friction p358 (drivetrain donor x p18 ratio)")
        tp47 = self._fold_p18.get("TP47") or self._fold_tp("TP47")[0]
        nested = self._nested_sim_choices()
        preds: dict[str, list[float]] = {
            "engine fit (#462)": [],
            "donor x p18": [],
            "donor unscaled": [],
            "host (H)": [],
            "host x p18": [],
            "engine medoid (nested)": [],
            "engine medoid (3h,10y)": [],
            "medoid x p18": [],
            "R (fleet ratio)": [],
            "host x mass (M)": [],
            "fleet shift (F)": [],
            "fleet pred (A)": [],
            "fleet median": [],
        }
        bases = self._clean_bases()
        for p, p18, base in zip(self.pairs, tp47, bases):
            ctx = self.context(p)
            best_lim, _, (_, fn, fyears) = nested[p.sid]
            rows = [r for r in ctx.model.rows if D.value(r["params"], 18) > 0]
            mr = statistics.median(D.value(r["params"], 358) / D.value(r["params"], 18) for r in rows)
            # Explicit legacy 3h/10y neighbors (independent of handling_dsf.FEEL_DONOR_COUNT/FEEL_YEAR_WINDOW;
            # family hosts keep ctx.host, matching build()).
            eng_ship = (
                ctx.host
                if ctx.family
                else D.feel_donor(
                    dataclasses.replace(ctx, neighbors=self._feel_neighbors(ctx, p, frozenset(), 3, 10)),
                    D.FEEL_GROUPS["engine"],
                )
            )
            eng_nest = (
                ctx.host
                if ctx.family
                else D.feel_donor(
                    dataclasses.replace(ctx, neighbors=self._feel_neighbors(ctx, p, frozenset(), fn, fyears)),
                    D.FEEL_GROUPS["engine"],
                )
            )
            drv = ctx.drive_donor or ctx.host
            cand = D.candidates(ctx, 358, {0: p.car.mass, 18: p18})
            p18_d = D.value(drv["params"], 18)
            p18_h = D.value(ctx.host["params"], 18)
            p18_m = D.value(eng_nest["params"], 18)
            p358_fit = ctx.model.predict_p358(p18, p.car.redline, p.car.mass, D.value(base, 523), ctx.specs.power)
            preds["engine fit (#462)"].append(p358_fit if p358_fit is not None else cand["H"])
            preds["donor x p18"].append(D.value(drv["params"], 358) * p18 / p18_d if p18_d > 0 else cand["H"])
            preds["donor unscaled"].append(D.value(drv["params"], 358))
            preds["host (H)"].append(cand["H"])
            preds["host x p18"].append(cand["H"] * p18 / p18_h if p18_h > 0 else cand["H"])
            preds["engine medoid (nested)"].append(D.value(eng_nest["params"], 358))
            preds["engine medoid (3h,10y)"].append(D.value(eng_ship["params"], 358))
            preds["medoid x p18"].append(D.value(eng_nest["params"], 358) * p18 / p18_m if p18_m > 0 else cand["H"])
            preds["R (fleet ratio)"].append(mr * p18)
            preds["host x mass (M)"].append(cand["M"])
            preds["fleet shift (F)"].append(self.f_values(ctx, 358, cand["H"])[best_lim])
            preds["fleet pred (A)"].append(cand["A"])
            preds["fleet median"].append(statistics.median(D.value(r["params"], 358) for r in rows))

        print("parameter error (all 48 pairs):")
        p48 = self._param_report(
            358, preds, list(range(len(self.pairs))), ("host (H)", "engine medoid (nested)", "engine medoid (3h,10y)")
        )
        idx47 = [i for i, p in enumerate(self.pairs) if D.value(self.truth(p), 282) > 1.5]
        print(f"parameter error ({len(idx47)} multi-gear pairs):")
        p47 = self._param_report(358, preds, idx47, ("host (H)", "engine medoid (nested)", "engine medoid (3h,10y)"))
        print("handling_sim behaviour (48 pairs, varying p358 on zero-leakage nested base):")
        sims = {k: self._sim_metrics_for(358, vals) for k, vals in preds.items()}
        beh_med = self._beh_compare(sims, "engine medoid (nested)")
        print("engine fit (#462) matched head-to-head against each baseline:")
        h2h = {}
        for ref_name in (
            "donor x p18",
            "host (H)",
            "donor unscaled",
            "engine medoid (nested)",
            "engine medoid (3h,10y)",
            "host x p18",
            "fleet pred (A)",
            "fleet shift (F)",
            "R (fleet ratio)",
            "fleet median",
        ):
            h2h[ref_name] = self._beh_compare(
                {"engine fit (#462)": sims["engine fit (#462)"], ref_name: sims[ref_name]}, ref_name
            )["engine fit (#462)"]
        self.out["p358"] = {"params_48": p48, "params_47": p47, "sim_vs_medoid": beh_med, "head_to_head": h2h}

    def drag(self) -> None:
        print("\n## #516 aerodynamic drag p509 (rule M)")
        nested = self._nested_sim_choices()
        preds: dict[str, list[float]] = {
            "host x mass (M)": [],
            "host (H)": [],
            "3-host median (N3, fam)": [],
            "3-host median (N)": [],
            "fleet shift (F)": [],
            "fleet pred (A)": [],
            "fleet median": [],
            "Forza drag": [],
        }
        for p in self.pairs:
            ctx = self.context(p)
            best_lim = nested[p.sid][0]
            cand = D.candidates(ctx, 509, {0: p.car.mass})
            hv = cand["H"]
            nbs3 = self._feel_neighbors(ctx, p, frozenset(), 3, 10, keep_family=False)
            nbs3_fam = self._feel_neighbors(ctx, p, frozenset(), 3, 20, keep_family=True)
            preds["host x mass (M)"].append(cand.get("M", hv))
            preds["host (H)"].append(hv)
            preds["3-host median (N3, fam)"].append(
                statistics.median(D.value(nb["params"], 509) for nb in nbs3_fam) if len(nbs3_fam) >= 3 else hv
            )
            preds["3-host median (N)"].append(statistics.median(D.value(nb["params"], 509) for nb in nbs3))
            preds["fleet shift (F)"].append(self.f_values(ctx, 509, hv)[best_lim])
            preds["fleet pred (A)"].append(cand.get("A", hv))
            preds["fleet median"].append(statistics.median(D.value(r["params"], 509) for r in ctx.model.rows))
            preds["Forza drag"].append(p.car.drag * S.LBF_MPH2 / S.IMPULSE)

        print("parameter error (all 48 pairs):")
        p48 = self._param_report(509, preds, list(range(len(self.pairs))), ("host (H)",), use_log=False)
        print("handling_sim behaviour (48 pairs, varying p509 on zero-leakage nested base):")
        sims = {k: self._sim_metrics_for(509, vals) for k, vals in preds.items()}
        beh = self._beh_compare(sims, "host (H)")
        stalls = {}
        for name, sim_list in sims.items():
            stalls[name] = sum(
                1 for base, m in zip(self._clean_bases(), sim_list) if m["v60"] < 0.90 * S.accessor(base)(160)
            )
        print("pairs with v60 < 0.90 x p160:", stalls)
        self.out["drag"] = {"params_48": p48, "sim": beh, "stalls_90pct": stalls}

    def _build_zero_leakage_vo3d(
        self,
        idx: int,
        p: Pair,
        p18: float,
        boxes: list[tuple[float, float, float]],
        cog_res_all: list[float],
        excl: frozenset[int],
        *,
        f_lim: float,
        fn: int,
        fy: int | None,
        eff: dict[int, str],
        p355_r: str,
        p358_r: str,
        torque_curve_medoid: bool = True,
        drag_n: int = 1,
    ) -> dict[int, float]:
        """Assemble one VO3D using only data outside `excl | p.group` (zero leakage)."""
        hide = excl | p.group
        ctx = self.context(p, excl)
        scales = self.fold_scales(hide)
        nbs = self._feel_neighbors(ctx, p, excl, fn, fy)
        c2 = dataclasses.replace(ctx, neighbors=nbs, scales=scales)
        merged = dict(ctx.base)
        merged[0] = p.car.mass
        merged[42] = p.car.redline
        merged[160] = H.dsf_top_speed(p.car)
        merged[298] = p.car.steer_max_angle
        merged[360] = p.car.drive_radius
        merged[392] = p.car.wheelbase
        merged[516] = p.car.shift_time
        rels, reverse, p361 = H.dsf_gearbox(p.car)
        merged[361], merged[275], merged[282] = p361, reverse, float(len(rels))
        for i, r in enumerate(rels):
            merged[276 + i] = r
        for j, ipid in enumerate(INERTIA):
            ks = [D.value(self.truth(q), ipid) / boxes[k][j] for k, q in enumerate(self.pairs) if q.sid not in hide]
            merged[ipid] = statistics.median(ks) * boxes[idx][j]
        cog_off = statistics.median(r for k, r in enumerate(cog_res_all) if self.pairs[k].sid not in hide)
        cy = self.fleet[p.sid]["hub_y"] + p.car.cm_height - p.car.drive_radius + cog_off
        merged[30] = cy
        if 599 in ctx.base:
            merged[599] = cy
        w_fold = self.w_rows(hide)
        lo, hi = self.bounds(w_fold)
        fw = min(max(p.car.front_weight, lo), hi)
        merged[32] = self.fleet[p.sid]["axle_mid"] + (fw - 0.5) * p.car.wheelbase
        merged[18] = p18
        mr = p.car.mass / D.value(ctx.base, 0)
        for pid, rule in eff.items():
            hv = D.value(ctx.base, pid)
            if rule == "M" and hv > 0:
                merged[pid] = hv * mr
            elif rule == "F":
                log, beta = ctx.model.coefficients(pid)
                d = sum(bi * (xn - xh) for bi, xn, xh in zip(beta, ctx.specs.x(), ctx.host_specs.x()))
                merged[pid] = (
                    hv * math.exp(max(-f_lim, min(f_lim, d))) if (log and hv > 0) else (hv + d if not log else hv)
                )
            elif rule == "A":
                merged[pid] = ctx.model.predict(pid, ctx.specs)
            elif rule == "W" and pid in D.WEIGHT_BALANCE:
                a_, b_ = self.line(w_fold, pid)
                merged[pid] = a_ + b_ * fw
            else:
                merged[pid] = hv
        if fn > 1 and not ctx.family:
            for gname, gpids in D.FEEL_GROUPS.items():
                if gname == "torque_curve" and not torque_curve_medoid:
                    continue
                donor = D.feel_donor(c2, gpids)
                if donor["id"] != ctx.host["id"]:
                    for pid in gpids:
                        if pid != 298 and eff.get(pid, "H") == "H":
                            merged[pid] = D.value(donor["params"], pid)
            if drag_n >= 3 and eff.get(509, "H") == "H" and len(nbs) >= drag_n:
                merged[509] = statistics.median(D.value(nb["params"], 509) for nb in nbs[:drag_n])
        drv = ctx.drive_donor or ctx.host
        p18_d = D.value(drv["params"], 18)
        p18_h = D.value(ctx.host["params"], 18)
        if p355_r == "R":
            ratios = [
                D.value(r["params"], 355) / D.value(r["params"], 18)
                for r in ctx.model.rows
                if D.value(r["params"], 18) > 0
            ]
            merged[355] = statistics.median(ratios) * p18
        elif p355_r == "A":
            merged[355] = ctx.model.predict(355, ctx.specs)
        elif p355_r == "donor_x_p18" and p18_d > 0:
            merged[355] = D.value(drv["params"], 355) * p18 / p18_d
        elif p355_r == "H":
            merged[355] = D.value(ctx.base, 355)
        elif p355_r == "medoid":
            eng = ctx.host if ctx.family else D.feel_donor(c2, D.FEEL_GROUPS["engine"])
            merged[355] = D.value(eng["params"], 355)
        if p358_r == "engine_fit":
            pred358 = ctx.model.predict_p358(p18, p.car.redline, p.car.mass, D.value(merged, 523), ctx.specs.power)
            if pred358 is not None:
                merged[358] = pred358
        elif p358_r == "donor_x_p18" and p18_d > 0:
            merged[358] = D.value(drv["params"], 358) * p18 / p18_d
        elif p358_r == "host_x_p18" and p18_h > 0:
            merged[358] = D.value(ctx.host["params"], 358) * p18 / p18_h
        if ctx.drive_donor is not None and ctx.drive_donor["id"] != ctx.host["id"]:
            for pid in D.DRIVE_GROUP:
                merged[pid] = D.value(ctx.drive_donor["params"], pid)
        elif p.car.drive == "FWD":
            merged[371] = 1.0
        elif p.car.drive == "RWD":
            merged[371] = 0.0
        return merged

    def _nested_combined_choices(
        self, boxes: list[tuple[float, float, float]], cog_res_all: list[float]
    ) -> dict[int, dict]:
        """Strictly out-of-fold nested selection of EVERY combined-pipeline choice inside each
        outer fold o (using only the 47 inner pairs and fleets excluding o.group | p.group):
        F_LIMIT, feel-donor config (n, years), the 14 decoded non-set GROUPS table rules
        (with inner-fold handling_sim 60-100 check for p369 F vs A), and the p355 rule
        (both best-MAD over candidates and with the 10%-vs-H table gate)."""
        non_set_pids = (1, 2, 13, 40, 183, 184, 186, 345, 366, 367, 368, 369, 505, 509)
        p355_cands = ("R", "H", "medoid", "donor_x_p18", "A")
        cfg_by_name = {c[0]: c for c in FEEL_CONFIGS}
        tp_rows = self._tp_data()
        truth_sims = self._truth_sim()
        choices: dict[int, dict] = {}
        counts = {
            "f_limit": {},
            "feel": {},
            "p369_sim": {},
            "p355_best": {},
            "p355_gated": {},
            "rules": {pid: {} for pid in non_set_pids},
        }
        for o in self.pairs:
            lim_errs: dict[float, list[float]] = {lim: [] for lim in F_LIMITS}
            feel_errs: dict[str, list[float]] = {c[0]: [] for c in FEEL_CONFIGS}
            pid_errs: dict[int, dict[str, list[float]]] = {pid: {} for pid in non_set_pids}
            inner_data = []
            for p_idx, p in enumerate(self.pairs):
                if p.sid == o.sid or p.sid in o.group:
                    continue
                hide = o.group | p.group
                train_tp = [r for r in tp_rows if r[0].sid not in hide and D.value(self.truth(r[0]), 282) > 1.5]
                c_tp = self._ols_tp(train_tp)
                p18_in = math.exp(c_tp[0] + c_tp[1] * tp_rows[p_idx][1] + c_tp[2] * tp_rows[p_idx][2])
                ctx = self.context(p, o.group)
                scales = self.fold_scales(hide)
                truth = self.truth(p)
                mr = p.car.mass / D.value(ctx.base, 0)
                for pid in non_set_pids:
                    hv = D.value(ctx.base, pid)
                    pid_errs[pid].setdefault("H", []).append(self.err(pid, hv, truth, scales))
                    mv = hv * mr if hv > 0 else hv
                    pid_errs[pid].setdefault("M", []).append(self.err(pid, mv, truth, scales))
                    pid_errs[pid].setdefault("A", []).append(
                        self.err(pid, ctx.model.predict(pid, ctx.specs), truth, scales)
                    )
                    for lim, val in self.f_values(ctx, pid, hv).items():
                        e = self.err(pid, val, truth, scales)
                        pid_errs[pid].setdefault(f"F@{lim}", []).append(e)
                        if pid in (13, 369):
                            lim_errs[lim].append(e)
                    if pid in D.WEIGHT_BALANCE:
                        pid_errs[pid].setdefault("W", []).append(
                            self.err(pid, self.w_value(pid, p, o.group), truth, scales)
                        )
                for cname, fe in self.feel_errors(p, o.group, scales).items():
                    feel_errs[cname].append(fe)
                inner_data.append((p_idx, p, p18_in, ctx, scales, truth))

            best_lim = min(F_LIMITS, key=lambda lim: statistics.mean(lim_errs[lim]))
            counts["f_limit"][best_lim] = counts["f_limit"].get(best_lim, 0) + 1
            best_feel_name = min(feel_errs, key=lambda c: statistics.mean(feel_errs[c]))
            counts["feel"][best_feel_name] = counts["feel"].get(best_feel_name, 0) + 1
            _, fn, fy = cfg_by_name[best_feel_name]

            rules: dict[int, str] = {}
            for pid in non_set_pids:
                mh = statistics.mean(pid_errs[pid]["H"])
                cands = {
                    "M": statistics.mean(pid_errs[pid]["M"]),
                    "F": statistics.mean(pid_errs[pid][f"F@{best_lim}"]),
                    "A": statistics.mean(pid_errs[pid]["A"]),
                }
                if "W" in pid_errs[pid]:
                    cands["W"] = statistics.mean(pid_errs[pid]["W"])
                best_r = min(cands, key=cands.get)
                pick = best_r if (mh - cands[best_r] >= MARGIN[0] and mh - cands[best_r] >= MARGIN[1] * mh) else "H"
                rules[pid] = pick
                counts["rules"][pid][pick] = counts["rules"][pid].get(pick, 0) + 1

            p355_errs: dict[str, list[float]] = {k: [] for k in p355_cands}
            for _p_idx, p, p18_in, ctx, scales, truth in inner_data:
                rows = [r for r in ctx.model.rows if D.value(r["params"], 18) > 0]
                mr355 = statistics.median(D.value(r["params"], 355) / D.value(r["params"], 18) for r in rows)
                drv = ctx.drive_donor or ctx.host
                p18_d = D.value(drv["params"], 18)
                nbs = self._feel_neighbors(ctx, p, o.group, fn, fy)
                eng = (
                    ctx.host
                    if ctx.family
                    else D.feel_donor(dataclasses.replace(ctx, neighbors=nbs), D.FEEL_GROUPS["engine"])
                )
                vals355 = {
                    "R": mr355 * p18_in,
                    "H": D.value(ctx.base, 355),
                    "medoid": D.value(eng["params"], 355),
                    "donor_x_p18": D.value(drv["params"], 355) * p18_in / p18_d
                    if p18_d > 0
                    else D.value(ctx.base, 355),
                    "A": ctx.model.predict(355, ctx.specs),
                }
                for k, v in vals355.items():
                    p355_errs[k].append(self.err(355, v, truth, scales))
            p355_means = {k: statistics.mean(v) for k, v in p355_errs.items()}
            p355_best = min(p355_means, key=p355_means.get)
            p355_gated = (
                p355_best
                if (
                    p355_best != "H"
                    and p355_means["H"] - p355_means[p355_best] >= MARGIN[0]
                    and p355_means["H"] - p355_means[p355_best] >= MARGIN[1] * p355_means["H"]
                )
                else "H"
            )
            counts["p355_best"][p355_best] = counts["p355_best"].get(p355_best, 0) + 1
            counts["p355_gated"][p355_gated] = counts["p355_gated"].get(p355_gated, 0) + 1

            # Inner-fold handling_sim 60-100 check for p369 (F vs A) strictly on the 47 inner pairs.
            p369_pick = rules[369]
            if rules[369] in ("A", "F"):
                e_a, e_f = [], []
                for p_idx, p, p18_in, _ctx, _scales, _truth in inner_data:
                    rv = truth_sims[p_idx].get("60-100")
                    if rv is None or rv <= 0:
                        continue
                    v_a = self._build_zero_leakage_vo3d(
                        p_idx,
                        p,
                        p18_in,
                        boxes,
                        cog_res_all,
                        o.group,
                        f_lim=best_lim,
                        fn=fn,
                        fy=fy,
                        eff={**rules, 369: "A"},
                        p355_r=p355_best,
                        p358_r="donor_x_p18",
                    )
                    v_f = dict(v_a)
                    v_f[369] = self.f_values(_ctx, 369, D.value(_ctx.base, 369))[best_lim]
                    ma = S.metrics(S.accessor(v_a), only="60-100").get("60-100")
                    mf = S.metrics(S.accessor(v_f), only="60-100").get("60-100")
                    if ma and mf and ma > 0 and mf > 0:
                        e_a.append(abs(math.log(ma / rv)))
                        e_f.append(abs(math.log(mf / rv)))
                if e_a and e_f and statistics.mean(e_f) < statistics.mean(e_a):
                    p369_pick = "F"
                else:
                    p369_pick = "A"
            counts["p369_sim"][p369_pick] = counts["p369_sim"].get(p369_pick, 0) + 1
            choices[o.sid] = {
                "f_lim": best_lim,
                "feel": (best_feel_name, fn, fy),
                "rules": {**rules, 369: p369_pick},
                "p355_best": p355_best,
                "p355_gated": p355_gated,
            }
            self._ctx = {k: v for k, v in self._ctx.items() if k[1] in {q.group for q in self.pairs}}
        print(
            f"# truly nested outer-fold choices (48 folds): F_LIMIT {counts['f_limit']}; "
            f"feel {counts['feel']}; p369 (inner sim) {counts['p369_sim']}; "
            f"p355 best-MAD {counts['p355_best']}; p355 10%-gated {counts['p355_gated']}",
            file=sys.stderr,
        )
        self.out["nested_combined_choices"] = {
            "f_limit": {str(k): v for k, v in counts["f_limit"].items()},
            "feel": counts["feel"],
            "p369_sim": counts["p369_sim"],
            "p355_best": counts["p355_best"],
            "p355_gated": counts["p355_gated"],
            "rules": counts["rules"],
        }
        return choices

    def combined(self) -> None:
        """Strictly zero-leakage full-pipeline comparison across all 48 pairs:
        (1) truly nested out-of-fold selection (every rule/limit/donor/sim choice repeated
            inside each outer fold on the 47 inner pairs alone), reported separately from
        (2) descriptive fixed configurations (host baseline, previous shipped rules, and
            current shipped rules)."""
        print("\n## Combined zero-leakage full-pipeline check (#516, #517, #522)")
        tp47 = self._fold_p18.get("TP47") or self._fold_tp("TP47")[0]
        boxes = []
        for p in self.pairs:
            w, h, length = p.car.block
            m = p.car.mass
            boxes.append(
                (m * (h * h + length * length) / 12, m * (w * w + length * length) / 12, m * (w * w + h * h) / 12)
            )
        cog_res_all = [
            D.value(self.truth(p), 30) - (self.fleet[p.sid]["hub_y"] + p.car.cm_height - p.car.drive_radius)
            for p in self.pairs
        ]
        nested_choices = self._nested_combined_choices(boxes, cog_res_all)

        fixed_before = {1: "M", 2: "M", 13: "F", 345: "W", 366: "A", 367: "A", 368: "M", 369: "F", 505: "W", 509: "M"}
        fixed_after = {1: "A", 2: "A", 13: "F", 345: "W", 366: "A", 367: "A", 368: "M", 369: "F", 505: "W", 509: "H"}
        pipelines = [
            ("host (H, no feel/table)", lambda _p: (0.22, 1, None, {509: "H"}, "H", "host_x_p18", False, 1)),
            (
                "before #516/#522 (0.22, 3h/10y, M, R)",
                lambda _p: (0.22, 3, 10, fixed_before, "R", "donor_x_p18", False, 1),
            ),
            (
                "before #462 (0.5, 5h/20y, A, H, don358)",
                lambda _p: (0.5, 5, 20, fixed_after, "A", "donor_x_p18", False, 1),
            ),
            (
                "nested (strict OOF, p355 best-MAD)",
                lambda p: (
                    nested_choices[p.sid]["f_lim"],
                    nested_choices[p.sid]["feel"][1],
                    nested_choices[p.sid]["feel"][2],
                    nested_choices[p.sid]["rules"],
                    nested_choices[p.sid]["p355_best"],
                    "engine_fit",
                    True,
                    3,
                ),
            ),
            (
                "shipped (#462: fit358, curv_med, N3)",
                lambda _p: (0.5, 5, 20, fixed_after, "A", "engine_fit", True, 3),
            ),
        ]
        sims_by: dict[str, list[dict[str, float | None]]] = {}
        res_out: dict[str, dict] = {}
        for label, spec_fn in pipelines:
            per_car_mad: list[float] = []
            sims: list[dict[str, float | None]] = []
            stalls = 0
            for idx, (p, p18) in enumerate(zip(self.pairs, tp47)):
                f_lim, fn, fy, eff, p355_r, p358_r, tc_med, drag_n = spec_fn(p)
                merged = self._build_zero_leakage_vo3d(
                    idx,
                    p,
                    p18,
                    boxes,
                    cog_res_all,
                    frozenset(),
                    f_lim=f_lim,
                    fn=fn,
                    fy=fy,
                    eff=eff,
                    p355_r=p355_r,
                    p358_r=p358_r,
                    torque_curve_medoid=tc_med,
                    drag_n=drag_n,
                )
                scales = self.fold_scales(p.group)
                truth = self.truth(p)
                wsum = sum(weight(pid) * self.err(pid, D.value(merged, pid), truth, scales) for pid in self.pids)
                wtot = sum(weight(pid) for pid in self.pids)
                per_car_mad.append(wsum / wtot)
                m_sim = S.metrics(S.accessor(merged))
                sims.append(m_sim)
                if m_sim["v60"] < 0.90 * S.accessor(merged)(160):
                    stalls += 1
            sims_by[label] = sims
            res_out[label] = {"mad": summary(per_car_mad), "stalls_90pct": stalls}
            print(
                f"  {label:40s} weighted MAD ({len(self.pids)} pids): {fmt(summary(per_car_mad))}; v60<0.9*p160: {stalls}"
            )
        print("handling_sim behaviour vs before #462:")
        beh = self._beh_compare(sims_by, "before #462 (0.5, 5h/20y, A, H, don358)")
        for k, entry in res_out.items():
            entry["sim"] = beh[k]
        self.out["combined"] = res_out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--only",
        default="inertia,cog,weight,split,torque,p355,p358,drag,rules,combined",
        help="comma list: inertia,cog,weight,split,torque,p355,p358,drag,rules,combined",
    )
    parser.add_argument("--json", type=Path)
    parser.add_argument("--reuse", action="store_true", help="the folds of the last run (out/handling-heldout.pickle)")
    parser.add_argument("--pairs", type=int, help="only the first N pairs (a quick check of the script)")
    args = parser.parse_args(argv)
    gentle.set_idle()
    with jobpool.acquire("handling_heldout", 600 << 20, log=print):
        study = Study(args.reuse)
        if args.pairs:
            study.pairs = study.pairs[: args.pairs]
        print(
            f"# {len(study.pairs)} pairs, {len(study.fleet)} vanilla vehicles; groups: "
            + ", ".join(f"{p.sid}:{sorted(p.group)}" for p in study.pairs if len(p.group) > 1)
        )
        steps = {
            "inertia": study.inertia,
            "cog": study.cog,
            "weight": study.balance,
            "split": study.split,
            "torque": study.torque,
            "p355": study.p355,
            "p358": study.p358,
            "drag": study.drag,
            "rules": study.selection,
            "combined": study.combined,
        }
        for name in args.only.split(","):
            steps[name.strip()]()
    if args.json:
        args.json.write_text(json.dumps(study.out, indent=1, default=str))


if __name__ == "__main__":
    main()
