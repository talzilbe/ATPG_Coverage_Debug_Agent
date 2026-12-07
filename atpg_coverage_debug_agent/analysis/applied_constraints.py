"""Constraints the ATPG tool reported it applied.

A constraint dofile is a program: its loops, conditions and collection
queries are evaluated by the tool, once per ATPG phase, and cannot be replayed
here. The tool's own reports list the outcome -- every constrained primary
input with its type, every ATPG constraint with the gate pin it sits on -- so
those reports, not the dofile, say what was applied. The dofile is still read,
to tell which of the applied constraints the user wrote.

A constraint that held in only some phases is listed and never matched to a
fault: a fault still undetected after every phase was not blocked by it.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from ..models import ConstraintRecord, MappingConfidence
from ..parser.fault_parser import normalize_object, open_fault_list

logger = logging.getLogger(__name__)

#: A located net whose name this many modules also use cannot be told apart
#: by name, which is how constraints are matched to fault sites.
MAX_NAME_SPREAD = 100

#: Origins, worded to follow "set by".
FLOW_ORIGIN = "the flow, not the constraint file"
UNKNOWN_ORIGIN = "an unknown source (no constraint file was read)"

_PIN_ROW = re.compile(r"^(?://)?\s*(\S+)\s+(CT?[01XZ])(?:\s|$)")
_PIN_DECORATION = re.compile(r"^(?://)?\s*(Primary Input\b.*|[-\s]*)$")
_ATPG_ROW = re.compile(
    r"^(?://)?\s*([01XZxz])\s+(static|dynamic)\s+'([^']+)'", re.I)
#: The tool names a primary input it added on an internal pin after the pin.
_ADDED_PIN_SUFFIX = "_pport"

_GET_PORTS = re.compile(r"get_ports\s+([^\]]*)")
_FOREACH_LIST = re.compile(r"foreach\s+(\w+)\s+\{([^{}]*)\}")
_ARG_TOKEN = re.compile(r"\{[^{}]*\}|\"[^\"]*\"|\S+")
_C_FLAG = re.compile(r"-(ct?[01xz])\b", re.I)
_FLAGS_WITH_ARGUMENT = ("-filter", "-direction", "-of_")


@dataclass
class _Row:
    obj: str
    code: str
    line: int
    text: str
    path: str


@dataclass
class AppliedConstraints:
    """What the reports of one run said was applied."""

    records: List[ConstraintRecord] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    #: Phases a report was read for, per kind; ``[]`` when not per phase.
    phases: Dict[str, List[str]] = field(default_factory=dict)
    #: Records naming an internal pin, placed in the netlist by :meth:`locate`.
    _pending: List[ConstraintRecord] = field(default_factory=list)
    _unlocated: int = 0

    def summary(self) -> Dict[str, Any]:
        """Counts a report needs to say what the tool reports gave us."""
        directory = os.path.dirname(self.files[0]) if self.files else ""
        phases = max(self.phases.values(), key=len, default=[])
        return {
            "directory": directory,
            "files": len(self.files),
            "kinds": ["ATPG" if kind == "atpg" else kind
                      for kind in sorted(self.phases, reverse=True)],
            "phases": list(phases),
            "pin": sum(1 for r in self.records
                       if r.directive == "add_input_constraints"),
            "atpg": sum(1 for r in self.records
                        if r.directive == "add_atpg_constraints"),
            "phase_specific": sum(1 for r in self.records if not r.all_phases),
            "unlocated": self._unlocated,
            "from_constraint_file": sum(
                1 for r in self.records
                if r.origin not in ("", FLOW_ORIGIN, UNKNOWN_ORIGIN)),
        }

    # -- which of them the constraint file wrote --------------------------
    def label_origins(self, dofile_records: Sequence[ConstraintRecord]
                      ) -> List[ConstraintRecord]:
        """Mark the applied constraints the constraint file wrote.

        Returns the dofile records that still stand on their own: one the
        tool reported as applied is represented by the applied record.
        """
        by_object: Dict[str, ConstraintRecord] = {}
        for record in self.records:
            for name in (record.targets[:1] + [record.signal or ""]):
                if name:
                    by_object.setdefault(normalize_object(name), record)

        kept: List[ConstraintRecord] = []
        for written in dofile_records:
            hit = (by_object.get(written.normalized_signal or "")
                   if written.kind == "constrain" else None)
            if hit is None:
                kept.append(written)
            elif not hit.origin:
                hit.origin = _where(written)

        for block in dofile_records:
            if (block.kind != "conditional"
                    or "add_input_constraint" not in block.raw_text):
                continue
            patterns = _port_patterns(block.raw_text)
            codes = {c.lower() for c in _C_FLAG.findall(block.raw_text)}
            if not patterns:
                continue
            for record in self.records:
                if (record.origin or record.directive != "add_input_constraints"
                        or not record.signal):
                    continue
                if codes and not codes & {k.lstrip("-") for k in record.options}:
                    continue
                for pattern in patterns:
                    if fnmatch.fnmatchcase(record.signal, pattern):
                        record.origin = f"{_where(block)}, pattern {pattern}"
                        break

        default = FLOW_ORIGIN if dofile_records else UNKNOWN_ORIGIN
        for record in self.records:
            record.origin = record.origin or default
        return kept

    # -- where an internal pin sits in the netlist ------------------------
    def locate(self, connectivity: Any, mapper: Any) -> None:
        """Name each internal-pin constraint after the net it holds.

        A driving pin holds its net, which is followed up through the module
        ports to the widest scope it reaches, because a library cell's output
        is called ``o`` in every wrapper around it. An input of a block holds
        the port inside that block. A constraint whose net cannot be followed
        or named distinctly keeps no signal, so it is listed and not matched.
        """
        netlist = connectivity.netlist
        for record in self._pending:
            obj = record.targets[0]
            mapping = mapper.map_object(obj)
            home = netlist.modules.get(mapping.module_name or "")
            instance = (home.instances.get(mapping.instance_name)
                        if home is not None else None)
            if (mapping.confidence not in (MappingConfidence.HIGH,
                                           MappingConfidence.MEDIUM)
                    or instance is None or not mapping.pin_name
                    or not mapping.matched_net):
                self._leave_unlocated(
                    record, "its pin was not found in the netlist")
                continue
            module, net = home.name, mapping.matched_net
            scope = normalize_object(obj).split("/")[:-2]
            pin = mapping.pin_name.lower()
            block = netlist.modules.get(instance.cell_type)
            if block is not None:
                port = next((p for p in block.ports if p.name.lower() == pin),
                            None)
                drives = port is not None and port.direction == "output"
            else:
                port = None
                drives = any(name == instance.name and p.lower() == pin
                             for name, p in home.nets[net].drivers
                             ) if net in home.nets else False
            if drives:
                while scope and _is_port(netlist.modules.get(module), net):
                    parents = connectivity.parents_of(module)
                    if len(parents) != 1 or parents[0][1] != scope[-1]:
                        break
                    parent_module, parent_instance = parents[0]
                    bound = netlist.modules[parent_module].instances[
                        parent_instance].pin_net(net)
                    if not bound:
                        break
                    module, net, scope = parent_module, bound, scope[:-1]
                if scope and _is_port(netlist.modules.get(module), net):
                    self._leave_unlocated(
                        record, f"its net leaves module '{module}' through "
                                f"port '{net}' and could not be followed "
                                f"further")
                    continue
            elif port is not None:
                module, net = block.name, port.name
                scope = scope + [instance.name]
            else:
                self._leave_unlocated(
                    record, "it sits on an input pin of a cell, which no net "
                            "is named after")
                continue
            spread = sum(1 for m in netlist.modules.values() if net in m.nets)
            if spread > MAX_NAME_SPREAD:
                self._leave_unlocated(
                    record, f"its net '{net}' in module '{module}' has a name "
                            f"{spread} modules use")
                continue
            record.signal = "/".join(scope + [net])
            record.normalized_signal = normalize_object(record.signal)
            record.notes = _join(
                record.notes, f"on net '{net}' of module '{module}'")
        self._pending = []

    def _leave_unlocated(self, record: ConstraintRecord, reason: str) -> None:
        self._unlocated += 1
        record.notes = _join(
            record.notes, f"listed but not matched to faults: {reason}")


def _join(notes: str, more: str) -> str:
    return f"{notes}; {more}" if notes else more


def _where(record: ConstraintRecord) -> str:
    name = os.path.basename(record.source_file) or "the constraint file"
    return f"{name}:{record.line_number}"


def _is_port(module: Any, net: str) -> bool:
    if module is None:
        return False
    if any(port.name == net for port in module.ports):
        return True
    found = module.nets.get(net)
    return bool(found is not None and getattr(found, "is_port", False))


def _port_patterns(text: str) -> List[str]:
    """Port-name globs the ``get_ports`` calls in a dofile block ask for."""
    lists = {name: values.split()
             for name, values in _FOREACH_LIST.findall(text)}
    patterns: List[str] = []
    for arguments in _GET_PORTS.findall(text):
        skip = False
        for token in _ARG_TOKEN.findall(arguments):
            if skip:
                skip = False
                continue
            if token.startswith("-"):
                skip = token.lower().startswith(_FLAGS_WITH_ARGUMENT)
                continue
            for word in token.strip("{}\"").split():
                if word.startswith("$"):
                    patterns.extend(lists.get(word.lstrip("$:{").rstrip("}"), []))
                elif "$" not in word and "[" not in word:
                    patterns.append(word)
    return list(dict.fromkeys(patterns))


# ---------------------------------------------------------------------------
# Reading the reports
# ---------------------------------------------------------------------------
def _read_rows(path: str, kind: str) -> Tuple[List[_Row], List[str]]:
    """Rows of one report, and the lines that were not understood."""
    rows: List[_Row] = []
    unknown: List[str] = []
    with open_fault_list(path) as handle:
        for number, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            if kind == "pin":
                match = _PIN_ROW.match(text)
                if match:
                    rows.append(_Row(match.group(1), match.group(2), number,
                                     " ".join(text.lstrip("/").split()), path))
                elif not _PIN_DECORATION.match(text):
                    unknown.append(text)
            else:
                match = _ATPG_ROW.match(text)
                if match:
                    rows.append(_Row(match.group(3),
                                     f"{match.group(1).upper()} "
                                     f"{match.group(2).lower()}",
                                     number, text, path))
                elif not text.startswith("//"):
                    unknown.append(text)
    return rows, unknown


def _record(kind: str, row: _Row) -> ConstraintRecord:
    if kind == "pin":
        directive = "add_input_constraints"
        value, options = row.code[-1], {"-" + row.code.lower(): ""}
        obj = row.obj.lstrip("\\")
        if "/" in obj and obj.endswith(_ADDED_PIN_SUFFIX):
            obj = obj[:-len(_ADDED_PIN_SUFFIX)]
    else:
        directive = "add_atpg_constraints"
        value, mode = row.code.split()
        options = {"-" + mode: ""}
        obj = row.obj
    internal = "/" in obj.strip("/")
    signal = None if internal or kind == "atpg" else obj
    return ConstraintRecord(
        raw_text=row.text, line_number=row.line, kind="constrain",
        signal=signal,
        normalized_signal=normalize_object(signal) if signal else None,
        value=value, directive=directive, options=options, targets=[obj],
        source_file=row.path)


def read_applied_constraints(reports: Iterable[Any]) -> AppliedConstraints:
    """Read the applied-constraint *reports* of one run.

    *reports* are :class:`.input_discovery.ConstraintReport` items. A report
    that cannot be read is warned about and skipped.
    """
    applied = AppliedConstraints()
    by_kind: Dict[str, Dict[str, List[_Row]]] = {}
    for report in reports:
        try:
            rows, unknown = _read_rows(report.path, report.kind)
        except OSError as exc:
            applied.warnings.append(
                f"WARNING: applied-constraint report {report.path} could not "
                f"be read ({exc}); it was skipped.")
            continue
        applied.files.append(report.path)
        by_kind.setdefault(report.kind, {})[report.phase] = rows
        if unknown:
            applied.warnings.append(
                f"WARNING: {len(unknown)} line(s) of "
                f"{os.path.basename(report.path)} were not understood as "
                f"constraint rows, e.g. '{unknown[0][:120]}'.")

    for kind, per_phase in by_kind.items():
        order = list(per_phase)
        applied.phases[kind] = [p for p in order if p]
        seen: Dict[str, Dict[str, _Row]] = {}
        for phase, rows in per_phase.items():
            for row in rows:
                seen.setdefault(row.obj, {}).setdefault(phase, row)
        for per_object in seen.values():
            record = _record(kind, next(iter(per_object.values())))
            codes = {row.code for row in per_object.values()}
            record.phases = [p for p in order if p and p in per_object]
            if len(per_object) < len(order) or len(codes) > 1:
                record.all_phases = False
                if len(codes) > 1:
                    record.value = None
                    held = ", ".join(f"{p}={per_object[p].code.split()[0]}"
                                     for p in order if p in per_object)
                else:
                    held = ", ".join(record.phases) + " only"
                record.notes = (f"held in {held}, of {len(order)} phases; "
                                f"not counted as a blocker")
            if record.signal is None:
                if "/" in record.targets[0].strip("/"):
                    applied._pending.append(record)
                else:
                    applied._unlocated += 1
                    record.notes = _join(
                        record.notes, "listed but not matched to faults: it "
                        "names an ATPG function, not a netlist object")
            applied.records.append(record)

    logger.info("Read %d applied constraint(s) from %d tool report(s).",
                len(applied.records), len(applied.files))
    return applied
