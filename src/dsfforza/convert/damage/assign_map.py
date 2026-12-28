"""Per-triangle panel assignments and cache keys for host fields."""

from __future__ import annotations

import itertools
from collections import Counter, defaultdict
from collections.abc import Mapping

import numpy as np

_FIELD_TOKENS = itertools.count(1)


def _field_token(f) -> int | tuple[str, int]:
    """Monotonic per-instance cache key for a HostField, immune to id() address reuse."""
    d = getattr(f, "__dict__", None)
    if d is None:
        return ("id", id(f))
    tok = d.get("_cache_token")
    if tok is None:
        tok = d["_cache_token"] = next(_FIELD_TOKENS)
    return tok


class _AssignMap(Mapping):
    """Compact per-subsection panel assignment map compatible with `dict[(sid, k), pair]`.

    Stores uniform subsections as `(pair, count)` and mixed subsections as `(int16 ids, pair_table)`,
    eliminating hundreds of thousands of per-triangle `(sid, k)` tuple keys and `dict.get` calls.
    """

    __slots__ = ("_arrays", "_extra", "_len", "_uniform", "box_votes")

    def __init__(self):
        self._uniform: dict[int, tuple[tuple, int]] = {}
        self._arrays: dict[int, tuple[np.ndarray, list[tuple]]] = {}
        self._extra: dict[tuple[int, int], tuple] = {}
        self.box_votes: dict[int, dict[tuple, np.ndarray]] = {}
        self._len: int | None = 0

    def set_sub_uniform(self, sid: int, pair: tuple, count: int) -> None:
        if count <= 0:
            return
        self._arrays.pop(sid, None)
        self._uniform[sid] = (pair, count)
        self._len = None

    def set_sub_array(self, sid: int, pair_ids: np.ndarray, pair_table: list[tuple]) -> None:
        if not len(pair_ids):
            return
        self._uniform.pop(sid, None)
        self._arrays[sid] = (pair_ids, pair_table)
        self._len = None

    def reassign_sub(self, sub, pair, counts: Counter) -> None:
        """Replace all previous votes, including individual slow-path entries."""
        sid, n = id(sub), len(sub.tri_array())
        previous = self.sub_pairs_ks(sid, n)
        if not previous:
            return
        # Preserve the original partition for mirror mounts, collision boxes
        # and final UPVH pivots. A tall static wing must not lift the hinge.
        self.box_votes[sid] = previous
        for old, indices in previous.items():
            counts[old] -= len(indices)
            if not counts[old]:
                del counts[old]
        if sid not in self._uniform and sid not in self._arrays:
            for k in range(n):
                self._extra.pop((sid, k), None)
        self.set_sub_uniform(sid, pair, n)
        counts[pair] += n

    def set_sub_labels(self, sid: int, labels: list[tuple], start: int, count: int) -> None:
        if count <= 0:
            return
        first = labels[start]
        all_same = True
        for i in range(start + 1, start + count):
            if labels[i] != first:
                all_same = False
                break
        if all_same:
            self.set_sub_uniform(sid, first, count)
            return
        pair_table: list[tuple] = []
        pmap: dict[tuple, int] = {}
        ids = np.empty(count, dtype=np.int16)
        for j in range(count):
            pr = labels[start + j]
            pid = pmap.get(pr)
            if pid is None:
                pid = len(pair_table)
                pmap[pr] = pid
                pair_table.append(pr)
            ids[j] = pid
        self.set_sub_array(sid, ids, pair_table)

    def __setitem__(self, key: tuple[int, int], pair: tuple) -> None:
        sid, k = key
        u = self._uniform.get(sid)
        if u is not None:
            if u[0] == pair and 0 <= k < u[1]:
                return
            arr = np.zeros(max(u[1], k + 1), dtype=np.int16)
            arr[u[1] :] = -1
            self._arrays[sid] = (arr, [u[0]])
            del self._uniform[sid]
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            if 0 <= k < len(ids):
                try:
                    pid = ptable.index(pair)
                except ValueError:
                    pid = len(ptable)
                    ptable.append(pair)
                ids[k] = pid
                self._len = None
                return
        self._extra[key] = pair
        self._len = None

    def get(self, key: tuple[int, int], default=None):
        sid, k = key
        u = self._uniform.get(sid)
        if u is not None:
            return u[0] if 0 <= k < u[1] else default
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            if 0 <= k < len(ids):
                pid = int(ids[k])
                return ptable[pid] if pid >= 0 else default
            return default
        return self._extra.get(key, default)

    def __getitem__(self, key: tuple[int, int]):
        val = self.get(key, _MISSING)
        if val is _MISSING:
            raise KeyError(key)
        return val

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, tuple) or len(key) != 2:
            return False
        return self.get(key, _MISSING) is not _MISSING

    def __len__(self) -> int:
        if self._len is None:
            total = sum(cnt for _, cnt in self._uniform.values()) + len(self._extra)
            for ids, _ in self._arrays.values():
                total += int((ids >= 0).sum())
            self._len = total
        return self._len

    def __iter__(self):
        for sid, (_, cnt) in self._uniform.items():
            for k in range(cnt):
                yield (sid, k)
        for sid, (ids, _) in self._arrays.items():
            for k in np.flatnonzero(ids >= 0).tolist():
                yield (sid, k)
        yield from self._extra

    def sub_pairs_ks(self, sid: int, n_t: int) -> dict[tuple, np.ndarray]:
        """Return `{pair: k_arr (int64)}` for subsection `sid` without per-triangle dict lookups."""
        u = self._uniform.get(sid)
        if u is not None:
            cnt = min(u[1], n_t)
            return {u[0]: np.arange(cnt, dtype=np.int64)} if cnt > 0 else {}
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            if len(ids) > n_t:
                ids = ids[:n_t]
            out: dict[tuple, np.ndarray] = {}
            for pid, pr in enumerate(ptable):
                ks = np.flatnonzero(ids == pid)
                if len(ks):
                    out[pr] = ks.astype(np.int64, copy=False)
            return out
        if not self._extra:
            return {}
        by_p: dict[tuple, list[int]] = defaultdict(list)
        extra_get = self._extra.get
        for k in range(n_t):
            pr = extra_get((sid, k))
            if pr is not None:
                by_p[pr].append(k)
        return {pr: np.asarray(ks, dtype=np.int64) for pr, ks in by_p.items()}

    def sub_pairs(self, sid: int) -> set[tuple]:
        u = self._uniform.get(sid)
        if u is not None:
            return {u[0]}
        a = self._arrays.get(sid)
        if a is not None:
            ids, ptable = a
            return {ptable[int(pid)] for pid in np.unique(ids).tolist() if pid >= 0}
        return {pr for (s, _), pr in self._extra.items() if s == sid}

    def subset(self, sub_owner: dict[int, int]) -> tuple[_AssignMap, dict[tuple, set]]:
        """Filter to subsections in `sub_owner` and build `members` in O(subsections)."""
        out = _AssignMap()
        members: dict[tuple, set] = defaultdict(set)
        for sid, val in self._uniform.items():
            owner = sub_owner.get(sid)
            if owner is not None:
                out._uniform[sid] = val
                members[val[0]].add(owner)
        for sid, val in self._arrays.items():
            owner = sub_owner.get(sid)
            if owner is not None:
                out._arrays[sid] = val
                ids, ptable = val
                for pid in np.unique(ids).tolist():
                    if pid >= 0:
                        members[ptable[pid]].add(owner)
        for (sid, k), pr in self._extra.items():
            owner = sub_owner.get(sid)
            if owner is not None:
                out._extra[(sid, k)] = pr
                members[pr].add(owner)
        out.box_votes = {sid: votes for sid, votes in self.box_votes.items() if sid in sub_owner}
        out._len = None
        return out, members

    def members_by_owner(self, sub_owner: dict[int, int]) -> dict[tuple, set]:
        members: dict[tuple, set] = defaultdict(set)
        for sid, (pr, _) in self._uniform.items():
            members[pr].add(sub_owner[sid])
        for sid, (ids, ptable) in self._arrays.items():
            owner = sub_owner[sid]
            for pid in np.unique(ids).tolist():
                if pid >= 0:
                    members[ptable[pid]].add(owner)
        for (sid, _), pr in self._extra.items():
            members[pr].add(sub_owner[sid])
        return members


_MISSING = object()
