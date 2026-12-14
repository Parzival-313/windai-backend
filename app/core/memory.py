"""Stdlib-only process memory reporting for startup and first-advisor-call logs."""

import ctypes
import logging
import sys
from pathlib import Path

try:
    import resource as _resource
except ImportError:  # pragma: no cover - Windows does not ship `resource`
    _resource = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_PROC_STATUS = Path("/proc/self/status")


def _read_proc_status_kb(field: str) -> float | None:
    if not _PROC_STATUS.exists():
        return None
    try:
        for line in _PROC_STATUS.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(f"{field}:"):
                parts = line.split()
                if len(parts) >= 2:
                    return float(parts[1])
    except OSError:
        return None
    return None


def _win32_memory_mb() -> dict[str, float | None]:
    class _ProcessMemoryCounters(ctypes.Structure):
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

    try:
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        handle = ctypes.windll.kernel32.GetCurrentProcess()  # type: ignore[attr-defined]
        ok = ctypes.windll.kernel32.K32GetProcessMemoryInfo(  # type: ignore[attr-defined]
            handle, ctypes.byref(counters), counters.cb
        )
        if not ok:
            return {"rss_mb": None, "peak_rss_mb": None}
        mib = 1024.0 * 1024.0
        return {
            "rss_mb": round(counters.WorkingSetSize / mib, 2),
            "peak_rss_mb": round(counters.PeakWorkingSetSize / mib, 2),
        }
    except Exception:
        return {"rss_mb": None, "peak_rss_mb": None}


def get_process_memory_mb() -> dict[str, float | None]:
    """Return current and peak process RSS in MiB using only the Python stdlib."""
    if sys.platform == "win32":
        return _win32_memory_mb()

    rss_kb = _read_proc_status_kb("VmRSS")
    hwm_kb = _read_proc_status_kb("VmHWM")
    rss_mb = round(rss_kb / 1024.0, 2) if rss_kb is not None else None
    peak_rss_mb = round(hwm_kb / 1024.0, 2) if hwm_kb is not None else None

    if peak_rss_mb is None and _resource is not None:
        try:
            maxrss = float(_resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss)
            divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
            peak_rss_mb = round(maxrss / divisor, 2)
        except Exception:
            peak_rss_mb = None

    return {"rss_mb": rss_mb, "peak_rss_mb": peak_rss_mb}


def log_process_memory(
    phase: str, *, log: logging.Logger | None = None
) -> dict[str, float | None]:
    """Log process RSS in MiB for the given lifecycle phase."""
    mem = get_process_memory_mb()
    (log or logger).info(
        "process memory",
        extra={
            "phase": phase,
            "rss_mb": mem["rss_mb"],
            "peak_rss_mb": mem["peak_rss_mb"],
        },
    )
    return mem
