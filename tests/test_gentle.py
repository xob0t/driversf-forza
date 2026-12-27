"""out/gentle (src/dsfforza/build/gentle.py): Idle priority for the process and every
process it starts, at most CORES jobs, and no CPU affinity (issue #325).

    uv run python tests/test_gentle.py      # or every test: uv run python -m tests
"""

from __future__ import annotations

import os
import subprocess
import sys

from dsfforza.build import gentle

# Run in a child (gentle.apply changes the process it runs in for good): apply, then report
# this process's priority class and affinity, and those of a child started Below Normal.
PROBE = r"""
import ctypes, os, subprocess, sys
from ctypes import wintypes
from dsfforza.build import gentle
k = ctypes.WinDLL("kernel32")
k.GetCurrentProcess.restype = wintypes.HANDLE
k.GetPriorityClass.argtypes = (wintypes.HANDLE,)
k.GetProcessAffinityMask.argtypes = (wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t))
def state():
    mine, system = ctypes.c_size_t(), ctypes.c_size_t()
    k.GetProcessAffinityMask(k.GetCurrentProcess(), ctypes.byref(mine), ctypes.byref(system))
    return k.GetPriorityClass(k.GetCurrentProcess()), mine.value == system.value
if sys.argv[1:] == ["child"]:
    k.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)  # a worker asks for Below Normal
    print(*state())
else:
    print(gentle.apply(), *state())
    out = subprocess.run([sys.executable, "-c", sys.argv[1], "child"], capture_output=True, text=True,
                         creationflags=0x4000)
    print(out.stdout.strip())
"""


def test_gentle_is_idle_for_the_children_and_pins_no_cpu():
    if os.name != "nt":
        return
    env = {**os.environ, "DSFFORZA_GENTLE": "1"}
    out = subprocess.run([sys.executable, "-c", PROBE, PROBE], capture_output=True, text=True, env=env, check=True)
    me, child = out.stdout.split("\n")[:2]
    assert me.split() == ["True", str(gentle.IDLE), "True"], out.stdout + out.stderr  # Idle, every CPU
    assert child.split() == [str(gentle.IDLE), "True"], out.stdout + out.stderr  # held at Idle, every CPU


# set_priority in a child (it changes the process for good), then its priority class.
SET_PRIORITY = r"""
import ctypes
from ctypes import wintypes
from dsfforza.build import gentle
k = ctypes.WinDLL("kernel32")
k.GetCurrentProcess.restype = wintypes.HANDLE
k.GetPriorityClass.argtypes = (wintypes.HANDLE,)
print(gentle.set_priority(gentle.BELOW_NORMAL), k.GetPriorityClass(k.GetCurrentProcess()))
"""


def test_set_priority_changes_the_class():
    if os.name != "nt":
        return
    env = {k: v for k, v in os.environ.items() if k != "DSFFORZA_GENTLE"}
    out = subprocess.run([sys.executable, "-c", SET_PRIORITY], capture_output=True, text=True, env=env, check=True)
    ok, priority = out.stdout.split()
    # Idle when this test itself runs in an Idle job (a gentle build), which holds its children.
    assert ok == "True" and int(priority) in (gentle.BELOW_NORMAL, gentle.IDLE), out.stdout + out.stderr


def test_gentle_caps_the_jobs():
    saved = os.environ.get("DSFFORZA_GENTLE")
    try:
        os.environ["DSFFORZA_GENTLE"] = "1"
        assert gentle.jobs(12) == gentle.CORES == 2 and gentle.creation_flags(0x4000) == (
            gentle.IDLE if os.name == "nt" else 0x4000
        )
        os.environ["DSFFORZA_GENTLE"] = "0"
        if not gentle.FLAG.exists() and not (gentle.main_checkout() / "out" / "gentle").exists():
            assert gentle.jobs(12) == 12 and gentle.creation_flags(0x4000) == 0x4000
    finally:
        if saved is None:
            os.environ.pop("DSFFORZA_GENTLE", None)
        else:
            os.environ["DSFFORZA_GENTLE"] = saved


def test_gui_assets_and_cockpit_survey_use_idle_priority():
    from pathlib import Path
    from types import SimpleNamespace
    from unittest import mock

    import numpy as np

    from dsfforza.convert import cockpit_survey
    from dsfforza.game import gui_assets

    # gui_assets workers and entrypoints call gentle.set_idle().
    with (
        mock.patch.object(gentle, "set_idle") as set_idle,
        mock.patch.object(gentle, "apply") as apply,
        mock.patch.object(gui_assets.jobs, "one_blas_thread"),
        mock.patch.object(gui_assets.backdrop, "one_blas_thread"),
        mock.patch.object(gui_assets.pipeline, "one_blas_thread"),
    ):
        gui_assets._init_backdrop_worker(Path("v.sp"), np.zeros((1, 1, 3)), np.zeros((1, 1), bool))
        gui_assets._start_render_process()
        assert set_idle.call_count == 2

        with mock.patch.object(gui_assets.pipeline, "_build", return_value={}):
            gui_assets.build(Path("m.json"), Path("out"))
        assert set_idle.call_count == 3 and apply.call_count == 1

        with mock.patch.object(gui_assets.cli, "vanilla_backdrop_with_coverage", side_effect=RuntimeError("stop")):
            try:
                gui_assets._cmd_backdrop(SimpleNamespace(gui=None, rebuild=False, jobs=1, cache_dir=None, out=None))
            except RuntimeError as exc:
                assert str(exc) == "stop"
        assert set_idle.call_count == 4 and apply.call_count == 2

    # cockpit_survey uses gentle.set_idle() (Windows Idle + POSIX nice 19).
    with mock.patch.object(gentle, "set_idle") as set_idle:
        cockpit_survey._idle_priority()
        set_idle.assert_called_once_with()
