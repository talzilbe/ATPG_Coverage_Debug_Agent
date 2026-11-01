"""Comparing two runs: matching, attribution, diffs, agent hand-off, export."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from atpg_coverage_debug_agent.analysis import investigate
from atpg_coverage_debug_agent.analysis.netlist_digest import (
    NetlistDigest,
    build_digest,
    diff_digests,
)
from atpg_coverage_debug_agent.analysis.run_compare import (
    PrefixRename,
    RunSide,
    compare_runs,
    detect_prefix_map,
    make_renamer,
)
from atpg_coverage_debug_agent.app import run_analysis
from atpg_coverage_debug_agent.reporting import compare_report
from atpg_coverage_debug_agent.reporting.session_report import (
    load_report,
    save_report,
)

FIXTURE = Path(__file__).parent / "fixtures" / "partitions" / "synth_a"


@pytest.fixture(scope="module")
def run_a():
    return run_analysis(str(FIXTURE / "netlist.v"), str(FIXTURE / "faults.mtfi"),
                        str(FIXTURE / "constraints.do"))


def make_run(tmp_path: Path, name: str, fault_edits=(), wrap: str = "",
             extra_constraints: str = "", drop_constraint: str = "",
             netlist_edit=None):
    """A variant of the fixture run with the given changes applied."""
    folder = tmp_path / name
    folder.mkdir()
    faults = (FIXTURE / "faults.mtfi").read_text()
    for old, new in fault_edits:
        assert old in faults, old
        faults = faults.replace(old, new)
    if wrap:
        faults = faults.replace('"/top/', f'"/top/{wrap}/')
    (folder / "faults.mtfi").write_text(faults)
    cons = (FIXTURE / "constraints.do").read_text()
    if drop_constraint:
        assert drop_constraint in cons
        cons = cons.replace(drop_constraint, "")
    (folder / "constraints.do").write_text(cons + "\n" + extra_constraints)
    netlist = (FIXTURE / "netlist.v").read_text()
    if netlist_edit:
        netlist = netlist_edit(netlist)
    (folder / "netlist.v").write_text(netlist)
    return run_analysis(str(folder / "netlist.v"), str(folder / "faults.mtfi"),
                        str(folder / "constraints.do"))


DS_AND0 = '0,  DS,        "/top/blk_a/u_and0/y"'
UC_UC0 = '0,  UC,        "/top/blk_uc/u_uc0/a"'
ABORT_LINE = "set_atpg_limits -abort_limit 500\n"


# ---------------------------------------------------------------------------
# Netlist summary
# ---------------------------------------------------------------------------
def test_the_netlist_summary_counts_elaborated_cells(run_a):
    digest = run_a.netlist_digest
    assert digest is not None
    assert digest.top_module == "top"
    assert digest.totals["cells"] == 20
    assert digest.totals["sequential"] == 8
    assert digest.totals["tie_cells"] == 1
    assert "u_blk_tc/u_inner" in digest.hierarchy
    assert NetlistDigest.from_dict(digest.as_dict()).as_dict() == digest.as_dict()


def test_a_saved_report_keeps_its_netlist_summary(run_a, tmp_path):
    path = tmp_path / "a.json"
    save_report(run_a, str(path), dump_categories=False)
    loaded = load_report(str(path))
    assert loaded.netlist_digest.as_dict() == run_a.netlist_digest.as_dict()


def test_the_netlist_diff_names_the_changed_block(run_a, tmp_path):
    b = make_run(tmp_path, "b", netlist_edit=lambda t: t.replace(
        "  gcell_and2 u_uc1 (.a(c0), .b(a), .y(y));",
        "  gcell_and2 u_uc1 (.a(c0), .b(a), .y(c1));\n"
        "  gcell_tielo u_new_tie (.y(t0));\n"
        "  gcell_and2 u_uc2 (.a(c1), .b(t0), .y(y));"))
    diff = diff_digests(run_a.netlist_digest, b.netlist_digest)
    assert diff["available"] and not diff["identical"]
    assert diff["totals"]["cells"]["delta"] == 2
    assert diff["totals"]["tie_cells"]["delta"] == 1
    assert diff["hierarchy"][0]["path"] == "u_blk_uc"
    assert diff["hierarchy"][0]["status"] == "changed"


def test_a_missing_netlist_summary_is_said_not_guessed():
    diff = diff_digests(None, NetlistDigest())
    assert diff["available"] is False
    assert "run A" in diff["reason"]


def test_build_digest_handles_an_empty_netlist():
    assert build_digest(None) is None


# ---------------------------------------------------------------------------
# Matching and renames
# ---------------------------------------------------------------------------
def test_a_run_compared_with_itself_has_no_moves(run_a):
    comp = compare_runs(RunSide("A", run_a), RunSide("A again", run_a))
    assert comp.moves == []
    assert comp.counts["unchanged_loss"] == len(run_a.fault_results)
    assert comp.metrics["test_coverage"]["delta"] == 0
    assert comp.detected_renames == []


def test_a_wrapper_rename_is_detected_and_applied(run_a, tmp_path):
    b = make_run(tmp_path, "b", wrap="wrap")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    assert [(r.from_prefix, r.to_prefix) for r in comp.renames] == [
        ("top", "top/wrap")]
    assert comp.renames[0].count == 42
    assert comp.moves == []
    assert any("top -> top/wrap" in w for w in comp.warnings)


def test_renames_turned_off_show_the_faults_as_left_and_new(run_a, tmp_path):
    b = make_run(tmp_path, "b", wrap="wrap")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b), renames=[])
    assert comp.renames == []
    assert comp.counts["worse"] == comp.counts["better"] == 14
    assert {m.cause for m in comp.moves} == {"fault_list_scope"}


def test_a_disabled_rename_is_not_applied(run_a, tmp_path):
    b = make_run(tmp_path, "b", wrap="wrap")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b),
                        renames=[PrefixRename("top", "top/wrap",
                                              enabled=False)])
    assert comp.counts["worse"] == 14


def test_a_user_rename_is_used_as_given(run_a, tmp_path):
    b = make_run(tmp_path, "b", wrap="wrap")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b),
                        renames=[PrefixRename("top/blk_tc", "top/wrap/blk_tc")])
    renamed = {m.a_path for m in comp.moves}
    assert "top/blk_tc/u_tc0/d" not in renamed
    assert comp.renames[0].count == 5


def test_a_rename_never_breaks_a_path_b_already_has():
    rename = make_renamer([PrefixRename("top", "top/wrap")],
                          targets={"top/x/y", "top/wrap/z/y"})
    assert rename("top/x/y") == "top/x/y"
    assert rename("top/z/y") == "top/wrap/z/y"
    assert rename("top/q/y") == "top/q/y"


def test_coincidental_leaf_names_do_not_invent_a_rename():
    a = {f"top/blk{i}/u{i}/y" for i in range(100)} | {"top/x/u0/z/q"}
    b = {f"top/blk{i}/u{i}/y" for i in range(100)} | {"top/k/u0/z/q"}
    assert detect_prefix_map(a, b) == []


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------
def test_a_new_constraint_is_named_as_the_cause(run_a, tmp_path):
    b = make_run(tmp_path, "b",
                 fault_edits=[(DS_AND0, '0,  AU.PC,     "/top/blk_a/u_and0/y"')],
                 extra_constraints="add_cell_constraints C0 top/blk_a/u_and0\n")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    assert comp.counts["worse"] == 1
    move = comp.moves[0]
    assert (move.path, move.direction, move.cause) == (
        "top/blk_a/u_and0/y", "worse", "constraint_change")
    assert move.constraint == "add_cell_constraints C0 top/blk_a/u_and0"
    row = next(r for r in comp.constraints["rows"] if r["status"] == "added")
    assert row["faults_worse"] == 1
    assert comp.metrics["test_coverage"]["delta"] < 0
    assert comp.gap_plan[0]["cause"] == "constraint_change"
    assert "add_cell_constraints C0 top/blk_a/u_and0" in \
        comp.gap_plan[0]["steps"][0]


def test_a_fault_dropped_from_the_list_is_scope_not_a_fix(run_a, tmp_path):
    b = make_run(tmp_path, "b", fault_edits=[(UC_UC0 + ";", "")])
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    move = next(m for m in comp.moves if m.path == "top/blk_uc/u_uc0/a")
    assert (move.direction, move.b_status, move.cause) == (
        "better", "absent", "fault_list_scope")


def test_an_aborted_fault_names_the_changed_abort_limit(run_a, tmp_path):
    b = make_run(tmp_path, "b",
                 fault_edits=[(DS_AND0, '0,  UO.AAB,    "/top/blk_a/u_and0/y"')],
                 drop_constraint=ABORT_LINE,
                 extra_constraints="set_atpg_limits -abort_limit 50\n")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    move = comp.moves[0]
    assert move.cause == "atpg_effort"
    assert "-abort_limit 500" in move.detail and "-abort_limit 50" in move.detail
    changed = [r for r in comp.constraints["rows"] if r["status"] == "changed"]
    assert changed and changed[0]["directive"] == "set_atpg_limits"


def test_a_class_change_inside_the_loss_is_a_reclassification(run_a, tmp_path):
    b = make_run(tmp_path, "b", fault_edits=[(
        '1,  UC,        "/top/blk_uc/u_uc1/a"',
        '1,  UO,        "/top/blk_uc/u_uc1/a"')])
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    assert comp.counts["reclassified"] == 1
    assert comp.moves[0].a_class == "UC" and comp.moves[0].b_class == "UO"


def test_the_bridge_adds_up_to_the_moves(run_a, tmp_path):
    b = make_run(tmp_path, "b",
                 fault_edits=[(DS_AND0, '0,  AU.PC,     "/top/blk_a/u_and0/y"'),
                              (UC_UC0 + ";", "")],
                 extra_constraints="add_cell_constraints C0 top/blk_a/u_and0\n")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    assert sum(r["worse"] for r in comp.bridge) == comp.counts["worse"]
    assert sum(r["better"] for r in comp.bridge) == comp.counts["better"]
    assert comp.counts["net_loss_delta"] == (
        comp.counts["b_loss"] - comp.counts["a_loss"])


def test_a_saved_report_side_is_flagged(run_a, tmp_path):
    path = tmp_path / "a.json"
    save_report(run_a, str(path), dump_categories=False)
    saved = load_report(str(path))
    b = make_run(tmp_path, "b",
                 fault_edits=[(DS_AND0, '0,  AU.PC,     "/top/blk_a/u_and0/y"')])
    comp = compare_runs(RunSide("A", saved, "report", str(path)),
                        RunSide("B", b))
    assert comp.sides["a"]["full_fault_list"] is False
    assert any("saved report" in w for w in comp.warnings)
    assert comp.moves[0].a_status == "unknown"


def test_a_comparison_serialises_to_json(run_a, tmp_path):
    b = make_run(tmp_path, "b",
                 fault_edits=[(DS_AND0, '0,  AU.PC,     "/top/blk_a/u_and0/y"')])
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    data = json.loads(json.dumps(comp.as_dict()))
    assert data["moves_total"] == 1
    assert data["fix_outcomes"] is not None


# ---------------------------------------------------------------------------
# Agent hand-off
# ---------------------------------------------------------------------------
@pytest.fixture
def compared(run_a, tmp_path):
    b = make_run(tmp_path, "b", wrap="wrap",
                 fault_edits=[(DS_AND0, '0,  AU.PC,     "/top/blk_a/u_and0/y"')],
                 extra_constraints="add_cell_constraints C0 "
                                   "top/wrap/blk_a/u_and0\n")
    comp = compare_runs(RunSide("A", run_a), RunSide("B", b))
    b.comparison = comp
    return comp, run_a, b


def _tool(compare, b, **args):
    return investigate.run_tool("compare_runs", args,
                                fault_results=b.fault_results,
                                constraints=b.constraints, netlist=b.netlist,
                                compare=compare)


def test_the_compare_runs_tool_answers_every_view(compared):
    comp, a, b = compared
    payload = investigate.serialize_comparison(comp, a)
    assert _tool(payload, b)["counts"]["worse"] == 1
    moves = _tool(payload, b, view="moves", cause="constraint_change")
    assert moves["total"] == 1
    assert _tool(payload, b, view="moves", direction="better")["total"] == 0
    fault = _tool(payload, b, view="fault", path="/top/wrap/blk_a/u_and0/y")
    assert fault["moved"] and fault["moves"][0]["a_path"] == \
        "top/blk_a/u_and0/y"
    assert _tool(payload, b, view="constraints")["added"] == 1
    assert _tool(payload, b, view="renames")["applied"][0]["to"] == "top/wrap"
    for view in ("categories", "netlist", "hotspots", "gap_plan"):
        assert "error" not in _tool(payload, b, view=view), view
    assert "error" in _tool(payload, b, view="nope")


def test_the_tool_says_when_no_comparison_is_loaded(run_a):
    data = investigate.run_tool("compare_runs", {}, fault_results=[],
                                constraints=[], netlist=None, compare=None)
    assert "Compare Runs" in data["hint"]


def test_the_payload_carries_the_comparison_and_its_task(compared):
    from atpg_coverage_debug_agent.agent.debug_agent import (
        _regression_note,
        build_user_payload,
    )
    comp, a, b = compared
    text = build_user_payload(b, agentic=True)
    assert "# RUN COMPARISON" in text
    assert "## TASK -- RUN COMPARISON" in text
    assert "constraint_change | 1 | 0 | +1" in text
    assert "compare_runs" in text
    assert "## A. Verdict" in text
    payload = investigate.serialize_comparison(comp, a)
    assert _regression_note(payload) == ""


def test_the_guardrail_accepts_run_a_paths(compared):
    from atpg_coverage_debug_agent.analysis.guardrails import (
        PathRegistry,
        check_text,
    )
    _comp, _a, b = compared
    registry = PathRegistry.from_report(b)
    assert registry.is_known("top/blk_a/u_and0/y")
    assert not check_text("See `top/blk_a/u_and0/y`.", registry, "answer")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def test_the_html_and_markdown_reports_carry_the_findings(compared, tmp_path):
    comp, _a, _b = compared
    html_path = tmp_path / "c.html"
    md_path = tmp_path / "c.md"
    compare_report.write_compare_report(comp, str(html_path),
                                        answer_md="## A. Verdict\nDropped.")
    compare_report.write_compare_report(comp, str(md_path))
    html = html_path.read_text()
    assert "Run comparison" in html and "Agent Smith explanation" in html
    assert "Constraint change" in html and "top/wrap/blk_a/u_and0" in html
    md = md_path.read_text()
    assert md.startswith("# Run comparison: A -> B")
    assert "## Gap plan" in md and "Agent Smith explanation" not in md
