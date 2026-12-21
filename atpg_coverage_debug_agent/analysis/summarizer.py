"""Summarisation and repeated-pattern detection, plus the orchestration entry.

:func:`build_report` is the single high-level call that ties parsers, the
connectivity model, the mapper and the root-cause engine together into an
:class:`AnalysisReport`.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import List, Optional, Tuple

from ..config.analysis_config import AnalysisConfig, resolve
from ..diagnostics import UnrecognisedTracker
from ..models import (
    AnalysisReport,
    AnalysisSummary,
    ConstraintRecord,
    FaultAnalysisResult,
    FaultClass,
    FaultRecord,
    PatternGroup,
    RootCause,
)
from ..parser.verilog_parser import VerilogNetlist
from .attribution import attribute_categories
from .census import build_census, census_warnings
from .connectivity import ConnectivityModel
from .disposition import classify_snapshot
from .mapper import FaultMapper
from .reachability import profile_categories
from .recommend import build_recommendations
from .root_cause import RootCauseEngine
from .statistics import (compute_statistics, enrich_categories,
                         exclude_subclass, select_categories)
from .unresolved import diagnose_unresolved

logger = logging.getLogger(__name__)


class Summarizer:
    """Builds the executive summary and repeated-pattern groups."""

    def __init__(self, faults: List[FaultRecord],
                 results: List[FaultAnalysisResult],
                 constraints: List[ConstraintRecord]) -> None:
        self.faults = faults
        self.results = results
        self.constraints = constraints

    def summary(self, warnings: Optional[List[str]] = None,
                unresolved_causes: Optional[dict] = None) -> AnalysisSummary:
        class_counts = Counter(f.fault_class.value for f in self.faults)
        subtype_counts = Counter(
            (f.raw_class_token or f.fault_class.value) for f in self.faults
        )
        coverage_loss = [r for r in self.results]

        root_causes = Counter(r.root_cause.value for r in coverage_loss)
        # Rank hotspots over the ACTIONABLE population only. Ranking over the
        # raw loss total puts tie cells at the top -- one constant driver can
        # hold tens of thousands of undetectable faults -- and buries the
        # instances that are actually worth opening. The tied and unmapped
        # populations are enumerated in their own section instead.
        actionable_results = [
            r for r in coverage_loss
            if r.connectivity_known and r.root_cause is not RootCause.TIED_CONSTANT
        ]
        ranked = actionable_results or coverage_loss
        instances = Counter(
            r.instance_name for r in ranked if r.instance_name
        )
        modules = Counter(
            r.mapping.cell_type for r in ranked if r.mapping.cell_type
        )
        constraint_counter: Counter = Counter()
        for r in coverage_loss:
            if r.constraint_related:
                for fact in r.observed_facts:
                    if fact.startswith("Constraint ("):
                        constraint_counter[fact] += 1

        # Evidence quality. Faults that never mapped and faults held at a hard
        # constant are both counted separately: the first rest on no evidence
        # at all, the second are undetectable by construction. Leaving either
        # inside the general loss total is what makes a priority ranking wrong.
        mapped = sum(1 for r in coverage_loss if r.connectivity_known)
        unmapped = len(coverage_loss) - mapped
        scan_counts = Counter(r.scan_cell_state or "unknown"
                              for r in coverage_loss)
        tied = sum(1 for r in coverage_loss
                   if r.root_cause is RootCause.TIED_CONSTANT)
        actionable = len(actionable_results)

        return AnalysisSummary(
            total_faults=len(self.faults),
            class_counts=dict(class_counts),
            subtype_counts=dict(subtype_counts),
            coverage_loss_count=len(coverage_loss),
            top_root_causes=root_causes.most_common(5),
            top_instances=instances.most_common(10),
            top_modules=modules.most_common(10),
            top_constraints=constraint_counter.most_common(5),
            warnings=warnings or [],
            mapped_count=mapped,
            unmapped_count=unmapped,
            scan_evidence_counts=dict(scan_counts),
            tied_constant_count=tied,
            actionable_loss_count=actionable,
            unresolved_causes=dict(unresolved_causes or {}),
        )

    def patterns(self) -> List[PatternGroup]:
        """Group repeated issues to surface systemic problems."""
        groups: List[PatternGroup] = []

        # By root cause.
        rc_counter: Counter = Counter()
        rc_samples = {}
        for r in self.results:
            key = r.root_cause.value
            rc_counter[key] += 1
            rc_samples.setdefault(key, []).append(r.fault.fault_object)
        for key, count in rc_counter.most_common():
            if count >= 2:
                groups.append(PatternGroup(
                    kind="root_cause", key=key, count=count,
                    sample_faults=rc_samples[key][:5],
                ))

        # By instance.
        inst_counter: Counter = Counter()
        inst_samples = {}
        for r in self.results:
            if r.instance_name:
                inst_counter[r.instance_name] += 1
                inst_samples.setdefault(r.instance_name, []).append(
                    r.fault.fault_object)
        for key, count in inst_counter.most_common():
            if count >= 2:
                groups.append(PatternGroup(
                    kind="instance", key=key, count=count,
                    sample_faults=inst_samples[key][:5],
                ))

        # By constraint.
        con_counter: Counter = Counter()
        con_samples = {}
        for r in self.results:
            if r.constraint_related:
                for fact in r.observed_facts:
                    if fact.startswith("Constraint ("):
                        con_counter[fact] += 1
                        con_samples.setdefault(fact, []).append(
                            r.fault.fault_object)
        for key, count in con_counter.most_common():
            if count >= 2:
                groups.append(PatternGroup(
                    kind="constraint", key=key, count=count,
                    sample_faults=con_samples[key][:5],
                ))

        # By unresolved boundary.
        unresolved = [r for r in self.results
                      if r.mapping.confidence.value == "unresolved"]
        if len(unresolved) >= 2:
            groups.append(PatternGroup(
                kind="boundary", key="unresolved_mapping",
                count=len(unresolved),
                sample_faults=[r.fault.fault_object for r in unresolved[:5]],
            ))
        return groups


def triage_population(statistics, disposition, faults: List[FaultRecord]):
    """Pick the statistics and faults the triage should be built from.

    A fault-disposition step reclassifies a block of faults into a waiver
    subclass and excludes it from the relevant coverage column. That step
    rewrites the AU subclass distribution, so the triage is built from the
    RELEVANT population -- the one the ATPG tool itself debugs against --
    while the census still reconciles against the full population.

    Returns:
        ``(relevant_statistics_or_None, triage_statistics, triage_faults)``.
    """
    if not disposition.has_relevant_population:
        return None, statistics, faults
    relevant = exclude_subclass(statistics, disposition.waiver_subclass)
    waived = disposition.waiver_subclass.upper()
    triage_faults = [f for f in faults
                     if (f.dotted_class or "").upper() != waived]
    return relevant, relevant, triage_faults


def build_report(netlist: VerilogNetlist, faults: List[FaultRecord],
                 constraints: List[ConstraintRecord],
                 parser_warnings: Optional[List[str]] = None,
                 progress=None,
                 config: Optional[AnalysisConfig] = None,
                 faults_path: str = "",
                 fault_list_candidates=None,
                 cache=None, locate=None,
                 fault_model: str = "stuck") -> AnalysisReport:
    """Run the full analysis pipeline and return an :class:`AnalysisReport`.

    Args:
        netlist: Parsed netlist.
        faults: Parsed fault records.
        constraints: Parsed constraint records (may be empty).
        parser_warnings: Aggregated warnings from the parsing stage.
        progress: Optional ``callable(done:int, total:int, msg:str)`` for UI
            progress reporting.
        config: Analysis configuration; the active one is used when omitted.
        faults_path: Path the fault list was read from, used only to place the
            snapshot relative to the run's fault-disposition step.
        fault_list_candidates: Sibling fault lists found beside it.
        cache: Optional ``AnalysisCache``; constraint-independent results
            (mappings, tie drivers, site profiles) are reused from it.
        locate: Optional ``callable(connectivity, mapper)`` that places
            constraints naming an internal pin before any fault is matched.

    Returns:
        A populated :class:`AnalysisReport`.
    """
    config = resolve(config)
    warnings: List[str] = list(parser_warnings or [])
    warnings.extend(netlist.warnings)

    if not constraints:
        warnings.append(
            "No constraints provided/parsed; constraint-related diagnoses are "
            "disabled."
        )

    connectivity = ConnectivityModel(netlist)
    mapper = FaultMapper(connectivity, cache=cache)
    if locate is not None:
        locate(connectivity, mapper)
    engine = RootCauseEngine(connectivity, mapper, constraints)

    loss_faults = [f for f in faults if f.is_coverage_loss]
    results: List[FaultAnalysisResult] = []
    total = len(loss_faults)
    # Unmapped fault objects get the same treatment as an unrecognised class:
    # counted per distinct cause, sampled verbatim, and measured against a
    # configurable threshold. Silent fallback is banned tool-wide, not just in
    # the fault-class map.
    mapping_tracker = UnrecognisedTracker(
        domain="unmapped fault object",
        threshold_pct=config.unmapped_object_threshold_pct,
        sample_limit=config.sample_limit,
        fatal=config.unmapped_object_fatal,
    )
    for idx, fault in enumerate(loss_faults, start=1):
        result = engine.analyze_fault(fault)
        results.append(result)
        mapping_tracker.seen()
        if not result.connectivity_known:
            leaf = (fault.normalized_object or "").split("/")[-1] or "(empty)"
            mapping_tracker.add(leaf, sample=fault.fault_object,
                                line_number=fault.line_number)
        if progress is not None and (idx % 25 == 0 or idx == total):
            progress(idx, total, f"Analysed {idx}/{total} coverage-loss faults")

    mapping_report = mapping_tracker.enforce()
    warnings.extend(mapping_report.warnings())

    summarizer = Summarizer(faults, results, constraints)

    # Explain the mapping holes before anything is concluded from them.
    diagnosis = diagnose_unresolved(results, netlist)
    if diagnosis.unresolved:
        warnings.append(diagnosis.note)
        for group in diagnosis.groups[:5]:
            warnings.append(
                f"  unresolved [{group.cause}] x{group.count} "
                f"(family '{group.family}'): "
                f"{group.as_dict()['meaning']}"
            )

    summary = summarizer.summary(warnings, diagnosis.by_cause)
    patterns = summarizer.patterns()

    statistics = compute_statistics(faults, config=config)

    disposition = classify_snapshot(faults_path, statistics,
                                    fault_list_candidates, config)
    relevant, triage_stats, triage_faults = triage_population(
        statistics, disposition, faults)

    selected = enrich_categories(select_categories(triage_stats), triage_faults)
    if progress is not None:
        progress(0, 0, "Tracing blocking sources (tie cells, constraints)")
    attribute_categories(selected, results, connectivity, constraints,
                         cache=cache)
    if progress is not None:
        progress(0, 0, "Profiling hard-to-test fault sites")
    profile_categories(selected, results, connectivity, constraints,
                       cache=cache)
    recommendations = build_recommendations(triage_stats, selected,
                                            fault_model=fault_model)

    logger.info(
        "Analysis complete: %d total faults, %d coverage-loss faults, "
        "%d pattern group(s).",
        len(faults), len(results), len(patterns),
    )
    report = AnalysisReport(
        summary=summary,
        fault_results=results,
        pattern_groups=patterns,
        warnings=warnings,
        statistics=statistics,
        relevant_statistics=relevant,
        disposition=disposition,
        selected_categories=selected,
        recommendations=recommendations,
        unresolved_diagnosis=diagnosis,
    )
    if disposition.warnings:
        report.warnings.extend(disposition.warnings)
        report.summary.warnings = list(report.warnings)

    # Hard self-check, on every run rather than only under test: the fault
    # classes must sum to the population the report puts on its cover. A
    # residual here is a defect in this tool, and the one thing that must
    # never happen to it is being quietly absorbed -- a reader who finds an
    # unexplained delta will invent a bucket to hold it.
    census_issues = census_warnings(build_census(report, config=config))
    if census_issues:
        report.warnings.extend(census_issues)
        report.summary.warnings = list(report.warnings)

    # Compare the ATPG tool's own subclass with the structural root cause on
    # every mapped fault, then turn every recorded weak spot -- reduced
    # confidence, partial attribution, mixed profile, contradiction -- into
    # an ordered list of questions the reviewer should spend its budget on.
    from .agreement import cross_check
    from .open_questions import build_open_questions
    report.agreement = cross_check(results)
    report.open_questions = build_open_questions(report)
    return report
