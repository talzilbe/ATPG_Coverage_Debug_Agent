"""GUI side of at-speed support: the model picker and the triage labels."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from atpg_coverage_debug_agent.app import run_analysis  # noqa: E402
from atpg_coverage_debug_agent.config import settings as settings_mod  # noqa: E402
from atpg_coverage_debug_agent.gui import main_window as mw  # noqa: E402
from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "partitions" / "synth_a"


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
    win._table_fill = None
    for _ in range(3):
        qapp.processEvents()
    win.agent_panel.shutdown()
    win.close()


@pytest.fixture
def transition_faults(tmp_path):
    path = tmp_path / "blk.faults.mtfi"
    path.write_text((FIXTURE / "faults.mtfi").read_text().replace(
        "FaultType (Stuck)", "FaultType (Transition)"))
    return str(path)


def test_the_picker_defaults_to_auto(window):
    labels = [window.fault_model_combo.itemText(i)
              for i in range(window.fault_model_combo.count())]
    assert labels == ["Auto-detect", "Stuck-at", "Transition (at-speed)"]
    assert window.fault_model_choice() == "auto"


def test_the_note_names_the_detected_model(window, transition_faults):
    window.faults_picker.set_path(transition_faults)
    window._update_fault_model_note()
    assert "Transition (at-speed)" in window.fault_model_note.text()
    window.faults_picker.set_path(str(FIXTURE / "faults.mtfi"))
    window._update_fault_model_note()
    assert "Stuck-at" in window.fault_model_note.text()
    window.fault_model_combo.setCurrentIndex(2)
    assert window.fault_model_note.text() == ""
    assert window.fault_model_choice() == "transition"


def test_the_triage_columns_follow_the_model(window, transition_faults):
    report = run_analysis(str(FIXTURE / "netlist.v"), transition_faults,
                          str(FIXTURE / "constraints.do"))
    window._base_report = report
    window._apply_report(report)
    table = window.triage_panel.category_table
    assert [table.horizontalHeaderItem(c).text() for c in (4, 5)] == [
        "str", "stf"]
    assert "slow-to-rise" in table.horizontalHeaderItem(4).toolTip()
    assert "Transition (at-speed)" in window._exec_html
    window.triage_panel.clear()
    assert table.horizontalHeaderItem(4).text() == "sa0"
