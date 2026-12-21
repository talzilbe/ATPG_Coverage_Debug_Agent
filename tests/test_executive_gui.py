"""The Summary tab shows the executive view first, and the GUI stays responsive.

Offscreen tests for: the executive/full toggle, the preliminary view arriving
mid-run, the executive export, the background fill of the fault table, the
agent's idle notice and the run history.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402

from atpg_coverage_debug_agent.analysis import executive as ex  # noqa: E402
from atpg_coverage_debug_agent.app import run_analysis  # noqa: E402
from atpg_coverage_debug_agent.config import settings as settings_mod  # noqa: E402
from atpg_coverage_debug_agent.gui import main_window as mw  # noqa: E402
from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    win = mw.MainWindow()
    yield win
    # A chunked table fill schedules single-shot timers that hold the window;
    # let them fire while it is still alive rather than in a later test.
    win._table_fill = None
    for _ in range(3):
        qapp.processEvents()
    win.agent_panel.shutdown()
    win.close()


@pytest.fixture(scope="module")
def demo_report():
    demo = mw._demo_inputs()
    if demo is None:
        pytest.skip("demo data not present")
    return run_analysis(*demo)


def _show(win, report):
    win._base_report = report
    win._apply_report(report)
    win._after_new_report()


# ---------------------------------------------------------------------------
# Summary tab: executive first, full report on demand
# ---------------------------------------------------------------------------
def test_the_user_guide_lives_in_its_own_module():
    from atpg_coverage_debug_agent.gui import help_text
    assert mw._HELP_HTML is help_text.HELP_HTML
    assert "Executive summary" in help_text.HELP_HTML
    assert "Idle notice after" in help_text.HELP_HTML


def test_the_executive_view_is_shown_first(window, demo_report):
    _show(window, demo_report)
    text = window.summary_view.toPlainText()
    assert window.summary_mode == "exec"
    assert "What is losing coverage" in text
    assert "Recommended first actions" in text
    assert "1. ATPG Constraint Analysis" not in text
    assert window.summary_mode_exec.isChecked()
    assert window.summary_mode_full.isEnabled()


def test_the_full_report_is_rendered_only_when_asked_for(window, demo_report):
    _show(window, demo_report)
    assert window._report_html is None
    window._set_summary_mode("full")
    assert window._report_html is not None
    assert "ATPG Constraint Analysis" in window.summary_view.toPlainText()
    assert window.dashboard.isVisibleTo(window)
    window._set_summary_mode("exec")
    assert "What is losing coverage" in window.summary_view.toPlainText()
    assert not window.dashboard.isVisibleTo(window)


def test_the_page_link_switches_to_the_full_report(window, demo_report):
    from PySide6.QtCore import QUrl
    _show(window, demo_report)
    window._on_summary_link(QUrl("mode:full"))
    assert window.summary_mode == "full"
    window._on_summary_link(QUrl("tab:agent"))
    assert window.tabs.currentWidget() is window._agent_tab


def test_the_preliminary_view_appears_mid_run(window, demo_report):
    demo = mw._demo_inputs()
    from atpg_coverage_debug_agent.parser.fault_parser import \
        parse_fault_list_file_ex
    faults = parse_fault_list_file_ex(demo[1]).records
    pre = ex.build_preliminary(faults, faults_path=demo[1], design="demo")
    window._worker = object()  # a run is in flight
    window._on_preview_ready(pre)
    text = window.summary_view.toPlainText()
    assert "Preliminary" in text and "What is losing coverage" in text
    assert window.summary_mode_exec.isEnabled()
    assert not window.summary_mode_full.isEnabled()
    window._worker = None
    # The finished report replaces it with the final digest.
    _show(window, demo_report)
    text = window.summary_view.toPlainText()
    assert "Final" in text and "Preliminary" not in text


def test_clear_resets_the_summary_to_the_welcome_page(window, demo_report):
    _show(window, demo_report)
    window._set_summary_mode("full")
    window.on_clear()
    assert window.summary_mode == "exec"
    assert "getting started" in window.summary_view.toPlainText()
    assert not window.summary_mode_full.isEnabled()


def test_the_executive_summary_can_be_exported(window, demo_report, tmp_path,
                                               monkeypatch):
    _show(window, demo_report)
    out = tmp_path / "exec.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(out), "")))
    assert window.exec_html_action.isEnabled()
    window.on_export_executive_html()
    html = out.read_text(encoding="utf-8")
    assert "Recommended first actions" in html
    assert "mode:full" not in html


def _capture_browser(window, monkeypatch, tmp_path):
    opened = []
    window.outdir_picker.set_path(str(tmp_path))
    monkeypatch.setattr(window, "_publish_in_browser",
                        lambda serve_dir, path: opened.append(path))
    return opened


def test_the_browser_menu_offers_both_reports(window, demo_report):
    _show(window, demo_report)
    menu = window.open_browser_btn.menu()
    assert [a.text() for a in menu.actions()] == [
        "Full technical report", "Executive summary"]
    assert window.open_browser_btn.isEnabled()


@pytest.mark.parametrize("mode, name, marker", [
    ("exec", "atpg_executive_summary.html", "Recommended first actions"),
    ("full", "atpg_coverage_report.html", "ATPG Constraint Analysis"),
])
def test_a_plain_click_opens_the_report_on_screen(window, demo_report,
                                                  monkeypatch, tmp_path,
                                                  mode, name, marker):
    _show(window, demo_report)
    window._set_summary_mode(mode)
    opened = _capture_browser(window, monkeypatch, tmp_path)
    window.open_browser_btn.click()
    assert [os.path.basename(p) for p in opened] == [name]
    assert marker in (tmp_path / name).read_text(encoding="utf-8")


def test_the_menu_picks_the_other_report(window, demo_report, monkeypatch,
                                         tmp_path):
    _show(window, demo_report)
    opened = _capture_browser(window, monkeypatch, tmp_path)
    window.browser_full_action.trigger()
    window.browser_exec_action.trigger()
    assert [os.path.basename(p) for p in opened] == [
        "atpg_coverage_report.html", "atpg_executive_summary.html"]
    exec_html = (tmp_path / "atpg_executive_summary.html").read_text(
        encoding="utf-8")
    assert "mode:full" not in exec_html and "tab:agent" not in exec_html


# ---------------------------------------------------------------------------
# Large fault tables fill in the background
# ---------------------------------------------------------------------------
def test_a_large_table_fills_in_chunks_and_can_be_drained(window, demo_report,
                                                          monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "TABLE_SYNC_ROWS", 10)
    monkeypatch.setattr(mw.MainWindow, "TABLE_CHUNK_ROWS", 25)
    n = len(demo_report.fault_results)
    assert n > 10
    window._populate_table(demo_report)
    assert window._table_fill is not None
    assert window.table.rowCount() == 0
    window._fill_table_chunk(window._table_fill_gen)
    assert window.table.rowCount() == 25
    window._ensure_table_complete()
    assert window._table_fill is None
    assert window.table.rowCount() == n
    assert window.table.isSortingEnabled()


def test_the_filter_waits_for_the_whole_table(window, demo_report,
                                              monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "TABLE_SYNC_ROWS", 10)
    monkeypatch.setattr(mw.MainWindow, "TABLE_CHUNK_ROWS", 25)
    window._populate_table(demo_report)
    window.filter_text.setText("u_fifo")
    window._apply_filter()
    assert window._table_fill is None
    assert window.table.rowCount() == len(demo_report.fault_results)
    shown = [r for r in range(window.table.rowCount())
             if not window.table.isRowHidden(r)]
    assert shown and all("u_fifo" in window.table.item(r, 0).text()
                         for r in shown)


def test_a_new_report_cancels_a_pending_fill(window, demo_report,
                                             monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "TABLE_SYNC_ROWS", 10)
    window._populate_table(demo_report)
    stale_gen = window._table_fill_gen
    window.on_clear()
    window._fill_table_chunk(stale_gen)
    assert window.table.rowCount() == 0


# ---------------------------------------------------------------------------
# Agent panel: idle notice (advisory) and run history
# ---------------------------------------------------------------------------
@pytest.fixture
def panel(qapp, monkeypatch, demo_report):
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    p = AgentPanel()
    p.set_report(demo_report, None)
    yield p
    p.shutdown()


def test_the_idle_notice_fires_once_and_never_stops_the_run(panel):
    import time as time_mod
    warnings = []
    panel.idle_warning.connect(warnings.append)
    panel.idle_warn_spin.setValue(15)
    panel._start_busy("Thinking")
    panel._busy_timer.stop()
    # Silent for 14 minutes: nothing yet.
    panel._last_activity = time_mod.monotonic() - 14 * 60
    panel._check_idle()
    assert warnings == []
    # 16 minutes: exactly one notice, then quiet until new activity.
    panel._last_activity = time_mod.monotonic() - 16 * 60
    panel._check_idle()
    panel._check_idle()
    assert warnings == [16]
    assert "press Stop" in panel.trace_view.toPlainText()
    assert panel._busy_started  # still running: nothing was stopped
    # Output re-arms the notice.
    panel._on_response_token("still here")
    assert panel.idle_seconds() < 1
    panel._last_activity = time_mod.monotonic() - 16 * 60
    panel._check_idle()
    assert warnings == [16, 16]
    panel._stop_busy()


def test_the_idle_notice_can_be_turned_off(panel):
    import time as time_mod
    warnings = []
    panel.idle_warning.connect(warnings.append)
    panel.idle_warn_spin.setValue(0)
    panel._start_busy("Thinking")
    panel._busy_timer.stop()
    panel._last_activity = time_mod.monotonic() - 3 * 3600
    panel._check_idle()
    assert warnings == []
    panel._stop_busy()
    assert panel.export_settings()["idle_warn_minutes"] == 0
    panel.import_settings({"idle_warn_minutes": 42})
    assert panel.idle_warn_spin.value() == 42


def test_tool_calls_count_as_activity(panel, tmp_path):
    import json
    import time as time_mod

    class _Sess:
        tool_log_path = str(tmp_path / "tool_calls.jsonl")
    (tmp_path / "tool_calls.jsonl").write_text(
        json.dumps({"ts": "t", "tool": "list_faults", "args": {}, "chars": 5,
                    "ms": 1}) + "\n")
    panel._mcp_session = _Sess()
    panel._start_busy("Thinking")
    panel._busy_timer.stop()
    panel._last_activity = time_mod.monotonic() - 20 * 60
    panel._poll_tool_log()
    assert panel.idle_seconds() < 1
    panel._stop_busy()
    panel._mcp_session = None


def test_earlier_runs_can_be_read_again(panel):
    panel._chat_backend = "cli"
    panel._on_finished("## Verdict\nFirst answer about AU.TC.\n")
    assert not panel.runs_combo.isVisibleTo(panel)
    panel._on_finished("## Verdict\nSecond answer about UO.AAB.\n")
    assert panel.runs_combo.isVisibleTo(panel)
    assert panel.runs_combo.count() == 2
    assert panel.runs_combo.itemText(0).startswith("Latest run")
    assert "Second answer" in panel.response_view.toPlainText()
    panel.runs_combo.setCurrentIndex(1)
    text = panel.response_view.toPlainText()
    assert "First answer" in text and "earlier run" in text
    # The latest answer stays the one the chat and export work from.
    assert "Second answer" in panel._last_response
    panel.runs_combo.setCurrentIndex(0)
    assert "Second answer" in panel.response_view.toPlainText()


def test_run_history_is_saved_with_the_investigation_and_capped(panel):
    panel._chat_backend = "cli"
    for i in range(panel.MAX_RUNS + 3):
        panel._on_finished(f"## Verdict\nAnswer {i}.\n")
    assert len(panel._runs) == panel.MAX_RUNS
    assert panel._runs[0]["headline"].startswith(
        f"Answer {panel.MAX_RUNS + 2}")
    data = panel.export_investigation()
    assert len(data["runs"]) == panel.MAX_RUNS
    panel.import_investigation(None)
    assert panel._runs == [] and not panel.runs_combo.isVisibleTo(panel)
    panel.import_investigation(data)
    assert len(panel._runs) == panel.MAX_RUNS
    assert panel.runs_combo.count() == panel.MAX_RUNS
