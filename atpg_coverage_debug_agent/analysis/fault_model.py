"""Which fault model a fault list holds: stuck-at or transition (at-speed).

The structural analysis is the same for both models; what differs is how the
values 0/1 are named, which run settings shape the coverage, and which fixes
apply. Stuck-at stays the default whenever nothing says otherwise.
"""

from __future__ import annotations

import glob
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger(__name__)

STUCK = "stuck"
TRANSITION = "transition"

#: Fault-model names and run/path words, mapped to a model.
_ALIASES = {
    "stuck": STUCK, "stuck_at": STUCK, "stuck-at": STUCK, "stuckat": STUCK,
    "saf": STUCK, "sa": STUCK,
    "transition": TRANSITION, "atspeed": TRANSITION, "at_speed": TRANSITION,
    "at-speed": TRANSITION, "tdf": TRANSITION, "delay": TRANSITION,
}

#: Files a run folder may hold that carry secrets; never opened.
SECRET_FILES = frozenset({"all_environment_variable.tcl",
                          "sage_only_env_vars_setup.tcl",
                          "load_flat_model.do"})

#: Larger files are not scanned for run settings.
MAX_SCAN_BYTES = 4_000_000
#: At most this many at-speed settings are kept.
MAX_SETTINGS = 12
#: How far above the fault list a run's mode folder may sit.
_RUN_CLIMB = 3

_FAULT_TYPE_LINE = re.compile(
    r"^\s*(?:set_fault_type|set\s+fault\s+type)\s+(?:-\w+\s+)*([A-Za-z_]+)",
    re.I)
_FAULT_MODE_VAR = re.compile(
    r"ATPG_FAULT_MODE\)?\s*\"?\s*([A-Za-z0-9_]+)", re.I)
_SETTING_LINE = re.compile(
    r"^\s*(?:set_transition_holdpi|set\s+transition\s+holdpi|"
    r"set_split_capture_cycle|set\s+split\s+capture|"
    r"set_clock_restriction|set\s+clock\s+restriction|"
    r"set_output_masks|set\s+output\s+masks|"
    r"set_external_capture_options|set_capture_procedures|"
    r"set_fault_sampling|add_false_paths|read_sdc|"
    r"set_clock_off_simulation|set_pattern_type)\b", re.I)


def normalize_model(name: Optional[str]) -> str:
    """``stuck`` / ``transition`` / another lower-case model name / ``""``."""
    text = str(name or "").strip().strip('"').lower()
    if not text:
        return ""
    return _ALIASES.get(text, text.replace(" ", "_"))


def model_title(model: str) -> str:
    """Human name of *model* for titles."""
    model = normalize_model(model) or STUCK
    if model == STUCK:
        return "Stuck-at"
    if model == TRANSITION:
        return "Transition (at-speed)"
    return model.replace("_", " ").capitalize()


def value_label(model: str, value: str, long: bool = False) -> str:
    """How fault value 0/1 reads under *model* (sa0 / slow-to-rise ...)."""
    value = str(value or "").strip()
    if normalize_model(model) == TRANSITION and value in ("0", "1"):
        if long:
            return "slow-to-rise" if value == "0" else "slow-to-fall"
        return "str" if value == "0" else "stf"
    if long:
        return f"stuck-at-{value}"
    return f"sa{value}"


def split_label(model: str) -> str:
    """Name of the 0/1 split, e.g. ``stuck-at`` or ``slow-to-rise/fall``."""
    if normalize_model(model) == TRANSITION:
        return "slow-to-rise / slow-to-fall"
    return "stuck-at"


@dataclass
class FaultModelInfo:
    """The analysed fault model and how it was decided."""

    model: str = STUCK
    #: ``header`` / ``run`` / ``path`` / ``user`` / ``assumed``.
    source: str = "assumed"
    evidence: str = ""
    #: Every model the fault list declared, as written there.
    models_in_file: List[str] = field(default_factory=list)
    #: The declared name whose faults were analysed when there were several.
    analysed_name: str = ""
    #: At-speed run settings read from the run's dofiles, verbatim.
    settings: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def is_transition(self) -> bool:
        return self.model == TRANSITION

    @property
    def title(self) -> str:
        return model_title(self.model)

    def describe(self) -> str:
        how = {"header": "declared in the fault list",
               "run": "read from the run folder",
               "path": "guessed from the file and folder names",
               "user": "chosen by the user",
               "assumed": "assumed (nothing said otherwise)"}.get(
                   self.source, self.source)
        return f"{self.title} — {how}"

    def as_dict(self) -> Dict[str, Any]:
        return {"model": self.model, "source": self.source,
                "evidence": self.evidence,
                "models_in_file": list(self.models_in_file),
                "analysed_name": self.analysed_name,
                "settings": list(self.settings),
                "warnings": list(self.warnings)}

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "FaultModelInfo":
        if not data:
            return cls()
        return cls(model=normalize_model(data.get("model")) or STUCK,
                   source=str(data.get("source") or "assumed"),
                   evidence=str(data.get("evidence") or ""),
                   models_in_file=list(data.get("models_in_file") or []),
                   analysed_name=str(data.get("analysed_name") or ""),
                   settings=list(data.get("settings") or []),
                   warnings=list(data.get("warnings") or []))


def model_of(report: Any) -> str:
    """The analysed model of *report*; stuck-at for reports without one."""
    info = getattr(report, "fault_model", None)
    if isinstance(info, FaultModelInfo):
        return info.model
    if isinstance(info, dict):
        return normalize_model(info.get("model")) or STUCK
    return STUCK


def info_of(report: Any) -> FaultModelInfo:
    info = getattr(report, "fault_model", None)
    if isinstance(info, FaultModelInfo):
        return info
    return FaultModelInfo.from_dict(info if isinstance(info, dict) else None)


# ---------------------------------------------------------------------------
# Run-folder evidence
# ---------------------------------------------------------------------------
def find_mode_dir(faults_path: str) -> Optional[str]:
    """The ATPG mode folder above *faults_path* (it holds a ``do`` folder)."""
    current = os.path.dirname(os.path.abspath(faults_path or ""))
    for _ in range(_RUN_CLIMB):
        if os.path.isdir(os.path.join(current, "do")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def _scan_files(mode_dir: str) -> List[str]:
    files = sorted(glob.glob(os.path.join(glob.escape(mode_dir), "*.tcl")))
    for pattern in ("*.do", "*.tcl"):
        files += sorted(glob.glob(os.path.join(glob.escape(mode_dir), "do",
                                               pattern)))
    out = []
    for path in files:
        if os.path.basename(path) in SECRET_FILES or not os.path.isfile(path):
            continue
        try:
            if os.path.getsize(path) > MAX_SCAN_BYTES:
                continue
        except OSError:
            continue
        out.append(path)
    return out


def _strip_comment(line: str) -> str:
    return line.split("#", 1)[0].rstrip()


def read_run_evidence(mode_dir: str) -> Dict[str, Any]:
    """Fault type and at-speed settings a run's own dofiles record."""
    found: Dict[str, Any] = {"model": "", "evidence": "", "settings": []}
    for path in _scan_files(mode_dir):
        name = os.path.basename(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for number, raw in enumerate(lines, 1):
            line = _strip_comment(raw)
            if not line.strip():
                continue
            model = ""
            match = _FAULT_TYPE_LINE.match(line)
            if match:
                model = normalize_model(match.group(1))
            elif line.lstrip().startswith("set") and "ATPG_FAULT_MODE" in line:
                var = _FAULT_MODE_VAR.search(line)
                if var:
                    model = normalize_model(var.group(1))
            if model in (STUCK, TRANSITION) and not found["model"]:
                found["model"] = model
                found["evidence"] = f"{name}:{number}: {line.strip()}"
            if (_SETTING_LINE.match(line)
                    and line.strip() not in found["settings"]
                    and len(found["settings"]) < MAX_SETTINGS):
                found["settings"].append(line.strip())
    return found


def _path_tokens(path: str) -> List[str]:
    parts = os.path.abspath(path or "").split(os.sep)[-7:]
    tokens: List[str] = []
    for part in parts:
        tokens.append(part.lower())
        tokens.extend(t for t in re.split(r"[._\-]+", part.lower()) if t)
    return tokens


def model_from_path(path: str) -> str:
    """A model the file or folder names point at, or ``""`` when unclear."""
    hits = {_ALIASES[t] for t in _path_tokens(path) if t in _ALIASES}
    return hits.pop() if len(hits) == 1 else ""


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------
def loss_by_model(header: Any, config: Any = None) -> Dict[str, int]:
    """Coverage-loss faults per declared model, from the parser's census."""
    from ..config.analysis_config import resolve
    config = resolve(config)
    out: Dict[str, int] = {}
    for name, counts in (getattr(header, "per_model_counts", None) or {}).items():
        out[name] = sum(n for token, n in counts.items()
                        if config.is_loss_class(str(token).strip().upper()))
    return out


def detect_fault_model(header: Any = None, faults_path: str = "",
                       override: Optional[str] = None,
                       config: Any = None) -> FaultModelInfo:
    """Decide the model to analyse.

    Order: the user's choice, the fault list header, the run's own dofiles,
    the file and folder names, then stuck-at.
    """
    declared: List[str] = list(getattr(header, "fault_models", None) or [])
    info = FaultModelInfo(models_in_file=declared)
    wanted = normalize_model(override) if override not in (None, "", "auto") else ""

    if len(declared) > 1:
        names = {normalize_model(n): n for n in declared}
        if wanted and wanted in names:
            info.analysed_name = names[wanted]
        else:
            losses = loss_by_model(header, config)
            info.analysed_name = max(declared, key=lambda n: losses.get(n, 0))
        others = [n for n in declared if n != info.analysed_name]
        info.warnings.append(
            f"The fault list holds {', '.join(declared)} faults; only the "
            f"{info.analysed_name} faults are analysed. The census still "
            f"lists {', '.join(others)}.")
    elif declared:
        info.analysed_name = declared[0]

    mode_dir = find_mode_dir(faults_path) if faults_path else None
    run = read_run_evidence(mode_dir) if mode_dir else {}
    path_model = model_from_path(faults_path) if faults_path else ""

    if wanted:
        info.model, info.source = wanted, "user"
        info.evidence = "picked in the GUI / command line"
    elif info.analysed_name:
        info.model, info.source = normalize_model(info.analysed_name), "header"
        info.evidence = f"FaultType ({info.analysed_name})"
    elif run.get("model"):
        info.model, info.source = run["model"], "run"
        info.evidence = run["evidence"]
    elif path_model:
        info.model, info.source = path_model, "path"
        info.evidence = os.path.basename(faults_path)
    info.model = info.model or STUCK

    for other, where in ((run.get("model"), "the run's dofiles"),
                         (path_model, "the file names")):
        if other and other != info.model and info.source in ("header", "user"):
            info.warnings.append(
                f"{where.capitalize()} point at {model_title(other)}, but "
                f"{info.title} is analysed ({info.describe()}).")
    if info.is_transition:
        info.settings = list(run.get("settings") or [])
    return info


def filter_to_model(faults: Sequence[Any], info: FaultModelInfo,
                    header: Any = None) -> List[Any]:
    """Only the faults of the analysed model, when a list declared several.

    *header* supplies ``model_starts``: where each FaultType block begins in
    the parsed record list.
    """
    starts = list(getattr(header, "model_starts", None) or [])
    if len(info.models_in_file) < 2 or not info.analysed_name or not starts:
        return list(faults)
    kept: List[Any] = []
    bounds = starts + [(len(faults), "")]
    for (begin, name), (end, _next) in zip(bounds, bounds[1:]):
        if name == info.analysed_name:
            kept.extend(faults[begin:end])
    return kept


#: Lines read by :func:`peek_header`; the FaultType block opens near the top.
_PEEK_LINES = 60
_FAULT_TYPE_BLOCK = re.compile(r"^\s*FaultType\s*\(\s*\"?([^)\"]*)\"?\s*\)")


@dataclass
class PeekedHeader:
    fault_models: List[str] = field(default_factory=list)
    per_model_counts: Dict[str, Dict[str, int]] = field(default_factory=dict)


def peek_header(path: str) -> PeekedHeader:
    """The ``FaultType`` names in the first lines of a fault list (cheap)."""
    import gzip

    header = PeekedHeader()
    with open(path, "rb") as raw:
        magic = raw.read(2)
    opener = gzip.open if magic == b"\x1f\x8b" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        for number, line in enumerate(fh):
            if number >= _PEEK_LINES:
                break
            match = _FAULT_TYPE_BLOCK.match(line)
            if match and match.group(1).strip() not in header.fault_models:
                header.fault_models.append(match.group(1).strip())
    return header


def model_choices() -> Iterable[tuple]:
    """``(label, value)`` pairs for a model picker."""
    return (("Auto-detect", "auto"), ("Stuck-at", STUCK),
            ("Transition (at-speed)", TRANSITION))
