"""A compact structural summary of a netlist, small enough to save with a report.

Comparing two runs needs to say what changed in the design between them, but
holding two full netlists in memory is not affordable on a large partition and
a saved report keeps no netlist at all. The digest is the part of the netlist
a comparison reads: elaborated cell counts (total, sequential, scan, non-scan,
constant drivers), the leaf cell-type histogram, per-module totals and the
counts under each instance path near the top of the hierarchy.

Every count is *elaborated*: a module instantiated four times contributes its
cells four times, which is what the fault list sees.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

#: Instance paths below this depth are not recorded per path.
HIERARCHY_DEPTH = 3
#: At most this many instance paths are recorded.
MAX_HIERARCHY_PATHS = 3000

STAT_KEYS = ("cells", "sequential", "scan", "non_scan", "tie_cells")


@dataclass
class _ModuleStats:
    counts: Counter = field(default_factory=Counter)
    cell_types: Counter = field(default_factory=Counter)


@dataclass
class NetlistDigest:
    """Elaborated structural counts of one netlist."""

    top_module: str = ""
    module_count: int = 0
    top_ports: int = 0
    totals: Dict[str, int] = field(default_factory=dict)
    cell_types: Dict[str, int] = field(default_factory=dict)
    #: Module definition -> elaborated cell count of ONE instance of it.
    modules: Dict[str, int] = field(default_factory=dict)
    #: Instance path (without the top module) -> elaborated stats.
    hierarchy: Dict[str, Dict[str, int]] = field(default_factory=dict)
    hierarchy_truncated: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "top_module": self.top_module,
            "module_count": self.module_count,
            "top_ports": self.top_ports,
            "totals": dict(self.totals),
            "cell_types": dict(self.cell_types),
            "modules": dict(self.modules),
            "hierarchy": {k: dict(v) for k, v in self.hierarchy.items()},
            "hierarchy_truncated": self.hierarchy_truncated,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]
                  ) -> Optional["NetlistDigest"]:
        if not data:
            return None
        return cls(
            top_module=str(data.get("top_module", "") or ""),
            module_count=int(data.get("module_count", 0) or 0),
            top_ports=int(data.get("top_ports", 0) or 0),
            totals={k: int(v) for k, v in (data.get("totals") or {}).items()},
            cell_types={k: int(v) for k, v in
                        (data.get("cell_types") or {}).items()},
            modules={k: int(v) for k, v in (data.get("modules") or {}).items()},
            hierarchy={k: {kk: int(vv) for kk, vv in v.items()}
                       for k, v in (data.get("hierarchy") or {}).items()},
            hierarchy_truncated=bool(data.get("hierarchy_truncated", False)),
        )


def _leaf_stats(inst: Any, netlist: Any) -> Counter:
    from ..parser.verilog_parser import is_clock_pin, scan_pin_role
    from .connectivity import is_tie_cell

    stats: Counter = Counter(cells=1)
    pins = [p.name for p in (inst.pins or [])]
    sequential = any(is_clock_pin(p) for p in pins)
    scan = any(scan_pin_role(p) in ("scan_in", "shift_enable") for p in pins)
    if sequential:
        stats["sequential"] += 1
        stats["scan" if scan else "non_scan"] += 1
    if is_tie_cell(inst, netlist):
        stats["tie_cells"] += 1
    return stats


def build_digest(netlist: Any) -> Optional[NetlistDigest]:
    """Summarise *netlist*; ``None`` when there is nothing parsed."""
    modules = getattr(netlist, "modules", None) or {}
    if not modules:
        return None
    top = getattr(netlist, "top_module", None) or netlist.infer_top() or ""
    memo: Dict[str, _ModuleStats] = {}

    def stats_of(name: str, stack: Tuple[str, ...] = ()) -> _ModuleStats:
        if name in memo:
            return memo[name]
        result = _ModuleStats()
        if name in stack:
            # A recursive instantiation would never terminate; count it once.
            return result
        for inst in modules[name].instances.values():
            if inst.cell_type in modules:
                child = stats_of(inst.cell_type, stack + (name,))
                result.counts.update(child.counts)
                result.cell_types.update(child.cell_types)
            else:
                result.counts.update(_leaf_stats(inst, netlist))
                result.cell_types[inst.cell_type] += 1
        memo[name] = result
        return result

    for name in modules:
        stats_of(name)

    digest = NetlistDigest(top_module=top, module_count=len(modules))
    if top in modules:
        top_stats = memo[top]
        digest.totals = {k: int(top_stats.counts.get(k, 0)) for k in STAT_KEYS}
        digest.cell_types = dict(top_stats.cell_types)
        digest.top_ports = len(modules[top].ports or [])
        _walk_hierarchy(digest, modules, memo, top)
    digest.modules = {name: int(s.counts.get("cells", 0))
                      for name, s in memo.items()}
    return digest


def _walk_hierarchy(digest: NetlistDigest, modules: Dict[str, Any],
                    memo: Dict[str, _ModuleStats], top: str) -> None:
    queue: List[Tuple[str, str, int]] = [("", top, 0)]
    while queue:
        prefix, module, depth = queue.pop(0)
        if depth >= HIERARCHY_DEPTH:
            continue
        for inst in modules[module].instances.values():
            if inst.cell_type not in modules:
                continue
            path = f"{prefix}/{inst.name}" if prefix else inst.name
            if len(digest.hierarchy) >= MAX_HIERARCHY_PATHS:
                digest.hierarchy_truncated = True
                return
            counts = memo[inst.cell_type].counts
            digest.hierarchy[path] = {k: int(counts.get(k, 0))
                                      for k in STAT_KEYS}
            queue.append((path, inst.cell_type, depth + 1))


def _delta_rows(a: Dict[str, int], b: Dict[str, int],
                limit: int) -> List[Dict[str, Any]]:
    rows = []
    for key in set(a) | set(b):
        va, vb = int(a.get(key, 0)), int(b.get(key, 0))
        if va != vb:
            rows.append({"name": key, "a": va, "b": vb, "delta": vb - va})
    rows.sort(key=lambda r: (-abs(r["delta"]), r["name"]))
    return rows[:limit]


def diff_digests(a: Optional[NetlistDigest], b: Optional[NetlistDigest],
                 rename=None, limit: int = 50) -> Dict[str, Any]:
    """What changed structurally from *a* to *b*.

    *rename* maps an A instance path into B's namespace, so a wrapper
    inserted above a block does not read as that block being removed.
    """
    if a is None or b is None:
        missing = [side for side, d in (("A", a), ("B", b)) if d is None]
        return {"available": False,
                "reason": ("No netlist summary for run "
                           + " and ".join(missing)
                           + " (a report saved by an older version, or its "
                           "netlist file is no longer readable).")}
    rename = rename or (lambda p: p)
    totals = {k: {"a": int(a.totals.get(k, 0)), "b": int(b.totals.get(k, 0)),
                  "delta": int(b.totals.get(k, 0)) - int(a.totals.get(k, 0))}
              for k in STAT_KEYS}
    a_hier = {rename(p): v for p, v in a.hierarchy.items()}
    hier_rows = []
    for path in set(a_hier) | set(b.hierarchy):
        va, vb = a_hier.get(path), b.hierarchy.get(path)
        if va == vb:
            continue
        row = {"path": path,
               "status": ("added" if va is None else
                          "removed" if vb is None else "changed")}
        for k in STAT_KEYS:
            x = int((va or {}).get(k, 0))
            y = int((vb or {}).get(k, 0))
            row[k] = {"a": x, "b": y, "delta": y - x}
        hier_rows.append(row)
    hier_rows.sort(key=lambda r: (-abs(r["cells"]["delta"]),
                                  -abs(r["non_scan"]["delta"]), r["path"]))
    modules_added = sorted(set(b.modules) - set(a.modules))
    modules_removed = sorted(set(a.modules) - set(b.modules))
    return {
        "available": True,
        "top_module": {"a": a.top_module, "b": b.top_module},
        "module_count": {"a": a.module_count, "b": b.module_count,
                         "delta": b.module_count - a.module_count},
        "top_ports": {"a": a.top_ports, "b": b.top_ports,
                      "delta": b.top_ports - a.top_ports},
        "totals": totals,
        "cell_types": _delta_rows(a.cell_types, b.cell_types, limit),
        "modules_added": modules_added[:limit],
        "modules_added_total": len(modules_added),
        "modules_removed": modules_removed[:limit],
        "modules_removed_total": len(modules_removed),
        "hierarchy": hier_rows[:limit],
        "hierarchy_total": len(hier_rows),
        "identical": (not hier_rows and not modules_added
                      and not modules_removed
                      and all(t["delta"] == 0 for t in totals.values())
                      and a.cell_types == b.cell_types),
    }
