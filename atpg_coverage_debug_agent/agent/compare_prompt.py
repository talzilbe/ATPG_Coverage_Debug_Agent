"""Prompt section for the two-run comparison (Compare Runs tab).

The deterministic comparison (:mod:`..analysis.run_compare`) is handed to
the model as a compact digest plus an output contract that reuses the
headings of the main system prompt, so the answer renders in the same
foldable layout as a single-run diagnosis.
"""

from __future__ import annotations

from typing import Any, Dict, List

MAX_CATEGORY_ROWS = 15
MAX_CONSTRAINT_ROWS = 20
MAX_HIER_ROWS = 10
MAX_HOTSPOT_ROWS = 10
MAX_SAMPLE_WORSE = 30
MAX_SAMPLE_BETTER = 15


def _pct(v: Any) -> str:
    return "n/a" if v is None else f"{v:.4f}%"


def _signed(v: Any) -> str:
    return "n/a" if v is None else f"{v:+}"


def _side_lines(tag: str, side: Dict[str, Any]) -> List[str]:
    src = {"files": "analysed from its files",
           "report": f"saved report {side.get('report_path') or ''}".strip(),
           "current": "the analysis open in the main window"}.get(
               side.get("source"), side.get("source", ""))
    return [
        f"- {tag} '{side.get('label')}' ({src}): design "
        f"{side.get('design') or '-'}; netlist {side.get('netlist') or '-'}; "
        f"fault list {side.get('faults') or '-'}; constraints "
        f"{side.get('constraints') or '-'}; {side.get('total_faults', 0):,} "
        f"faults, {side.get('loss_count', 0):,} coverage-loss; "
        f"{side.get('constraint_count', 0)} constraint directives."]


def comparison_lines(comp: Any, agentic: bool = False) -> List[str]:
    """The comparison section appended to the user payload."""
    d = comp.as_dict(max_moves=0)
    lines: List[str] = [
        "",
        f"# RUN COMPARISON: A = baseline '{comp.a_label}', "
        f"B = new '{comp.b_label}'",
        "This session compares two ATPG runs. Every section above describes "
        "run B. The comparison below was computed deterministically from "
        "both runs' inputs; its counts are exact -- quote them, never "
        "re-derive or re-add them.",
        "",
        "## Runs",
    ]
    lines += _side_lines("A", d["sides"]["a"])
    lines += _side_lines("B", d["sides"]["b"])

    lines += ["", "## Coverage A -> B"]
    for name in ("test_coverage", "fault_coverage", "atpg_effectiveness"):
        m = d["metrics"].get(name) or {}
        lines.append(f"- {name}: {_pct(m.get('a'))} -> {_pct(m.get('b'))} "
                     f"(delta {_signed(m.get('delta'))} points)")
    for name in ("total_faults", "coverage_loss"):
        m = d["metrics"].get(name) or {}
        lines.append(f"- {name}: {m.get('a')} -> {m.get('b')} "
                     f"(delta {_signed(m.get('delta'))})")
    if d["roles"]:
        lines.append("- coverage roles: " + "; ".join(
            f"{r} {v['a']}->{v['b']}" for r, v in d["roles"].items()))
    c = d["counts"]
    lines.append(f"- faults that moved: {c['worse']} became coverage loss, "
                 f"{c['better']} stopped being loss, {c['reclassified']} "
                 f"changed loss category, {c['unchanged_loss']} were loss in "
                 "both with the same class.")

    lines += ["", "## Faults that moved, by cause (the bridge; counts, not "
              "predictions)",
              "cause | became loss | stopped being loss | net"]
    for row in d["bridge"]:
        lines.append(f"{row['cause']} | {row['worse']} | {row['better']} | "
                     f"{row['net']:+}")
    lines.append("Cause meanings: fault_list_scope = the fault exists in "
                 "only one run's fault list; constraint_change = a "
                 "constraint added/removed/changed reaches it; "
                 "constant_driver = a constant drives the site; scan_change "
                 "= non-scan/unstitched neighbour; atpg_effort = aborted "
                 "class; structural = the netlist changed in that "
                 "hierarchy; unmapped = not found in the netlist; "
                 "unexplained = the inputs show no difference at the site.")

    if d["categories"]:
        lines += ["", "## Categories that changed",
                  "subclass | role | A | B | delta | main cause in | "
                  "main cause out"]
        for r in d["categories"][:MAX_CATEGORY_ROWS]:
            lines.append(f"{r['subclass']} | {r['role']} | {r['a']} | "
                         f"{r['b']} | {r['delta']:+} | "
                         f"{r['main_cause_in'] or '-'} | "
                         f"{r['main_cause_out'] or '-'}")

    cons = d["constraints"]
    lines += ["", f"## Constraint differences ({cons.get('added', 0)} added, "
              f"{cons.get('removed', 0)} removed, {cons.get('changed', 0)} "
              f"changed, {cons.get('unchanged', 0)} unchanged)"]
    rows = sorted(cons.get("rows", []),
                  key=lambda r: -(r["faults_worse"] + r["faults_better"]))
    for r in rows[:MAX_CONSTRAINT_ROWS]:
        lines.append(f"- {r['status']}: A `{r['a_text'] or '-'}` -> B "
                     f"`{r['b_text'] or '-'}` (moved faults reached: "
                     f"{r['faults_worse']} worse, {r['faults_better']} "
                     "better)")
    if len(rows) > MAX_CONSTRAINT_ROWS:
        lines.append(f"- ({MAX_CONSTRAINT_ROWS} of {len(rows)} listed; "
                     "compare_runs view=constraints has all)")

    net = d["netlist"]
    lines += ["", "## Netlist differences"]
    if not net.get("available"):
        lines.append(f"- {net.get('reason', 'not available')}")
    elif net.get("identical"):
        lines.append("- The netlist summaries are identical.")
    else:
        lines.append("- totals: " + "; ".join(
            f"{k} {v['a']}->{v['b']}" for k, v in net["totals"].items()))
        lines.append(f"- modules added: {net.get('modules_added_total', 0)}, "
                     f"removed: {net.get('modules_removed_total', 0)}")
        for r in net.get("hierarchy", [])[:MAX_HIER_ROWS]:
            lines.append(f"- {r['status']} {r['path']}: cells "
                         f"{r['cells']['a']}->{r['cells']['b']}, non-scan "
                         f"flops {r['non_scan']['a']}->{r['non_scan']['b']}, "
                         f"tie cells {r['tie_cells']['a']}->"
                         f"{r['tie_cells']['b']}")

    if d["hotspots"]:
        lines += ["", "## Hierarchy areas whose coverage loss changed most",
                  "path | A loss | B loss | delta"]
        for r in d["hotspots"][:MAX_HOTSPOT_ROWS]:
            lines.append(f"{r['path']} | {r['a']} | {r['b']} | "
                         f"{r['delta']:+}")

    renames = [r for r in d["renames"] if r["enabled"]]
    if renames:
        lines += ["", "## Hierarchy renames applied to A's paths"]
        for r in renames:
            lines.append(f"- {r['from']} -> {r['to']} ({r['count']} faults)")
    if d["warnings"]:
        lines += ["", "## Comparison warnings"]
        lines += [f"- {w}" for w in d["warnings"]]

    worse = [m for m in comp.moves if m.direction != "better"]
    better = [m for m in comp.moves if m.direction == "better"]
    if comp.moves:
        lines += ["", "## Sample moved faults (path | stuck | A class -> B "
                  "class | cause | detail)"]
        for m in worse[:MAX_SAMPLE_WORSE] + better[:MAX_SAMPLE_BETTER]:
            lines.append(f"{m.path} | {m.stuck or '-'} | "
                         f"{m.a_class or m.a_status} -> "
                         f"{m.b_class or m.b_status} | {m.cause} | "
                         f"{m.detail or '-'}")
        shown = min(len(worse), MAX_SAMPLE_WORSE) + min(len(better),
                                                       MAX_SAMPLE_BETTER)
        if shown < len(comp.moves):
            lines.append(f"({shown} of {len(comp.moves)} moved faults "
                         "listed" + ("; compare_runs view=moves pages "
                                     "through all)" if agentic else ")"))

    if d["gap_plan"]:
        lines += ["", "## Deterministic gap plan"]
        for i, g in enumerate(d["gap_plan"], 1):
            lines.append(f"G{i}. {g['label']} ({g['faults']} faults): "
                         + " ".join(g["steps"][:2]))

    lines += [
        "",
        "## TASK -- RUN COMPARISON (this replaces the TASK above and the "
        "system prompt's final question)",
        "Explain to the engineer WHY coverage changed from A to B, what the "
        "key differences between the two runs are, and what to do to close "
        "the gap (or keep a gain). Use the output headings of the system "
        "prompt with this meaning:",
        "- `## A. Verdict`: first line `Confidence: ...`; then coverage A -> "
        "B in one sentence and the one or two input differences that drive "
        "it, with the fault counts from the bridge.",
        "- `## Actions`: 1-3 steps that close the gap, most valuable first, "
        "pointing at a gap-plan entry (G1, G2...) or a constraint line. "
        "Never predict a coverage gain; the re-run measures it.",
        "- `## E. Detailed Debug Notes`: one `### E<n>: <key difference>` per "
        "key difference, largest fault count first: what changed in the "
        "inputs, which faults it reaches (count plus one or two verbatim "
        "sample paths), the mechanism, then `#### Evidence`.",
        "- `## B. Evidence Gaps That Change The Answer`: e.g. faults "
        "attributed 'unexplained', a saved-report side, a missing netlist "
        "summary, a fault-model or collapsing mismatch.",
        "- `## C. Corrections To The Computed Analysis`: only where you "
        "disagree with a computed cause: fault | computed cause | your cause "
        "| evidence.",
        "- `## F. Fix Plan Review`: review the deterministic gap plan above.",
        "Rules: 'unexplained' means the inputs show no difference at that "
        "site -- say so and name what would settle it (for example "
        "analyze_fault in both runs, or the two ATPG dofiles); never invent "
        "a cause. Paths from either run may be quoted, copied exactly.",
    ]
    if agentic:
        lines.append(
            "Tools: `compare_runs` answers about the comparison (view = "
            "overview | categories | moves | fault | constraints | netlist | "
            "hotspots | gap_plan | renames; moves filter by direction, cause, "
            "subclass, path). Every other tool answers about run B. Check "
            "the largest causes with compare_runs view=moves and a few "
            "samples with view=fault before concluding.")
        lines.append(
            "Tessent: when `tessent_session_status` lists a session for each "
            "run, settle 'unexplained' moves in the tool itself: "
            "`tessent_run_both` runs one script in both runs (e.g. "
            "report_statistics, or analyze_fault on a fault whose path is "
            "the same in A and B); `tessent_run` with run='A' or run='B' "
            "targets one run; `tessent_collect_evidence` with run='A' "
            "samples A's own fault list. Quote both transcripts and say "
            "which run each came from.")
    return lines
