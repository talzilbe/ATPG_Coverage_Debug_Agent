"""High-level application service tying parsing and analysis together.

Both the CLI and GUI call into :func:`run_analysis` / :func:`analyze_paths`
so the orchestration logic lives in exactly one place.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .analysis.applied_constraints import read_applied_constraints
from .analysis.disposition import select_fault_list
from .analysis.input_discovery import find_constraint_reports
from .analysis.summarizer import build_report
from .config.analysis_config import AnalysisConfig, resolve
from .models import AnalysisReport
from .parser import netlist_cache
from .parser.constraint_parser import parse_constraints_file_ex
from .parser.fault_parser import parse_fault_list_file_ex

logger = logging.getLogger(__name__)


@dataclass
class AnalysisInputs:
    """Resolved input paths for one analysis run."""

    netlist_path: str
    faults_path: str
    constraints_path: Optional[str] = None
    #: Optional report_statistics / analyze_fault output (file or directory).
    tool_reports_path: Optional[str] = None
    #: ``auto`` (or empty) to detect, else ``stuck`` / ``transition``.
    fault_model: Optional[str] = None


class AnalysisCancelled(Exception):
    """Raised from a progress callback to stop an analysis between steps."""


def _validate(path: str, label: str) -> None:
    if not path:
        raise ValueError(f"{label} path was not provided.")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{label} file not found: {path}")

def _design_name(netlist_path: Optional[str]) -> Optional[str]:
    """Derive a design name from a netlist file path (strip common suffixes)."""
    if not netlist_path:
        return None
    base = os.path.basename(netlist_path)
    for ext in (".v.gz", ".gz", ".v"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return base or None


def _source_metadata(inputs: "AnalysisInputs",
                     faults_path: Optional[str] = None) -> dict:
    """Source paths + design name recorded on the report for the cover header."""
    return {
        "design": _design_name(inputs.netlist_path),
        "netlist": inputs.netlist_path,
        "faults": faults_path or inputs.faults_path,
        "constraints": inputs.constraints_path,
    }


def analyze_paths(inputs: AnalysisInputs, progress=None,
                  skill_manager=None,
                  config: Optional[AnalysisConfig] = None,
                  preview=None) -> AnalysisReport:
    """Parse the three artefacts and run the analysis pipeline.

    Args:
        inputs: Resolved input paths.
        progress: Optional ``callable(done, total, msg)`` progress callback.
        skill_manager: Optional SkillManager to run analysis skills.
        config: Analysis configuration. When omitted the active configuration
            is used, which is loaded from ``ATPG_ANALYSIS_CONFIG`` or falls
            back to the documented defaults. Everything design-specific — the
            fault-class role map, scan and clock pin names, tie-cell and
            dangling-net conventions, thresholds — lives there, so a new
            partition is onboarded without touching code.
        preview: Optional ``callable(ExecutiveSummary)`` invoked once, as
            soon as the fault list is parsed and before the netlist is read,
            with the preliminary manager-level digest. A failure inside it is
            logged and never fails the run.

    Returns:
        A populated :class:`AnalysisReport`.

    Raises:
        FileNotFoundError / ValueError: when required inputs are missing.
        ..diagnostics.ThresholdExceeded: when too large a share of the fault
            list carries a class the configuration does not describe. Failing
            here is deliberate: a census that silently drops records produces
            coverage numbers that look plausible and are wrong.
    """
    _validate(inputs.netlist_path, "Netlist")

    config = resolve(config)
    warnings: List[str] = []

    # A directory resolves to its best candidate; an explicitly named file is
    # always honoured, with a better-looking sibling reported rather than
    # silently substituted.
    faults_path, candidates, select_warnings = select_fault_list(
        inputs.faults_path, config)
    warnings.extend(select_warnings)
    _validate(faults_path, "Fault list")

    # The fault list is parsed FIRST: everything a reader needs for a first
    # look (census, loss categories, first fixes) comes from it alone, and the
    # netlist stages that follow are the slow part of the run.
    if progress:
        progress(0, 5, "Parsing fault list")
    fault_parse = parse_fault_list_file_ex(faults_path, config=config)
    faults = fault_parse.records
    warnings.extend(fault_parse.warnings)

    from .analysis.fault_model import detect_fault_model, filter_to_model
    model_info = detect_fault_model(fault_parse.header, faults_path,
                                    override=inputs.fault_model,
                                    config=config)
    faults = filter_to_model(faults, model_info, fault_parse.header)
    warnings.extend(model_info.warnings)

    if preview is not None:
        try:
            from .analysis.executive import build_preliminary
            preview(build_preliminary(
                faults, config=config, faults_path=faults_path,
                fault_list_candidates=candidates,
                design=_design_name(inputs.netlist_path) or "",
                fault_model=model_info))
        except Exception as exc:  # noqa: BLE001 - a preview never fails a run
            logger.warning("Preliminary summary not built: %s", exc)

    if progress:
        progress(1, 5, "Parsing netlist")
    netlist, netlist_origin = netlist_cache.load_or_parse(inputs.netlist_path)

    constraints = []
    constraint_parse = None
    if inputs.constraints_path:
        if os.path.isfile(inputs.constraints_path):
            if progress:
                progress(2, 5, "Parsing constraints")
            # The netlist is handed to the constraint parser so ``[get_pins
            # -hier ...]`` collections resolve to real objects instead of
            # being recorded as unresolved patterns.
            constraint_parse = parse_constraints_file_ex(
                inputs.constraints_path, config=config, netlist=netlist)
            constraints = constraint_parse.records
            warnings.extend(constraint_parse.warnings)
        else:
            warnings.append(
                f"Constraint file not found: {inputs.constraints_path}"
            )

    # What the tool reported it applied outranks what the dofile appears to
    # say: the dofile's loops and conditions were evaluated by the tool.
    applied = None
    reports = (find_constraint_reports(faults_path, config)
               if config.use_constraint_reports else [])
    if reports:
        if progress:
            progress(2, 5, "Reading the applied constraints")
        applied = read_applied_constraints(reports)
        warnings.extend(applied.warnings)
        if applied.records:
            constraints = applied.records + applied.label_origins(constraints)
            if constraint_parse is not None and constraint_parse.unresolved_count:
                kinds = " and ".join(
                    f"{'ATPG' if kind == 'atpg' else kind} constraints"
                    for kind in sorted(applied.phases, reverse=True))
                warnings.append(
                    f"The {kinds} the ATPG tool applied were read from its "
                    f"own report(s) in {os.path.dirname(applied.files[0])}, "
                    f"so the unevaluated constraint-file directives hide "
                    f"none of that kind.")

    if progress:
        progress(3, 5, "Running analysis")
    from .analysis.analysis_cache import AnalysisCache
    cache = AnalysisCache.for_netlist(inputs.netlist_path, config)
    report = build_report(netlist, faults, constraints, warnings,
                          progress=progress, config=config,
                          faults_path=faults_path,
                          fault_list_candidates=candidates,
                          cache=cache,
                          locate=applied.locate if applied else None,
                          fault_model=model_info.model)
    report.fault_model = model_info
    if cache is not None:
        cache.save()

    # Retain the parsed artefacts so the agentic AI layer can build a live
    # AnalysisContext and invoke skills as tools on demand.
    report.netlist = netlist
    report.faults = faults
    report.constraints = constraints
    report.sources = _source_metadata(inputs, faults_path)
    report.sources["netlist_origin"] = netlist_origin
    if cache is not None:
        report.sources["analysis_cache"] = cache.stats()
    report.fault_list_header = fault_parse.header
    report.class_diagnostics = fault_parse.unrecognised
    report.constraint_diagnostics = (constraint_parse.summary()
                                     if constraint_parse else None)
    if applied is not None and applied.records:
        report.constraint_diagnostics = dict(
            report.constraint_diagnostics
            or {"files": [], "directives": 0, "resolved": 0, "unresolved": 0,
                "expanded_objects": 0, "unrecognised": None})
        report.constraint_diagnostics["applied"] = applied.summary()
        report.sources["constraint_reports"] = os.path.dirname(
            applied.files[0])
    report.analysis_config = config.documented_patterns()
    from .analysis.netlist_digest import build_digest
    try:
        report.netlist_digest = build_digest(netlist)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Netlist summary not built: %s", exc)

    # Self-audit: the paths and claims this tool just generated must trace
    # back to the inputs. A violation here is a defect in the tool, so it is
    # surfaced as a warning rather than silently shipped.
    from .analysis.guardrails import audit_report, issues_as_warnings
    audit_issues = audit_report(report)
    if audit_issues:
        report.warnings.extend(issues_as_warnings(audit_issues))
        report.summary.warnings = list(report.warnings)

    if inputs.tool_reports_path:
        if progress:
            progress(0, 0, "Reading Tessent reports")
        from .analysis.tool_evidence import (apply_tool_evidence,
                                             load_tool_evidence)
        apply_tool_evidence(report, load_tool_evidence(inputs.tool_reports_path))
        report.sources["tool_reports"] = inputs.tool_reports_path

    if skill_manager is not None:
        if progress:
            progress(4, 5, "Running skills")
        from .skills.base import AnalysisContext
        from .analysis.investigate import (serialize_context, serialize_design,
                                           serialize_triage)
        ctx = AnalysisContext(
            netlist=netlist,
            faults=faults,
            constraints=constraints,
            fault_results=report.fault_results,
            pattern_groups=report.pattern_groups,
            summary=report.summary,
            triage=serialize_triage(report.statistics,
                                    report.selected_categories,
                                    report.recommendations),
            context=serialize_context(report),
            design=serialize_design(netlist, report),
        )
        report.skill_results = skill_manager.run_all(ctx)

    from .analysis.executive import build_final
    try:
        report.executive = build_final(report)
    except Exception as exc:  # noqa: BLE001 - the digest never fails a run
        logger.warning("Executive summary not built: %s", exc)

    if progress:
        progress(5, 5, "Complete")
    return report


def run_analysis(netlist_path: str, faults_path: str,
                 constraints_path: Optional[str] = None,
                 progress=None, skill_manager=None,
                 config: Optional[AnalysisConfig] = None,
                 tool_reports_path: Optional[str] = None,
                 fault_model: Optional[str] = None) -> AnalysisReport:
    """Convenience wrapper accepting raw path strings."""
    return analyze_paths(
        AnalysisInputs(netlist_path, faults_path, constraints_path,
                       tool_reports_path, fault_model),
        progress=progress,
        skill_manager=skill_manager,
        config=config,
    )


@dataclass
class PartitionInputs:
    """One named partition: a display name plus its resolved input paths."""

    name: str
    inputs: AnalysisInputs


def analyze_partitions(partitions: List["PartitionInputs"], progress=None,
                       skill_manager=None,
                       config: Optional[AnalysisConfig] = None
                       ) -> List[Tuple[str, AnalysisReport]]:
    """Analyse several partitions and return ``[(name, report), ...]``.

    Each partition is analysed independently through :func:`analyze_paths`, so
    the returned reports are self-contained and can be shown side by side. The
    optional ``progress`` callback receives ``(done_partitions, total, msg)``
    where the message is prefixed with the active partition name.

    Raises:
        FileNotFoundError / ValueError: propagated from the first partition
        whose inputs are missing.
    """
    results: List[Tuple[str, AnalysisReport]] = []
    total = len(partitions)
    for i, part in enumerate(partitions):
        def _sub(done, sub_total, msg, _i=i, _name=part.name):
            if progress:
                progress(_i, total, f"[{_name}] {msg}")
        report = analyze_paths(part.inputs, progress=_sub,
                               skill_manager=skill_manager, config=config)
        results.append((part.name, report))
    if progress:
        progress(total, total, "All partitions complete")
    return results
