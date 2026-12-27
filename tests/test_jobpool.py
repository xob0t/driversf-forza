"""The machine-wide job pool (src/dsfforza/build/jobpool.py): slots across processes, freed
when their process dies, capped by holds while a test run's game loads.

uv run python -m tests jobpool
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from dsfforza.build import jobpool


@contextlib.contextmanager
def _pool_directory():
    """Windows can keep slot and queue files locked briefly after a child exits."""
    tmp = tempfile.TemporaryDirectory()
    try:
        yield tmp.name
    finally:
        deadline = time.monotonic() + 5
        while True:
            try:
                tmp.cleanup()
                break
            except OSError as error:
                # Deleting a child can still be pending when rmtree removes its parent (WinError 145).
                retryable = isinstance(error, PermissionError) or error.errno == errno.ENOTEMPTY
                if os.name != "nt" or not retryable or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)


HOLDER = """
import sys, time
from pathlib import Path
from dsfforza.build import jobpool
slots = [jobpool.try_acquire("child", folder=Path(sys.argv[1]), total=int(sys.argv[2])) for _ in range(int(sys.argv[3]))]
print(sum(s is not None for s in slots), flush=True)
time.sleep(60)
"""


def _child(folder: Path, total: int, count: int) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(folder), str(total), str(count)], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout.readline().strip() == str(count)
    return proc


def test_slots_are_shared_and_freed_when_the_holder_dies():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        child = _child(folder, 4, 3)  # another process holds 3 of 4
        again = None
        try:
            mine = jobpool.try_acquire("me", folder=folder, total=4)
            assert mine is not None
            assert jobpool.try_acquire("me", folder=folder, total=4, queue=False) is None  # all 4 busy
            assert {s["label"] for s in jobpool.status(folder, 4)["busy"]} == {"child", "me"}
            mine.release()
            again = jobpool.try_acquire("me", folder=folder, total=4)
            assert again is not None
        finally:
            child.kill()
            child.wait()
        # The child's 3 slots went with it (Windows drops a dead process's locks soon after
        # it ends, "depending on available system resources": LockFileEx).
        more, deadline = [], time.monotonic() + 30
        while len(more) < 3 and time.monotonic() < deadline:
            slot = jobpool.try_acquire("me", folder=folder, total=4)
            if slot is None:
                time.sleep(0.1)
            else:
                more.append(slot)
        assert len(more) == 3
        for s in [again, *more]:
            s.release()
        assert jobpool.held() == 0


WAITER = """
import sys
from pathlib import Path
from dsfforza.build import jobpool
print("waiting", flush=True)
slot = jobpool.acquire("waiter", folder=Path(sys.argv[1]), total=1, poll=0.05)
print("got it", flush=True)
sys.stdin.readline()
"""


def test_a_freed_slot_goes_to_who_waited_longest():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        mine = jobpool.try_acquire("me", folder=folder, total=1)
        waiter = subprocess.Popen(
            [sys.executable, "-c", WAITER, str(folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        try:
            assert waiter.stdout.readline().strip() == "waiting"
            deadline = time.monotonic() + 30
            while not list((folder / "queue").glob("*.lock")) and time.monotonic() < deadline:
                time.sleep(0.05)
            mine.release()
            assert jobpool.try_acquire("me", folder=folder, total=1) is None  # the waiter is first
            assert waiter.stdout.readline().strip() == "got it"
            assert jobpool.try_acquire("me", folder=folder, total=1) is None  # it holds the slot
        finally:
            waiter.stdin.close()
            waiter.wait()
        jobpool.leave_queue()


GB = jobpool.GB


def _proc(pid: int, private_ws: int, parent: int = 0, name: str = "python.exe", created: int = 0, ws: int = 0):
    return jobpool.Proc(pid, parent, name, (ws, 0, 0, 0, private_ws), created)


@contextlib.contextmanager
def _ram_check():
    """The RAM budget on (the test run turns it off for its own builds: tests/__main__.py),
    with the default SPARE whatever the owner set."""
    saved = {name: os.environ.pop(name, None) for name in (jobpool.RAM_ENV, jobpool.SPARE_ENV)}
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is not None:
                os.environ[name] = value


def test_every_slot_waits_for_ram_the_first_of_a_process_too():
    with _ram_check(), _pool_directory() as tmp:
        kw = {"folder": Path(tmp), "total": 4, "vm_holds": [], "procs": dict}
        other = _child(Path(tmp), 4, 1)  # another process's job runs (it reserves nothing)
        try:
            assert jobpool.held() == 0  # this process holds none: no exception for it (#613)
            # 4 GB available less 3 GB spare: 1 GB for jobs.
            assert jobpool.try_acquire("a", ram=2 * GB, free=lambda: 4 * GB, queue=False, **kw) is None
            first = jobpool.try_acquire("a", ram=2 * GB, free=lambda: 6 * GB, **kw)
            assert first is not None
            # The first job reserves its 2 GB before it uses any: 6 - 2 - 3 = 1 GB left.
            assert jobpool.try_acquire("b", ram=2 * GB, free=lambda: 6 * GB, queue=False, **kw) is None
            second = jobpool.try_acquire("b", ram=1 * GB, free=lambda: 6 * GB, **kw)
            assert second is not None
            first.release()
            second.release()
        finally:
            other.kill()
            other.wait()


def test_one_job_goes_ahead_when_nothing_runs_and_no_vm_is_held():
    """#654: on an 8 GB PC SPARE and a conversion worker's peak never fit in the available
    RAM. With no slot busy nothing of the pool's will free any, so one job goes ahead; the
    next waits for it, and a RAM hold or an earlier waiter keeps the budget as it was."""
    with _ram_check(), _pool_directory() as tmp:
        folder = Path(tmp)
        free_low = lambda: int(3.5 * GB)  # noqa: E731
        kw = {"folder": folder, "total": 4, "procs": dict, "queue": False, "free": free_low}
        # 3.5 GB available, 3 spare: 0.5 GB for a WORKER_RAM worker. Nothing busy: granted, and said so.
        why: dict = {}
        first = jobpool.try_acquire("car1", ram=jobpool_worker_ram(), vm_holds=[], why=why, **kw)
        assert first is not None and why["reason"] == "over" and why["need"] == jobpool_worker_ram()
        assert "one job at a time" in jobpool.wait_text(why)
        # A slot busy: the next one waits, for the RAM.
        assert jobpool.try_acquire("car2", ram=jobpool_worker_ram(), vm_holds=[], why=why, **kw) is None
        assert why["reason"] == "ram" and jobpool.wait_text(why).startswith(
            f"waiting for RAM: needs {jobpool_worker_ram() / GB:.1f} GB"
        )
        first.release()
        # A held test VM: no exception, the job waits for its series to end.
        hold = [{"vmx": "a", "vm_pid": 99}]
        assert jobpool.try_acquire("car2", ram=jobpool_worker_ram(), vm_holds=hold, why=why, **kw) is None
        assert why["reason"] == "ram" and why["vms"] == jobpool.VM_RAM
        held = _hold(folder, cpus=0, vmx="C:/VMs/a/a.vmx")  # the same, read from holds\ (the default)
        assert (
            jobpool.try_acquire(
                "car2", ram=jobpool_worker_ram(), procs=dict, folder=folder, total=4, queue=False, free=free_low
            )
            is None
        )
        held.unlink()
        # An earlier waiter: the exception is its, not this later job's.
        (folder / "queue").mkdir(exist_ok=True)
        waiter = subprocess.Popen([sys.executable, "-c", TICKET, str(folder)], stdout=subprocess.PIPE, text=True)
        try:
            assert waiter.stdout.readline().strip() == "queued"
            assert jobpool.try_acquire("car2", ram=jobpool_worker_ram(), vm_holds=[], why=why, **kw) is None
            assert why["reason"] == "ram" and why["waiting"] == 1
        finally:
            waiter.kill()
            waiter.wait()
        # It is gone (Windows drops its lock soon after): this one goes ahead again.
        again, deadline = None, time.monotonic() + 30
        while again is None and time.monotonic() < deadline:
            again = jobpool.try_acquire("car2", ram=jobpool_worker_ram(), vm_holds=[], why=why, **kw)
            time.sleep(0.05 if again is None else 0)
        assert again is not None and why["reason"] == "over"
        again.release()
        # A job that fits isn't "over".
        small = jobpool.try_acquire("small", ram=GB // 4, vm_holds=[], why=why, **kw)
        assert small is not None and not why
        small.release()


def test_a_slot_past_a_shrunk_pool_still_counts():
    """out/gentle shrinks size() while a job holds a slot past the new size: that slot is
    still busy and still reserves its RAM, so the next job neither goes ahead past the budget
    (#654's exception is for nothing busy) nor takes a slot the held ones already fill."""
    with _ram_check(), _pool_directory() as tmp:
        folder = Path(tmp)
        kw = {"folder": folder, "procs": dict, "vm_holds": []}
        slots = [jobpool.try_acquire(f"car{i}", ram=3 * GB, total=3, free=lambda: 100 * GB, **kw) for i in range(3)]
        assert all(slots) and slots[2].path.name == "slot-02.lock"
        slots[0].release()
        slots[1].release()
        # The pool is 2 now; slot-02's job still runs: 4 GB available - 3 GB it may still take - 3 spare.
        why: dict = {}
        assert jobpool.try_acquire("next", ram=3 * GB, total=2, free=lambda: 4 * GB, queue=False, why=why, **kw) is None
        assert why["reason"] == "ram" and why["growing"] == 3 * GB
        assert [s["slot"] for s in jobpool.status(folder, 2)["busy"]] == [2]
        # Without the RAM check, two busy of a pool of 2: no slot either.
        slots[0] = jobpool.try_acquire("again", total=3, **kw)
        assert slots[0] is not None and slots[0].path.name == "slot-00.lock"
        assert jobpool.try_acquire("next", total=2, queue=False, why=why, **kw) is None
        assert why["reason"] == "slots" and why["busy"] == 2
        slots[0].release()
        slots[2].release()


def test_acquire_says_why_it_waits():
    with _ram_check(), _pool_directory() as tmp:
        folder = Path(tmp)
        other = _child(folder, 1, 1)  # the pool's one slot is another process's
        said: list[str] = []
        try:
            assert jobpool.try_acquire("x", folder=folder, total=1, queue=False, why=(why := {})) is None
            assert why["reason"] == "slots" and jobpool.wait_text(why) == "waiting for a slot: 1 of 1 busy"
            # acquire() logs it once, then gets the slot when the other process ends.
            import threading

            threading.Timer(1.0, other.kill).start()
            slot = jobpool.acquire("x", folder=folder, total=1, log=said.append, poll=0.1)
            assert slot is not None
            slot.release()
        finally:
            other.kill()
            other.wait()
            jobpool.leave_queue()
        assert said == ["job pool: x: waiting for a slot: 1 of 1 busy (uv run dsff jobpool status)"]


def test_a_build_says_why_its_cars_wait_once_per_kind():
    """port_batch.run_workers' report (#654): the display gets the figures as they move, the
    log one line per kind, and a car that starts within the budget clears it."""
    from dsfforza.build import port_batch

    logged, events = [], []

    def progress(_event, **data):
        events.append(data["text"])

    room = {"available": 4 * GB, "growing": 0, "vms": 0, "spare": 3 * GB, "headroom": GB}
    said = port_batch.say_pool_wait(jobpool._why("ram", room, 3 * GB, 0, 0), {}, logged.append, progress)
    room["available"] = 5 * GB
    said = port_batch.say_pool_wait(jobpool._why("ram", room, 3 * GB, 0, 0), said, logged.append, progress)
    said = port_batch.say_pool_wait(jobpool._why("over", room, 3 * GB, 0, 0), said, logged.append, progress)
    said = port_batch.say_pool_wait({}, said, logged.append, progress)
    port_batch.say_pool_wait({}, said, logged.append, progress)
    assert len(logged) == 2 and logged[0].startswith("  job pool: waiting for RAM: needs 3.0 GB")
    over = "RAM low (5.0 GB available - 3.0 GB spare); one job at a time, needs 3.0 GB"
    assert logged[1] == f"  job pool: {over} (uv run dsff jobpool status)"
    assert (
        len(events) == 4
        and events[0].startswith("waiting for RAM: needs 3.0 GB; 4.0 GB available")
        and events[-1] is None
    )


def jobpool_worker_ram() -> int:
    from dsfforza.build import port_batch

    return port_batch.WORKER_RAM


def test_a_slot_counts_what_its_job_holds_once():
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder, me = Path(tmp), os.getpid()
        slot = jobpool.try_acquire(
            "a", ram=4 * GB, free=lambda: 10 * GB, folder=folder, total=4, vm_holds=[], procs=dict
        )
        infos = jobpool._slot_infos(folder, 4)
        # The job holds 3 of its 4 GB, which the host's 7 GB available already leave out.
        room = jobpool.budget(infos, 7 * GB, {me: _proc(me, 3 * GB)}, vm_holds=[], keep=3 * GB)
        assert room["growing"] == 1 * GB and room["headroom"] == 3 * GB
        # Past its reservation it adds nothing more.
        room = jobpool.budget(infos, 5 * GB, {me: _proc(me, 5 * GB)}, vm_holds=[], keep=3 * GB)
        assert room["growing"] == 0 and room["headroom"] == 2 * GB
        slot.release()


def test_growth_between_the_two_samples_is_not_credited_twice():
    """A job that grows between the reads of the processes and of the available RAM: its
    memory is out of the available RAM or still in its slot's reservation, at least once."""
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder, me = Path(tmp), os.getpid()
        kw = {"folder": folder, "total": 4, "vm_holds": [], "queue": False}
        job = jobpool.try_acquire("job", ram=4 * GB, free=lambda: 10 * GB, procs=dict, **kw)
        assert job is not None
        grown = []  # the job takes its 4 GB right after the first of the two reads

        def free():
            avail = 5 * GB if grown else 9 * GB
            grown.append(1)
            return avail

        def procs():
            table = {me: _proc(me, 4 * GB if grown else 0)}
            grown.append(1)
            return table

        # 9 GB, the job holding nothing yet, or 5 GB, the job holding its 4: 2 GB either way, but
        # 9 GB with the job holding 4 would credit its 4 GB twice (6 GB).
        assert jobpool.try_acquire("next", ram=4 * GB, free=free, procs=procs, **kw) is None
        assert jobpool.vm_gate("none.json", folder, free=free, procs=procs)["ok"]  # no hold: nothing to check
        job.release()


def test_attach_keeps_the_reservation_readable():
    """Slot.attach rewrites the slot text under pool.lock, which grants read it under."""
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        kw = {"folder": folder, "total": 4, "vm_holds": [], "procs": dict, "free": lambda: 10 * GB}
        slot = jobpool.try_acquire("car", ram=2 * GB, child=True, **kw)
        with jobpool._pool_lock(folder):
            # While another process holds pool.lock (counting slots), attach waits for it.
            import threading

            done = threading.Event()
            threading.Thread(target=lambda: (slot.attach(7), done.set()), daemon=True).start()
            assert not done.wait(0.5)
            assert jobpool._slot_infos(folder, 4)[0]["mem_pid"] is None
        assert done.wait(30)
        info = jobpool._slot_infos(folder, 4)[0]
        assert info["mem_pid"] == 7 and info["ram"] == 2 * GB
        # A holder that keeps pool.lock past the timeout: attach doesn't write without it, and
        # the slot keeps counting what it counted (#619).
        with jobpool._pool_lock(folder):
            assert slot.attach(9, timeout=0.2) is False
        assert jobpool._slot_infos(folder, 4)[0]["mem_pid"] == 7
        slot.attach(123456)  # longer and shorter texts both read back whole
        slot.attach(8)
        assert json.loads(slot.path.read_text(encoding="utf-8"))["mem_pid"] == 8
        # The readers fail closed the same way: past the lock's timeout a RAM-checked grant gets
        # no slot and the VM gate says not ok; a grant without a RAM check still goes on.
        with jobpool._pool_lock(folder):
            assert jobpool.try_acquire("car", ram=GB, queue=False, lock_timeout=0.2, **kw) is None
            gate = jobpool.vm_gate("x.json", folder, free=kw["free"], procs=dict, lock_timeout=0.2)
            assert not gate["ok"] and gate["locked"] is False
            plain = jobpool.try_acquire("tool", queue=False, lock_timeout=0.2, **kw)
            assert plain is not None
        plain.release()
        slot.release()


def test_a_child_job_reserves_all_until_attached_then_counts_its_process_tree():
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder, me = Path(tmp), os.getpid()
        kw = {"folder": folder, "total": 4, "vm_holds": [], "procs": dict, "free": lambda: 10 * GB}
        slot = jobpool.try_acquire("car", ram=2 * GB, child=True, **kw)
        assert jobpool._slot_infos(folder, 4)[0]["mem_pid"] is None
        # The build process is large: none of it counts for its child's slot.
        assert (
            jobpool.budget(jobpool._slot_infos(folder, 4), 10 * GB, {me: _proc(me, 5 * GB)}, [], 0)["growing"] == 2 * GB
        )
        slot.attach(900)
        info = jobpool._slot_infos(folder, 4)[0]
        assert info["mem_pid"] == 900 and info["label"] == "car" and info["ram"] == 2 * GB
        # 900 is a venv launcher whose interpreter, 901, holds the memory. 902 is older than 900:
        # an earlier process of that pid started it, so it isn't counted.
        procs = {
            900: _proc(900, 10 << 20, parent=me, created=100),
            901: _proc(901, int(1.5 * GB), parent=900, created=101),
            902: _proc(902, 1 * GB, parent=900, created=50),
        }
        assert jobpool.tree_private_ws(procs, 900) == int(1.5 * GB) + (10 << 20)
        assert jobpool.budget([info], 10 * GB, procs, [], 0)["growing"] == 2 * GB - int(1.5 * GB) - (10 << 20)
        slot.release()


def test_a_ram_hold_reserves_what_its_vm_still_needs():
    vmx, mks, idle = int(7.2 * GB), int(0.5 * GB), int(5.5 * GB)
    procs = {
        1: _proc(1, 0, name="vmware-vmx.exe", ws=vmx),
        2: _proc(2, 0, parent=1, name="mksSandbox.exe", ws=mks),
        3: _proc(3, 0, name="vmware-vmx.exe", ws=idle),  # another VM, up and idle, no hold: just used RAM
    }
    off = jobpool.budget([], 20 * GB, procs, vm_holds=[{"vmx": "a", "vm_pid": 99}], keep=3 * GB)
    assert off["vms"] == jobpool.VM_RAM and off["headroom"] == 20 * GB - jobpool.VM_RAM - 3 * GB
    in_game = jobpool.budget([], 13 * GB, procs, vm_holds=[{"vmx": "a", "vm_pid": 1}], keep=3 * GB)
    assert in_game["vms"] == jobpool.VM_RAM - vmx - mks  # not counted twice: it holds most of it
    up = jobpool.budget([], 13 * GB, procs, vm_holds=[{"vmx": "b", "vm_pid": 3}], keep=3 * GB)
    assert up["vms"] == jobpool.VM_RAM - idle  # an idle VM that is up: the rest of its need
    assert jobpool.budget([], 13 * GB, procs, vm_holds=[], keep=3 * GB)["vms"] == 0  # nobody holds: nothing


def test_vm_pid_from_vmware_log():
    with tempfile.TemporaryDirectory() as tmp:
        vmx = Path(tmp) / "t.vmx"
        (Path(tmp) / "vmware.log").write_text(
            '2026-11-14T06:24:55.221Z -INFO vmware-vmx.exe 7712 [ws@4413 threadName="vmx"] Log for VMware '
            "Workstation pid=7712 version=26.0.1 build=25688693 option=Release\n",
            encoding="utf-8",
        )
        import datetime

        epoch = datetime.datetime(1601, 1, 1, tzinfo=datetime.UTC)
        at = datetime.datetime(2026, 11, 14, 6, 24, 50, tzinfo=datetime.UTC)
        created = int((at - epoch).total_seconds() * 10_000_000)
        assert jobpool.vm_pid(str(vmx), {7712: _proc(7712, 0, name="vmware-vmx.exe", created=created)}) == 7712
        # The VM is off and the pid is another process now, or a vmx started much later.
        assert jobpool.vm_pid(str(vmx), {7712: _proc(7712, 0, name="chrome.exe", created=created)}) is None
        late = created + 3600 * 10_000_000
        assert jobpool.vm_pid(str(vmx), {7712: _proc(7712, 0, name="vmware-vmx.exe", created=late)}) is None
        assert jobpool.vm_pid(str(Path(tmp) / "none" / "x.vmx"), {}) is None


def test_vm_gate_waits_for_running_jobs_and_earlier_holds():
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        first = _hold(folder, cpus=0, vmx="C:/VMs/a/a.vmx", since=time.time() - 5)
        second = _hold(folder, cpus=0, vmx="C:/VMs/b/b.vmx")
        assert jobpool.capacity(folder, 4) == 4  # a RAM hold reserves no CPU
        assert [h["file"] for h in jobpool.ram_holds(folder)] == [first.name, second.name]
        # 14 GB available less 3 spare: the first VM's 7.7 GB fits, both don't.
        gate = jobpool.vm_gate(first.name, folder, free=lambda: 14 * GB, procs=dict)
        assert gate["ok"] and gate["need"] == jobpool.VM_RAM
        assert not jobpool.vm_gate(second.name, folder, free=lambda: 14 * GB, procs=dict)["ok"]
        assert jobpool.vm_gate(second.name, folder, free=lambda: 19 * GB, procs=dict)["ok"]
        # While they hold, no job is granted against them.
        kw = {"folder": folder, "total": 4, "procs": dict, "queue": False}
        assert jobpool.try_acquire("job", ram=2 * GB, free=lambda: 19 * GB, **kw) is None
        slot = jobpool.try_acquire("job", ram=2 * GB, free=lambda: 21 * GB, **kw)
        assert slot is not None
        # A running job's growth comes before the VM: 14 GB now waits for the 2 GB it may take.
        first.unlink()
        second_gate = jobpool.vm_gate(second.name, folder, free=lambda: 12 * GB, procs=dict)
        assert not second_gate["ok"] and second_gate["growing"] == 2 * GB
        slot.release()
        assert jobpool.vm_gate(second.name, folder, free=lambda: 12 * GB, procs=dict)["ok"]


def test_vm_gate_checks_a_hold_an_earlier_one_of_the_same_vm_shadows():
    """A series that ended and left its hold (its PowerShell session still alive): the next
    series' hold of that VM is still checked, its need counted once."""
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        _hold(folder, cpus=0, vmx="C:/VMs/a/a.vmx", since=time.time() - 60)
        mine = _hold(folder, cpus=0, vmx="C:/VMs/A/a.vmx")
        assert [h["file"] for h in jobpool.ram_holds(folder)] != [mine.name]  # shadowed in the budget
        gate = jobpool.vm_gate(mine.name, folder, free=lambda: 9 * GB, procs=dict)
        assert not gate["ok"] and gate["need"] == jobpool.VM_RAM and gate["vms"] == 0
        assert jobpool.vm_gate(mine.name, folder, free=lambda: 11 * GB, procs=dict)["ok"]


def test_concurrent_jobs_keep_the_floor():
    """Jobs of three sizes ask, start, grow to their peaks and end, with the owner's 8 GB
    used and a series holding a VM that is off: the host's available RAM stays above SPARE
    plus the VM's need throughout. When the VM is up and in game, above SPARE."""
    with _ram_check(), tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        holding: dict[int, int] = {}  # fake pid -> bytes it holds now
        vm = {"ws": 0}
        hold = {"vmx": "a", "vm_pid": 5}

        def avail():
            return 32 * GB - 8 * GB - sum(holding.values()) - vm["ws"]

        def procs():
            table = {pid: _proc(pid, held) for pid, held in holding.items()}
            if vm["ws"]:
                table[5] = _proc(5, 0, name="vmware-vmx.exe", ws=vm["ws"])
            return table

        running, granted, refused = [], 0, 0
        for step in range(90):
            if step == 45:  # the VM powers on and the game renders: it holds its whole need
                vm["ws"] = jobpool.VM_RAM
            ram = (4 * GB, int(1.9 * GB), int(2.6 * GB))[step % 3]
            kw = {"free": avail, "procs": procs, "folder": folder, "total": 16, "vm_holds": [hold], "child": True}
            slot = jobpool.try_acquire(f"job{step}", ram, queue=False, **kw)
            if slot is None:
                refused += 1
            else:
                granted += 1
                pid = 1000 + step
                slot.attach(pid)
                holding[pid] = 0
                running.append((slot, pid, ram))
            holding.update({pid: peak for _, pid, peak in running})  # each running job grows to its peak
            assert avail() >= jobpool.SPARE + jobpool.VM_RAM - vm["ws"], step
            if step % 5 == 4 and running:  # one ends now and then
                slot, pid, _ = running.pop(0)
                holding.pop(pid)
                slot.release()
        assert granted >= 10 and refused >= 10
        for slot, _, _ in running:
            slot.release()


TICKET = """
import sys, time
from pathlib import Path
from dsfforza.build import jobpool
jobpool._join_queue(Path(sys.argv[1]), 4 << 30)
print("queued", flush=True)
time.sleep(60)
"""


def test_a_later_smaller_job_leaves_the_ram_an_earlier_waiter_wants():
    with _ram_check(), _pool_directory() as tmp:
        folder = Path(tmp)
        (folder / "queue").mkdir()
        waiter = subprocess.Popen([sys.executable, "-c", TICKET, str(folder)], stdout=subprocess.PIPE, text=True)
        try:
            assert waiter.stdout.readline().strip() == "queued"
            kw = {"folder": folder, "total": 4, "vm_holds": [], "procs": dict, "queue": False, "free": lambda: 9 * GB}
            # 9 GB available less 3 spare: 6 GB, of which the earlier waiter wants 4.
            assert jobpool.try_acquire("small", ram=3 * GB, **kw) is None
            small = jobpool.try_acquire("small", ram=2 * GB, **kw)
            assert small is not None
            small.release()
        finally:
            waiter.kill()
            waiter.wait()


def test_processes_reads_this_process():
    if os.name != "nt":
        return
    me = jobpool.processes()[os.getpid()]
    assert me.name.lower().startswith("python") and me.private_ws > 0 and me.peak_ws >= me.ws > 0


def _hold(folder: Path, **values) -> Path:
    (folder / "holds").mkdir(parents=True, exist_ok=True)
    now = time.time()
    hold = {"pid": os.getpid(), "since": now, "until": now + 600, "cpus": 3, **values}
    path = folder / "holds" / f"series-{hold['pid']}-{time.time_ns()}.json"
    path.write_text(json.dumps(hold), encoding="utf-8")
    return path


def test_a_hold_reserves_cpus_until_the_world_loads():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "pool"
        runs = Path(tmp) / "runs"
        runs.mkdir()
        hold = _hold(folder, runs=str(runs), prefix="vm2-")
        assert jobpool.capacity(folder, 4) == 1
        slot = jobpool.try_acquire("a", folder=folder, total=4)
        assert slot is not None and jobpool.try_acquire("b", folder=folder, total=4, queue=False) is None
        # Another VM's run folder, or an older one of this VM, doesn't end it.
        (runs / "vm1-x").mkdir()
        (runs / "vm1-x" / "events.json").write_text('[{"message": "story world ready after 3 presses"}]')
        assert jobpool.capacity(folder, 4) == 1
        run = runs / "vm2-20261105-120000"
        run.mkdir()
        (run / "events.json").write_text('[{"message": "launch"}]')
        assert jobpool.capacity(folder, 4) == 1
        (run / "events.json").write_text('[{"message": "Story world ready after 14 presses"}]')
        assert jobpool.capacity(folder, 4) == 4 and not hold.exists()
        slot.release()


def test_world_ready_ignores_prior_run_folder_and_mtime_bump():
    """#1093: archive 2's CPU hold is not ended immediately by archive 1's finished folder,
    even when archive 1's mtime was just bumped by cpu-gate.txt / overlay cleanup."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "pool"
        runs = Path(tmp) / "runs"
        runs.mkdir()
        # Archive 1 finished right before archive 2 calls Enter-PoolHold.
        prior = runs / "vm1-20261225-190000"
        prior.mkdir()
        (prior / "result.json").write_text('{"stage": "finished"}', encoding="utf-8")
        (prior / "events.json").write_text('[{"message": "Story world ready"}]', encoding="utf-8")
        (prior / "cpu-gate.txt").write_text("CPU gate: passed\n", encoding="utf-8")

        # Hold with `ignore` listing archive 1 stays active even when created in the same millisecond.
        hold = _hold(folder, runs=str(runs), prefix="vm1-", ignore=["VM1-20261225-190000"])
        assert jobpool.capacity(folder, 4) == 1 and hold.exists()

        # Single-string `ignore` (e.g. if a caller didn't wrap a 1-element array) is also honored.
        hold_str = _hold(folder, runs=str(runs), prefix="vm1-", ignore="vm1-20261225-190000", cpus=1)
        assert jobpool.capacity(folder, 4) == 0 and hold_str.exists()
        hold_str.unlink()

        # On NTFS (st_birthtime available), even an older hold without `ignore` ignores a prior
        # folder whose creation time predates `since - 2`, despite a fresh st_mtime bump.
        if getattr(prior.stat(), "st_birthtime", None):
            later_since = prior.stat().st_birthtime + 10
            (prior / "overlay.txt").write_text("C:\\mod\n", encoding="utf-8")  # bumps st_mtime to now
            assert not jobpool._world_ready(str(runs), "vm1-", later_since)

        # Archive 2's new run folder ends the hold once it reaches Story world ready or result.json.
        run2 = runs / "vm1-20261225-190100"
        run2.mkdir()
        (run2 / "events.json").write_text('[{"message": "launch"}]', encoding="utf-8")
        assert jobpool.capacity(folder, 4) == 1 and hold.exists()
        (run2 / "events.json").write_text('[{"message": "Story world ready after 5 presses"}]', encoding="utf-8")
        assert jobpool.capacity(folder, 4) == 4 and not hold.exists()


def test_a_hold_ends_with_its_process_or_its_time():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        _hold(folder, pid=proc.pid, cpus=4)
        assert jobpool.capacity(folder, 4) == 4
        _hold(folder, until=time.time() - 1, cpus=4)
        assert jobpool.capacity(folder, 4) == 4
        _hold(folder, cpus=99)  # a host run: every slot
        assert jobpool.capacity(folder, 4) == 0


def test_executor_processes_take_slots():
    with tempfile.TemporaryDirectory() as tmp:
        saved = os.environ.get(jobpool.POOL_ENV)
        os.environ[jobpool.POOL_ENV] = tmp
        try:
            with jobpool.executor(2, "test") as pool:
                held = [f.result() for f in [pool.submit(jobpool.held) for _ in range(6)]]
            assert held == [1] * 6  # each process on one slot of its own
        finally:
            if saved is None:
                os.environ.pop(jobpool.POOL_ENV, None)
            else:
                os.environ[jobpool.POOL_ENV] = saved


LAST_TASK = """
import functools, json, os, sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from dsfforza.build import jobpool


def task(folder, owner, last):
    # The last task: a hold takes every slot, so no slot is granted after it (as a test VM's
    # RAM hold refuses a DIFF_RAM grant).
    held = jobpool.held()
    if last:
        now = time.time()
        hold = {"pid": owner, "since": now, "until": now + 600, "cpus": 999}
        (Path(folder) / "holds").mkdir(exist_ok=True)
        (Path(folder) / "holds" / "series-test.json").write_text(json.dumps(hold), encoding="utf-8")
    return held


if __name__ == "__main__":
    folder = sys.argv[1]
    os.environ[jobpool.POOL_ENV] = folder
    with ProcessPoolExecutor(max_workers=2, max_tasks_per_child=1) as pool:
        run = functools.partial(jobpool.on_slot, "test", 0, task)
        print(list(pool.map(run, [folder] * 3, [os.getpid()] * 3, [False, False, True])), flush=True)
    print("shut down", jobpool.status(Path(folder))["busy"], flush=True)
"""


def test_one_task_processes_take_slots_per_task_and_shut_down_under_a_hold():
    """render_compare diff's executor (max_tasks_per_child=1) starts a process after the last
    task too; it takes no slot, so the executor shuts down while a hold refuses every grant
    (#619). A slot taken in the process's initializer would wait there until the hold ends."""
    with _pool_directory() as tmp:
        script = Path(tmp) / "last_task.py"
        script.write_text(LAST_TASK, encoding="utf-8")
        pool = Path(tmp) / "pool"
        pool.mkdir()
        env = {**os.environ, jobpool.RAM_ENV: "off"}
        done = subprocess.run(
            [sys.executable, str(script), str(pool)], capture_output=True, text=True, timeout=120, env=env, check=True
        )
        assert done.stdout.splitlines() == ["[1, 1, 1]", "shut down []"], done.stdout + done.stderr
    try:
        jobpool.executor(2, "test", max_tasks_per_child=1)
    except ValueError:
        pass
    else:
        raise AssertionError("jobpool.executor took max_tasks_per_child")


def test_powershell_sees_a_held_slot():
    if os.name != "nt":
        return
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        slot = jobpool.try_acquire("ps", folder=folder, total=2)
        script = (
            f"$busy = 0; foreach ($f in Get-ChildItem -LiteralPath '{folder}' -Filter 'slot-*.lock') {{"
            " $fs = [IO.File]::Open($f.FullName, 'Open', 'ReadWrite', 'ReadWrite');"
            " try { $fs.Lock(1GB, 1); $fs.Unlock(1GB, 1) } catch { $busy++ } finally { $fs.Dispose() } }; $busy"
        )
        run = ["powershell", "-NoProfile", "-Command", script]
        assert subprocess.run(run, capture_output=True, text=True, check=True).stdout.strip() == "1"
        slot.release()
        assert subprocess.run(run, capture_output=True, text=True, check=True).stdout.strip() == "0"


def test_runner_cleans_up_temp_pool_dir_only_when_created():
    from unittest import mock

    from tests import __main__ as runner

    created: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def track_mkdtemp(*a, **kw):
        path = real_mkdtemp(*a, **kw)
        created.append(Path(path))
        return path

    with (
        mock.patch.dict(os.environ, {}, clear=False),
        mock.patch.object(tempfile, "mkdtemp", side_effect=track_mkdtemp),
    ):
        os.environ.pop("DSFFORZA_POOL", None)
        assert runner.main(["--no-lint", "nonexistent_test_file_name_xyz"]) == 1
        assert len(created) == 1 and not created[0].exists()
        assert "DSFFORZA_POOL" not in os.environ

    with (
        tempfile.TemporaryDirectory() as caller_pool,
        mock.patch.dict(os.environ, {"DSFFORZA_POOL": caller_pool}, clear=False),
    ):
        assert runner.main(["--no-lint", "nonexistent_test_file_name_xyz"]) == 1
        assert Path(caller_pool).is_dir()
        assert os.environ["DSFFORZA_POOL"] == caller_pool


# --- yielding executor (#618) -------------------------------------------------------------------

_INIT_STATE: dict[str, int] = {}


def _init_counter(tag: int) -> None:
    _INIT_STATE["tag"] = tag
    _INIT_STATE["calls"] = _INIT_STATE.get("calls", 0) + 1


def _init_boom() -> None:
    raise RuntimeError("init failed")


def _pid_and_state(x: int, delay: float = 0.0) -> tuple[int, int, int, int]:
    if delay:
        time.sleep(delay)
    return (x, os.getpid(), jobpool.held(), _INIT_STATE.get("tag", -1))


def _add_pair(a: int, b: int) -> int:
    return a + b


def _raise_on_zero(x: int) -> int:
    if x == 0:
        raise ValueError("zero not allowed")
    return x * 2


def _write_cpu_hold_task(folder_str: str, owner_pid: int, trigger: bool) -> int:  # noqa: FBT001 - worker helper
    held = jobpool.held()
    if trigger:
        now = time.time()
        hold = {"pid": owner_pid, "since": now, "until": now + 600, "cpus": 999}
        holds_dir = Path(folder_str) / "holds"
        holds_dir.mkdir(exist_ok=True)
        (holds_dir / "series-test-last.json").write_text(json.dumps(hold), encoding="utf-8")
    return held


def test_should_yield_only_when_a_hold_is_blocked():
    """should_yield() is False when holds/ is empty or all holds pass their gates, and True
    only when an active VM RAM hold fails vm_gate or a CPU hold puts capacity below busy slots."""
    with _ram_check(), _pool_directory() as tmp:
        folder = Path(tmp)
        assert not jobpool.should_yield(folder, free=lambda: 1 * GB, procs=dict, total=4)
        # Active RAM hold with plenty of headroom: vm_gate passes, workers stay warm.
        ram_hold = _hold(folder, cpus=0, vmx="C:/VMs/test/test.vmx")
        slot = jobpool.try_acquire(
            "worker", ram=1 * GB, free=lambda: 20 * GB, procs=dict, folder=folder, total=4, vm_holds=[]
        )
        assert slot is not None
        assert not jobpool.should_yield(folder, free=lambda: 20 * GB, procs=dict, total=4)
        # Tight RAM: 11 GB avail - 1 GB growing - 7.7 GB VM - 3 GB spare = -0.7 GB < 0 -> yield!
        assert jobpool.should_yield(folder, free=lambda: 11 * GB, procs=dict, total=4)
        # Once the slot is freed: 11 GB - 0 - 7.7 - 3 = +0.3 GB >= 0 -> no longer blocked.
        slot.release()
        assert not jobpool.should_yield(folder, free=lambda: 11 * GB, procs=dict, total=4)
        ram_hold.unlink()

        # Excess CPU hold (capacity < busy) triggers yield even when RAM checks are off.
        s1 = jobpool.try_acquire("w1", folder=folder, total=4)
        s2 = jobpool.try_acquire("w2", folder=folder, total=4)
        assert s1 is not None and s2 is not None
        cpu_hold = _hold(folder, cpus=3)  # capacity = 4 - 3 = 1 < 2 busy
        saved_ram = os.environ.get(jobpool.RAM_ENV)
        os.environ[jobpool.RAM_ENV] = "off"
        try:
            assert jobpool.should_yield(folder, total=4)
            s1.release()  # now 1 busy <= capacity 1
            assert not jobpool.should_yield(folder, total=4)
        finally:
            if saved_ram is None:
                os.environ.pop(jobpool.RAM_ENV, None)
            else:
                os.environ[jobpool.RAM_ENV] = saved_ram
            s2.release()
            cpu_hold.unlink()


def test_pool_worker_yields_after_shrink_without_a_hold():
    """Run the worker loop synchronously so the first task can switch on gentle mode."""
    from queue import SimpleQueue
    from unittest import mock

    from dsfforza.build import gentle

    with (
        tempfile.TemporaryDirectory() as tmp,
        _ram_check(),
        mock.patch.object(os, "cpu_count", return_value=4),
        mock.patch.object(gentle, "enabled", return_value=False) as enabled,
    ):
        folder = Path(tmp)
        with jobpool.acquire("a", folder=folder), jobpool.acquire("b", folder=folder):
            calls, results = SimpleQueue(), SimpleQueue()
            calls.put((1, setattr, (enabled, "return_value", True), {}))
            calls.put((2, jobpool.held, (), {}))
            calls.put(None)
            jobpool._pool_worker(0, "c", 0, folder, 0, None, (), calls, results, None)
            assert results.get_nowait() == ("ready", 0)
            assert results.get_nowait() == ("result", 1, True, None, True, 0)
            assert calls.get_nowait()[0] == 2
            assert jobpool.held() == 2


def test_executor_does_not_replace_workers_above_a_reduced_limit():
    """Deliver yield messages to the manager with work still queued."""
    from unittest import mock

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(jobpool, "size", return_value=4) as limit:
        ctx = mock.Mock()
        ctx.Pipe.return_value = (mock.Mock(), mock.Mock())
        pool = jobpool.PoolExecutor(4, "test", folder=Path(tmp), mp_context=ctx)
        pool._pending.extend(range(8))
        pool._maybe_spawn()
        assert ctx.Process.call_count == 4
        for wid in range(4):
            pool._handle_message(("ready", wid))
        pool._ready_idle = 0  # all four workers have an item in flight

        limit.return_value = 2
        for wid in (3, 2):
            pool._handle_message(("result", wid, True, None, True, wid))
            pool._maybe_spawn()
        assert len(pool._workers) == 2 and not pool._starting
        assert ctx.Process.call_count == 4

        limit.return_value = 4
        pool._maybe_spawn()
        assert ctx.Process.call_count == 6 and len(pool._starting) == 2


def test_executor_zero_respawns_when_no_hold_blocks():
    """With no blocking hold, PoolExecutor keeps workers persistent (zero respawns), runs the
    initializer once per worker, and supports multi-iterable map() with chunksize."""
    from tests import test_jobpool as m

    with _pool_directory() as tmp:
        folder = Path(tmp)
        with jobpool.executor(2, "test", folder=folder, initializer=m._init_counter, initargs=(42,)) as pool:
            rows = list(pool.map(m._pid_and_state, range(16)))
            sums = list(pool.map(m._add_pair, range(12), range(100, 112), chunksize=4))
        assert [r[0] for r in rows] == list(range(16))
        assert all(r[2] == 1 and r[3] == 42 for r in rows)
        assert len({r[1] for r in rows}) <= 2  # at most 2 worker PIDs: zero respawns
        assert sums == [i + 100 + i for i in range(12)]
        assert jobpool.status(folder)["busy"] == []


def test_executor_yields_slot_and_ram_on_blocked_ram_hold_and_resumes():
    """Real worker processes yield both their jobpool slot and OS process between items when a
    VM RAM hold fails vm_gate, wait until the hold clears without spawning idle replacements,
    and then resume remaining tasks on fresh workers (#618)."""
    from tests import test_jobpool as m

    from dsfforza.build import port_batch

    avail = port_batch.free_ram()
    if avail is None or avail < 5 * GB:
        return  # host too tight to set a synthetic spare ceiling safely
    # Pick SPARE so 2 * 1 GB workers easily fit with no hold (~4 GB headroom), while adding an
    # off-VM RAM hold (VM_RAM = 7.7 GB) pushes headroom well below 0 (~-3.7 GB).
    spare_gb = max(0.0, (avail - 4 * GB) / GB)
    with _ram_check(), _pool_directory() as tmp:
        folder = Path(tmp)
        os.environ[jobpool.SPARE_ENV] = f"{spare_gb:.3f}"
        with jobpool.executor(
            2, "yield-test", ram=1 * GB, folder=folder, poll=0.05, initializer=m._init_counter, initargs=(7,)
        ) as pool:
            # Phase 1: warm up persistent workers with no hold -> 0 respawns.
            warm = [pool.submit(m._pid_and_state, i, 0.08) for i in range(4)]
            warm_res = [f.result(timeout=30) for f in warm]
            deadline = time.monotonic() + 15
            while pool._starting and time.monotonic() < deadline:
                time.sleep(0.05)
            pids_before = {proc.pid for proc in pool._workers.values() if proc.pid is not None}
            assert 1 <= len(pids_before) <= 2
            assert {r[1] for r in warm_res} <= pids_before
            assert all(r[2] == 1 and r[3] == 7 for r in warm_res)
            assert len(jobpool.status(folder)["busy"]) == len(pids_before)

            # Phase 2: write a VM RAM hold whose vm_gate cannot pass while workers hold slots.
            hold = _hold(folder, cpus=0, vmx="C:/nonexistent/yield_test.vmx")
            try:
                assert not jobpool.vm_gate(hold.name, folder)["ok"]

                # Submit more items than live workers: each alive worker finishes 1 item, sees
                # should_yield() == True, releases its slot and exits; remaining items wait!
                f_finish = [pool.submit(m._pid_and_state, 10 + i, 0.08) for i in range(len(pids_before))]
                f_queued = [pool.submit(m._pid_and_state, 20 + i, 0.0) for i in range(4)]
                fin_res = [f.result(timeout=30) for f in f_finish]
                assert {r[1] for r in fin_res} <= pids_before

                # Wait until all yielded workers have exited and released every slot.
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if not jobpool.status(folder)["busy"] and not pool._workers:
                        break
                    time.sleep(0.05)
                assert jobpool.status(folder)["busy"] == []
                assert not pool._workers
                assert all(not jobpool._alive(pid) for pid in pids_before)
                assert all(not f.done() for f in f_queued)  # queued items stay paused behind the hold
            finally:
                # Phase 3: always clear the hold before __exit__ so a failure never blocks shutdown.
                hold.unlink(missing_ok=True)

            resumed = [f.result(timeout=30) for f in f_queued]
            pids_after = {r[1] for r in resumed}
            assert pids_after.isdisjoint(pids_before)
            assert all(r[2] == 1 and r[3] == 7 for r in resumed)
        assert jobpool.status(folder)["busy"] == []


def test_executor_shuts_down_cleanly_after_last_task_under_hold():
    """Regression for #619: when the last task triggers a hold that blocks all further grants,
    PoolExecutor does not spawn an extra replacement worker and shuts down immediately."""
    from tests import test_jobpool as m

    with _pool_directory() as tmp:
        folder = Path(tmp)
        with jobpool.executor(2, "test", folder=folder, poll=0.05) as pool:
            res = list(pool.map(m._write_cpu_hold_task, [str(folder)] * 3, [os.getpid()] * 3, [False, False, True]))
        assert res == [1, 1, 1]
        assert jobpool.status(folder)["busy"] == []


def test_executor_cancel_futures_while_paused_behind_hold():
    """shutdown(cancel_futures=True) returns promptly even when all workers yielded and pending
    tasks are paused behind an active hold."""
    from tests import test_jobpool as m

    with _pool_directory() as tmp:
        folder = Path(tmp)
        pool = jobpool.executor(1, "test", folder=folder, poll=0.05)
        first = pool.submit(m._write_cpu_hold_task, str(folder), os.getpid(), True)
        pending = [pool.submit(m._pid_and_state, i) for i in range(4)]
        assert first.result(timeout=30) == 1
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (jobpool.status(folder)["busy"] or pool._workers):
            time.sleep(0.05)
        assert not pool._workers
        pool.shutdown(wait=True, cancel_futures=True)
        assert all(f.cancelled() for f in pending)
        assert jobpool.status(folder)["busy"] == []


def test_executor_propagates_task_and_initializer_errors():
    """Task exceptions keep their type without breaking the pool; initializer failures surface
    as BrokenProcessPool."""
    from concurrent.futures.process import BrokenProcessPool

    from tests import test_jobpool as m

    with _pool_directory() as tmp:
        folder = Path(tmp)
        with jobpool.executor(1, "test", folder=folder, poll=0.05) as pool:
            bad = pool.submit(m._raise_on_zero, 0)
            good = pool.submit(m._raise_on_zero, 5)
            try:
                bad.result(timeout=30)
            except ValueError as err:
                assert "zero not allowed" in str(err)
            else:
                raise AssertionError("expected ValueError")
            assert good.result(timeout=30) == 10

        with jobpool.executor(1, "test", folder=folder, poll=0.05, initializer=m._init_boom) as pool:
            fut = pool.submit(m._raise_on_zero, 1)
            try:
                fut.result(timeout=30)
            except BrokenProcessPool:
                pass
            else:
                raise AssertionError("expected BrokenProcessPool")


def test_can_reuse_obeys_gentle_limit_across_builds():
    """One build holds slot 0. The other has only two workers but must give up slot 2."""
    from unittest import mock

    with (
        tempfile.TemporaryDirectory() as tmp,
        _ram_check(),
        mock.patch.object(os, "cpu_count", return_value=4),
        jobpool.acquire("other build", folder=Path(tmp), total=4),
        jobpool.acquire("a", folder=Path(tmp), total=4) as low,
        jobpool.acquire("b", folder=Path(tmp), total=4) as high,
        mock.patch.dict(os.environ, {"DSFFORZA_GENTLE": "1"}),
    ):
        assert jobpool.can_reuse(low, "next")
        assert not jobpool.can_reuse(high, "extra")


def test_can_reuse_yields_when_another_pid_waits_in_queue():
    """#1071: _has_queue_waiters checks queue/*.lock (not .json) so persistent workers yield
    their slot to waiting processes."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        slot = jobpool.try_acquire("car1", folder=folder, total=2)
        assert slot is not None
        try:
            assert jobpool.can_reuse(slot, "car2")
            queue = folder / "queue"
            queue.mkdir(exist_ok=True)
            # Our own process's ticket (main or thread) and stray .json files do not force a yield.
            (queue / f"{os.getpid()}.lock").write_text("{}", encoding="utf-8")
            (queue / f"{os.getpid()}-12345.lock").write_text("{}", encoding="utf-8")
            (queue / "999999.json").write_text("{}", encoding="utf-8")
            assert jobpool.can_reuse(slot, "car3")
            # Another process's .lock ticket makes can_reuse() return False immediately.
            stale = queue / "999999.lock"
            stale.write_text("{}", encoding="utf-8")
            assert not jobpool.can_reuse(slot, "car4")
        finally:
            slot.release()
        # A stale unlocked queue ticket is unlinked on try_acquire() so can_reuse() recovers,
        # and probing a missing ticket via _slot_busy() never recreates it.
        reacquired = jobpool.try_acquire("car4", folder=folder, total=2)
        assert reacquired is not None
        try:
            assert not stale.exists()
            assert not jobpool._slot_busy(stale)
            assert not stale.exists()
            assert jobpool.can_reuse(reacquired, "car5")
        finally:
            reacquired.release()


def test_concurrent_threads_acquire_and_queue_safely():
    """#1073: concurrent threads in the same process acquiring/queuing/releasing against a
    contended pool never corrupt _TICKETS/_HELD or unlink each other's queue tickets."""
    import concurrent.futures
    import threading

    with _pool_directory() as tmp:
        folder = Path(tmp)
        barrier = threading.Barrier(6)

        def worker(idx: int) -> int:
            barrier.wait(timeout=10)
            for _ in range(3):
                slot = jobpool.acquire(f"t-{idx}", folder=folder, total=1, poll=0.01)
                assert slot is not None
                time.sleep(0.01)
                slot.release()
            return idx

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            done = [f.result(timeout=30) for f in [pool.submit(worker, i) for i in range(6)]]
        assert sorted(done) == list(range(6))
        assert jobpool.held() == 0
        assert not list((folder / "queue").glob("*.lock"))


def test_run_workers_closes_idle_workers_when_pool_denies_slot():
    """#1072: when a persistent port_batch worker yields its slot (can_reuse -> False) and the
    pool denies a new slot (e.g. VM hold) while cars are still pending, run_workers closes the
    idle worker immediately instead of keeping its process alive and pinning RAM."""
    from unittest import mock

    from dsfforza.build import port_batch

    created_workers: list[port_batch._PoolWorker] = []

    class FakeWorker(port_batch._PoolWorker):
        def __init__(self, _flags: int, **_kw):
            self.closed = False
            self.killed = False
            self.jobs = 0
            self._alive = True
            self._current: tuple[dict, Path] | None = None
            self.proc = type("P", (), {"pid": 1000 + len(created_workers), "_handle": 0})()
            created_workers.append(self)

        def alive(self) -> bool:
            return self._alive and not self.closed and not self.killed

        def should_recycle(self) -> bool:
            return False

        def send(self, job: dict, work: Path) -> None:
            self.jobs += 1
            self._current = (job, work)

        def poll_done(self) -> tuple[bool, int | None]:
            if self._current is None:
                return False, None
            job, _work = self._current
            self._current = None
            Path(job["report"]).write_text(json.dumps({"media": job["media"], "ok": True}), encoding="utf-8")
            return True, 0

        def close(self) -> None:
            self.closed = True
            self._alive = False

        def kill(self) -> None:
            self.killed = True
            self._alive = False

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        jobs = [
            {"media": "CAR_1", "spool_id": 1, "report": str(work / "CAR_1.json")},
            {"media": "CAR_2", "spool_id": 2, "report": str(work / "CAR_2.json")},
        ]
        # Allow slot for CAR_1, deny twice (simulating an active VM hold), then allow CAR_2.
        acquire_calls = 0
        closed_while_denied = False

        def fake_try_acquire(label, *_a, **_kw):
            nonlocal acquire_calls, closed_while_denied
            acquire_calls += 1
            if acquire_calls == 1:
                return jobpool.Slot(None, None, label)
            if acquire_calls in (2, 3):
                if acquire_calls == 3 and created_workers:
                    closed_while_denied = created_workers[0].closed
                return None
            return jobpool.Slot(None, None, label)

        with (
            mock.patch.object(port_batch.pool, "_PoolWorker", FakeWorker),
            mock.patch.object(jobpool, "try_acquire", side_effect=fake_try_acquire),
            mock.patch.object(jobpool, "can_reuse", return_value=False),
            mock.patch.object(jobpool, "adopt"),
            mock.patch.object(jobpool, "leave_queue"),
        ):
            results = port_batch.run_workers(jobs, work, parallel=1, log=lambda *_: None)

        assert results["CAR_1"]["ok"] and results["CAR_2"]["ok"]
        assert len(created_workers) == 2
        assert closed_while_denied, "yielded worker must be closed while pool denies slots"
        assert all(w.closed for w in created_workers)
