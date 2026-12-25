"""Offline unit tests for `dsfforza.harness.dyno` and `dsfforza.game.xref` (issue #1069)."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dsfforza.game import xref
from dsfforza.harness import dyno


class DynoAndXrefTests(unittest.TestCase):
    def test_dyno_analyse_launch_fallback_uses_sliced_index(self) -> None:
        # 40 idle samples followed by 25 moving samples that jump straight past 5 m/s
        # so len(launch) < 3 triggers the fallback t[go - first] (first=40, go=40, len(t)=25).
        r = dyno.Run(car=300, run=1)
        for i in range(40):
            r.n.append(i * 60)
            r.v.append(0.0)
            r.pos.append((0.0, 0.0, 0.0))
            r.lateral.append(0.0)
        z = 0.0
        prev_v = 0.0
        for j in range(25):
            speed = 6.0 + j * 1.5
            r.n.append(40 * 60 + j)
            r.v.append(speed)
            if j > 0:
                z += 0.5 * (prev_v + speed) * 0.01
            r.pos.append((0.0, 0.0, z))
            r.lateral.append(0.0)
            prev_v = speed
        res = dyno.analyse(r)
        self.assertNotIn("error", res)
        self.assertAlmostEqual(res["period"], 0.01, places=6)
        self.assertAlmostEqual(res["top_at_s"], 24 * 0.01, places=6)

        # Also test non-zero pre-launch samples (first < go, first > 0) with fallback.
        r2 = dyno.Run(car=301, run=1)
        for i in range(10):
            r2.n.append(i * 60)
            r2.v.append(0.0)
            r2.pos.append((0.0, 0.0, 0.0))
            r2.lateral.append(0.0)
        # 3 creeping samples right before launch (first=10, go=13 -> go - first = 3)
        z = 0.0
        prev_v = 0.0
        for k in range(3):
            speed = 0.2 + 0.1 * k
            r2.n.append(600 + k)
            r2.v.append(speed)
            z += 0.5 * (prev_v + speed) * 0.01
            r2.pos.append((0.0, 0.0, z))
            r2.lateral.append(0.0)
            prev_v = speed
        for j in range(25):
            speed = 6.0 + j * 1.5
            r2.n.append(603 + j)
            r2.v.append(speed)
            z += 0.5 * (prev_v + speed) * 0.01
            r2.pos.append((0.0, 0.0, z))
            r2.lateral.append(0.0)
            prev_v = speed
        res2 = dyno.analyse(r2)
        self.assertNotIn("error", res2)
        # t0 must be t[go - first] = 3 * 0.01, so top_at_s is (27 - 3) * 0.01 = 0.24 s.
        self.assertAlmostEqual(res2["top_at_s"], 24 * 0.01, places=6)

    def test_dyno_load_labels_supports_spool_id_and_legacy_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m1 = Path(tmp) / "port_car.json"
            m1.write_text(
                json.dumps(
                    {
                        "cars": [
                            {"spool_id": 291, "name": "2010 Nissan 370Z", "host": 45},
                            {"id": 292, "car": "Legacy Car", "host": 12},
                        ]
                    }
                )
            )
            m2 = Path(tmp) / "list.json"
            m2.write_text(json.dumps([{"spool_id": 293, "name": "List Car", "host": 7}]))
            labels = dyno._load_labels([m1, m2])
            self.assertEqual(
                labels,
                {
                    291: "2010 Nissan 370Z on 45",
                    292: "Legacy Car on 12",
                    293: "List Car on 7",
                },
            )

    def test_xref_rebuild_is_reachable(self) -> None:
        with mock.patch.object(xref, "build") as build_mock:
            xref.main(["dsff xref", "rebuild"])
            build_mock.assert_called_once_with()

        with self.assertRaises(SystemExit):
            xref.main(["dsff xref", "disp"])

        out = io.StringIO()
        with (
            mock.patch.object(xref, "index", return_value={"disp": {0x130: [0x401000]}, "imm": {}, "flow": {}}),
            mock.patch.object(xref, "disasm", return_value=["00401000  90  nop "]),
            contextlib.redirect_stdout(out),
        ):
            xref.main(["dsff xref", "disp", "0x130"])
        self.assertIn("00401000", out.getvalue())


if __name__ == "__main__":
    unittest.main()
