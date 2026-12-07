"""Find the fault list and constraints that belong with a netlist.

An ATPG run keeps its inputs in one tree (for example a SAGE ``WORK`` area
with ``<recipe>/netlist``, ``<recipe>/faultlist`` and
``proj_common/atpg_files``), but the netlist is not always at the same depth.
The search therefore starts in the netlist's folder and climbs, trying the
configured relative patterns at each level; the nearest level that matches
wins. Which fault list is chosen reuses the disposition ranking, so the GUI and
the analysis agree on what "the final list" means.

The search also runs the other way: :func:`discover_run` takes a run folder at
any level (workarea, run, ``WORK`` or one ATPG mode folder) and returns the
netlist, fault list and constraints of one mode.

Nothing here reads file contents: the GUI's own input check verifies whatever
is filled in.
"""

from __future__ import annotations

import fnmatch
import glob
import logging
import os
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from ..config.analysis_config import AnalysisConfig, resolve
from .disposition import FaultListCandidate, find_fault_list_candidates

logger = logging.getLogger(__name__)

_COMPRESSION_SUFFIXES = (".gz", ".bz2", ".xz", ".z")
_NETLIST_SUFFIXES = (".v", ".vg", ".sv", ".verilog", ".vnet", ".vlg")
_DOFILE_SUFFIXES = (".do", ".dofile", ".tcl")

#: How far above a folder inside a run its mode folder is looked for.
_MODE_CLIMB_LEVELS = 6


@dataclass
class InputChoice:
    """One input picked for the user, with why, and what else was there."""

    path: str
    reason: str
    directory: str
    #: Other usable files in :attr:`directory`, best first.
    alternatives: List[str] = field(default_factory=list)
    #: Other folders that also held candidates.
    other_dirs: List[str] = field(default_factory=list)
    note: str = ""


@dataclass
class InputDiscovery:
    netlist: str
    stem: str
    faults: Optional[InputChoice] = None
    constraints: Optional[InputChoice] = None


@dataclass
class ConstraintReport:
    """One report in which the ATPG tool listed the constraints it applied."""

    path: str
    #: ``pin`` (primary-input constraints) or ``atpg`` (ATPG constraints).
    kind: str
    #: ``ph3``; ``""`` when the run wrote one report rather than one per phase.
    phase: str = ""


@dataclass
class RunDiscovery:
    """What a run folder holds: its ATPG modes, and one mode's inputs."""

    folder: str
    #: Every mode folder found, most recently written first.
    modes: List[str] = field(default_factory=list)
    #: The mode the inputs below belong to; ``""`` when none was found.
    mode: str = ""
    netlist: Optional[InputChoice] = None
    faults: Optional[InputChoice] = None
    constraints: Optional[InputChoice] = None
    constraint_reports: List[ConstraintReport] = field(default_factory=list)


def design_stem(netlist_path: str) -> str:
    """The design name a netlist file is named after: ``top.v.gz`` -> ``top``."""
    name = os.path.basename((netlist_path or "").strip())
    lower = name.lower()
    for suffix in _COMPRESSION_SUFFIXES:
        if lower.endswith(suffix):
            name, lower = name[:-len(suffix)], lower[:-len(suffix)]
            break
    for suffix in _NETLIST_SUFFIXES:
        if lower.endswith(suffix):
            name = name[:-len(suffix)]
            break
    return name


def _ancestors(netlist_path: str, levels: int) -> List[str]:
    current = os.path.dirname(os.path.abspath(netlist_path))
    found = [current]
    for _ in range(max(0, levels)):
        parent = os.path.dirname(current)
        if parent == current:
            break
        found.append(parent)
        current = parent
    return found


def _glob(root: str, pattern: str) -> List[str]:
    return sorted(glob.glob(os.path.join(glob.escape(root), pattern)))


def _name_keys(stem: str) -> List[str]:
    """Spellings of the design name a flow may use in its file names.

    Some flows drop the underscores, and a netlist may carry a view tag after
    the design name (``top.pt_nonpg.v``).
    """
    keys: List[str] = []
    for base in (stem, stem.split(".", 1)[0]):
        for key in (base.lower(), base.lower().replace("_", "")):
            if key and key not in keys:
                keys.append(key)
    return keys


def _named_after(name: str, stem: str) -> bool:
    if not stem:
        return False
    name = name.lower()
    return any(name == key or name.startswith(key + ".")
               or name.startswith(key + "_") for key in _name_keys(stem))


def _prefer_stem(candidates: Sequence[FaultListCandidate],
                 stem: str) -> List[FaultListCandidate]:
    # Stable: the disposition rank still orders files within each group.
    return sorted(candidates, key=lambda c: not _named_after(c.name, stem))


def _fault_reason(chosen: FaultListCandidate, ordered: Sequence[FaultListCandidate],
                  stem: str) -> str:
    if chosen.named_post_disposition:
        lower = chosen.name.lower()
        tag = (" ('.fd' in its name)" if ".fd" in lower else
               " (written after fault disposition)" if ".disposition." in lower
               else "")
        reason = f"{chosen.name} is the final fault list{tag}"
    elif chosen.phase is not None:
        reason = (f"{chosen.name} is from the latest ATPG phase (phase "
                  f"{chosen.phase}); no final fault list was found")
    elif len(ordered) > 1:
        reason = f"{chosen.name} is the most recently written fault list"
    else:
        reason = f"{chosen.name} is the only fault list there"
    if stem and not _named_after(chosen.name, stem):
        reason += f"; none there is named after the design '{stem}'"
    return reason


def _fault_choice(directory: str, ordered: Sequence[FaultListCandidate],
                  stem: str, others: Sequence[str], origin: str) -> InputChoice:
    chosen = ordered[0]
    alternatives = [c.path for c in ordered[1:]]
    reason = _fault_reason(chosen, ordered, stem)
    note = f"{origin}: {reason}. "
    if alternatives:
        note += (f"{len(alternatives)} other fault list(s) are in {directory} "
                 "\u2014 use 'Pick another' or edit the path.")
    else:
        note += f"It is the only fault list in {directory}."
    if others:
        note += (f" {len(others)} other fault-list folder(s) were found next "
                 f"to it, e.g. {others[0]}.")
    return InputChoice(chosen.path, reason, directory, alternatives,
                       list(others), note)


def find_fault_list(netlist_path: str, config: Optional[AnalysisConfig] = None
                    ) -> Optional[InputChoice]:
    """The fault list that most likely belongs with *netlist_path*, or None."""
    config = resolve(config)
    stem = design_stem(netlist_path)
    for level, root in enumerate(_ancestors(netlist_path, config.discovery_max_levels)):
        scored: List[Tuple[str, List[FaultListCandidate]]] = []
        seen = set()
        for pattern in config.fault_list_dir_globs:
            for directory in _glob(root, pattern):
                if directory in seen or not os.path.isdir(directory):
                    continue
                seen.add(directory)
                candidates = find_fault_list_candidates(directory, config)
                if level > 0:
                    # Above the netlist's own folder, unrelated runs are in reach.
                    candidates = [c for c in candidates if _named_after(c.name, stem)]
                if candidates:
                    scored.append((directory, _prefer_stem(candidates, stem)))
        if not scored:
            continue
        directory, ordered = max(
            scored, key=lambda s: (_named_after(s[1][0].name, stem), s[1][0].rank))
        others = [d for d, _ in scored if d != directory]
        return _fault_choice(directory, ordered, stem, others,
                             "Auto-filled from the netlist's run folder")
    return None


def find_constraints(netlist_path: str, config: Optional[AnalysisConfig] = None
                     ) -> Optional[InputChoice]:
    """The constraints dofile named after the design, or None."""
    config = resolve(config)
    stem = design_stem(netlist_path)
    if not stem:
        return None
    # A view tag after the design name is not part of the dofile's name.
    stems = list(dict.fromkeys([stem, stem.split(".", 1)[0]]))
    for root in _ancestors(netlist_path, config.discovery_max_levels):
        for pattern in config.constraint_file_globs:
            matches = [m for s in stems
                       for m in _glob(root, pattern.replace("{stem}", glob.escape(s)))
                       if os.path.isfile(m)]
            if not matches:
                continue
            matches = list(dict.fromkeys(matches))
            matches.sort(key=_mtime, reverse=True)
            chosen = matches[0]
            directory = os.path.dirname(chosen)
            siblings = [os.path.join(directory, n) for n in _listdir(directory)
                        if n.lower().endswith(_DOFILE_SUFFIXES)]
            alternatives = matches[1:] + [p for p in siblings
                                          if p != chosen and p not in matches]
            name = os.path.basename(chosen)
            reason = f"{name} is named after the design '{stems[-1]}'"
            note = f"Auto-filled from the netlist's run folder: {reason}."
            if alternatives:
                note += (f" {len(alternatives)} other dofile(s) are in {directory}; "
                         "edit the path to use another one.")
            return InputChoice(chosen, reason, directory, alternatives, [], note)
    return None


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


#: The fault list sits in the mode folder or one folder below it.
_REPORT_CLIMB_LEVELS = 2


def find_constraint_reports(faults_path: str,
                            config: Optional[AnalysisConfig] = None
                            ) -> List[ConstraintReport]:
    """The applied-constraint reports of the run *faults_path* belongs to.

    One report per kind and phase, ordered by kind then phase; ``[]`` when
    the run wrote none.
    """
    config = resolve(config)
    if not (faults_path or "").strip():
        return []
    excluded = [p.lower() for p in config.constraint_report_exclude_patterns]
    design = os.path.basename(faults_path).split(".", 1)[0].lower()
    for root in _ancestors(faults_path, _REPORT_CLIMB_LEVELS):
        found: dict = {}
        for kind, patterns in (("pin", config.pin_constraint_report_globs),
                               ("atpg", config.atpg_constraint_report_globs)):
            for pattern in patterns:
                for path in _glob(root, pattern):
                    name = os.path.basename(path).lower()
                    if (not os.path.isfile(path)
                            or any(fnmatch.fnmatch(name, p) for p in excluded)):
                        continue
                    number = config.phase_of(name)
                    key = (kind, -1 if number is None else number)
                    found.setdefault(key, []).append(path)
        if not found:
            continue
        reports = []
        for (kind, number), paths in sorted(found.items()):
            # Another design's report in the same folder is not this run's.
            paths.sort(key=lambda p: (
                os.path.basename(p).lower().split(".", 1)[0] == design,
                _mtime(p)), reverse=True)
            reports.append(ConstraintReport(
                paths[0], kind, "" if number < 0 else f"ph{number}"))
        return reports
    return []


def _listdir(directory: str) -> List[str]:
    try:
        return sorted(n for n in os.listdir(directory)
                      if os.path.isfile(os.path.join(directory, n)))
    except OSError:
        return []


def discover_inputs(netlist_path: str, config: Optional[AnalysisConfig] = None
                    ) -> InputDiscovery:
    """Both inputs for *netlist_path*; a failed search leaves that input None."""
    result = InputDiscovery(netlist=netlist_path, stem=design_stem(netlist_path))
    if not (netlist_path or "").strip():
        return result
    for attr, finder in (("faults", find_fault_list),
                         ("constraints", find_constraints)):
        try:
            setattr(result, attr, finder(netlist_path, config))
        except OSError as exc:
            logger.warning("Input search for %s failed: %s", attr, exc)
    return result


# ---------------------------------------------------------------------------
# From a run folder
# ---------------------------------------------------------------------------
def _is_mode_dir(path: str, config: AnalysisConfig) -> bool:
    return any(os.path.isdir(os.path.join(path, marker))
               for marker in config.run_mode_markers)


def find_run_modes(folder: str, config: Optional[AnalysisConfig] = None,
                   climb: bool = True) -> List[str]:
    """The ATPG mode folders of the run *folder* points at, newest first.

    *folder* may be a workarea, a run, a ``WORK`` area, a mode folder or, with
    *climb*, a folder inside one; ``[]`` when it is none of these.
    """
    config = resolve(config)
    folder = (folder or "").strip()
    if not folder:
        return []
    folder = os.path.abspath(os.path.expanduser(folder))
    if not os.path.isdir(folder):
        return []
    for pattern in config.run_mode_globs:
        hits = [folder] if not pattern else _glob(folder, pattern)
        modes = [h for h in hits if os.path.isdir(h) and _is_mode_dir(h, config)]
        if modes:
            return sorted(modes, key=_mtime, reverse=True)
    current = folder
    for _ in range(_MODE_CLIMB_LEVELS if climb else 0):
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
        if _is_mode_dir(current, config):
            return [current]
    return []


def _looks_like_netlist(name: str) -> bool:
    lower = name.lower()
    for suffix in _COMPRESSION_SUFFIXES:
        if lower.endswith(suffix):
            lower = lower[:-len(suffix)]
            break
    return lower.endswith(_NETLIST_SUFFIXES)


def find_netlist(mode_dir: str, config: Optional[AnalysisConfig] = None
                 ) -> Optional[InputChoice]:
    """The design netlist an ATPG mode folder was run on, or None."""
    config = resolve(config)
    excluded = [p.lower() for p in config.netlist_exclude_patterns]
    for pattern in config.netlist_file_globs:
        hits = []
        for path in _glob(mode_dir, pattern):
            name = os.path.basename(path)
            if (os.path.isfile(path) and _looks_like_netlist(name)
                    and not any(fnmatch.fnmatch(name.lower(), p) for p in excluded)):
                hits.append(os.path.normpath(path))
        if not hits:
            continue
        # The design netlist dwarfs any wrapper or stub beside it.
        hits.sort(key=lambda p: (-_size(p), p))
        chosen = hits[0]
        directory = os.path.dirname(chosen)
        reason = f"{os.path.basename(chosen)} is the netlist in {directory}"
        note = f"Filled from the run folder: {reason}."
        if len(hits) > 1:
            note += (f" {len(hits) - 1} other netlist(s) are there; edit the "
                     "path to use another one.")
        return InputChoice(chosen, reason, directory, hits[1:], [], note)
    return None


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def discover_run(folder: str, mode: Optional[str] = None,
                 config: Optional[AnalysisConfig] = None) -> RunDiscovery:
    """The inputs of one ATPG mode of the run *folder* points at.

    *mode* picks a mode by folder or by name; without it the most recently
    written one is used. ``RunDiscovery.mode`` stays empty when *folder* is
    not a run.
    """
    config = resolve(config)
    result = RunDiscovery(folder=(folder or "").strip())
    try:
        result.modes = find_run_modes(folder, config)
    except OSError as exc:
        logger.warning("Looking for an ATPG run in %s failed: %s", folder, exc)
    if not result.modes:
        return result
    chosen = result.modes[0]
    if mode:
        wanted = [m for m in result.modes
                  if m == mode or os.path.basename(m) == mode]
        if wanted:
            chosen = wanted[0]
    result.mode = chosen
    try:
        result.netlist = find_netlist(chosen, config)
        stem = design_stem(result.netlist.path) if result.netlist else ""
        for pattern in config.fault_list_dir_globs:
            candidates = [c for d in _glob(chosen, pattern) if os.path.isdir(d)
                          for c in find_fault_list_candidates(d, config)]
            if not candidates:
                continue
            candidates.sort(key=lambda c: c.rank, reverse=True)
            ordered = _prefer_stem(candidates, stem)
            result.faults = _fault_choice(
                os.path.dirname(ordered[0].path), ordered, stem, [],
                "Filled from the run folder")
            break
        if result.netlist is not None:
            result.constraints = find_constraints(result.netlist.path, config)
        if result.faults is not None and config.use_constraint_reports:
            result.constraint_reports = find_constraint_reports(
                result.faults.path, config)
    except OSError as exc:
        logger.warning("Input search in %s failed: %s", chosen, exc)
    return result
