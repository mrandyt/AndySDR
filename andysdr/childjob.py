"""Helper programs (SatDump, DSD-FME, multimon-ng ...) must never outlive AndySDR.

21 Dec 2026: two SatDump copies started at 14:19 and 14:57 were still running at 16:47.  AndySDR had been ended without
a clean shutdown (a crash, and the 'end the old copy' step of an update), and Windows does not end the programs a
program started when it dies.  They went on decoding nothing, held the SatDump files open and made the installer stop
with code 5 half way, so the new version was left next to the old web pages.

Two safeguards, Windows only:
  * adopt(proc)  puts each helper into a job object that Windows closes when AndySDR ends, however it ends - the job is
                 set to end every program in it at that moment;
  * sweep(folder) at start-up ends any program still running from the decoders folder: leftovers of an older run, or of
                 a copy made before this safeguard existed.
Both are best effort and never raise.
"""
import logging
import os
import sys

log = logging.getLogger(__name__)

_job = None
_job_tried = False


def _is_inside(path, folder):
    """True when `path` is a file somewhere below `folder` (Windows paths: case does not matter)."""
    if not path or not folder:
        return False
    p = path.replace("\\", "/").lower()
    f = folder.replace("\\", "/").lower().rstrip("/")
    return p.startswith(f + "/")


if sys.platform.startswith("win"):
    import ctypes
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class _ExtLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _KILL_ON_JOB_CLOSE = 0x2000
    _EXTENDED_LIMITS = 9

    def _kernel():
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        return k

    def _make_job():
        k = _kernel()
        job = k.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObject")
        info = _ExtLimits()
        info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject")
        return job                              # kept for the life of the program: Windows closes it when we end

    def _running_programs():
        """[(pid, full path)] of the programs running now that this user may look at."""
        ps = ctypes.WinDLL("psapi", use_last_error=True)
        k = _kernel()
        ids = (wintypes.DWORD * 4096)()
        need = wintypes.DWORD(0)
        if not ps.EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(need)):
            return []
        out = []
        for pid in list(ids)[: need.value // ctypes.sizeof(wintypes.DWORD)]:
            if not pid:
                continue
            h = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            try:
                buf = ctypes.create_unicode_buffer(1040)
                size = wintypes.DWORD(1040)
                if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    out.append((int(pid), buf.value))
            finally:
                k.CloseHandle(h)
        return out

    def _terminate(pid):
        k = _kernel()
        h = k.OpenProcess(0x0001, False, pid)                # PROCESS_TERMINATE
        if not h:
            return False
        try:
            return bool(k.TerminateProcess(h, 1))
        finally:
            k.CloseHandle(h)
else:                                                   # pragma: no cover - AndySDR's helpers only run on Windows
    def _make_job():
        raise OSError("job objects exist on Windows only")

    def _running_programs():
        return []

    def _terminate(pid):
        return False


def adopt(proc):
    """Put a helper program that was just started into the job that ends with AndySDR.  False when that did not work."""
    global _job, _job_tried
    if not sys.platform.startswith("win") or proc is None:
        return False
    try:
        if _job is None and not _job_tried:
            _job_tried = True
            _job = _make_job()
        if _job is None:
            return False
        k = _kernel()
        if not k.AssignProcessToJobObject(_job, int(proc._handle)):          # noqa: SLF001 - subprocess keeps the handle here
            log.warning("could not tie %s to AndySDR (error %s)", getattr(proc, "pid", "?"), ctypes.get_last_error())
            return False
        return True
    except Exception as e:                                # noqa: BLE001
        log.warning("helper program not tied to AndySDR: %s", e)
        return False


def sweep(folder, list_fn=None, kill_fn=None, me=None):
    """End every program that runs from `folder` (the decoders folder) except this one.  Returns the paths it ended."""
    list_fn = list_fn or _running_programs
    kill_fn = kill_fn or _terminate
    me = os.getpid() if me is None else me
    ended = []
    try:
        for pid, path in list_fn():
            if pid != me and _is_inside(path, folder):
                if kill_fn(pid):
                    ended.append(path)
                    log.warning("ended a helper left running by an earlier AndySDR: %s (process %s)", path, pid)
    except Exception:                                      # noqa: BLE001
        log.exception("sweep of old helper programs")
    return ended
