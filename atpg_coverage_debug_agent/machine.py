"""How much memory this machine can give the app, and whether a job fits.

Standard library only: ``/proc/meminfo``, cgroup memory limits and the
per-process address-space limit.  Everything here is an estimate meant for
warnings, never for refusing to run.
"""

from __future__ import annotations

import os
import resource
import socket
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional

GB = 1024 ** 3
MB = 1024 ** 2

#: ``ATPG_MACHINE_CHECK=0`` turns every warning off (tests set it).
CHECK_ENV = "ATPG_MACHINE_CHECK"
#: Overrides :data:`LOW_TOTAL_GB`.
MIN_GB_ENV = "ATPG_MACHINE_MIN_GB"

#: Below this total (or memory cap) the machine is "low".
LOW_TOTAL_GB = 32
#: Below this it is "very low".
VERY_LOW_TOTAL_GB = 16
#: An analysis whose estimate exceeds this share of available memory warns.
FIT_SHARE = 0.80
#: The watchdog warns when available memory drops below this share.
WATCHDOG_SHARE = 0.10
#: A local Tessent session wants at least this much available memory.
VISUALIZER_MIN_GB = 16

# Peak memory = SLOPE x (uncompressed fault list + netlist) + BASE.  Fitted on
# three real partitions (0.9M to 6.1M faults); within ~10% of each.
EST_SLOPE = 10.5
EST_BASE_BYTES = 800 * MB
#: Expansion assumed for compressed files whose size is not recorded.
COMPRESSION_RATIO = 25

#: Never claim the remainder of a cgroup limit above this (= unlimited).
_UNLIMITED = 1 << 60

LEVEL_OK = "ok"
LEVEL_LOW = "low"
LEVEL_VERY_LOW = "very_low"


def enabled(environ: Optional[Dict[str, str]] = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(CHECK_ENV, "1").strip() != "0"


def low_total_bytes(environ: Optional[Dict[str, str]] = None) -> int:
    env = os.environ if environ is None else environ
    try:
        gb = float(env.get(MIN_GB_ENV, "") or LOW_TOTAL_GB)
    except ValueError:
        gb = LOW_TOTAL_GB
    return int(gb * GB)


def gb(value: Optional[int]) -> str:
    """``"41.2 GB"``, or ``"unknown"``."""
    if value is None:
        return "unknown"
    return f"{value / GB:.1f} GB"


@dataclass
class MachineInfo:
    host: str = ""
    total: Optional[int] = None
    available: Optional[int] = None
    swap_total: Optional[int] = None
    cgroup_limit: Optional[int] = None
    cgroup_usage: Optional[int] = None
    rlimit_as: Optional[int] = None
    cpus: Optional[int] = None

    @property
    def limit(self) -> Optional[int]:
        """The most memory this process may use: the tightest cap."""
        caps = [v for v in (self.total, self.cgroup_limit, self.rlimit_as) if v]
        return min(caps) if caps else None

    @property
    def usable(self) -> Optional[int]:
        """Memory a new job can still get: available, within any cap."""
        values = []
        if self.available is not None:
            values.append(self.available)
        if self.cgroup_limit:
            values.append(max(0, self.cgroup_limit - (self.cgroup_usage or 0)))
        return min(values) if values else None

    def as_dict(self) -> Dict[str, object]:
        return {"host": self.host, "total": self.total,
                "available": self.available, "swap_total": self.swap_total,
                "cgroup_limit": self.cgroup_limit,
                "cgroup_usage": self.cgroup_usage,
                "rlimit_as": self.rlimit_as, "cpus": self.cpus,
                "limit": self.limit, "usable": self.usable}


def parse_meminfo(text: str) -> Dict[str, int]:
    """``/proc/meminfo`` as bytes per key."""
    out: Dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if not parts:
            continue
        try:
            value = int(parts[0])
        except ValueError:
            continue
        out[key.strip()] = value * 1024 if parts[1:2] == ["kB"] else value
    return out


def _read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _read_int(path: str) -> Optional[int]:
    text = _read(path)
    if text is None:
        return None
    text = text.strip()
    if text == "max":
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return None if value <= 0 or value >= _UNLIMITED else value


def _own_cgroup(root: str) -> str:
    """This process's cgroup v2 directory below *root* (root itself if unknown)."""
    text = _read("/proc/self/cgroup") or ""
    for line in text.splitlines():
        if line.startswith("0::"):
            rel = line[3:].strip().lstrip("/")
            path = os.path.join(root, rel)
            if rel and os.path.isdir(path):
                return path
    return root


def read_cgroup(root: str = "/sys/fs/cgroup") -> tuple:
    """``(limit, usage)`` in bytes from cgroup v2 or v1; None when unlimited."""
    v2 = _own_cgroup(root)
    limit = _read_int(os.path.join(v2, "memory.max"))
    if limit is not None or os.path.exists(os.path.join(v2, "memory.max")):
        return limit, _read_int(os.path.join(v2, "memory.current"))
    v1 = os.path.join(root, "memory")
    return (_read_int(os.path.join(v1, "memory.limit_in_bytes")),
            _read_int(os.path.join(v1, "memory.usage_in_bytes")))


def probe(meminfo_path: str = "/proc/meminfo",
          cgroup_root: str = "/sys/fs/cgroup") -> MachineInfo:
    info = MachineInfo(host=socket.gethostname())
    mem = parse_meminfo(_read(meminfo_path) or "")
    info.total = mem.get("MemTotal")
    info.available = mem.get("MemAvailable", mem.get("MemFree"))
    info.swap_total = mem.get("SwapTotal")
    info.cgroup_limit, info.cgroup_usage = read_cgroup(cgroup_root)
    try:
        soft = resource.getrlimit(resource.RLIMIT_AS)[0]
        info.rlimit_as = None if soft in (resource.RLIM_INFINITY, -1) else soft
    except (OSError, ValueError):
        info.rlimit_as = None
    try:
        info.cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        info.cpus = os.cpu_count()
    return info


@dataclass
class Assessment:
    level: str = LEVEL_OK
    reasons: List[str] = field(default_factory=list)
    advice: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.level == LEVEL_OK


def assess(info: MachineInfo,
           environ: Optional[Dict[str, str]] = None) -> Assessment:
    """Is this machine big enough for typical partitions?"""
    low = low_total_bytes(environ)
    very_low = min(low, VERY_LOW_TOTAL_GB * GB)
    result = Assessment()
    limit = info.limit
    if limit is None:
        return result
    if info.total and limit == info.total:
        what = f"This machine has {gb(info.total)} of memory"
    else:
        what = f"This session may use at most {gb(limit)} of memory"
    if limit < very_low:
        result.level = LEVEL_VERY_LOW
    elif limit < low:
        result.level = LEVEL_LOW
    if not result.ok:
        result.reasons.append(
            f"{what}; large partitions need {gb(low)} or more.")
        result.advice.append(
            "Analysing a large fault list, or running Tessent here, may fail "
            "or slow the machine down. Reopen on a heavier machine "
            "(Help > Machine Check).")
    return result


def uncompressed_size(path: str) -> int:
    """Bytes the file holds once decompressed (estimated for bz2/xz)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            magic = handle.read(6)
            if magic[:2] == b"\x1f\x8b":
                handle.seek(-4, os.SEEK_END)
                isize = struct.unpack("<I", handle.read(4))[0]
                # ISIZE is modulo 4 GiB: keep the multiple implied by the ratio.
                guess = size * COMPRESSION_RATIO
                wraps = max(0, round((guess - isize) / (1 << 32)))
                return isize + wraps * (1 << 32)
            if magic[:3] == b"BZh" or magic == b"\xfd7zXZ\x00":
                return size * COMPRESSION_RATIO
        return size
    except (OSError, struct.error):
        return 0


@dataclass
class Estimate:
    bytes: int
    basis: str

    def text(self) -> str:
        return f"about {gb(self.bytes)} ({self.basis})"


def estimate_analysis(faults_path: str, netlist_path: str = "") -> Estimate:
    """Peak memory for analysing one fault list against one netlist."""
    data = uncompressed_size(faults_path) if faults_path else 0
    data += uncompressed_size(netlist_path) if netlist_path else 0
    return Estimate(int(EST_SLOPE * data + EST_BASE_BYTES),
                    f"estimated from {gb(data)} of uncompressed input")


def combine(estimates: List[Estimate], keep_all: bool = True) -> Estimate:
    """Several analyses: the sum when all stay in memory, else the largest."""
    if not estimates:
        return Estimate(0, "nothing to analyse")
    if keep_all:
        total = sum(e.bytes for e in estimates) - EST_BASE_BYTES * (len(estimates) - 1)
        return Estimate(total, f"{len(estimates)} analyses kept in memory")
    return max(estimates, key=lambda e: e.bytes)


@dataclass
class Fit:
    fits: bool
    message: str


def check_fit(estimate: Estimate, info: MachineInfo) -> Fit:
    usable = info.usable
    if usable is None or estimate.bytes <= FIT_SHARE * usable:
        return Fit(True, "")
    return Fit(False, (
        f"This analysis needs {estimate.text()}, but {info.host or 'this machine'}"
        f" has only {gb(usable)} available. It may fail or make the machine "
        "very slow."))


def watchdog_alarm(info: MachineInfo) -> Optional[str]:
    """A warning when available memory is nearly exhausted, else None."""
    usable, limit = info.usable, info.limit
    if usable is None or not limit or usable >= WATCHDOG_SHARE * limit:
        return None
    return (f"Memory is almost exhausted: {gb(usable)} of {gb(limit)} left on "
            f"{info.host or 'this machine'}.")


def visualizer_alarm(info: MachineInfo, sessions_open: int = 0) -> Optional[str]:
    """A warning before starting a local Tessent session, else None."""
    usable = info.usable
    need = VISUALIZER_MIN_GB * GB * (1 + sessions_open)
    if usable is None or usable >= need:
        return None
    extra = (f" {sessions_open} Tessent session(s) are already running here."
             if sessions_open else "")
    return (f"Only {gb(usable)} of memory is available on "
            f"{info.host or 'this machine'}; a Tessent session on a large "
            f"design can need {VISUALIZER_MIN_GB} GB or more.{extra}")


def suggested_memory_gb(needed: int, choices: List[int]) -> int:
    """The smallest choice (in GB) that holds *needed* bytes with headroom."""
    for choice in sorted(choices):
        if choice * GB * FIT_SHARE >= needed:
            return choice
    return max(choices) if choices else 0
