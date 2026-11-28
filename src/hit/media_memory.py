"""Inspect current system pressure before starting a heavy local model."""

import ctypes
import os
import re
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from .store import HitError
else:
    from store import HitError


def _query(*command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=3, check=False,
                                env={**os.environ, "LC_ALL": "C"})
        return result.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _values(text, separator):
    return {key.strip(): value.strip() for line in text.splitlines()
            if separator in line for key, value in [line.split(separator, 1)]}


def _snapshot():
    if sys.platform == "darwin":
        values = _values(_query("/usr/sbin/sysctl", "kern.memorystatus_vm_pressure_level", "vm.swapusage"), ":")
        level = {"1": "normal", "2": "warning", "4": "critical"}.get(values.get("kern.memorystatus_vm_pressure_level"))
        free = re.search(r"free percentage:\s*(\d+)%", _query("/usr/bin/memory_pressure", "-Q"))
        swap = re.search(r"\bused = ([\d.]+[KMGT])", values.get("vm.swapusage", ""))
        return {"pressure": level, "available_percent": int(free[1]) if free else None,
                "swap_used": swap[1] if swap else None}
    if sys.platform.startswith("linux"):
        try:
            values = _values(Path("/proc/meminfo").read_text(), ":")
            def size(key):
                return int(values[key].split()[0])

            return {"pressure": None, "available_percent": round(100 * size("MemAvailable") / size("MemTotal"), 1),
                    "swap_used": f"{(size('SwapTotal') - size('SwapFree')) / 1024:.1f}M"}
        except (OSError, KeyError, ValueError, ZeroDivisionError):
            pass
    return {"pressure": None, "available_percent": None, "swap_used": None}


def _swapout_bytes():
    if sys.platform == "darwin":
        text = _query("/usr/bin/vm_stat")
        counts = re.search(r"^Swapouts:\s*(\d+)", text, re.MULTILINE)
        page_size = re.search(r"page size of (\d+) bytes", text)
        return int(counts[1]) * int(page_size[1]) if counts and page_size else None
    if sys.platform.startswith("linux"):
        try:
            counts = re.search(r"^pswpout (\d+)", Path("/proc/vmstat").read_text(), re.MULTILINE)
            return int(counts[1]) * os.sysconf("SC_PAGE_SIZE") if counts else None
        except (OSError, ValueError):
            pass
    return None


class _RusageV4(ctypes.Structure):
    # Darwin struct rusage_info_v4 in <sys/resource.h>.
    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("before_rss", ctypes.c_uint64 * 6),
                ("rss", ctypes.c_uint64), ("footprint", ctypes.c_uint64),
                ("before_peak", ctypes.c_uint64 * 20), ("peak", ctypes.c_uint64),
                ("after_peak", ctypes.c_uint64 * 6)]


def process_footprint(pid):
    """Return kernel RSS, physical footprint, and lifetime peak in bytes on macOS."""
    if sys.platform != "darwin":
        return None
    try:
        query = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage
        query.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
        metrics = _RusageV4()
        if query(pid, 4, ctypes.byref(metrics)) == 0:
            return {"rss_bytes": metrics.rss, "physical_footprint_bytes": metrics.footprint,
                    "peak_physical_footprint_bytes": metrics.peak}
    except (OSError, AttributeError):
        pass
    return None


def _largest_processes():
    owners = []
    for line in _query("/bin/ps", "-axo", "pid=,rss=,comm=").splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) != 3 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        pid, rss = map(int, fields[:2])
        if pid != os.getpid() and rss:
            owners.append({"pid": pid, "rss_bytes": rss * 1024, "name": Path(fields[2]).name})
    for owner in owners:
        if measured := process_footprint(owner["pid"]):
            owner["physical_footprint_bytes"] = measured["physical_footprint_bytes"]
    owners.sort(key=lambda owner: owner.get("physical_footprint_bytes", owner["rss_bytes"]), reverse=True)
    for owner in owners[:3]:
        # Inspect arguments privately to label known Python model workers.
        command = _query("/bin/ps", "-p", str(owner["pid"]), "-o", "command=").lower()
        if "comfyui" in command and "main.py" in command:
            owner["name"] = "ComfyUI"
        elif "ltx-2-mlx" in command:
            owner["name"] = "LTX MLX"
    return owners[:3]


def preflight(job):
    report = _snapshot()
    available = report["available_percent"]
    blocked = report["pressure"] in ("warning", "critical") or (available is not None and available < 10)
    if not blocked and available is not None and available < 25:
        before = _swapout_bytes()
        if before is not None:
            began = time.monotonic()
            time.sleep(0.25)
            after = _swapout_bytes()
            if after is not None:
                recent = round(max(0, after - before) / (time.monotonic() - began))
                report["recent_swapout_bytes_per_second"] = recent
                blocked = recent >= 64 * 1024**2
    if not blocked:
        return
    owners = report["largest_processes"] = _largest_processes()
    item = owners[0] if owners else None
    holder = ""
    if item:
        rss = f"{item['rss_bytes'] / 1024**3:.1f} GiB RSS"
        footprint = item.get("physical_footprint_bytes")
        usage = f"{footprint / 1024**3:.1f} GiB physical footprint, {rss}" if footprint is not None else rss
        holder = f" Largest competing process: {item['name']} (PID {item['pid']}, {usage})."
    free = f", {available:g}% reported available" if available is not None else ""
    pressure = f"API pressure {report['pressure']}" if report["pressure"] else "memory pressure"
    raise HitError("media_memory_pressure", f"{job} needs more memory ({pressure}{free}).{holder} "
                   "Finish or close other model jobs and retry after memory pressure drops.", details=report)
