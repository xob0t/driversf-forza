"""The player bootstrap (tools/game/lua/player/bootstrap.lua) against stubbed DriverNGHook
globals (lupa, Lua 5.1): it runs another mod's bootstrap that tools/install.ps1 kept as
dsfcars/chained-bootstrap.lua before its own register.lua, and survives that file failing.

    uv run python tests/test_bootstrap.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import itertools
from pathlib import Path

from lupa import lua51

REPO = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO / "tools" / "game" / "lua" / "player" / "bootstrap.lua"
TEST_BOOTSTRAP = REPO / "tools" / "game" / "lua" / "bootstrap.lua"  # run-test.ps1 -Probe
BS = chr(92)
CHAINED = f"dsfcars{BS}chained-bootstrap.lua"

# The shape of Felony Rework 2.3's Common/UserLuaScripts/bootstrap.lua (research/felony-rework.md).
FELONY = """
UserBootstrapper = {}
function UserBootstrapper.Init() table.insert(events, "felony Init") end
function UserBootstrapper.Launch()
  table.insert(events, "felony Launch")
  user_open("mo.lua")
  user_open("felonyrework.lua")
end
function UserBootstrapper.Shutdown() table.insert(events, "felony Shutdown") end
return UserBootstrapper
"""


def run(files: dict[str, str], bootstrap: Path = BOOTSTRAP, raising: str = "") -> tuple[list[str], list[str]]:
    """Init, Launch and Shutdown of the player bootstrap with these user files; returns
    (events, printed lines). A file's source runs when user_open loads it."""
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    printed: list[str] = []
    g.print = lambda *a: printed.append(" ".join(str(x) for x in a))
    lua.execute("events = {}")
    loader = lua.execute(
        "return function(src, name) local fn, err = loadstring(src, name) "
        "if not fn then return false, err end local ok, v = pcall(fn) "
        "if not ok then return false, v end return true, v end"
    )

    def user_open(name):
        name = str(name)
        lua.execute(f"table.insert(events, 'open {name.replace(BS, '/')}')")
        return loader(files[name], name) if name in files else (False, "missing")

    g.py_user_open = user_open
    # DriverNGHook's user_open is a Lua function that can raise (a script error); this one
    # raises for the file named `raising`.
    lua.execute(
        "user_open = function(name) if name == " + repr(raising) + " then error('script error in ' .. name, 0) end "
        "return py_user_open(name) end"
    )
    lua.execute(
        "collectgarbage = (function(gc) return function(what, ...) "
        "if what == 'stop' or what == 'restart' then table.insert(events, 'gc ' .. what) end "
        "return gc(what, ...) end end)(collectgarbage)"
    )
    g.py_exists = lambda name: str(name) in files
    lua.execute("user_fileExists = function(name) return py_exists(name) end")  # a Lua function, as DriverNGHook's
    ok, boot = loader(bootstrap.read_text(encoding="utf-8"), "bootstrap.lua")
    assert ok, boot
    boot.Init()
    boot.Launch()
    boot.Shutdown()
    events = [e for e in g.events.values() if not str(e).startswith("gc ")]
    if raising:
        lua.execute("caught_ok, caught = pcall(user_open, " + repr(raising) + ")")
        events.append(f"raised {g.caught_ok} {g.caught}")
        events += [e for e in list(g.events.values())[-2:] if str(e).startswith("gc ")]
    return events, printed


def test_a_chained_bootstrap_runs_first():
    events, printed = run(
        {CHAINED: FELONY, "felonyrework.lua": "", f"dsfcars{BS}register.lua": "table.insert(events, 'register')"}
    )
    assert events == [
        "open dsfcars/chained-bootstrap.lua",
        "felony Init",
        "felony Launch",
        "open mo.lua",  # not shipped with Felony Rework; its own bootstrap opens it anyway
        "open felonyrework.lua",
        "open dsfcars/register.lua",
        "register",
        "felony Shutdown",
    ], events
    assert not printed, printed


def test_without_a_chained_bootstrap_only_register_loads():
    events, _ = run({f"dsfcars{BS}register.lua": ""})
    assert events == ["open dsfcars/register.lua"], events


def test_a_failing_chained_bootstrap_does_not_stop_register():
    broken = "local B = {} function B.Launch() error('boom') end return B"
    events, printed = run({CHAINED: broken, f"dsfcars{BS}register.lua": "table.insert(events, 'register')"})
    assert events[-1] == "register", events
    assert any("chained-bootstrap.lua Launch failed" in line and "boom" in line for line in printed), printed
    events, printed = run({CHAINED: "return nil", f"dsfcars{BS}register.lua": ""})
    assert events == ["open dsfcars/chained-bootstrap.lua", "open dsfcars/register.lua"], events
    assert any("returned no bootstrapper" in line for line in printed), printed


def test_the_test_bootstrap_chains_too():
    events, _ = run({CHAINED: FELONY, "felonyrework.lua": ""}, TEST_BOOTSTRAP)
    assert events[:5] == [
        "open dsfcars/chained-bootstrap.lua",
        "felony Init",
        "felony Launch",
        "open mo.lua",
        "open felonyrework.lua",
    ], events
    assert "open dsfcars/register.lua" in events and events[-1] == "felony Shutdown", events
    assert "open dsfcars/docdump.lua" not in events, events


def test_a_chained_bootstrap_that_opens_register_lua_registers_once():
    """A player who added user_open("dsfcars\\\\register.lua") to the other mod's bootstrap
    (INSTALL.md): install.ps1 chains that file, and ours skips its call of register.lua."""
    # dsfforza: the folder's name before the rename to dsfcars, which such a line of an older
    # install names (that folder is gone once install.ps1 has moved it).
    for folder, bootstrap in itertools.product(("dsfcars", "dsfforza"), (BOOTSTRAP, TEST_BOOTSTRAP)):
        extra = 'user_open("felonyrework.lua")\n  user_open("' + folder + BS * 2 + 'register.lua")'
        chained = FELONY.replace('user_open("felonyrework.lua")', extra)
        files = {
            CHAINED: chained,
            "felonyrework.lua": "",
            f"dsfcars{BS}register.lua": "table.insert(events, 'register')",
        }
        events, printed = run(files, bootstrap)
        assert events.count("register") == 1, (folder, bootstrap.name, events)
        assert any("opens register.lua; skipped" in line for line in printed), printed


def test_the_collector_restarts_when_a_user_file_raises():
    """The GC wrapper around user_open restarts the collector and passes the error on."""
    for bootstrap in (BOOTSTRAP, TEST_BOOTSTRAP):
        events, _ = run({f"dsfcars{BS}register.lua": ""}, bootstrap, raising="bad.lua")
        assert events[-3:] == ["raised False script error in bad.lua", "gc stop", "gc restart"], (
            bootstrap.name,
            events,
        )


def test_nested_user_open_keeps_gc_stopped_until_outer_returns():
    """Inner user_open calls must not restart the Lua GC while the outer user_open is still running (#1085)."""
    for bootstrap in (BOOTSTRAP, TEST_BOOTSTRAP):
        lua = lua51.LuaRuntime(unpack_returned_tuples=True)
        g = lua.globals()
        g.print = lambda *_a: None
        lua.execute("log = {}")
        loader = lua.execute(
            "return function(src, name) local fn, err = loadstring(src, name) "
            "if not fn then return false, err end local ok, v = pcall(fn) "
            "if not ok then return false, v end return true, v end"
        )
        files = {
            f"dsfcars{BS}register.lua": (
                "table.insert(log, 'outer_start')\nuser_open('inner.lua')\ntable.insert(log, 'outer_after_inner')\n"
            ),
            "inner.lua": "table.insert(log, 'inner')\nreturn { ok = true }\n",
        }
        g.py_user_open = lambda name, _loader=loader, _files=files: (
            _loader(_files[str(name)], str(name)) if str(name) in _files else (False, "missing")
        )
        lua.execute("user_open = function(name) return py_user_open(name) end")
        lua.execute(
            "collectgarbage = (function(gc) return function(what, ...) "
            "if what == 'stop' or what == 'restart' then table.insert(log, 'gc_' .. what) end "
            "return gc(what, ...) end end)(collectgarbage)"
        )
        g.py_exists = lambda name, _files=files: str(name) in _files
        lua.execute("user_fileExists = function(name) return py_exists(name) end")
        ok, boot = loader(bootstrap.read_text(encoding="utf-8"), "bootstrap.lua")
        assert ok, boot
        boot.Launch()
        log = list(g.log.values())
        # Outer register.lua stops GC once before outer_start and restarts only after outer_after_inner.
        idx_start = log.index("outer_start")
        idx_after = log.index("outer_after_inner")
        assert log[idx_start - 1] == "gc_stop", (bootstrap.name, log)
        assert "gc_restart" not in log[idx_start : idx_after + 1], (bootstrap.name, log)
        assert log[idx_after + 1] == "gc_restart", (bootstrap.name, log)
