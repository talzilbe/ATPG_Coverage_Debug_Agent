"""An at-speed (transition) fault list is analysed and labelled as one."""

from __future__ import annotations

from pathlib import Path

import pytest

from atpg_coverage_debug_agent.agent.debug_agent import build_user_payload
from atpg_coverage_debug_agent.analysis.executive import build_final
from atpg_coverage_debug_agent.analysis.investigate import serialize_context
from atpg_coverage_debug_agent.app import run_analysis
from atpg_coverage_debug_agent.knowledge.fixes import fixes_for_subclass
from atpg_coverage_debug_agent.knowledge.subclasses import describe_subclass
from atpg_coverage_debug_agent.reporting.executive_report import \
    build_executive_html
from atpg_coverage_debug_agent.reporting.html_report import build_html_report
from atpg_coverage_debug_agent.reporting.markdown_report import \
    render_markdown
from atpg_coverage_debug_agent.reporting.session_report import (load_report,
                                                                save_report)

FIXTURE = Path(__file__).parent / "fixtures" / "partitions" / "synth_a"


def _transition_files(tmp_path):
    faults = tmp_path / "blk.faults.mtfi"
    faults.write_text((FIXTURE / "faults.mtfi").read_text().replace(
        "FaultType (Stuck)", "FaultType (Transition)"))
    return (str(FIXTURE / "netlist.v"), str(faults),
            str(FIXTURE / "constraints.do"))


@pytest.fixture
def stuck():
    return run_analysis(str(FIXTURE / "netlist.v"),
                        str(FIXTURE / "faults.mtfi"),
                        str(FIXTURE / "constraints.do"))


@pytest.fixture
def transition(tmp_path):
    return run_analysis(*_transition_files(tmp_path))


def test_the_model_is_recorded(stuck, transition):
    assert stuck.fault_model.model == "stuck"
    assert transition.fault_model.model == "transition"
    assert transition.fault_model.source == "header"


def test_counts_do_not_depend_on_the_model(stuck, transition):
    assert stuck.summary.total_faults == transition.summary.total_faults
    assert (stuck.statistics.as_dict()["subclasses"]
            == transition.statistics.as_dict()["subclasses"])


def test_the_full_report_names_the_model(stuck, transition):
    html = build_html_report(transition)
    assert "Transition (At-Speed) Fault Coverage" in html
    assert "Stuck-At" not in html
    assert "<th>str</th><th>stf</th>" in html
    plain = build_html_report(stuck)
    assert "Gate-Level Stuck-At Fault Coverage Analysis" in plain
    assert ">Fault model:</td>" not in plain


def test_markdown_and_executive_name_the_model(transition):
    md = render_markdown(transition)
    assert "**Fault model:** Transition (at-speed)" in md
    assert "| str | stf |" in md
    summary = build_final(transition)
    assert summary.fault_model == "transition"
    html = build_executive_html(summary, design_name="blk")
    assert "blk \u00b7 Transition (at-speed)" in html


def test_the_agent_is_told(stuck, transition):
    payload = build_user_payload(transition, 50)
    assert "## Fault Model: TRANSITION (AT-SPEED)" in payload
    assert "| str | stf |" in payload
    assert "Fault Model: TRANSITION" not in build_user_payload(stuck, 50)
    assert serialize_context(transition)["fault_model"]["model"] == \
        "transition"


def test_the_fix_plan_uses_at_speed_knowledge():
    assert "at speed" in describe_subclass("AU", "transition").title
    assert describe_subclass("AU").title == "ATPG untestable (unclassified)"
    ids = [f.fix_id for f in fixes_for_subclass("AU", "transition")]
    assert ids[0] == "ts_review_atspeed_settings"
    assert [f.fix_id for f in fixes_for_subclass("AU")] == ["generic_review"]
    assert "ts_review_atspeed_settings" in [
        f.fix_id for f in fixes_for_subclass("AU.PC", "transition")]
    # Subclasses that mean the same for both models are not overlaid.
    assert describe_subclass("AU.TC", "transition") is describe_subclass(
        "AU.TC")


def test_recommendation_evidence_names_the_split(transition):
    text = " ".join(" ".join(r.evidence) for r in transition.recommendations)
    assert "slow-to-rise / slow-to-fall split" in text
    assert "stuck-at split" not in text


def test_the_model_survives_a_save(transition, tmp_path):
    path = tmp_path / "s.json"
    save_report(transition, str(path), dump_categories=False)
    again = load_report(str(path))
    assert again.fault_model.model == "transition"
    # The reload rebuilds the plan with the transition wording.
    text = " ".join(" ".join(r.evidence) for r in again.recommendations)
    assert "slow-to-rise / slow-to-fall split" in text


def test_an_old_session_reads_as_stuck_at(stuck, tmp_path):
    path = tmp_path / "s.json"
    stuck.fault_model = None
    save_report(stuck, str(path), dump_categories=False)
    assert load_report(str(path)).fault_model is None
    assert "Stuck-At" in build_html_report(load_report(str(path)))


def test_the_user_can_override_the_model(tmp_path):
    netlist, faults, constraints = _transition_files(tmp_path)
    report = run_analysis(netlist, faults, constraints, fault_model="stuck")
    assert report.fault_model.model == "stuck"
    assert report.fault_model.source == "user"
