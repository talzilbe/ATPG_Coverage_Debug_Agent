"""The Compare Runs tab and its wiring into the main window (offscreen)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from atpg_coverage_debug_agent.config import settings as settings_mod  # noqa: E402
from atpg_coverage_debug_agent.gui import main_window as mw  # noqa: E402
from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel  # noqa: E402
from atpg_coverage_debug_agent.gui.compare_panel import ComparePanel  # noqa: E402
from atpg_coverage_debug_agent.reporting.session_report import save_report  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "partitions" / "synth_a"
DS_AND0 = '0,  DS,        "/top/blk_a/u_and0/y"'


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def run_b_files(tmp_path):
    folder = tmp_path / "run_b"
    folder.mkdir()
    faults = (FIXTURE / "faults.mtfi").read_text().replace(
        DS_AND0, '0,  AU.PC,     "/top/blk_a/u_and0/y"')
    (folder / "faults.mtfi").write_text(faults.replace('"/top/', '"/top/w/'))
    (folder / "constraints.do").write_text(
        (FIXTURE / "constraints.do").read_text()
        + "\nadd_cell_constraints C0 top/w/blk_a/u_and0\n")
    (folder / "netlist.v").write_text((FIXTURE / "netlist.v").read_text())
    return {"source": "files", "label": "B",
            "netlist": str(folder / "netlist.v"),
            "faults": str(folder / "faults.mtfi"),
            "constraints": str(folder / "constraints.do")}


A_FILES = {"source": "files", "label": "A",
           "netlist": str(FIXTURE / "netlist.v"),
           "faults": str(FIXTURE / "faults.mtfi"),
           "constraints": str(FIXTURE / "constraints.do")}


@pytest.fixture
def panel(qapp):
    p = ComparePanel()
    yield p
    p.shutdown()


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    win = mw.MainWindow()
    yield win
    win.agent_panel.shutdown()
    win.compare_panel.shutdown()
    win.close()


def test_compare_refuses_until_both_runs_are_given(panel):
    assert panel.on_compare() is False
    assert "Run A" in panel.state_label.text()
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_source("current")
    assert panel.on_compare() is False
    assert "no analysis is open" in panel.state_label.text()


def test_a_comparison_fills_every_view(panel, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    assert panel.run_sync()
    comp = panel.comparison()
    assert comp.counts["worse"] == 1
    assert "Test coverage dropped" in panel.overview_view.toPlainText()
    assert panel.moves_table.rowCount() == 1
    assert panel.constraints_table.rowCount() == 1
    assert panel.categories_table.rowCount() >= 1
    assert "Constraint change" in panel.gap_view.toPlainText()
    assert panel.renames_table.rowCount() == 1
    assert "top/w" in panel.renames_note.text()
    assert panel.explain_btn.isEnabled() and panel.export_btn.isEnabled()


def test_editing_the_renames_recompares_without_reanalysing(panel,
                                                             run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    reports = panel.reports()
    panel.renames_table.item(0, 0).setCheckState(Qt.Unchecked)
    assert panel.run_sync(renames=panel.renames())
    assert panel.reports()[0] is reports[0]
    assert panel.comparison().counts["worse"] == 15


def test_turning_detection_off_matches_exact_paths(panel, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.auto_rename_check.setChecked(False)
    panel.run_sync()
    assert panel.comparison().renames == []
    assert "exact path" in panel.renames_note.text()


def test_the_move_filters_and_menu(panel, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    panel.direction_filter.setCurrentIndex(
        panel.direction_filter.findData("better"))
    assert panel.moves_table.rowCount() == 0
    panel.direction_filter.setCurrentIndex(0)
    panel.path_filter.setText("u_and0")
    assert panel.moves_table.rowCount() == 1
    path = panel.moves_table.item(0, 0).data(Qt.UserRole)
    model = panel.move_menu_model(path)
    assert [a for _l, a in model] == [f"copy:{path}", f"show:{path}"]
    seen = []
    panel.signal_inspect_requested.connect(seen.append)
    panel.run_move_action(f"show:{path}")
    assert seen == [path]


def test_swap_exchanges_the_sides(panel, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.swap_sides()
    assert panel.side_a.spec()["label"] == "B"
    assert panel.side_b.spec()["netlist"] == A_FILES["netlist"]


def test_settings_round_trip(panel, qapp, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.auto_rename_check.setChecked(False)
    other = ComparePanel()
    other.import_settings(panel.export_settings())
    assert other.side_b.spec() == panel.side_b.spec()
    assert not other.auto_rename_check.isChecked()


def test_export_writes_the_report(panel, run_b_files, tmp_path):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    path = panel.export_to(str(tmp_path / "cmp.html"))
    assert "Run comparison" in Path(path).read_text()


def test_fix_outcomes_are_saved_when_ticked(panel, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    if panel.outcomes_table.rowCount() == 0:
        pytest.skip("run A proposed no fix")
    assert panel.save_fix_outcomes() == 0
    panel.outcomes_table.item(0, 0).setCheckState(Qt.Checked)
    assert panel.save_fix_outcomes() == 1


def test_the_tab_is_in_the_main_window(window):
    titles = [window.tabs.tabText(i) for i in range(window.tabs.count())]
    assert "Compare Runs" in titles
    assert window.minimumSizeHint().height() < 800


def test_explain_opens_run_b_and_hands_the_agent_the_comparison(
        window, run_b_files, monkeypatch):
    runs = []
    monkeypatch.setattr(window.agent_panel, "blocking_gaps", lambda: [])
    monkeypatch.setattr(window.agent_panel, "should_suggest_visualizer",
                        lambda: False)
    monkeypatch.setattr(window.agent_panel, "on_run",
                        lambda: runs.append(True))
    p = window.compare_panel
    p.side_a.set_spec(A_FILES)
    p.side_b.set_spec(run_b_files)
    assert p.run_sync()
    p.on_explain()
    assert runs == [True]
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Agent Smith"
    a, b = p.reports()
    assert window._report is b
    assert b.comparison is p.comparison()
    assert window.agent_panel._compare["comparison"]["b_label"] == "B"
    banner = window.agent_panel.compare_banner
    assert banner.isVisibleTo(window.agent_panel)
    assert "B</i>" in window.agent_panel.compare_banner_label.text()
    window.agent_panel._last_response = "## A. Verdict\nCoverage dropped."
    assert window._comparison_answer().startswith("## A. Verdict")
    window.agent_panel.back_to_compare_btn.click()
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Compare Runs"
    window.agent_panel.stop_comparing()
    assert window.agent_panel._compare is None and b.comparison is None
    assert not banner.isVisibleTo(window.agent_panel)


def test_explain_says_what_is_missing_when_the_agent_is_not_ready(
        window, run_b_files, monkeypatch):
    runs = []
    monkeypatch.setattr(window.agent_panel, "blocking_gaps",
                        lambda: [("Copilot CLI", "not found")])
    monkeypatch.setattr(window.agent_panel, "on_run",
                        lambda: runs.append(True))
    p = window.compare_panel
    p.side_a.set_spec(A_FILES)
    p.side_b.set_spec(run_b_files)
    p.run_sync()
    window._switch_to_tab("Compare Runs")
    p.on_explain()
    assert runs == []
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Compare Runs"
    assert "Copilot CLI: not found" in p.state_label.text()


@pytest.mark.parametrize("choice", ["open", "cancel", "run"])
def test_explain_asks_about_the_visualizer_like_run_does(
        window, run_b_files, monkeypatch, choice):
    runs, asked = [], []
    agent = window.agent_panel
    monkeypatch.setattr(agent, "blocking_gaps", lambda: [])
    monkeypatch.setattr(agent, "should_suggest_visualizer", lambda: True)
    monkeypatch.setattr(agent, "ask_open_visualizer",
                        lambda: asked.append(True) or choice)
    monkeypatch.setattr(agent, "on_run", lambda: runs.append(True))
    p = window.compare_panel
    p.side_a.set_spec(A_FILES)
    p.side_b.set_spec(run_b_files)
    p.run_sync()
    window._switch_to_tab("Compare Runs")
    p.on_explain()
    assert asked == [True]
    tab = window.tabs.tabText(window.tabs.currentIndex())
    if choice == "run":
        assert runs == [True] and tab == "Agent Smith"
        # The agent's own Run check is skipped, so the user is asked once.
        assert agent._skip_visualizer_once
    else:
        assert runs == []
        assert window._report is not p.reports()[1]
    if choice == "open":
        assert "Visualizer" in tab
        assert "Ask Agent Smith" in p.state_label.text()
    if choice == "cancel":
        assert tab == "Compare Runs"


def test_explain_does_not_ask_when_no_visualizer_is_needed(
        window, run_b_files, monkeypatch):
    agent = window.agent_panel
    monkeypatch.setattr(agent, "blocking_gaps", lambda: [])
    monkeypatch.setattr(agent, "should_suggest_visualizer", lambda: False)
    monkeypatch.setattr(agent, "ask_open_visualizer",
                        lambda: pytest.fail("must not ask"))
    monkeypatch.setattr(agent, "on_run", lambda: None)
    p = window.compare_panel
    p.side_a.set_spec(A_FILES)
    p.side_b.set_spec(run_b_files)
    p.run_sync()
    p.on_explain()
    assert window._report is p.reports()[1]


def test_an_open_analysis_becomes_run_b_by_default(qapp, run_b_files):
    from atpg_coverage_debug_agent.app import run_analysis
    current = run_analysis(run_b_files["netlist"], run_b_files["faults"],
                           run_b_files["constraints"])
    p = ComparePanel()
    p.set_current_provider(lambda: ("design", current))
    assert p.side_b.source() == "current"
    assert p.side_a.source() == "report"
    assert "saved report" in p.hint_label.text()
    p.side_a.set_spec(A_FILES)
    p.refresh_current()
    assert p.side_a.source() == "files"


def test_matching_stays_hidden_without_a_rename(panel):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(dict(A_FILES, label="B"))
    panel.run_sync()
    assert not panel.matching_box.isVisibleTo(panel)
    panel.run_next_action("next:matching")
    assert panel.matching_box.isVisibleTo(panel)


def test_a_detected_rename_shows_the_matching_box(panel, run_b_files):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    assert panel.matching_box.isVisibleTo(panel)


def test_what_next_links(panel, run_b_files, monkeypatch, tmp_path):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    assert "What next?" in panel.overview_view.toPlainText()
    seen = []
    panel.explain_requested.connect(lambda *args: seen.append(args))
    panel.run_next_action("next:explain")
    assert len(seen) == 1
    panel.run_next_action("next:gap")
    assert panel.results.tabText(panel.results.currentIndex()) == "Gap plan"
    exported = []
    monkeypatch.setattr(panel, "on_export", exported.append)
    panel.run_next_action("next:export_md")
    assert exported == ["md"]


def test_the_sub_tabs_put_the_gap_plan_second(panel):
    titles = [panel.results.tabText(i) for i in range(panel.results.count())]
    assert titles[:3] == ["Overview", "Gap plan", "Fault moves"]


def test_compare_with_a_previous_report_uses_the_tab(window, run_b_files,
                                                      tmp_path):
    from atpg_coverage_debug_agent.app import run_analysis
    current = run_analysis(run_b_files["netlist"], run_b_files["faults"],
                           run_b_files["constraints"])
    window._base_report = current
    window._apply_report(current)
    baseline = run_analysis(A_FILES["netlist"], A_FILES["faults"],
                            A_FILES["constraints"])
    path = tmp_path / "baseline.json"
    save_report(baseline, str(path), dump_categories=False)
    assert window.compare_with_saved_report(str(path), sync=True)
    p = window.compare_panel
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Compare Runs"
    assert p.side_a.spec()["source"] == "report"
    assert p.side_b.spec()["source"] == "current"
    assert p.reports()[1] is current
    assert p.comparison().counts["worse"] == 1


def test_the_help_explains_how_to_run_a_comparison():
    html = mw._HELP_HTML
    assert '<a name="compare"></a><h2>8. Compare Runs' in html
    for text in ("How to run it", "Ask Agent Smith",
                 "do <b>not</b> need to run Agent Smith",
                 "Back to Compare Runs",
                 "Edit renames", "Detect renamed / wrapped hierarchy",
                 "compare_runs"):
        assert text in html
    assert mw._TAB_HELP["Compare Runs"] == "compare"


def _at_speed_copy(spec, tmp_path):
    faults = tmp_path / "at_speed.mtfi"
    faults.write_text(Path(spec["faults"]).read_text().replace(
        "FaultType (Stuck)", "FaultType (Transition)"))
    return dict(spec, faults=str(faults), label="B (at-speed)")


@pytest.mark.parametrize("confirm", [False, True])
def test_comparing_stuck_at_with_at_speed_is_flagged(panel, run_b_files,
                                                     tmp_path, monkeypatch,
                                                     confirm):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(_at_speed_copy(run_b_files, tmp_path))
    assert panel.run_sync()
    comp = panel.comparison()
    assert comp.model_mismatch
    assert comp.fault_models == {"a": "stuck", "b": "transition"}
    assert comp.headlines[0].startswith("Not comparable")
    assert "different fault models" in panel.state_label.text()
    sent = []
    panel.explain_requested.connect(lambda *a: sent.append(a))
    monkeypatch.setattr(panel, "confirm_mixed_models", lambda: confirm)
    panel.on_explain()
    assert bool(sent) is confirm


def test_same_model_comparisons_are_not_flagged(panel, run_b_files,
                                                monkeypatch):
    panel.side_a.set_spec(A_FILES)
    panel.side_b.set_spec(run_b_files)
    panel.run_sync()
    assert not panel.comparison().model_mismatch
    monkeypatch.setattr(panel, "confirm_mixed_models",
                        lambda: pytest.fail("must not ask"))
    panel.on_explain()
