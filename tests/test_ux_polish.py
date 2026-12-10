"""Theme, shortcuts, palette, checklist, drag & drop, undo and other UX aids."""

from __future__ import annotations

import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from atpg_coverage_debug_agent.agent import answer_format  # noqa: E402
from atpg_coverage_debug_agent.app import run_analysis  # noqa: E402
from atpg_coverage_debug_agent.config import settings as settings_mod  # noqa: E402
from atpg_coverage_debug_agent.gui import main_window as mw  # noqa: E402
from atpg_coverage_debug_agent.gui import shortcuts, theme  # noqa: E402
from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel  # noqa: E402
from atpg_coverage_debug_agent.gui.command_palette import (  # noqa: E402
    PaletteEntry, rank_entries,
)
from atpg_coverage_debug_agent.gui.getting_started import STEP_IDS  # noqa: E402
from atpg_coverage_debug_agent.gui.input_check import classify_file  # noqa: E402
from atpg_coverage_debug_agent.gui.preferences import PreferencesDialog  # noqa: E402
from atpg_coverage_debug_agent.reporting.html_report import build_html_report  # noqa: E402
from atpg_coverage_debug_agent.reporting.session_report import save_report  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _light_afterwards(qapp):
    yield
    theme.apply_app(qapp, theme.LIGHT, 0)


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    win = mw.MainWindow()
    yield win
    win.agent_panel.shutdown()
    win.close()


@pytest.fixture(scope="module")
def demo():
    demo = mw._demo_inputs()
    if demo is None:
        pytest.skip("demo data not present")
    return demo


@pytest.fixture(scope="module")
def demo_report(demo):
    return run_analysis(*demo)


def _show(win, report):
    win._base_report = report
    win._apply_report(report)
    win._after_new_report()


def _declared_colours(html):
    """(role, colour) for every colour in a CSS declaration of *html*."""
    out = []
    for m in theme._DECL_RE.finditer(html):
        role = theme._role_for(m.group(1))
        for c in theme._COLOUR_RE.findall(m.group(3)):
            out.append((role, c))
    return out


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------
def test_light_theme_leaves_every_colour_alone():
    theme.set_current(theme.LIGHT)
    assert theme.adapt(mw._HELP_HTML) == mw._HELP_HTML


def test_dark_theme_has_dark_fills_and_light_text(demo_report):
    theme.set_current(theme.DARK)
    answer = answer_format.render_answer_html(
        answer_format.parse_answer("## Verdict\nAU.TC is tied off.\n"
                                   "## Actions\n1. Waive it\n"),
        set(), lambda s: s)
    sources = [mw._HELP_HTML, mw._WELCOME_HTML, answer,
               build_html_report(demo_report)]
    for html in sources:
        adapted = theme.adapt(html)
        colours = _declared_colours(adapted)
        assert colours
        for role, colour in colours:
            lum = theme.luminance(colour)
            if role == "bg":
                assert lum < 0.5, colour
            elif role == "fg":
                assert lum >= 0.6, colour
        # A light background must never survive into the dark theme.
        assert not re.search(r"background(-color)?\s*:\s*#f", adapted, re.I)


def test_character_entities_are_not_mistaken_for_colours():
    theme.set_current(theme.DARK)
    html = "<p style='color:#333'>Next:&#160;go &#9654; on</p>"
    assert "&#160;" in theme.adapt(html) and "&#9654;" in theme.adapt(html)


def test_exported_html_does_not_depend_on_the_theme(demo_report):
    theme.set_current(theme.LIGHT)
    light = build_html_report(demo_report)
    theme.set_current(theme.DARK)
    assert build_html_report(demo_report) == light


def test_switching_theme_restyles_the_views_and_is_remembered(window,
                                                              demo_report):
    _show(window, demo_report)
    light_html = window.summary_view.toHtml()
    window.set_theme(theme.DARK)
    assert window._settings.theme == "dark"
    assert theme.is_dark()
    assert window.summary_view.toHtml() != light_html
    assert window.theme_actions["dark"].isChecked()
    assert "Light" in window.theme_btn.text()
    window.toggle_theme()
    assert window._settings.theme == "light"
    assert window.summary_view.toHtml() == light_html


def test_static_stylesheets_follow_the_theme(window):
    raw = window.analyze_btn.styleSheet()
    window.set_theme(theme.DARK)
    assert window.analyze_btn.styleSheet() != raw
    window.set_theme(theme.LIGHT)
    assert window.analyze_btn.styleSheet() == raw


def test_font_size_is_clamped_and_saved(window):
    assert window.set_font_delta(50) == theme.MAX_FONT_DELTA
    assert window._settings.font_delta == theme.MAX_FONT_DELTA
    assert window.change_font(-100) == theme.MIN_FONT_DELTA
    assert window.set_font_delta(0) == 0


# ---------------------------------------------------------------------------
# Shortcuts and help
# ---------------------------------------------------------------------------
def _window_keys(win):
    from PySide6.QtGui import QAction, QKeySequence
    keys = []
    for act in win.findChildren(QAction):
        for seq in act.shortcuts():
            if not seq.isEmpty():
                keys.append(seq.toString(QKeySequence.PortableText))
    return keys


def test_every_window_shortcut_is_bound_once(window):
    from PySide6.QtGui import QKeySequence
    keys = _window_keys(window)
    assert len(keys) == len(set(keys)), sorted(keys)
    for s in shortcuts.window_shortcuts():
        expected = QKeySequence(s.keys).toString(QKeySequence.PortableText)
        assert expected in keys, s


def test_help_maps_every_shortcut():
    assert '<a name="shortcuts"></a>' in mw._HELP_HTML
    for s in shortcuts.SHORTCUTS:
        assert f"<code>{shortcuts.html.escape(s.keys)}</code>" in mw._HELP_HTML


def test_every_help_link_has_its_anchor(window):
    from PySide6.QtWidgets import QToolButton
    anchors = set(mw._TAB_HELP.values())
    for btn in window.findChildren(QToolButton):
        if btn.property("help_anchor"):
            anchors.add(btn.property("help_anchor"))
    assert {"inputs", "actions"} <= anchors
    for name in anchors:
        assert f'<a name="{name}"></a>' in mw._HELP_HTML, name


SINGLE_PROMPT = (
    "Take this github repo: https://github.com/talzilbe/ATPG_Coverage_Debug_Agent",
    "Clone it to the current directory.",
    'Go over the README file in the repo and install all the "Agent Smith" '
    'requirements and addons.',
    "Make sure the CLI is installed and the paths in the GUI are filled with "
    "the local installation.",
    "Once you are done - open the GUI and make sure it stays open even if i "
    "close the vs-code or chat session",
)


def test_help_and_readme_give_the_single_prompt_and_the_sign_in_steps():
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(repo, "README.md"), encoding="utf-8") as handle:
        readme = handle.read()
    for name, text in (("help", mw._HELP_HTML), ("readme", readme)):
        for line in SINGLE_PROMPT:
            assert line in text, (name, line)
        assert "https://github.com/settings/personal-access-tokens/new" in text
        assert "Copilot Requests" in text, name
        assert "Sign in with device code" in text, name
        # The token is the main way, so it is explained first.
        assert text.index("Option A") < text.index("Option B"), name
        # The install recipe puts the CLI where the GUI looks for it.
        assert "copilot-linux-x64.tar.gz | tar -xz -C tools/copilot-cli" in text, name
        assert "setsid nohup .venv/bin/python -m atpg_coverage_debug_agent" in text, name
    for anchor in ("install", "signin"):
        assert f'<a name="{anchor}"></a>' in mw._HELP_HTML


# ---------------------------------------------------------------------------
# Drag and drop
# ---------------------------------------------------------------------------
def test_dropped_files_are_recognised_by_content(demo, demo_report, tmp_path):
    netlist, faults, constraints = demo
    assert classify_file(netlist) == "netlist"
    assert classify_file(faults) == "faults"
    assert classify_file(constraints) == "constraints"
    assert classify_file(str(tmp_path)) == "outdir"
    report = tmp_path / "r.json"
    save_report(demo_report, str(report), dump_categories=False)
    assert classify_file(str(report)) == "report"
    junk = tmp_path / "notes.txt"
    junk.write_text("hello\n")
    assert classify_file(str(junk)) is None


def test_dropping_files_fills_the_boxes(window, demo, tmp_path):
    junk = tmp_path / "notes.txt"
    junk.write_text("hello\n")
    result = window.handle_dropped_paths(list(demo) + [str(junk)])
    assert window.netlist_picker.path() == demo[0]
    assert window.faults_picker.path() == demo[1]
    assert window.constraints_picker.path() == demo[2]
    assert result["unknown"] == [str(junk)]
    assert "not recognised" in window.toast.label.text()


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------
def test_a_waiver_can_be_undone(window, demo_report):
    _show(window, demo_report)
    before = window._report.summary.coverage_loss_count
    window.table.selectRow(0)
    window._exclude_selected_faults()
    assert window._report.summary.coverage_loss_count == before - 1
    assert window.undo_action.isEnabled()
    assert window.toast.action_btn.text() == "Undo"
    assert window.undo_exclusion()
    assert window._report.summary.coverage_loss_count == before
    assert not window.undo_action.isEnabled()
    assert not window.undo_exclusion()


def test_a_new_report_forgets_the_undo_history(window, demo_report):
    _show(window, demo_report)
    window.table.selectRow(0)
    window._exclude_selected_faults()
    window.on_clear()
    assert window._undo_stack == [] and not window.undo_action.isEnabled()


# ---------------------------------------------------------------------------
# Command palette
# ---------------------------------------------------------------------------
def test_ranking_prefers_contiguous_matches():
    hits = []
    entries = [PaletteEntry(label, lambda lbl=label: hits.append(lbl))
               for label in ("File \u203a Export CSV\u2026",
                             "View \u203a Theme \u203a Dark",
                             "Edit \u203a Preferences\u2026")]
    assert rank_entries("dark", entries)[0].label.endswith("Dark")
    assert rank_entries("ecsv", entries)[0].label.startswith("File")
    assert rank_entries("zzz", entries) == []
    assert len(rank_entries("", entries)) == 3


def test_palette_lists_menu_commands_and_faults(window, demo_report):
    labels = [e.label for e in window.palette_entries("theme dark")]
    assert labels and labels[0] == "View \u203a Theme \u203a Dark"
    assert any("Preferences" in e.label for e in window.palette_entries("pref"))
    assert "run Analyze" in window.palette_entries("@x")[0].label
    _show(window, demo_report)
    fault = demo_report.fault_results[0].fault.fault_object
    entries = window.palette_entries("@" + fault[-12:])
    assert any(e.label == fault for e in entries)
    next(e for e in entries if e.label == fault).callback()
    assert window.tabs.tabText(window.tabs.currentIndex()) == \
        "Coverage Loss Table"


def test_palette_runs_the_chosen_command(window):
    palette = window.command_palette
    palette.open()
    palette.edit.setText("toggle light")
    assert palette.entries()
    palette.run_current()
    assert theme.is_dark()
    assert not palette.isVisible()


# ---------------------------------------------------------------------------
# Getting Started, preferences, status bar, find, toasts
# ---------------------------------------------------------------------------
def test_getting_started_ticks_itself_and_is_remembered(window, demo,
                                                        demo_report):
    gs = window.getting_started
    assert gs.isVisibleTo(window._summary_tab) and gs.done_steps() == []
    window.netlist_picker.set_path(demo[0])
    window.faults_picker.set_path(demo[1])
    assert gs.is_done("inputs")
    _show(window, demo_report)
    assert gs.is_done("analyze")
    window._switch_to_tab("Triage & Fix Plan")
    assert gs.is_done("triage")
    window.agent_panel.run_completed.emit()
    window.visualizer_panel.launched.emit()
    assert gs.all_done()
    assert window._settings.getting_started_done == STEP_IDS
    window.set_checklist_visible(False)
    assert window._settings.getting_started_hidden
    assert not gs.isVisibleTo(window._summary_tab)


def test_preferences_apply_every_choice(window, qapp):
    dlg = PreferencesDialog(window.preference_values(), window)
    dlg.theme_combo.setCurrentIndex(dlg.theme_combo.findData(theme.DARK))
    dlg.font_spin.setValue(2)
    dlg.advanced_check.setChecked(True)
    dlg.checklist_check.setChecked(False)
    window.apply_preferences(dlg.values())
    assert theme.is_dark() and theme.font_delta() == 2
    assert window.advanced_tabs_action.isChecked()
    assert window._settings.getting_started_hidden
    window.set_font_delta(0)


def test_status_bar_shows_report_agent_and_visualizer(window, demo_report):
    assert window.report_chip.text() == "No report loaded"
    assert "Visualizer" in window.vis_chip.text()
    assert window.agent_chip.text()
    _show(window, demo_report)
    assert f"{demo_report.summary.coverage_loss_count:,} loss" in \
        window.report_chip.text()


def test_find_targets_the_current_tab(window, demo_report):
    _show(window, demo_report)
    window._switch_to_tab("Summary")
    window.on_find()
    assert window.find_bar.isVisibleTo(window)
    assert window.find_bar._target is window.summary_view
    window.find_bar.edit.setText("Coverage")
    assert window.find_bar.find_next()
    window._switch_to_tab("Coverage Loss Table")
    assert not window.find_bar.isVisibleTo(window)


def test_toast_runs_its_action_once(window):
    hits = []
    window.notify("done", "ok", action="Undo", callback=lambda: hits.append(1))
    assert window.toast.isVisibleTo(window)
    window.toast.action_btn.click()
    window.toast.action_btn.click()
    assert hits == [1]
    assert not window.toast.isVisibleTo(window)


def test_missing_constraints_is_a_notice_not_a_dialog(window, demo):
    window.netlist_picker.set_path(demo[0])
    window.faults_picker.set_path(demo[1])
    window.constraints_picker.set_path("")
    window.autosave_check.setChecked(False)
    window._start_analysis = lambda inputs: None
    window.on_analyze()
    assert "No constraint file" in window.toast.label.text()


def test_auto_save_is_on_by_default(window):
    assert window.autosave_check.isChecked()
    assert window._settings.auto_save_report


def test_auto_save_is_switched_on_once_for_older_settings(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"auto_save_report": false}')
    s = settings_mod.AppSettings.load(path)
    assert s.auto_save_report and s.auto_save_default_applied
    s.auto_save_report = False
    s.save(path)
    assert not settings_mod.AppSettings.load(path).auto_save_report


def test_auto_save_without_output_dir_asks_for_one(window, demo, tmp_path,
                                                  monkeypatch):
    window.netlist_picker.set_path(demo[0])
    window.faults_picker.set_path(demo[1])
    window.outdir_picker.set_path("")
    started = []
    window._start_analysis = lambda inputs: started.append(inputs)
    monkeypatch.setattr(mw.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: ""))
    window.on_analyze()
    assert not started
    assert "Output dir" in window.statusBar().currentMessage()
    monkeypatch.setattr(mw.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(tmp_path)))
    monkeypatch.setattr(mw.QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("r", True)))
    window.on_analyze()
    assert started
    assert window.outdir_picker.path() == str(tmp_path)
    assert window._pending_save_path == str(tmp_path / "r.json")


def test_output_dir_is_remembered_as_soon_as_it_is_set(window, tmp_path):
    window.outdir_picker.set_path(str(tmp_path))
    loaded = settings_mod.AppSettings.load()
    assert loaded.last_output_dir == str(tmp_path)


def test_saving_a_report_fills_an_empty_output_dir(window, demo_report,
                                                  tmp_path, monkeypatch):
    _show(window, demo_report)
    window.outdir_picker.set_path("")
    target = tmp_path / "saved.json"
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(target), "")))
    window.on_save_report()
    assert target.is_file()
    assert window.outdir_picker.path() == str(tmp_path)


def test_dark_check_boxes_get_a_drawn_tick(qapp):
    theme.apply_app(qapp, theme.DARK)
    sheet = qapp.styleSheet()
    match = re.search(r"QCheckBox::indicator:checked \{ image: url\(([^)]+)\)",
                      sheet)
    assert match and os.path.isfile(match.group(1))
    assert "background-color: #4fc1ff" not in sheet


def _live_panel(port_file):
    from types import SimpleNamespace
    from atpg_coverage_debug_agent.gui.visualizer_panel import VisualizerPanel
    panel = VisualizerPanel()
    panel._begin_session(SimpleNamespace(token="tok", port_file=str(port_file)))
    panel._poll_session()
    return panel


def test_a_closed_tessent_session_is_noticed(qapp, tmp_path):
    import socket
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port_file = tmp_path / "control.port"
    port_file.write_text(str(server.getsockname()[1]), encoding="utf-8")
    panel = _live_panel(port_file)
    try:
        assert panel.has_live_session()
        assert panel._check_alive() and panel.has_live_session()
        server.close()
        panel._check_alive()
        assert panel.has_live_session(), "one miss is not enough"
        assert not panel._check_alive()
        assert not panel.has_live_session()
        assert panel.agent_target() is None
        assert "closed" in panel.session_label.text()
    finally:
        server.close()
        panel.stop_log_tail()


# ---------------------------------------------------------------------------
# Start-up sign-in check
# ---------------------------------------------------------------------------
def _fake_cli(tmp_path, exit_code):
    import stat
    import sys
    script = tmp_path / f"copilot_{exit_code}"
    script.write_text(f"#!{sys.executable}\nimport sys\nprint('pong')\n"
                      f"sys.exit({exit_code})\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


def _wait_for_auth(qapp, panel, seconds=20):
    import time
    deadline = time.monotonic() + seconds
    while panel._auth_proc is not None and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    assert panel._auth_proc is None, "the sign-in check never finished"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_saved_token_is_checked_at_start_up(window, qapp, tmp_path,
                                              monkeypatch, exit_code):
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    panel = window.agent_panel
    panel.auth_remember_check.setChecked(False)
    panel.cli_path_edit.setText(_fake_cli(tmp_path, exit_code))
    panel.auth_token_edit.setText("github_pat_test")
    seen = []
    panel.auto_auth_finished.connect(lambda ok, msg: seen.append((ok, msg)))
    assert window.auto_check_sign_in()
    assert "checking" in dict((l, d) for l, _s, d, _a in
                              panel.readiness_items())["Sign-in"]
    _wait_for_auth(qapp, panel)
    assert seen and seen[0][0] is (exit_code == 0)
    assert panel._auth_state == ("ok" if exit_code == 0 else "fail")
    if exit_code == 0:
        assert "ready" in window.toast.label.text()
        assert "sign-in" not in window.agent_chip.text()
    else:
        assert "failed" in window.toast.label.text()
        window.toast.action_btn.click()
        assert window.agent_panel.tabs.currentIndex() == \
            window.agent_panel.tabs.count() - 1


def test_no_token_means_no_start_up_check(window, monkeypatch, tmp_path):
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    window.agent_panel.auth_token_edit.setText("")
    window.agent_panel.cli_path_edit.setText(_fake_cli(tmp_path, 0))
    assert not window.auto_check_sign_in()
    assert window.agent_panel._auth_proc is None


# ---------------------------------------------------------------------------
# Finding your way around (new-user round 2)
# ---------------------------------------------------------------------------
def test_checklist_folds_after_the_first_analysis(window, demo_report):
    gs = window.getting_started
    assert gs.is_expanded()
    _show(window, demo_report)
    assert gs.is_done("analyze") and not gs.is_expanded()
    assert gs.steps_box.isHidden()
    gs.toggle_btn.click()
    assert gs.is_expanded()


def test_checklist_starts_folded_for_a_returning_user(qapp, tmp_path,
                                                      monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    s = settings_mod.AppSettings.load()
    s.getting_started_done = ["inputs", "analyze"]
    s.save()
    win = mw.MainWindow()
    try:
        assert not win.getting_started.is_expanded()
    finally:
        win.agent_panel.shutdown()
        win.close()


def test_welcome_text_does_not_repeat_the_checklist():
    assert "<ol" not in mw._WELCOME_HTML
    assert "Analyze" in mw._WELCOME_HTML and "demo" in mw._WELCOME_HTML


def test_tour_follows_the_tab_the_user_opens(window, demo_report):
    _show(window, demo_report)
    bar = window.tour_bar
    assert bar.step == 0
    window._switch_to_tab("Coverage Loss Table")
    assert bar.step == 3 and "Every fault" in bar.label.text()
    window._switch_to_tab("Triage & Fix Plan")
    assert bar.step == 1
    window.triage_panel.tabs.setCurrentIndex(2)
    assert bar.step == 2 and "Fix Plan" in bar.label.text()
    # Following never navigates: the inner tab the user chose is kept.
    window.triage_panel.tabs.setCurrentIndex(1)
    assert bar.step == 1
    assert window.triage_panel.tabs.currentIndex() == 1
    window._switch_to_tab("Compare Runs")
    assert bar.step == 1, "a tab without a step leaves the tour where it was"
    bar.next_btn.click()
    assert bar.step == 2
    assert window.tabs.tabText(window.tabs.currentIndex()) == \
        "Triage && Fix Plan"


def test_help_buttons_say_help(window):
    from PySide6.QtWidgets import QToolButton
    btns = [b for b in window.findChildren(QToolButton)
            if b.property("help_anchor") is not None]
    assert len(btns) >= 3
    assert all(b.text() == "?" for b in btns)
    assert all(b.toolTip().startswith("Help: ") for b in btns)


def test_inline_help_badges_sit_before_the_stretch(window):
    from PySide6.QtWidgets import QHBoxLayout, QToolButton
    for anchor in ("inputs", "actions"):
        btn = next(b for b in window.findChildren(QToolButton)
                   if b.property("help_anchor") == anchor)
        row = next(lay for lay in window.findChildren(QHBoxLayout)
                   if lay.indexOf(btn) >= 0)
        stretch = next(i for i in range(row.count())
                       if row.itemAt(i).spacerItem() is not None)
        assert row.indexOf(btn) < stretch, anchor


def test_root_cause_sits_beside_the_class_column(window):
    header = window.table.horizontalHeader()
    root = mw._TABLE_HEADERS.index("Root Cause")
    assert header.visualIndex(root) == 2
    assert header.visualIndex(mw._TABLE_HEADERS.index("Class")) == 1
    # Logical order is untouched, so every column lookup still works.
    assert window.table.horizontalHeaderItem(root).text() == "Root Cause"


def test_recent_button_explains_why_it_is_disabled(window):
    assert not window.recent_btn.isEnabled()
    assert "first Analyze" in window.recent_btn.toolTip()
    window._settings.remember_inputs({"netlist": "/a/n.v", "faults": "/a/f"})
    window._refresh_recent_menus()
    assert window.recent_btn.isEnabled()
    assert "first Analyze" not in window.recent_btn.toolTip()


def test_agent_chip_jumps_to_the_first_gap(window, monkeypatch):
    panel = window.agent_panel
    panel.cli_path_edit.setText("/no/such/copilot")
    panel.refresh_readiness()
    assert panel._readiness_action == "browse_cli"
    browsed = []
    monkeypatch.setattr(panel, "_on_browse_cli", lambda: browsed.append(1))
    window._update_status_chips()
    assert "first thing to fix" in window.agent_chip.toolTip()
    window.agent_chip.click()
    assert window.tabs.currentWidget() is window._agent_tab
    assert browsed == [1]
    assert not panel._connection_collapsed


def test_agent_settings_fold_when_the_cli_is_found(qapp, tmp_path,
                                                   monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    from atpg_coverage_debug_agent.gui import agent_panel as ap
    monkeypatch.setattr(ap, "_CLI_CANDIDATES", (_fake_cli(tmp_path, 0),))
    panel = AgentPanel()
    try:
        assert panel._connection_collapsed
        assert panel.connection_summary.isVisibleTo(panel)
        assert "Copilot CLI" in panel.connection_label.text()
        # Saved settings win over the default.
        panel.import_settings({"backend": "cli",
                               "connection_collapsed": False})
        assert not panel._connection_collapsed
        panel.import_settings({"backend": "cli"})
        assert panel._connection_collapsed
    finally:
        panel.shutdown()
    monkeypatch.setattr(ap, "_CLI_CANDIDATES", ("/no/such/copilot",))
    panel = AgentPanel()
    try:
        assert not panel._connection_collapsed
    finally:
        panel.shutdown()


def test_a_cli_installed_inside_the_clone_fills_its_own_path(
        qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    from atpg_coverage_debug_agent.gui import agent_panel as ap
    assert [os.path.relpath(p, ap._CLI_DIR) for p in ap._CLI_CANDIDATES] == [
        "copilot", os.path.join("bin", "copilot"),
        os.path.join("node_modules", ".bin", "copilot")]
    local = _fake_cli(tmp_path, 0)
    monkeypatch.setattr(ap, "_CLI_CANDIDATES",
                        (str(tmp_path / "absent"), local))
    panel = AgentPanel()
    try:
        assert panel.cli_path_edit.text() == local
        # A path saved for a copy that no longer exists does not replace it.
        panel.import_settings({"backend": "cli",
                               "cli_path": "/old/clone/copilot"})
        assert panel.cli_path_edit.text() == local
        other = tmp_path / "elsewhere" / "copilot"
        other.parent.mkdir()
        other.write_text("#!/bin/sh\n")
        panel.import_settings({"backend": "cli", "cli_path": str(other)})
        assert panel.cli_path_edit.text() == str(other)
    finally:
        panel.shutdown()
    monkeypatch.setattr(ap, "_CLI_CANDIDATES", (str(tmp_path / "absent"),))
    panel = AgentPanel()
    try:
        assert panel.cli_path_edit.text() == ""
        # With nothing found here, the saved path is still shown for fixing.
        panel.import_settings({"backend": "cli",
                               "cli_path": "/old/clone/copilot"})
        assert panel.cli_path_edit.text() == "/old/clone/copilot"
    finally:
        panel.shutdown()


def test_run_agent_is_the_primary_button(window):
    assert "#0b5394" in window.agent_panel.run_btn.styleSheet()


def test_visualizer_readiness_comes_before_the_form(window):
    from PySide6.QtWidgets import QGroupBox
    panel = window.visualizer_panel
    layout = panel.layout()
    order = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        w = item.widget()
        if isinstance(w, QGroupBox):
            order.append(w.title())
        elif item.layout() is not None and any(
                item.layout().itemAt(j).widget() is panel.launch_btn
                for j in range(item.layout().count())):
            order.append("<launch>")
    assert order.index("Ready to launch?") < order.index("<launch>")
    assert order.index("<launch>") < order.index("Project profile")
