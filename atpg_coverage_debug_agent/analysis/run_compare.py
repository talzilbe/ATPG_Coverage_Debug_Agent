"""Compare two ATPG runs and explain why coverage moved between them.

Run A is the baseline and run B the new run. Each side is an analysed
:class:`~atpg_coverage_debug_agent.models.AnalysisReport` (fresh from its
files, or a saved report). The comparison is deterministic and states only
what the inputs show:

* faults are matched by (hierarchy path, stuck value); when B's hierarchy was
  renamed or wrapped, a prefix rename is detected and applied to A's paths;
* every fault whose coverage-loss status or class changed is a *move*, and
  each move is attributed to the first input difference that explains it --
  the fault list, a constraint, a constant driver, scan, ATPG effort or a
  structural change -- or marked unexplained;
* the constraint files, the netlist summaries and the loss hotspots are
  diffed, and every cause is mapped to concrete next steps.

Nothing here predicts a coverage gain: the bridge only counts faults that
already moved, and the gap plan says what to change and re-measure.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ..parser.fault_parser import normalize_object

Key = Tuple[str, str]

#: A side shows this many faults per sample list.
MAX_SAMPLES = 5
#: Loss hotspots are tracked down to this many hierarchy levels.
HOTSPOT_DEPTH = 6
#: Rename detection looks at no more than this many unmatched A paths.
RENAME_SAMPLE = 20000
#: A rename must explain at least this share of the matched sample.
RENAME_MIN_SHARE = 0.05
RENAME_MIN_COUNT = 3

STATUS_LOSS = "loss"
STATUS_OK = "not_loss"
STATUS_ABSENT = "absent"
STATUS_UNKNOWN = "unknown"

#: Why a fault moved. Order is the attribution order.
CAUSES: Dict[str, Dict[str, Any]] = {
    "fault_list_scope": {
        "label": "Fault list scope",
        "worse": "fault is in B's fault list but not in A's (new logic, or a "
                 "different fault model / collapsing)",
        "better": "fault is in A's fault list but not in B's (logic removed, "
                  "or a different fault model / collapsing)",
        "fix_ids": [],
    },
    "constraint_change": {
        "label": "Constraint change",
        "worse": "a constraint added or changed in B reaches the fault",
        "better": "a constraint removed or changed in B used to reach the "
                  "fault",
        "fix_ids": ["pc_relax_to_ct", "pc_waive_named"],
    },
    "unmapped": {
        "label": "Not found in the netlist",
        "worse": "the fault could not be mapped onto B's netlist, so no "
                 "structural reason can be given",
        "better": "the fault could not be mapped onto A's netlist",
        "fix_ids": [],
    },
    "constant_driver": {
        "label": "Constant driver",
        "worse": "the site is driven by a constant (tie cell or tied net) "
                 "in B",
        "better": "the constant that drove the site in A is gone in B",
        "fix_ids": ["tc_tdr_topoff", "tc_input_constraint", "tc_rtl_change"],
    },
    "scan_change": {
        "label": "Scan",
        "worse": "the site is next to a non-scan or unstitched flop in B",
        "better": "the non-scan / unstitched flop next to the site in A is "
                  "scanned in B",
        "fix_ids": ["seq_drc_check", "seq_observe_point"],
    },
    "atpg_effort": {
        "label": "ATPG effort (aborted)",
        "worse": "ATPG aborted on the fault in B (abort limit / effort)",
        "better": "ATPG no longer aborts on the fault in B",
        "fix_ids": ["aab_abort_limit", "aab_control_cutpoint",
                    "aab_observe_cutpoint"],
    },
    "structural": {
        "label": "Netlist change in the region",
        "worse": "the netlist changed in the hierarchy around the fault",
        "better": "the netlist changed in the hierarchy around the fault",
        "fix_ids": ["aab_control_cutpoint", "aab_observe_cutpoint",
                    "generic_review"],
    },
    "unexplained": {
        "label": "No input difference found",
        "worse": "neither the constraints nor the netlist summary differ "
                 "around this fault; the difference is in how ATPG was run "
                 "(settings, patterns, tool version) or in detail the "
                 "inputs do not show",
        "better": "neither the constraints nor the netlist summary differ "
                  "around this fault",
        "fix_ids": ["generic_review"],
    },
}

_ABORT_TOKENS = ("AAB", "EAB")
_SIGNAL_IN_FACT = re.compile(r"signal '([^']+)'")


@dataclass
class RunSide:
    """One run of the comparison."""

    label: str
    report: Any
    #: ``files`` (analysed now), ``report`` (a saved report) or ``current``.
    source: str = "files"
    path: str = ""


@dataclass
class PrefixRename:
    """A hierarchy rename from A's namespace into B's."""

    from_prefix: str
    to_prefix: str
    count: int = 0
    enabled: bool = True

    def as_dict(self) -> Dict[str, Any]:
        return {"from": self.from_prefix, "to": self.to_prefix,
                "count": self.count, "enabled": self.enabled}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PrefixRename":
        return cls(str(data.get("from", "")), str(data.get("to", "")),
                   int(data.get("count", 0) or 0),
                   bool(data.get("enabled", True)))


@dataclass
class FaultMove:
    """One fault whose coverage-loss status or class differs between runs."""

    path: str
    stuck: str
    direction: str  # worse | better | reclassified
    a_class: str
    b_class: str
    a_status: str
    b_status: str
    cause: str
    detail: str = ""
    instance: str = ""
    a_root_cause: str = ""
    b_root_cause: str = ""
    #: Verbatim A-side path, when the rename changed it.
    a_path: str = ""
    constraint: str = ""

    def as_dict(self) -> Dict[str, Any]:
        data = {
            "path": self.path, "stuck": self.stuck,
            "direction": self.direction, "a_class": self.a_class,
            "b_class": self.b_class, "a_status": self.a_status,
            "b_status": self.b_status, "cause": self.cause,
            "detail": self.detail, "instance": self.instance,
            "a_root_cause": self.a_root_cause,
            "b_root_cause": self.b_root_cause,
        }
        if self.a_path and self.a_path != self.path:
            data["a_path"] = self.a_path
        if self.constraint:
            data["constraint"] = self.constraint
        return data


@dataclass
class Comparison:
    """Everything the comparison found, ready to render or hand to the agent."""

    a_label: str
    b_label: str
    sides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    renames: List[PrefixRename] = field(default_factory=list)
    detected_renames: List[PrefixRename] = field(default_factory=list)
    metrics: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    roles: Dict[str, Dict[str, int]] = field(default_factory=dict)
    transitions: Dict[str, int] = field(default_factory=dict)
    categories: List[Dict[str, Any]] = field(default_factory=list)
    moves: List[FaultMove] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    bridge: List[Dict[str, Any]] = field(default_factory=list)
    constraints: Dict[str, Any] = field(default_factory=dict)
    netlist: Dict[str, Any] = field(default_factory=dict)
    hotspots: List[Dict[str, Any]] = field(default_factory=list)
    gap_plan: List[Dict[str, Any]] = field(default_factory=list)
    fix_outcomes: List[Any] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    headlines: List[str] = field(default_factory=list)
    #: Analysed fault model per side, ``{"a": "stuck", "b": "transition"}``.
    fault_models: Dict[str, str] = field(default_factory=dict)
    #: Every path either run quoted, for the agent's path guardrail.
    known_paths: Set[str] = field(default_factory=set, repr=False)

    @property
    def model_mismatch(self) -> bool:
        return len(set(self.fault_models.values())) > 1

    def as_dict(self, max_moves: Optional[int] = None) -> Dict[str, Any]:
        moves = self.moves if max_moves is None else self.moves[:max_moves]
        return {
            "a_label": self.a_label, "b_label": self.b_label,
            "sides": self.sides,
            "renames": [r.as_dict() for r in self.renames],
            "detected_renames": [r.as_dict() for r in self.detected_renames],
            "metrics": self.metrics, "roles": self.roles,
            "transitions": self.transitions, "categories": self.categories,
            "counts": self.counts, "bridge": self.bridge,
            "constraints": self.constraints, "netlist": self.netlist,
            "hotspots": self.hotspots, "gap_plan": self.gap_plan,
            "fix_outcomes": [o.as_dict() if hasattr(o, "as_dict") else o
                             for o in self.fix_outcomes],
            "warnings": list(self.warnings),
            "headlines": list(self.headlines),
            "fault_models": dict(self.fault_models),
            "moves": [m.as_dict() for m in moves],
            "moves_total": len(self.moves),
        }


# ---------------------------------------------------------------------------
# Fault alignment
# ---------------------------------------------------------------------------
def _norm(path: str) -> str:
    return normalize_object(path or "")


def _key_of(fault: Any) -> Key:
    path = getattr(fault, "normalized_object", "") or _norm(fault.fault_object)
    return path, str(getattr(fault, "fault_type", "") or "")


def _side_faults(report: Any) -> Tuple[Dict[Key, Any], Dict[Key, Any], bool]:
    """(loss results by key, other fault records by key, full list known)."""
    loss: Dict[Key, Any] = {}
    for fr in getattr(report, "fault_results", None) or []:
        loss.setdefault(_key_of(fr.fault), fr)
    faults = getattr(report, "faults", None) or []
    total = int(getattr(getattr(report, "summary", None), "total_faults", 0)
                or 0)
    full = len(faults) > len(loss) or (total > 0 and len(faults) >= total)
    other: Dict[Key, Any] = {}
    if full:
        for f in faults:
            key = _key_of(f)
            if key not in loss:
                other.setdefault(key, f)
    return loss, other, full


def _common_suffix(a: List[str], b: List[str]) -> int:
    n = 0
    while n < len(a) and n < len(b) and a[-1 - n] == b[-1 - n]:
        n += 1
    return n


def detect_prefix_map(a_paths: Iterable[str], b_paths: Iterable[str],
                      sample: int = RENAME_SAMPLE) -> List[PrefixRename]:
    """Find hierarchy renames that turn A's paths into B's.

    Paths present in A but not in B are matched to B-only paths with the same
    last three hierarchy components. The differing leading part of each pair,
    plus the first shared component, is a candidate rename; a candidate is
    kept when it explains a real share of the matches, so a few coincidental
    leaf-name matches never invent a rename.
    """
    a_set, b_set = set(a_paths), set(b_paths)
    a_only = sorted(a_set - b_set)
    if not a_only or len(a_only) < max(RENAME_MIN_COUNT, 0.02 * len(a_set)):
        return []
    tails: Dict[Tuple[str, ...], Optional[List[str]]] = {}
    for path in b_set - a_set:
        parts = path.split("/")
        if len(parts) < 3:
            continue
        tail = tuple(parts[-3:])
        tails[tail] = None if tail in tails else parts
    pairs: Counter = Counter()
    matched = 0
    step = max(1, len(a_only) // sample)
    for path in a_only[::step]:
        parts = path.split("/")
        if len(parts) < 3:
            continue
        b_parts = tails.get(tuple(parts[-3:]))
        if not b_parts:
            continue
        common = _common_suffix(parts, b_parts)
        head_a, head_b = parts[:-common], b_parts[:-common]
        if head_a == head_b:
            continue
        if head_a:
            src, dst = "/".join(head_a), "/".join(head_b)
        else:
            # B wrapped A's top level: anchor on the first shared component.
            shared = parts[0]
            src, dst = shared, "/".join(head_b + [shared])
        pairs[(src, dst)] += 1
        matched += 1
    if not matched:
        return []
    floor = max(RENAME_MIN_COUNT, RENAME_MIN_SHARE * matched)
    best: Dict[str, PrefixRename] = {}
    for (src, dst), count in pairs.most_common():
        if count < floor:
            break
        if src not in best:
            best[src] = PrefixRename(src, dst, count * step)
    return sorted(best.values(), key=lambda r: -r.count)


def make_renamer(renames: Iterable[PrefixRename],
                 targets: Optional[Set[str]] = None) -> Callable[[str], str]:
    """A function mapping an A path into B's namespace.

    With *targets* (the paths B has) a path is renamed only when it is not
    already one of B's paths and the renamed path is, so a rename can never
    break a match that held without it.
    """
    active = sorted((r for r in renames if r.enabled and r.from_prefix),
                    key=lambda r: -len(r.from_prefix))
    if not active:
        return lambda path: path

    def rename(path: str) -> str:
        if targets is not None and path in targets:
            return path
        for r in active:
            if path == r.from_prefix or path.startswith(r.from_prefix + "/"):
                new = r.to_prefix + path[len(r.from_prefix):]
                if targets is None or new in targets:
                    return new
        return path
    return rename


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _enum(v: Any) -> str:
    return str(getattr(v, "value", v) or "")


def _role(dotted: Optional[str]) -> str:
    if not dotted:
        return ""
    from ..config.analysis_config import get_config
    return get_config().role_of(dotted).value


def _prefixes(path: str, depth: int = HOTSPOT_DEPTH) -> List[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, min(len(parts), depth + 1))]


def _metric_block(report: Any) -> Dict[str, Any]:
    stats = getattr(report, "statistics", None)
    if stats is None:
        return {}
    try:
        return stats.metrics()
    except Exception:  # noqa: BLE001
        return {}


def _header(report: Any) -> Dict[str, Any]:
    header = getattr(report, "fault_list_header", None)
    if header is None:
        return {}
    return {"fault_models": list(header.fault_models or []),
            "fault_collapsing": header.fault_collapsing,
            "collapsing_label": header.collapsing_label}


def _side_info(side: RunSide, full: bool) -> Dict[str, Any]:
    r = side.report
    sources = dict(getattr(r, "sources", None) or {})
    summary = getattr(r, "summary", None)
    return {
        "label": side.label,
        "source": side.source,
        "report_path": side.path,
        "design": sources.get("design"),
        "netlist": sources.get("netlist"),
        "faults": sources.get("faults"),
        "constraints": sources.get("constraints"),
        "total_faults": int(getattr(summary, "total_faults", 0) or 0),
        "loss_count": int(getattr(summary, "coverage_loss_count", 0) or 0),
        "constraint_count": len(getattr(r, "constraints", None) or []),
        "full_fault_list": full,
        "fault_list": _header(r),
        "edited": bool(getattr(r, "edits", None)),
    }


# ---------------------------------------------------------------------------
# Constraints
# ---------------------------------------------------------------------------
def _constraint_key(c: Any, rename: Callable[[str], str]) -> Tuple[str, str]:
    directive = (getattr(c, "directive", "") or getattr(c, "kind", "")
                 or "").strip().lower()
    signal = (getattr(c, "normalized_signal", None) or getattr(c, "signal", None)
              or "")
    signal = rename(_norm(signal)) if signal else ""
    if not signal:
        signal = " ".join(sorted((getattr(c, "options", None) or {}).keys()))
    return directive, signal


def _constraint_value(c: Any) -> str:
    parts = []
    if getattr(c, "value", None):
        parts.append(str(c.value))
    for k, v in sorted((getattr(c, "options", None) or {}).items()):
        parts.append(f"{k} {v}".strip())
    if getattr(c, "conditional", False):
        parts.append("(conditional)")
    return " ".join(parts)


def diff_constraints(a: Iterable[Any], b: Iterable[Any],
                     rename: Callable[[str], str]) -> Dict[str, Any]:
    """Added / removed / changed directives from A to B."""
    def index(records: Iterable[Any], ren) -> Dict[Tuple[str, str], List[Any]]:
        out: Dict[Tuple[str, str], List[Any]] = defaultdict(list)
        for c in records or []:
            out[_constraint_key(c, ren)].append(c)
        return out

    ia, ib = index(a, rename), index(b, lambda p: p)
    rows: List[Dict[str, Any]] = []
    unchanged = 0
    for key in sorted(set(ia) | set(ib)):
        ca, cb = ia.get(key, []), ib.get(key, [])
        va = sorted({_constraint_value(c) for c in ca})
        vb = sorted({_constraint_value(c) for c in cb})
        if ca and cb and va == vb:
            unchanged += 1
            continue
        status = "added" if not ca else "removed" if not cb else "changed"
        rows.append({
            "directive": key[0], "signal": key[1], "status": status,
            "a": "; ".join(va) if ca else None,
            "b": "; ".join(vb) if cb else None,
            "a_text": (ca[0].raw_text.strip() if ca else ""),
            "b_text": (cb[0].raw_text.strip() if cb else ""),
            "a_line": (ca[0].line_number if ca else None),
            "b_line": (cb[0].line_number if cb else None),
            "faults_worse": 0, "faults_better": 0,
        })
    return {"rows": rows, "unchanged": unchanged,
            "added": sum(1 for r in rows if r["status"] == "added"),
            "removed": sum(1 for r in rows if r["status"] == "removed"),
            "changed": sum(1 for r in rows if r["status"] == "changed")}


class _ConstraintMatcher:
    """Find which changed constraint reaches a fault."""

    def __init__(self, rows: List[Dict[str, Any]], statuses: Set[str]) -> None:
        self.by_signal: Dict[str, Dict[str, Any]] = {}
        self.by_leaf: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            if row["status"] not in statuses or not row["signal"]:
                continue
            if " " in row["signal"]:
                continue
            self.by_signal.setdefault(row["signal"], row)
            self.by_leaf.setdefault(row["signal"].split("/")[-1], row)

    def match(self, path: str, fr: Any) -> Optional[Dict[str, Any]]:
        if not self.by_signal or fr is None:
            return None
        for p in _prefixes(path, depth=64):
            if p in self.by_signal:
                return self.by_signal[p]
        mapping = getattr(fr, "mapping", None)
        inst = getattr(mapping, "instance_name", None)
        if inst and inst in self.by_signal:
            return self.by_signal[inst]
        for name in getattr(fr, "fan_in", None) or []:
            row = self.by_signal.get(name) or self.by_leaf.get(name)
            if row:
                return row
        for fact in getattr(fr, "observed_facts", None) or []:
            for sig in _SIGNAL_IN_FACT.findall(fact):
                sig = _norm(sig)
                row = self.by_signal.get(sig) or self.by_leaf.get(
                    sig.split("/")[-1])
                if row:
                    return row
        return None


def _global_effort_change(rows: List[Dict[str, Any]]) -> str:
    for row in rows:
        if "abort" in (row["signal"] or "") or "atpg_limits" in row["directive"]:
            return (f"{row['directive']} changed: "
                    f"{row['a'] or '(none)'} -> {row['b'] or '(none)'}")
    return ""


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------
def _is_tied(fr: Any) -> bool:
    return bool(getattr(fr, "tie_driver", None)) or _enum(
        getattr(fr, "root_cause", "")) == "tied_or_constant_hardware"


def _is_scan(fr: Any) -> bool:
    # scan_cell_state alone also says non_scan for combinational cells.
    rc = _enum(getattr(fr, "root_cause", ""))
    return rc in ("scan_to_non_scan_boundary", "non_scan_blocks_propagation",
                  "scan_capable_but_not_chain_connected")


def _is_aborted(dotted: str) -> bool:
    sub = (dotted or "").split(".", 1)
    return len(sub) == 2 and any(t in sub[1].upper() for t in _ABORT_TOKENS)


def _mapped(fr: Any) -> bool:
    known = getattr(fr, "connectivity_known", None)
    return True if known is None else bool(known)


class _RegionIndex:
    """Hierarchy paths whose netlist content changed."""

    def __init__(self, changed: Set[str]) -> None:
        self.changed = changed

    def hit(self, path: str) -> str:
        if not self.changed:
            return ""
        parts = path.split("/")
        for start in (0, 1):
            for p in _prefixes("/".join(parts[start:]), depth=8):
                if p in self.changed:
                    return p
        return ""


def _attribute(direction: str, path: str, status_other: str, fr: Any,
               dotted: str, matcher: _ConstraintMatcher, region: _RegionIndex,
               effort_note: str) -> Tuple[str, str, str]:
    """(cause, detail, constraint text) for one move."""
    if status_other == STATUS_ABSENT:
        side = "A" if direction == "worse" else "B"
        return "fault_list_scope", f"not in run {side}'s fault list", ""
    row = matcher.match(path, fr)
    if row is not None:
        text = row["b_text"] or row["a_text"]
        verb = {"added": "added in B", "removed": "removed in B",
                "changed": "changed in B"}[row["status"]]
        key = "faults_worse" if direction != "better" else "faults_better"
        row[key] += 1
        return ("constraint_change",
                f"{row['directive']} {row['signal']} ({verb})", text)
    if fr is not None and not _mapped(fr):
        return "unmapped", "fault object not found in the netlist", ""
    if fr is not None and _is_tied(fr):
        tie = getattr(fr, "tie_driver", None) or {}
        where = tie.get("instance") or tie.get("cell_type") or ""
        return "constant_driver", (f"constant driver {where}".strip()), ""
    if fr is not None and _is_scan(fr):
        return ("scan_change",
                _enum(getattr(fr, "root_cause", "")) or "non-scan neighbour",
                "")
    if _is_aborted(dotted):
        return "atpg_effort", effort_note or f"{dotted}: ATPG aborted", ""
    hit = region.hit(path)
    if hit:
        return "structural", f"netlist changed under {hit}", ""
    return "unexplained", "", ""


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------
def compare_runs(a: RunSide, b: RunSide,
                 renames: Optional[List[PrefixRename]] = None,
                 progress: Optional[Callable[[str], None]] = None
                 ) -> Comparison:
    """Compare run *a* (baseline) with run *b* (new).

    *renames* None detects hierarchy renames automatically; a list (possibly
    empty, or with entries disabled) is used as given.
    """
    def say(msg: str) -> None:
        if progress:
            progress(msg)

    say("Matching faults between the runs")
    a_loss, a_other, a_full = _side_faults(a.report)
    b_loss, b_other, b_full = _side_faults(b.report)
    a_paths = {k[0] for k in a_loss} | {k[0] for k in a_other}
    b_paths = {k[0] for k in b_loss} | {k[0] for k in b_other}
    detected = detect_prefix_map(a_paths, b_paths)
    use = detected if renames is None else list(renames)
    rename = make_renamer(use, b_paths)
    b_signals = {_norm(getattr(c, "normalized_signal", None)
                       or getattr(c, "signal", None) or "")
                 for c in getattr(b.report, "constraints", None) or []}
    rename_signal = make_renamer(use, b_signals)

    comp = Comparison(a_label=a.label, b_label=b.label,
                      renames=use, detected_renames=detected)
    comp.sides = {"a": _side_info(a, a_full), "b": _side_info(b, b_full)}

    a_orig: Dict[Key, str] = {}

    def remap(d: Dict[Key, Any]) -> Dict[Key, Any]:
        out: Dict[Key, Any] = {}
        for (path, stuck), v in d.items():
            new = rename(path)
            out.setdefault((new, stuck), v)
            if new != path:
                a_orig[(new, stuck)] = path
        return out

    a_loss, a_other = remap(a_loss), remap(a_other)
    applied = Counter()
    for new, old in ((k[0], v) for k, v in a_orig.items()):
        for r in use:
            if old == r.from_prefix or old.startswith(r.from_prefix + "/"):
                applied[(r.from_prefix, r.to_prefix)] += 1
                break
    for r in use:
        r.count = applied.get((r.from_prefix, r.to_prefix), 0)

    def status(loss, other, full, key) -> Tuple[str, str]:
        if key in loss:
            return STATUS_LOSS, loss[key].fault.dotted_class
        if key in other:
            return STATUS_OK, other[key].dotted_class
        return (STATUS_ABSENT if full else STATUS_UNKNOWN), ""

    say("Comparing the constraint files")
    comp.constraints = diff_constraints(
        getattr(a.report, "constraints", None) or [],
        getattr(b.report, "constraints", None) or [], rename_signal)
    rows = comp.constraints["rows"]
    worse_matcher = _ConstraintMatcher(rows, {"added", "changed"})
    better_matcher = _ConstraintMatcher(rows, {"removed", "changed"})
    effort_note = _global_effort_change(rows)

    say("Comparing the netlists")
    from .netlist_digest import diff_digests
    digest_a = getattr(a.report, "netlist_digest", None)
    digest_b = getattr(b.report, "netlist_digest", None)
    rename_hier = make_renamer(
        use, set(getattr(digest_b, "hierarchy", None) or {}))
    comp.netlist = diff_digests(digest_a, digest_b, rename=rename_hier,
                                limit=10 ** 6)
    changed_regions = {r["path"] for r in comp.netlist.get("hierarchy", [])}
    region = _RegionIndex(changed_regions)
    if comp.netlist.get("available"):
        # Only the top rows are shown; the full list was needed for regions.
        comp.netlist["hierarchy"] = comp.netlist["hierarchy"][:50]
        comp.netlist["cell_types"] = comp.netlist["cell_types"][:50]

    say("Attributing every moved fault")
    moves: List[FaultMove] = []
    unchanged = 0
    for key in sorted(set(a_loss) | set(b_loss)):
        sa, ca = status(a_loss, a_other, a_full, key)
        sb, cb = status(b_loss, b_other, b_full, key)
        if sa == STATUS_LOSS and sb == STATUS_LOSS:
            if ca == cb:
                unchanged += 1
                continue
            direction, fr, other_status = "reclassified", b_loss[key], sb
            cause = _attribute(direction, key[0], other_status, fr, cb,
                               worse_matcher, region, effort_note)
        elif sb == STATUS_LOSS:
            direction, fr = "worse", b_loss[key]
            cause = _attribute(direction, key[0], sa, fr, cb, worse_matcher,
                               region, effort_note)
        else:
            direction, fr = "better", a_loss[key]
            cause = _attribute(direction, key[0], sb, fr, ca, better_matcher,
                               region, effort_note)
        fa, fb = a_loss.get(key), b_loss.get(key)
        moves.append(FaultMove(
            path=key[0], stuck=key[1], direction=direction,
            a_class=ca, b_class=cb, a_status=sa, b_status=sb,
            cause=cause[0], detail=cause[1], constraint=cause[2],
            instance=(getattr(fr.mapping, "instance_name", "") or ""),
            a_root_cause=_enum(getattr(fa, "root_cause", "")) if fa else "",
            b_root_cause=_enum(getattr(fb, "root_cause", "")) if fb else "",
            a_path=a_orig.get(key, ""),
        ))
    order = {"worse": 0, "reclassified": 1, "better": 2}
    moves.sort(key=lambda m: (order[m.direction], m.cause, m.path))
    comp.moves = moves

    by_dir = Counter(m.direction for m in moves)
    comp.counts = {
        "a_loss": len(a_loss), "b_loss": len(b_loss),
        "worse": by_dir["worse"], "better": by_dir["better"],
        "reclassified": by_dir["reclassified"], "unchanged_loss": unchanged,
        "net_loss_delta": len(b_loss) - len(a_loss),
        "renamed_a_paths": len(set(a_orig.values())),
    }

    say("Summarising coverage, categories and hotspots")
    _fill_metrics(comp, a.report, b.report)
    _fill_transitions(comp, a_loss, a_other, a_full, b_loss, b_other, b_full)
    _fill_categories(comp, a.report, b.report)
    _fill_bridge(comp)
    _fill_hotspots(comp, a_loss, b_loss)
    _fill_warnings(comp, a, b, a_full, b_full)
    _fill_gap_plan(comp, b.report)
    try:
        from .fix_history import evaluate_fix_outcomes
        comp.fix_outcomes = evaluate_fix_outcomes(a.report, b.report)
    except Exception:  # noqa: BLE001
        comp.fix_outcomes = []
    _fill_headlines(comp)
    _fill_known_paths(comp, a.report, b.report)
    return comp


def _fill_metrics(comp: Comparison, ra: Any, rb: Any) -> None:
    ma, mb = _metric_block(ra), _metric_block(rb)
    for name in ("test_coverage", "fault_coverage", "atpg_effectiveness",
                 "total_faults"):
        va, vb = ma.get(name), mb.get(name)
        delta = (None if va is None or vb is None
                 else round(vb - va, 4))
        comp.metrics[name] = {"a": va, "b": vb, "delta": delta}
    la = int(getattr(ra.summary, "coverage_loss_count", 0) or 0)
    lb = int(getattr(rb.summary, "coverage_loss_count", 0) or 0)
    comp.metrics["coverage_loss"] = {"a": la, "b": lb, "delta": lb - la}
    roles_a, roles_b = ma.get("roles") or {}, mb.get("roles") or {}
    for role in sorted(set(roles_a) | set(roles_b)):
        x, y = int(roles_a.get(role, 0)), int(roles_b.get(role, 0))
        comp.roles[role] = {"a": x, "b": y, "delta": y - x}
    comp.metrics["formulas"] = {"a": ma.get("formulas", {}),
                                "b": mb.get("formulas", {})}


def _status_role(status: str, dotted: str) -> str:
    if status == STATUS_ABSENT:
        return "not in list"
    if status == STATUS_UNKNOWN:
        return "not loss (class not saved)"
    return _role(dotted) or "?"


def _fill_transitions(comp: Comparison, a_loss, a_other, a_full,
                      b_loss, b_other, b_full) -> None:
    def side(key, loss, other, full) -> Tuple[str, str]:
        if key in loss:
            return STATUS_LOSS, loss[key].fault.dotted_class
        if key in other:
            return STATUS_OK, other[key].dotted_class
        return (STATUS_ABSENT if full else STATUS_UNKNOWN), ""

    if a_full and b_full:
        keys: Iterable[Key] = (set(a_loss) | set(a_other) | set(b_loss)
                               | set(b_other))
    else:
        keys = set(a_loss) | set(b_loss)
    counts: Counter = Counter()
    for key in keys:
        ra = _status_role(*side(key, a_loss, a_other, a_full))
        rb = _status_role(*side(key, b_loss, b_other, b_full))
        counts[f"{ra} -> {rb}"] += 1
    comp.transitions = dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _fill_categories(comp: Comparison, ra: Any, rb: Any) -> None:
    def counts(report) -> Dict[str, int]:
        stats = getattr(report, "statistics", None)
        if stats is not None:
            return {s.subclass_id: s.count for s in stats.subclass_stats}
        return dict(getattr(report.summary, "subtype_counts", {}) or {})

    ca, cb = counts(ra), counts(rb)
    inflow: Dict[str, Counter] = defaultdict(Counter)
    outflow: Dict[str, Counter] = defaultdict(Counter)
    for m in comp.moves:
        if m.b_status == STATUS_LOSS:
            inflow[m.b_class][m.cause] += 1
        if m.a_status == STATUS_LOSS:
            outflow[m.a_class][m.cause] += 1
    rows = []
    for sub in set(ca) | set(cb):
        a_n, b_n = int(ca.get(sub, 0)), int(cb.get(sub, 0))
        role = _role(sub)
        if a_n == b_n and not inflow.get(sub) and not outflow.get(sub):
            continue
        cause_in = inflow.get(sub, Counter()).most_common(1)
        cause_out = outflow.get(sub, Counter()).most_common(1)
        rows.append({
            "subclass": sub, "role": role,
            "loss": role in ("AU", "ND"),
            "a": a_n, "b": b_n, "delta": b_n - a_n,
            "moved_in": sum(inflow.get(sub, Counter()).values()),
            "moved_out": sum(outflow.get(sub, Counter()).values()),
            "main_cause_in": cause_in[0][0] if cause_in else "",
            "main_cause_out": cause_out[0][0] if cause_out else "",
        })
    rows.sort(key=lambda r: (not r["loss"], -abs(r["delta"]), r["subclass"]))
    comp.categories = rows


def _fill_bridge(comp: Comparison) -> None:
    worse: Counter = Counter()
    better: Counter = Counter()
    for m in comp.moves:
        if m.direction == "worse":
            worse[m.cause] += 1
        elif m.direction == "better":
            better[m.cause] += 1
    rows = []
    for cause in CAUSES:
        w, b = worse.get(cause, 0), better.get(cause, 0)
        if not w and not b:
            continue
        rows.append({"cause": cause, "label": CAUSES[cause]["label"],
                     "worse": w, "better": b, "net": w - b})
    rows.sort(key=lambda r: -abs(r["net"]))
    comp.bridge = rows


def _fill_hotspots(comp: Comparison, a_loss: Dict[Key, Any],
                   b_loss: Dict[Key, Any]) -> None:
    ca: Counter = Counter()
    cb: Counter = Counter()
    for (path, _s) in a_loss:
        ca.update(_prefixes(path))
    for (path, _s) in b_loss:
        cb.update(_prefixes(path))
    delta = {p: cb.get(p, 0) - ca.get(p, 0) for p in set(ca) | set(cb)}
    children: Dict[str, List[str]] = defaultdict(list)
    for p in delta:
        if "/" in p:
            children[p.rsplit("/", 1)[0]].append(p)
    floor = max(2, int(0.01 * max(len(a_loss), len(b_loss), 1)))
    rows = []
    for p, d in delta.items():
        if abs(d) < floor:
            continue
        # A parent whose change sits almost entirely in one child is shown as
        # that child instead.
        if any(abs(delta[c]) >= 0.9 * abs(d) and (delta[c] > 0) == (d > 0)
               for c in children.get(p, [])):
            continue
        rows.append({"path": p, "a": ca.get(p, 0), "b": cb.get(p, 0),
                     "delta": d})
    rows.sort(key=lambda r: (-abs(r["delta"]), r["path"]))
    comp.hotspots = rows[:30]


def _fill_warnings(comp: Comparison, a: RunSide, b: RunSide,
                   a_full: bool, b_full: bool) -> None:
    w = comp.warnings
    from .fault_model import model_of, model_title
    comp.fault_models = {"a": model_of(a.report), "b": model_of(b.report)}
    if comp.model_mismatch:
        w.append(
            f"Run A is {model_title(comp.fault_models['a'])} and run B is "
            f"{model_title(comp.fault_models['b'])}: different fault models. "
            "Their faults, classes and coverage are not comparable; compare "
            "runs of the same model.")
    ha, hb = comp.sides["a"]["fault_list"], comp.sides["b"]["fault_list"]
    if ha and hb:
        if ha.get("fault_models") != hb.get("fault_models"):
            w.append(f"The fault lists declare different fault models "
                     f"(A: {ha.get('fault_models')}, B: "
                     f"{hb.get('fault_models')}); coverage figures are not "
                     "directly comparable.")
        if ha.get("fault_collapsing") != hb.get("fault_collapsing"):
            w.append(f"Fault collapsing differs (A: "
                     f"{ha.get('collapsing_label')}, B: "
                     f"{hb.get('collapsing_label')}); fault counts change "
                     "for that reason alone.")
    for side, full in (("A", a_full), ("B", b_full)):
        if not full:
            w.append(f"Run {side} is a saved report, which stores only its "
                     "coverage-loss faults: a fault that was not loss there "
                     "shows as 'not loss (class not saved)' and the fault "
                     "list scope cannot be checked for it.")
    for side, run in (("A", a), ("B", b)):
        if getattr(run.report, "edits", None):
            w.append(f"Run {side} has waived faults (Edit Report); waived "
                     "faults are left out of its side of the comparison.")
    ta = comp.sides["a"]["total_faults"]
    tb = comp.sides["b"]["total_faults"]
    if ta and tb and abs(tb - ta) > 0.1 * max(ta, tb):
        w.append(f"The fault lists differ in size by more than 10% "
                 f"({ta:,} vs {tb:,}): part of the coverage change is a "
                 "change of fault population, not of testability.")
    active = [r for r in comp.renames if r.enabled]
    if active:
        w.append("Hierarchy renames applied to run A's paths: "
                 + "; ".join(f"{r.from_prefix} -> {r.to_prefix}"
                             for r in active)
                 + ". Turn them off in the matching row if they are wrong.")
    if not comp.netlist.get("available"):
        w.append(comp.netlist.get("reason", "No netlist comparison."))


def _top_constraints(comp: Comparison, key: str, n: int = 5
                     ) -> List[Dict[str, Any]]:
    rows = [r for r in comp.constraints.get("rows", []) if r[key] > 0]
    rows.sort(key=lambda r: -r[key])
    return rows[:n]


def _fix_commands(fix_ids: List[str]) -> Tuple[List[str], List[str]]:
    from ..knowledge.fixes import FIX_CATALOG
    titles, commands = [], []
    for fid in fix_ids:
        fix = FIX_CATALOG.get(fid)
        if fix is None:
            continue
        titles.append(fix.title)
        commands.extend(fix.commands)
    return titles, commands


def _fill_gap_plan(comp: Comparison, rb: Any) -> None:
    worse = defaultdict(list)
    for m in comp.moves:
        if m.direction in ("worse", "reclassified") and m.b_status == STATUS_LOSS:
            worse[m.cause].append(m)
    plan: List[Dict[str, Any]] = []
    for cause, moves in sorted(worse.items(), key=lambda kv: -len(kv[1])):
        info = CAUSES[cause]
        steps: List[str] = []
        if cause == "fault_list_scope":
            steps.append("Confirm both fault lists use the same fault model "
                         "and collapsing (see the warnings).")
            if comp.netlist.get("modules_added"):
                steps.append("These faults sit in logic that is new in B "
                             "(see the Netlist view); debug them as B's own "
                             "coverage loss on the Triage tab.")
        elif cause == "constraint_change":
            for row in _top_constraints(comp, "faults_worse"):
                steps.append(
                    f"Review `{row['b_text'] or row['a_text']}` "
                    f"({row['status']} in B, line {row['b_line'] or '-'}): "
                    f"{row['faults_worse']} fault(s) lost coverage through "
                    "it. If B does not need it, remove it; otherwise relax "
                    "it to CT0/CT1 or top it off with the opposite value.")
        elif cause == "constant_driver":
            ties = Counter(m.detail for m in moves).most_common(3)
            for detail, n in ties:
                steps.append(f"{n} fault(s): {detail}. Find what makes it "
                             "constant in B (a new tie cell, a TDR or an "
                             "unconstrained input) and top it off or "
                             "escalate it.")
        elif cause == "scan_change":
            steps.append("Check scan insertion / stitching for the flops "
                         "next to these faults; compare the non-scan flop "
                         "count in the Netlist view.")
        elif cause == "atpg_effort":
            if any(m.detail and "->" in m.detail for m in moves):
                steps.append(moves[0].detail
                             + " -- restore the previous ATPG limits.")
            steps.append("Raise the abort limit for a top-off run or add a "
                         "control/observe cut-point on the hotspot.")
        elif cause == "structural":
            regions = Counter(m.detail for m in moves).most_common(3)
            for detail, n in regions:
                steps.append(f"{n} fault(s): {detail}. Diff that block's "
                             "netlist between the runs.")
        elif cause == "unmapped":
            steps.append("Check that B's netlist is the one its fault list "
                         "was generated on.")
        else:
            steps.append("Run analyze_fault on a few of these faults in both "
                         "runs: the inputs here show no difference, so the "
                         "cause is in how ATPG was run.")
        titles, commands = _fix_commands(info["fix_ids"])
        plan.append({
            "cause": cause, "label": info["label"], "faults": len(moves),
            "why": info["worse"], "steps": steps,
            "fixes": titles, "commands": commands,
            "samples": [m.path for m in moves[:MAX_SAMPLES]],
        })
    grown = {r["subclass"] for r in comp.categories
             if r["loss"] and r["delta"] > 0}
    from .fix_plan_edits import effective_plan
    try:
        plan_recs = [r for r in effective_plan(rb)
                     if r.subclass_id in grown
                     and not getattr(r, "superseded", False)]
    except Exception:  # noqa: BLE001
        plan_recs = []
    recs, seen = [], set()
    for rec in plan_recs:
        if rec.subclass_id not in seen and len(recs) < 3:
            seen.add(rec.subclass_id)
            recs.append(rec)
    for rec in recs:
        plan.append({
            "cause": "b_fix_plan", "label": f"B fix plan #{rec.rank}",
            "faults": 0, "why": f"category {rec.subclass_id} grew in B",
            "steps": [rec.fix.title], "fixes": [rec.fix.title],
            "commands": list(rec.fix.commands), "samples": [],
        })
    comp.gap_plan = plan


def _fmt_pct(v: Optional[float]) -> str:
    return "n/a" if v is None else f"{v:.2f}%"


def _fill_headlines(comp: Comparison) -> None:
    tc = comp.metrics.get("test_coverage", {})
    lines = []
    if tc.get("a") is not None and tc.get("b") is not None:
        d = tc["delta"]
        word = "rose" if d > 0 else "dropped" if d < 0 else "did not change"
        lines.append(f"Test coverage {word}: {_fmt_pct(tc['a'])} -> "
                     f"{_fmt_pct(tc['b'])} ({d:+.2f} points).")
    c = comp.counts
    lines.append(f"{c['worse']:,} fault(s) became coverage loss, "
                 f"{c['better']:,} stopped being loss, "
                 f"{c['reclassified']:,} changed loss category.")
    worst = [r for r in comp.bridge if r["net"] > 0]
    if worst:
        r = worst[0]
        lines.append(f"Main driver of new loss: {r['label']} "
                     f"({r['worse']:,} fault(s) lost, {r['better']:,} "
                     "recovered).")
    best = [r for r in comp.bridge if r["net"] < 0]
    if best:
        r = best[0]
        lines.append(f"Main driver of recovered coverage: {r['label']} "
                     f"({r['better']:,} fault(s)).")
    comp.headlines = lines
    if comp.model_mismatch:
        comp.headlines.insert(0, "Not comparable: run A and run B use "
                                 "different fault models (stuck-at vs "
                                 "at-speed).")


def _fill_known_paths(comp: Comparison, ra: Any, rb: Any) -> None:
    paths: Set[str] = set()
    for report in (ra, rb):
        for fr in getattr(report, "fault_results", None) or []:
            paths.add(fr.fault.fault_object)
            if getattr(fr.mapping, "instance_name", None):
                paths.add(fr.mapping.instance_name)
        for c in getattr(report, "constraints", None) or []:
            if getattr(c, "signal", None):
                paths.add(c.signal)
    for m in comp.moves:
        paths.add(m.path)
        if m.a_path:
            paths.add(m.a_path)
    for row in comp.hotspots:
        paths.add(row["path"])
    for row in comp.netlist.get("hierarchy", []) or []:
        paths.add(row["path"])
    for r in comp.renames:
        paths.update((r.from_prefix, r.to_prefix))
    comp.known_paths = paths


# ---------------------------------------------------------------------------
# Queries (agent tool + GUI share these)
# ---------------------------------------------------------------------------
def filter_moves(moves: Iterable[Dict[str, Any]], direction: str = "",
                 cause: str = "", subclass: str = "", path: str = ""
                 ) -> List[Dict[str, Any]]:
    """Moves (as dicts) matching every given filter."""
    sub = subclass.strip().upper()
    out = []
    for m in moves:
        if direction and m["direction"] != direction:
            continue
        if cause and m["cause"] != cause:
            continue
        if sub and sub not in ((m["a_class"] or "").upper(),
                               (m["b_class"] or "").upper()):
            continue
        if path and path not in m["path"] and path not in m.get("a_path", ""):
            continue
        out.append(m)
    return out


def ensure_digest(report: Any) -> None:
    """Rebuild a missing netlist summary from the report's netlist file."""
    if getattr(report, "netlist_digest", None) is not None:
        return
    from .netlist_digest import build_digest
    netlist = getattr(report, "netlist", None)
    if netlist is None:
        import os
        path = (getattr(report, "sources", None) or {}).get("netlist")
        if not path or not os.path.isfile(path):
            return
        from ..parser import netlist_cache
        try:
            netlist, _origin = netlist_cache.load_or_parse(path)
        except Exception:  # noqa: BLE001
            return
    try:
        report.netlist_digest = build_digest(netlist)
    except Exception:  # noqa: BLE001
        report.netlist_digest = None
