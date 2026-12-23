"""Deterministic snapshot of everything a stuck-at analysis produces.

``python -m tests.stuckat_snapshot`` rewrites the golden file; only do that for
an intended stuck-at change.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict

from atpg_coverage_debug_agent.agent.debug_agent import (
    AGENTIC_SYSTEM_PROMPT, SYSTEM_PROMPT, build_user_payload)
from atpg_coverage_debug_agent.analysis.executive import build_final
from atpg_coverage_debug_agent.analysis.investigate import serialize_triage
from atpg_coverage_debug_agent.analysis.tool_evidence import (
    build_collect_script, collect_targets)
from atpg_coverage_debug_agent.app import run_analysis
from atpg_coverage_debug_agent.launcher.profiles import load_profiles
from atpg_coverage_debug_agent.launcher.visualizer import fault_inspect_commands
from atpg_coverage_debug_agent.reporting.csv_report import render_rows
from atpg_coverage_debug_agent.reporting.html_report import build_html_report
from atpg_coverage_debug_agent.reporting.markdown_report import render_markdown

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLDEN = os.path.join(ROOT, "tests", "fixtures", "stuckat_golden.json")

CASES = {
    "demo": ("sample_data/demo_netlist.v", "sample_data/demo_faults.mtfi",
             "sample_data/demo_constraints.do"),
    "synth_a": ("tests/fixtures/partitions/synth_a/netlist.v",
                "tests/fixtures/partitions/synth_a/faults.mtfi",
                "tests/fixtures/partitions/synth_a/constraints.do"),
}

_HEADING = re.compile(r"<h([1-3])[^>]*>(.*?)</h\1>", re.S)
# The date alone too: the report cover prints it without a time.
_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?\b|"
                   r"\b[A-Z][a-z]+ \d{1,2}, \d{4}( \d{2}:\d{2})?\b")


def _clean(text: str) -> str:
    return _TIME.sub("<TIME>", str(text).replace(ROOT, "<ROOT>"))


def _sha(text: str) -> str:
    return hashlib.sha256(_clean(text).encode("utf-8")).hexdigest()


def _plain(value: Any) -> Any:
    return json.loads(_clean(json.dumps(value, sort_keys=True, default=str)))


def snapshot_report(report: Any) -> Dict[str, Any]:
    stats = report.statistics
    rows = render_rows(report)
    html = build_html_report(report)
    markdown = render_markdown(report)
    targets = collect_targets(report.fault_results, triage=serialize_triage(
        stats, report.selected_categories, report.recommendations))
    return _plain({
        "total_faults": report.summary.total_faults,
        "statistics": stats.as_dict(),
        "metrics": stats.metrics(),
        "selected": [{
            "subclass": c.subclass_id,
            "count": c.stat.count,
            "rank": c.rank,
            "reason": c.reason,
            "verdict": getattr(c.verdict, "actionable", None),
            "confidence": getattr(c.verdict, "confidence", None),
            "attribution": getattr(c.attribution, "verdict", None),
            "reachability": getattr(c.reachability, "dominant", None),
        } for c in report.selected_categories],
        "recommendations": [(r.rank, r.fix.fix_id, r.subclass_id,
                             r.fix.title, r.actionable)
                            for r in report.recommendations],
        "root_causes": dict(sorted(Counter(
            str(getattr(r.root_cause, "value", r.root_cause))
            for r in report.fault_results).items())),
        "csv_rows": rows,
        "html_headings": [h for _l, h in _HEADING.findall(html)],
        "html_sha": _sha(html),
        "markdown_headings": [line for line in markdown.splitlines()
                              if line.startswith("#")],
        "markdown_sha": _sha(markdown),
        "executive": build_final(report).as_dict(),
        "payload_sha": _sha(build_user_payload(report, 200)),
        "agentic_payload_sha": _sha(build_user_payload(report, 200,
                                                       agentic=True)),
        "collect_script": build_collect_script(targets),
    })


def snapshot_all() -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "system_prompt_sha": _sha(SYSTEM_PROMPT),
        "agentic_system_prompt_sha": _sha(AGENTIC_SYSTEM_PROMPT),
    }
    for name, (netlist, faults, constraints) in CASES.items():
        report = run_analysis(os.path.join(ROOT, netlist),
                              os.path.join(ROOT, faults),
                              os.path.join(ROOT, constraints))
        out[name] = snapshot_report(report)
    inspect = {}
    profiles = load_profiles([Path(ROOT) / "profiles"])
    for profile in sorted(profiles.values(), key=lambda p: p.name):
        inspect[profile.name] = {
            v: fault_inspect_commands(profile, "/top/u1/A", v)
            for v in ("0", "1", "")}
    out["fault_inspect"] = inspect
    return out


if __name__ == "__main__":
    os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
    with open(GOLDEN, "w", encoding="utf-8") as fh:
        json.dump(snapshot_all(), fh, indent=1, sort_keys=True)
        fh.write("\n")
    print("wrote", GOLDEN)
