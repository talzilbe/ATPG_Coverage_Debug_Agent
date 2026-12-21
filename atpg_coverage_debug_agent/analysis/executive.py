"""The manager-level digest of an analysis: a few numbers, a few sentences.

Two builders produce the same :class:`ExecutiveSummary` shape:

* :func:`build_preliminary` needs only the parsed fault list, so the GUI can
  show it within seconds of pressing Analyze while the netlist stages run.
  It uses the SAME statistics, selection, clustering, scoring and
  recommendation functions as :func:`..analysis.summarizer.build_report`, so
  every count it prints is the count the final report will print.
* :func:`build_final` reads the finished :class:`..models.AnalysisReport` and
  adds what only the netlist can tell: mapped/actionable counts, measured
  Tessent metrics, the agent-edited fix plan and the open questions.

Nothing here is new analysis; it is a projection chosen for a reader who
wants the picture, not the evidence. The full report and the agent keep the
evidence.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from ..knowledge.subclasses import describe_subclass
from ..models import FaultRecord

logger = logging.getLogger(__name__)

#: How many loss categories the digest shows.
MAX_CATEGORIES = 5
#: How many hierarchy blocks the digest shows.
MAX_HOTSPOTS = 5
#: How many first actions the digest shows.
MAX_ACTIONS = 3


@dataclass
class ExecCategory:
    """One coverage-loss category in plain words."""

    subclass: str
    count: int
    pct: float
    meaning: str
    actionable: str = "partial"
    confidence: str = ""
    top_block: str = ""
    top_block_share: float = 0.0


@dataclass
class ExecHotspot:
    """One hierarchy block where loss concentrates."""

    prefix: str
    count: int
    subclass: str


@dataclass
class ExecAction:
    """One recommended first action, one sentence, no tool commands."""

    subclass: str
    title: str
    sentence: str
    effort: str = ""
    risk: str = ""
    origin: str = "offline"


@dataclass
class ExecutiveSummary:
    """The digest itself. See the module docstring for who it is for."""

    preliminary: bool
    design: str = ""
    total_faults: int = 0
    loss_count: int = 0
    loss_pct: float = 0.0
    test_coverage: Optional[float] = None
    fault_coverage: Optional[float] = None
    measured_test_coverage: Optional[float] = None
    #: ``None`` while preliminary: these need the netlist.
    actionable_loss_count: Optional[int] = None
    mapped_count: Optional[int] = None
    unmapped_count: Optional[int] = None
    tied_constant_count: Optional[int] = None
    categories: List[ExecCategory] = field(default_factory=list)
    hotspots: List[ExecHotspot] = field(default_factory=list)
    actions: List[ExecAction] = field(default_factory=list)
    agent_focus: List[str] = field(default_factory=list)
    stage_note: str = ""
    population_note: str = ""
    #: ``transition`` for at-speed runs; ``""`` means stuck-at.
    fault_model: str = ""
    #: How the model was decided, for the title line.
    fault_model_note: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutiveSummary":
        data = dict(data or {})
        data["categories"] = [ExecCategory(**c)
                              for c in data.get("categories") or []]
        data["hotspots"] = [ExecHotspot(**h)
                            for h in data.get("hotspots") or []]
        data["actions"] = [ExecAction(**a)
                           for a in data.get("actions") or []]
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


def _one_sentence(text: str) -> str:
    text = " ".join((text or "").split())
    if not text:
        return ""
    for stop in (". ", "; "):
        idx = text.find(stop)
        if 0 < idx < len(text) - 1:
            text = text[: idx + 1]
            break
    return text if text.endswith((".", "!", "?")) else text + "."


def _meaning(subclass: str, fault_model: str = "") -> str:
    info = describe_subclass(subclass, fault_model or None)
    if info is None:
        return "A coverage-loss class this tool has no description for."
    return _one_sentence(info.meaning) or info.title


def _claim_free(text: str) -> str:
    """Drop a sentence that promises a coverage gain; keep factual ones."""
    from .guardrails import scan_claims
    sentence = _one_sentence(text)
    if sentence and scan_claims(sentence):
        return ""
    return sentence


def _categories(selected, fault_model: str = "") -> List[ExecCategory]:
    out: List[ExecCategory] = []
    for cat in (selected or [])[:MAX_CATEGORIES]:
        verdict = getattr(cat, "verdict", None)
        clusters = getattr(cat, "clusters", None)
        top = getattr(clusters, "top", None)
        confidence = getattr(verdict, "confidence", "")
        out.append(ExecCategory(
            subclass=cat.subclass_id,
            count=cat.stat.count,
            pct=round(cat.stat.pct, 2),
            meaning=_meaning(cat.subclass_id, fault_model),
            actionable=str(getattr(verdict, "actionable", "partial")),
            confidence=str(getattr(confidence, "value", confidence) or ""),
            top_block=top.prefix if top is not None else "",
            top_block_share=round(getattr(clusters, "top_share", 0.0) or 0.0,
                                  4),
        ))
    return out


def _hotspots(selected) -> List[ExecHotspot]:
    spots: List[ExecHotspot] = []
    for cat in selected or []:
        clusters = getattr(cat, "clusters", None)
        for cl in (getattr(clusters, "clusters", None) or [])[:3]:
            spots.append(ExecHotspot(prefix=cl.prefix, count=cl.count,
                                     subclass=cat.subclass_id))
    spots.sort(key=lambda s: (-s.count, s.prefix))
    return spots[:MAX_HOTSPOTS]


def _actions(recommendations) -> List[ExecAction]:
    actions: List[ExecAction] = []
    seen = set()
    for rec in recommendations or []:
        if getattr(rec, "superseded", False) or rec.subclass_id in seen:
            continue
        fix = rec.fix
        sentence = (_claim_free(getattr(fix, "rationale", ""))
                    or _claim_free(getattr(fix, "expected_effect", ""))
                    or "See the Fix Plan for the exact steps.")
        actions.append(ExecAction(
            subclass=rec.subclass_id,
            title=fix.title,
            sentence=sentence,
            effort=str(getattr(fix, "effort", "") or ""),
            risk=str(getattr(fix, "risk", "") or ""),
            origin=str(getattr(rec, "origin", "offline") or "offline"),
        ))
        seen.add(rec.subclass_id)
        if len(actions) == MAX_ACTIONS:
            break
    return actions


def _population_note(disposition) -> str:
    if disposition is None or not disposition.has_relevant_population:
        return ""
    return (f"{disposition.waiver_count:,} faults in the waiver class "
            f"{disposition.waiver_subclass} are excluded from the triage "
            "below, as the ATPG flow itself excludes them.")


def _model_fields(info) -> Dict[str, str]:
    """ExecutiveSummary fields for a FaultModelInfo; empty for stuck-at."""
    if info is None or getattr(info, "model", "stuck") == "stuck":
        return {}
    return {"fault_model": info.model, "fault_model_note": info.describe()}


def build_preliminary(faults: List[FaultRecord], config=None,
                      faults_path: str = "", fault_list_candidates=None,
                      design: str = "", fault_model=None) -> ExecutiveSummary:
    """Digest from the fault list alone, before the netlist is read.

    Mirrors the triage steps of :func:`..analysis.summarizer.build_report`
    so the figures it prints are the final report's figures. Fields that
    need the netlist stay ``None``.
    """
    from ..config.analysis_config import resolve
    from .disposition import classify_snapshot
    from .recommend import build_recommendations
    from .statistics import (compute_statistics, enrich_categories,
                             select_categories)
    from .summarizer import triage_population

    config = resolve(config)
    statistics = compute_statistics(faults, config=config)
    disposition = classify_snapshot(faults_path, statistics,
                                    fault_list_candidates, config)
    _, triage_stats, triage_faults = triage_population(
        statistics, disposition, faults)
    selected = enrich_categories(select_categories(triage_stats), triage_faults)
    model = _model_fields(fault_model)
    recommendations = build_recommendations(
        triage_stats, selected, fault_model=model.get("fault_model"))
    metrics = statistics.metrics() if hasattr(statistics, "metrics") else {}

    total = statistics.total_faults
    loss = statistics.loss_count
    return ExecutiveSummary(
        preliminary=True,
        design=design,
        total_faults=total,
        loss_count=loss,
        loss_pct=round(100.0 * loss / total, 2) if total else 0.0,
        test_coverage=metrics.get("test_coverage"),
        fault_coverage=metrics.get("fault_coverage"),
        categories=_categories(selected, model.get("fault_model", "")),
        hotspots=_hotspots(selected),
        actions=_actions(recommendations),
        agent_focus=[c.subclass_id for c in selected],
        stage_note=("Quick look from the fault list. The netlist is still "
                    "being analysed: mapped and actionable counts, blocking "
                    "sources and the final fix order follow."),
        population_note=_population_note(disposition),
        **model,
    )


def build_final(report: Any) -> ExecutiveSummary:
    """Digest from a finished report, including what the netlist told us."""
    from .tool_evidence import measured_metrics

    summary = report.summary
    statistics = getattr(report, "statistics", None)
    metrics = statistics.metrics() if statistics is not None else {}
    selected = getattr(report, "selected_categories", None) or []
    try:
        from .fix_plan_edits import effective_plan
        plan = effective_plan(report)
    except Exception:  # noqa: BLE001 - the digest must never fail a load
        plan = getattr(report, "recommendations", None) or []
    measured = measured_metrics(report)

    focus = [c.subclass_id for c in selected]
    for q in getattr(report, "open_questions", None) or []:
        subject = getattr(q, "subject", "")
        if subject and subject not in focus and len(focus) < 8:
            focus.append(subject)

    sources = getattr(report, "sources", None) or {}
    total = summary.total_faults
    loss = summary.coverage_loss_count
    from .fault_model import info_of
    model = _model_fields(info_of(report))
    return ExecutiveSummary(
        preliminary=False,
        design=str(sources.get("design") or ""),
        total_faults=total,
        loss_count=loss,
        loss_pct=round(100.0 * loss / total, 2) if total else 0.0,
        test_coverage=metrics.get("test_coverage"),
        fault_coverage=metrics.get("fault_coverage"),
        measured_test_coverage=measured.get("test_coverage"),
        actionable_loss_count=summary.actionable_loss_count,
        mapped_count=summary.mapped_count,
        unmapped_count=summary.unmapped_count,
        tied_constant_count=summary.tied_constant_count,
        categories=_categories(selected, model.get("fault_model", "")),
        hotspots=_hotspots(selected),
        actions=_actions(plan),
        agent_focus=focus,
        stage_note=("Agent Smith can now investigate the categories below "
                    "with the netlist evidence."),
        population_note=_population_note(getattr(report, "disposition",
                                                 None)),
        **model,
    )
