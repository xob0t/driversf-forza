"""Held-out validation of the fitted handling rules (issues #517, #518, #519, #520, #522;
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

    uv run python tools/re/handling_heldout.py [--only inertia,cog,weight,rules,feel,split] [--json out.json]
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
from dsfforza.build import host_select as HS

VARIANTS = ("civ", "cop", "taxi", "drift", "rally", "towtruck", "jackedup", "ambulance", "fast")
INERTIA = (15, 16, 17)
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
SHIPPED_FEEL = "3 hosts, 10 years"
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
        if self.reuse and cache.exists():
            outer_vals, outer_feel, inner = pickle.loads(cache.read_bytes())
        else:
            outer_vals, outer_feel, inner = self._folds(scope, t0)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(pickle.dumps((outer_vals, outer_feel, inner)))
        self._report(scope, outer_vals, outer_feel, inner)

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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--only", default="inertia,cog,weight,split,rules", help="comma list: inertia,cog,weight,split,rules"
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
            "rules": study.selection,
        }
        for name in args.only.split(","):
            steps[name.strip()]()
    if args.json:
        args.json.write_text(json.dumps(study.out, indent=1, default=str))


if __name__ == "__main__":
    main()
