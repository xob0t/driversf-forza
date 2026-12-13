"""Shared Win32 ctypes helpers (memory counters, GlobalMemoryStatusEx, Job Objects)."""

from __future__ import annotations

import contextlib
import ctypes
import os

JOB_OBJECT_BASIC_LIMIT_INFORMATION = 2
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_LIMIT_PRIORITY_CLASS = 0x20
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

if os.name == "nt":
    from ctypes import wintypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("load", ctypes.c_ulong),
            ("total", ctypes.c_ulonglong),
            ("avail", ctypes.c_ulonglong),
            ("page_total", ctypes.c_ulonglong),
            ("page_avail", ctypes.c_ulonglong),
            ("virt_total", ctypes.c_ulonglong),
            ("virt_avail", ctypes.c_ulonglong),
            ("ext", ctypes.c_ulonglong),
        ]

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("PageFaultCount", ctypes.c_uint32),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class JobBasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JobExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("Basic", JobBasicLimits),
            ("Io", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def _kernel32():
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def close_handle(handle) -> None:
    """Close a Windows handle, ignoring failures."""
    if os.name == "nt" and handle:
        with contextlib.suppress(AttributeError, OSError):
            _kernel32().CloseHandle(handle)


def memory_status(name: str) -> int | None:
    """One field of GlobalMemoryStatusEx (total, avail, page_total, page_avail), or None."""
    if os.name != "nt":
        return None
    status = MemoryStatusEx(length=ctypes.sizeof(MemoryStatusEx))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(getattr(status, name))


def memory_bytes() -> tuple[int | None, int | None]:
    """(total, available) physical RAM in bytes, or (None, None) outside Windows."""
    if os.name != "nt":
        return None, None
    status = MemoryStatusEx(length=ctypes.sizeof(MemoryStatusEx))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None, None
    return int(status.total), int(status.avail)


def self_private_bytes() -> int:
    """Current process private bytes (PagefileUsage on Windows), or 0 if unavailable."""
    if os.name != "nt":
        return 0
    try:
        pmc = ProcessMemoryCounters(cb=ctypes.sizeof(ProcessMemoryCounters))
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return int(pmc.PagefileUsage)
    except (OSError, AttributeError):
        pass
    return 0


def create_job_object(limit_flags: int, *, priority_class: int | None = None, extended: bool = False):
    """Create a configured Windows Job Object handle, or None on failure / non-Windows."""
    if os.name != "nt":
        return None
    k32 = _kernel32()
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    if extended:
        info = JobExtendedLimits()
        info.Basic.LimitFlags = limit_flags
        if priority_class is not None:
            info.Basic.PriorityClass = priority_class
        ok = k32.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
    else:
        limits = JobBasicLimits(LimitFlags=limit_flags, PriorityClass=priority_class or 0)
        ok = k32.SetInformationJobObject(
            job, JOB_OBJECT_BASIC_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        )
    if not ok:
        k32.CloseHandle(job)
        return None
    return job


def assign_to_job(job, proc_handle) -> bool:
    """Assign a Windows process handle to a Job Object."""
    if os.name != "nt" or not job:
        return False
    from ctypes import wintypes

    with contextlib.suppress(AttributeError, OSError):
        return bool(_kernel32().AssignProcessToJobObject(job, wintypes.HANDLE(int(proc_handle))))
    return False


def job_peak_memory(job) -> int | None:
    """PeakProcessMemoryUsed of a Windows Job Object, or None."""
    if os.name != "nt" or not job:
        return None
    info = JobExtendedLimits()
    if not _kernel32().QueryInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), None
    ):
        return None
    return int(info.PeakProcessMemoryUsed)
