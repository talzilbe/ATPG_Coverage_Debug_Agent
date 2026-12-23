"""Main application window for the PySide6 GUI — v2 with Skills system."""
from __future__ import annotations

import csv as csv_mod
import html as html_mod
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QByteArray, QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QKeySequence,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog,
    QFrame, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QProgressBar, QProgressDialog, QPushButton, QScrollArea, QSplitter, QStatusBar, QTabWidget,
    QTableWidget, QTableWidgetItem, QTextBrowser, QToolButton, QVBoxLayout,
    QWidget,
)

from .. import __version__, machine, updater
from ..app import AnalysisInputs, PartitionInputs, _design_name
from ..agent import cth_models
from ..analysis import investigate, report_edit
from ..analysis.fault_model import (detect_fault_model, model_choices,
                                    peek_header)
from ..analysis.input_discovery import (
    InputDiscovery, RunDiscovery, discover_inputs, discover_run, find_run_modes,
)
from ..config import credentials
from ..config.settings import AppSettings
from ..launcher import relocate
from ..launcher.visualizer import (LaunchInputError, job_remove_argv,
                                   job_status_argv, parse_job_status,
                                   read_job_id)
from ..models import AnalysisReport, FaultAnalysisResult
from ..reporting.csv_report import write_csv
from ..reporting.executive_report import build_executive_html
from ..reporting.html_report import build_html_report
from ..reporting.category_dump import dump_dir_for, write_category_dumps
from ..reporting.markdown_report import write_markdown
from ..reporting.session_report import load_report, save_report
from ..skills.manager import SkillManager
from .details_panel import DetailsPanel
from .skills_panel import SkillsPanel
from .agent_panel import AgentPanel
from .custom_skills_panel import CustomSkillsPanel
from .command_palette import FAULT_PREFIX, CommandPalette, PaletteEntry, rank_entries
from .empty_state import EmptyState
from .find_bar import FindBar
from .getting_started import GettingStarted
from .input_check import CHECKS, ERROR, OK, WARN, InputCheck, classify_file
from .preferences import PreferencesDialog
from . import reopen, shortcuts, theme
from .toast import Toast
from .compare_panel import ComparePanel
from .triage_panel import TriagePanel
from .visualizer_panel import (MAIN_SLOT, OTHER_SLOT, VisualizerPanel,
                               run_keys)
from .workers import OUT_OF_MEMORY, start_worker, start_multi_worker
from . import machine_check

logger = logging.getLogger(__name__)

_TABLE_HEADERS = [
    "Fault Object", "Class", "Mapped to", "Mapping confidence", "Instance",
    "Cell", "Fan-in", "Fan-out", "Controllability issue",
    "Observability issue", "Constraint touches it", "Scan boundary",
    "Root Cause",
]

#: Fault-class filter entries: (shown text, class code or "all").
_CLASS_FILTER_ITEMS = [
    ("all classes", "all"),
    ("AU — ATPG untestable", "AU"),
    ("UO — unobserved", "UO"),
    ("UC — uncontrolled", "UC"),
]

_TABLE_HEADER_TIPS = [
    "The fault site exactly as the fault list names it (hover a cell for the "
    "full path).",
    "Fault class from the ATPG tool: AU = ATPG untestable, UO = unobserved, "
    "UC = uncontrolled.",
    "The netlist instance the fault was mapped to.",
    "How sure the mapping is: high / medium / low, or unresolved when the "
    "object was not found in the netlist.",
    "Instance name of the mapped cell.",
    "Library cell type of the mapped instance.",
    "Number of cells driving this site ('?' = unknown because unmapped).",
    "Number of cells this site drives ('?' = unknown because unmapped).",
    "Controllability problem found at the site (yes/no).",
    "Observability problem found at the site (yes/no).",
    "A constraint in the dofile touches this site (yes/no).",
    "Whether the site sits on a scan boundary (yes / no / unknown).",
    "The structural root cause this tool derived for the fault.",
]

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def _html_escape(text) -> str:
    return html_mod.escape(str(text))


def _demo_inputs() -> Optional[tuple]:
    """(netlist, faults, constraints) of the bundled demo, if it is present."""
    base = os.path.join(_REPO_ROOT, "sample_data")
    paths = tuple(os.path.join(base, n) for n in (
        "demo_netlist.v", "demo_faults.mtfi", "demo_constraints.do"))
    return paths if all(os.path.isfile(p) for p in paths) else None


_WELCOME_HTML = """
<body style="font-family: Segoe UI, sans-serif; padding: 30px; color: #333;">
<h2 style="color:#0b5394;">ATPG Coverage Debug &mdash; getting started</h2>
<p style="font-size: 14px; line-height: 1.7;">Click <b>Open run
folder&hellip;</b> and pick your ATPG run: the netlist, fault list and
constraints are found for you. Or pick a <b>Netlist</b> and a
<b>Fault list</b> at the top yourself (constraints are optional), or
<b>drag the files or the run folder onto this window</b>. Then click the blue
<b>&#9654; Analyze</b> button (<b>Ctrl+R</b>). A one-page summary appears
here within seconds; the checklist above walks you through the rest.</p>
<p style="color:#555;">New here? Click <b>Try the demo data</b> above to load
a small example design. <b>Ctrl+Shift+P</b> finds any command by name,
<b>F1</b> opens the User Guide (with every keyboard shortcut), and
<b>View &rarr; Theme</b> switches between Light and Dark.</p>
</body>
"""


from .help_text import HELP_HTML as _HELP_HTML  # noqa: E402

#: Help anchor for each tab title (the "?" in the tab bar).
_TAB_HELP = {
    "Summary": "summary", "Triage & Fix Plan": "triage",
    "Coverage Loss Table": "table", "Agent Smith": "agent",
    "Tessent Visualizer": "visualizer", "Logs / Warnings": "logs",
    "Skills": "skills", "Custom Skills": "skills",
    "Compare Runs": "compare",
}


def _fmt_secs(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


#: (tab title, what to look at there) for the first-run tour.
TOUR_STEPS = [
    ("Summary",
     "<b>1/5 &nbsp;Summary.</b> The executive view shows the coverage numbers, "
     "what is losing coverage in plain words and the first actions \u2014 click "
     "a category to jump to it. <i>Full technical report</i> at the top "
     "switches to the complete evidence-level document."),
    ("Triage & Fix Plan",
     "<b>2/5 &nbsp;Categories.</b> One row per loss category. <i>What it "
     "means</i> explains the code in plain words; select a row for the "
     "reasoning, blocking sources and how hard the sites are to test."),
    ("Triage & Fix Plan",
     "<b>3/5 &nbsp;Fix Plan.</b> Ranked actions with the exact Tessent "
     "commands (<i>Copy commands</i>). The tool never runs them, and never "
     "predicts a gain \u2014 the re-run measures it."),
    ("Coverage Loss Table",
     "<b>4/5 &nbsp;Every fault.</b> Filter, sort, and select a row for its "
     "evidence on the right. Right-click a row to ask Agent Smith about it or "
     "open it in Tessent Visualizer."),
    ("Agent Smith",
     "<b>5/5 &nbsp;Agent Smith.</b> The line at the top says what is still "
     "missing (CLI, sign-in). Pick <i>Deep investigation</i> and press Run "
     "for a written diagnosis you can question further."),
]


class _TourBar(QFrame):
    """A slim, non-modal banner that walks a new user through the tabs."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self._window = window
        self._step = -1
        self._navigating = False
        self.setStyleSheet(
            "_TourBar { background: #fff8e1; border: 1px solid #f0c36d;"
            " border-radius: 4px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        row.addWidget(self.label, 1)
        self.back_btn = QPushButton("\u2039 Back")
        self.back_btn.clicked.connect(lambda: self.show_step(self._step - 1))
        row.addWidget(self.back_btn)
        self.next_btn = QPushButton("Next \u203a")
        self.next_btn.clicked.connect(self._next)
        row.addWidget(self.next_btn)
        self.skip_btn = QPushButton("Skip tour")
        self.skip_btn.clicked.connect(self.finish)
        row.addWidget(self.skip_btn)
        self.setVisible(False)

    @property
    def step(self) -> int:
        return self._step

    def start(self) -> None:
        self.show_step(0)

    def show_step(self, index: int, navigate: bool = True) -> None:
        index = max(0, min(index, len(TOUR_STEPS) - 1))
        self._step = index
        tab, text = TOUR_STEPS[index]
        if navigate:
            self._navigating = True
            try:
                self._window._switch_to_tab(tab)
                panel = self._window.triage_panel
                if tab == "Triage & Fix Plan":
                    panel.tabs.setCurrentIndex(
                        2 if "Fix Plan" in text[:40] else 0)
            finally:
                self._navigating = False
        self.label.setText(text)
        self.back_btn.setEnabled(index > 0)
        last = index == len(TOUR_STEPS) - 1
        self.next_btn.setText("Finish" if last else "Next \u203a")
        self.setVisible(True)

    def _next(self) -> None:
        if self._step >= len(TOUR_STEPS) - 1:
            self.finish()
        else:
            self.show_step(self._step + 1)

    def follow(self, tab: str, inner: int = -1) -> None:
        """The user opened *tab* themselves: describe it, without navigating."""
        if self._step < 0 or self._navigating:
            return
        matches = [i for i, (t, _text) in enumerate(TOUR_STEPS) if t == tab]
        if not matches:
            return
        if tab == "Triage & Fix Plan" and inner >= 0:
            want = matches[-1] if inner == 2 else matches[0]
        elif self._step in matches:
            return
        else:
            want = matches[0]
        if want != self._step:
            self.show_step(want, navigate=False)

    def stop(self) -> None:
        self._step = -1
        self.setVisible(False)

    def finish(self) -> None:
        self.stop()
        self._window._finish_tour()
        self._window.statusBar().showMessage(
            "Tour finished. Help \u2192 Show the Guided Tour replays it; "
            "F1 opens the full user guide.")


def update_bar_model(check) -> Optional[dict]:
    """Banner text, primary ``(action, label)`` and whether to show it."""
    if check is None or not check.actionable:
        return None
    esc = html_mod.escape
    text = f"<b>\u2b06 {esc(update_headline(check))}</b>"
    if check.kind == updater.UPDATE:
        primary = ("update", "Update and restart")
        text += " Your work is carried over."
    elif check.kind == updater.RESTART:
        primary = ("restart", "Restart now")
        text += " Your work is carried over."
    elif check.can_restart:
        primary = ("restart", f"Restart now (loads v{check.disk})")
        text += f" {esc(check.reason)}"
    else:
        primary = ("copy", "Copy the update command")
        text += f" {esc(check.reason)}"
    return {"text": text, "primary": primary}


class _UpdateBar(QFrame):
    """A banner above the tabs: a newer version exists, one click gets it.

    Unlike the corner notice it stays until the user acts, so a window left
    open on an old version keeps saying so.
    """

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self._window = window
        self._dismissed = ""
        self.setStyleSheet(
            "_UpdateBar { background: #e8f1fb; border: 1px solid #9fc3e6;"
            " border-radius: 4px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        row.addWidget(self.label, 1)
        self.primary_btn = QPushButton("")
        self.primary_btn.setStyleSheet(
            "QPushButton { background: #0b5394; color: white; font-weight: bold;"
            " padding: 4px 14px; border-radius: 4px; }")
        self.primary_btn.clicked.connect(
            lambda: self._window.run_update_action(self._action))
        row.addWidget(self.primary_btn)
        self.notes_btn = QPushButton("What's new\u2026")
        self.notes_btn.clicked.connect(self._window.show_update_dialog)
        row.addWidget(self.notes_btn)
        self.later_btn = QPushButton("Later")
        self.later_btn.setToolTip(
            "Hide this banner for now. The \u2b06 button in the status bar "
            "stays until you update.")
        self.later_btn.clicked.connect(self.dismiss)
        row.addWidget(self.later_btn)
        self.skip_btn = QPushButton("Skip this version")
        self.skip_btn.clicked.connect(
            lambda: self._window.run_update_action("skip"))
        row.addWidget(self.skip_btn)
        self._action = "close"
        self.setVisible(False)

    @property
    def action(self) -> str:
        return self._action

    def dismiss(self) -> None:
        check = self._window._update_check
        self._dismissed = check.target if check is not None else ""
        self.setVisible(False)

    def refresh(self, check, skipped: str) -> None:
        model = update_bar_model(check)
        if (model is None or check.target == skipped
                or check.target == self._dismissed):
            self.setVisible(False)
            return
        self._action, label = model["primary"]
        self.primary_btn.setText(label)
        theme.set_label(self.label, model["text"])
        self.setVisible(True)


class _QuietHTTPRequestHandler(SimpleHTTPRequestHandler):
    """A ``SimpleHTTPRequestHandler`` that logs to the logger, not stderr."""

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        logger.debug("report-server: " + format, *args)


class _DiscoveryRelay(QObject):
    """Carries a background input search back to the GUI thread."""

    done = Signal(str, object)


class _RunRelay(QObject):
    """Carries a background run-folder search back to the GUI thread."""

    done = Signal(str, str, object)


class _UpdateRelay(QObject):
    """Carries a background update check / update back to the GUI thread."""

    checked = Signal(object, bool)
    applied = Signal(object)


_HANDOFF_TEXT = {
    "cthai": {"title": "Reopen in Cth.ai",
              "opening": "Opening the app inside Cth.ai…",
              "start_failed": "Could not start the Cth.ai setup",
              "ended": "The Cth.ai setup ended",
              "cancelled": "Reopen in Cth.ai cancelled."},
    "update": {"title": "Restart with the new version",
               "opening": "Opening the new version…",
               "start_failed": "Could not start the new version",
               "ended": "The new version exited",
               "cancelled": "Restart cancelled; this window keeps running "
                            "the version it started with."},
    "heavy": {"title": "Reopen on a heavier machine",
              "opening": "Opening the app on the other machine…",
              "start_failed": "Could not reopen on the other machine",
              "ended": "The connection to the other machine ended",
              "cancelled": "Reopen on a heavier machine cancelled; keep "
                           "working here."},
}


def _release_notes_html(releases: List[dict]) -> str:
    parts = []
    for rel in releases:
        date = f" ({html_mod.escape(str(rel['date']))})" if rel.get("date") else ""
        items = "".join(f"<li>{html_mod.escape(str(n))}</li>"
                        for n in rel.get("notes") or [])
        parts.append(f"<p><b>What's new in {html_mod.escape(str(rel['version']))}"
                     f"</b>{date}</p><ul>{items}</ul>")
    return "".join(parts)


def current_release_notes() -> List[dict]:
    """The notes of the version this window is running."""
    rel = updater.read_release(updater.RELEASE_FILE)
    if not rel:
        return []
    return [r for r in rel["releases"]
            if updater.parse_version(r["version"])
            == updater.parse_version(__version__)]


def update_headline(check) -> str:
    if check.kind == updater.RESTART:
        return (f"Version {check.target} is installed. Restart to use it "
                f"(this window runs {check.running}).")
    return f"Version {check.target} is available (you have {check.running})."


def update_dialog_model(check, current_notes: Optional[List[dict]] = None
                        ) -> dict:
    """Title, text, informative HTML and ``[(action, label)]`` buttons."""
    esc = html_mod.escape
    keep = ("<p>Your reports, edits, agent chat and the connection to a "
            "running Tessent Visualizer session are carried over.</p>")
    if check is None or check.kind in (updater.UP_TO_DATE, updater.UNKNOWN):
        if check is not None and check.kind == updater.UNKNOWN:
            text = "Could not check for updates."
            info = f"<p>{esc(check.reason)}</p>"
        else:
            text = f"You have the latest version ({__version__})."
            info = ""
        return {"title": "Updates", "text": text,
                "info": info + _release_notes_html(current_notes or []),
                "buttons": [("close", "OK")]}
    notes = _release_notes_html(check.notes)
    if check.kind == updater.UPDATE:
        return {"title": "Update available", "text": update_headline(check),
                "info": notes + "<p><b>Update and restart</b> downloads it "
                "and reopens the app on the new version.</p>" + keep,
                "buttons": [("update", "Update and restart"),
                            ("later", "Later"),
                            ("skip", "Skip this version")]}
    if check.kind == updater.RESTART:
        return {"title": "Restart to update", "text": update_headline(check),
                "info": notes + keep,
                "buttons": [("restart", "Restart now"), ("later", "Later"),
                            ("skip", "Skip this version")]}
    buttons = []
    if check.can_restart:
        buttons.append(("restart", f"Restart now (loads {check.disk})"))
    if check.kind == updater.ASK:
        buttons.append(("copy", f"Copy the command for "
                                f"{check.owner or 'the owner'}"))
    else:
        buttons.append(("copy", "Copy the update command"))
    buttons += [("close", "Close"), ("skip", "Skip this version")]
    return {"title": "Update available", "text": update_headline(check),
            "info": f"<p>{esc(check.reason)}</p><p>To update: "
            f"<code>{esc(check.command)}</code></p>" + notes,
            "buttons": buttons}


class _FilePicker(QWidget):
    checked = Signal()

    def __init__(self, label: str, *, directory: bool = False,
                 check=None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._directory = directory
        self._check = check
        self.last_check: Optional[InputCheck] = None
        #: The path the app filled in itself; "" once the user takes over.
        self._auto_path = ""
        self._auto_note = ""
        self._alternatives: List[str] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(1)
        layout = QHBoxLayout()
        outer.addLayout(layout)
        title = QLabel(label)
        title.setMinimumWidth(230)
        layout.addWidget(title, 0)
        self.edit = QLineEdit(self)
        layout.addWidget(self.edit, 1)
        browse = QPushButton("Browse…", self)
        browse.clicked.connect(self._browse)
        layout.addWidget(browse, 0)
        self.status = QLabel("", self)
        self.status.setMinimumWidth(260)
        self.status.setWordWrap(True)
        layout.addWidget(self.status, 0)

        note_row = QHBoxLayout()
        note_row.addSpacing(236)
        self.note = QLabel("", self)
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.note.setStyleSheet("color: #5f6b7a; font-size: 11px;")
        self.note.hide()
        note_row.addWidget(self.note, 1)
        # Keeps the button at the right edge when the note is hidden; otherwise
        # the layout spreads the leftover space and the button drifts.
        note_row.addStretch(0)
        self.alt_btn = QToolButton(self)
        self.alt_btn.setText("Pick another ▾")
        self.alt_btn.setToolTip("Choose another file from the same folder.")
        self.alt_btn.setPopupMode(QToolButton.InstantPopup)
        self.alt_menu = QMenu(self.alt_btn)
        self.alt_menu.aboutToShow.connect(self._fill_alt_menu)
        self.alt_btn.setMenu(self.alt_menu)
        self.alt_btn.hide()
        note_row.addWidget(self.alt_btn, 0, Qt.AlignTop)
        outer.addLayout(note_row)

        # Checks touch the file system (possibly NFS), so wait for typing to stop.
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self.run_check)
        self.edit.textChanged.connect(lambda _t: self._timer.start())
        self.edit.textChanged.connect(self._on_text_changed)

    def _browse(self) -> None:
        start = os.path.dirname(self.path()) if self.path() else ""
        if self._directory:
            path = QFileDialog.getExistingDirectory(self, "Select directory", start)
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Select file", start)
        if path:
            self.edit.setText(path)

    def run_check(self) -> Optional[InputCheck]:
        """Re-check the path now and show the verdict beside the box."""
        self._timer.stop()
        if self._check is None:
            return None
        try:
            result = self._check(self.path())
        except Exception as exc:  # noqa: BLE001 - a check must never break the form
            result = InputCheck("warn", f"could not check: {exc}")
        self.last_check = result
        theme.set_label(
            self.status,
            f"<span style='color:{result.colour}; font-weight:bold;'>"
            f"{result.symbol}</span> <span style='color:{result.colour};'>"
            f"{_html_escape(result.message)}</span>")
        self.status.setToolTip(result.message)
        self.checked.emit()
        return result

    def path(self) -> str:
        return self.edit.text().strip()

    def set_path(self, value: str) -> None:
        self.edit.setText(value)
        self.run_check()

    @property
    def is_auto(self) -> bool:
        """True while the box still holds the path the app filled in."""
        return bool(self._auto_path) and self.path() == self._auto_path

    def set_auto(self, path: str, note: str, alternatives: List[str]) -> None:
        """Fill the box for the user, saying why and offering the other files."""
        self._auto_path = path
        self._auto_note = note
        self._alternatives = list(alternatives)
        self.set_path(path)
        self.note.setText(note)
        self.note.setToolTip(note)
        self.note.setVisible(bool(note))
        self.alt_btn.setVisible(bool(self._alternatives))

    def alt_menu_model(self) -> List[tuple]:
        """``(label, path)`` for every other file the user can switch to."""
        current = self.path()
        paths = ([self._auto_path] if self._auto_path else []) + self._alternatives
        model = []
        for path in paths:
            if not path or path == current or any(p == path for _, p in model):
                continue
            label = os.path.basename(path)
            if path == self._auto_path:
                label += "   (auto choice)"
            model.append((label, path))
        return model

    def _fill_alt_menu(self) -> None:
        self.alt_menu.clear()
        for label, path in self.alt_menu_model():
            action = self.alt_menu.addAction(label)
            action.setToolTip(path)
            action.triggered.connect(partial(self.set_path, path))

    def _on_text_changed(self, text: str) -> None:
        if not self._auto_path:
            return
        text = text.strip()
        if text == self._auto_path:
            self.note.setText(self._auto_note)
            self.note.setToolTip(self._auto_note)
            self.note.setVisible(bool(self._auto_note))
            self.alt_btn.setVisible(bool(self._alternatives))
            return
        if os.path.dirname(text) == os.path.dirname(self._auto_path):
            # The user picked a sibling: say so, and how to get back.
            note = ("Your choice \u2014 the automatic choice was "
                    f"{os.path.basename(self._auto_path)} (under Pick another).")
            self.note.setText(note)
            self.note.setToolTip(self._auto_path)
            self.note.setVisible(True)
            self.alt_btn.setVisible(bool(self._alternatives))
            return
        # The user took over: the reason no longer describes the box.
        self.note.hide()
        self._auto_path = ""
        self._auto_note = ""
        self._alternatives = []
        self.alt_btn.hide()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"Agent Smith  v{__version__}")
        self.resize(1400, 900)

        self._report: Optional[AnalysisReport] = None
        self._base_report: Optional[AnalysisReport] = None
        self._results: List[FaultAnalysisResult] = []
        self._report_html: Optional[str] = None
        # Executive digest shown first; "exec" | "full" picks the Summary view.
        self._executive = None
        self._exec_html: Optional[str] = None
        self.summary_mode = "exec"
        # Background fill of the Coverage Loss Table (large fault lists).
        self._table_fill: Optional[dict] = None
        self._table_fill_gen = 0
        self._thread: Optional[QThread] = None
        self._worker = None

        # Multi-partition state: a queue of partitions to analyze, and the
        # analyzed partitions (each keeps its own pristine base + current
        # report) plus the index of the one currently shown in every tab.
        self._queued: List[PartitionInputs] = []
        self._partitions: List[dict] = []
        self._active_idx: int = -1
        # Pending JSON path for an auto-saved report (set at Analyze time when
        # the Auto-save checkbox is on; consumed when the run finishes).
        self._pending_save_path: Optional[str] = None

        # Background HTTP server used to publish a shareable report link.
        self._report_server: Optional[ThreadingHTTPServer] = None
        self._report_server_thread: Optional[threading.Thread] = None
        self._report_server_dir: Optional[str] = None

        self._settings = AppSettings.load()
        self._skill_manager = SkillManager()
        if self._settings.skills:
            self._skill_manager.from_config(self._settings.skills)
        # Earlier states of the current report, newest last, for Ctrl+Z.
        self._undo_stack: List[AnalysisReport] = []
        self._settings.font_delta = theme.clamp_font_delta(
            getattr(self._settings, "font_delta", 0))
        theme.apply_app(QApplication.instance(),
                        getattr(self._settings, "theme", theme.LIGHT),
                        self._settings.font_delta)

        self._build_ui()
        self._build_menu()
        self._build_status_chips()
        self._restore_paths()
        self._refresh_recent_menus()
        self.toast = Toast(self)
        self._init_updates()
        self.command_palette = CommandPalette(self, self.palette_entries)
        self.setAcceptDrops(True)
        self._init_getting_started()
        theme.refresh(self)

    # ------------------------------------------------------------------
    # Filling the fault list and constraints from the netlist
    # ------------------------------------------------------------------
    def _on_autofill_toggled(self, on: bool) -> None:
        self._save_settings()
        if on:
            # Ticking it is a request to fill from the netlist already entered.
            self._discovered_for = ""
            self._inputs_netlist = ""
            self._on_netlist_checked()

    def _on_netlist_checked(self) -> None:
        check = self.netlist_picker.last_check
        path = self.netlist_picker.path()
        if os.environ.get("ATPG_INPUT_DISCOVERY", "1").strip() == "0":
            return
        if not path or check is None or check.state != OK:
            return
        if path == self._discovered_for:
            return
        self._discovered_for = path
        if self._discovery_sync:
            self._apply_discovery(path, discover_inputs(path))
            return
        relay = self._discovery_relay

        def work() -> None:
            try:
                result = discover_inputs(path)
            except Exception:  # noqa: BLE001 - a search must never break the form
                logger.exception("Searching for inputs next to %s failed", path)
                return
            try:
                relay.done.emit(path, result)
            except RuntimeError:
                pass  # the window closed while searching

        # The search walks folders that may be on NFS; keep the form responsive.
        threading.Thread(target=work, name="input-discovery", daemon=True).start()

    def _apply_discovery(self, netlist: str, result: InputDiscovery) -> List[str]:
        """Fill the boxes from the netlist's run folder.

        A netlist for another design replaces both paths when the option is on;
        otherwise only empty or still auto-filled boxes are touched.
        """
        if netlist != self.netlist_picker.path():
            return []
        new_design = (self.autofill_check.isChecked()
                      and netlist != self._inputs_netlist)
        self._inputs_netlist = netlist
        filled: List[str] = []
        # Only the fault list offers "Pick another"; constraints are edited by hand.
        for label, picker, choice, offer in (
                ("fault list", self.faults_picker, result.faults, True),
                ("constraints", self.constraints_picker, result.constraints, False)):
            if choice is None:
                continue
            if picker.path() and not picker.is_auto and not new_design:
                continue
            picker.set_auto(choice.path, choice.note,
                            choice.alternatives if offer else [])
            filled.append(label)
        if getattr(self, "toast", None) is None:
            return filled
        if filled:
            self.notify("Filled the " + " and ".join(filled) + " from the "
                        "netlist's run folder \u2014 see the note under each box.")
        elif new_design and result.faults is None:
            self.notify("No fault list was found near the new netlist; set the "
                        "Fault list yourself.", "warn")
        return filled

    # ------------------------------------------------------------------
    # Opening an ATPG run folder
    # ------------------------------------------------------------------
    def on_open_run_folder(self) -> None:
        start = self._run_folder or os.path.dirname(self.netlist_picker.path())
        path = QFileDialog.getExistingDirectory(
            self, "Open ATPG run folder", start)
        if path:
            self.open_run_folder(path)

    def open_run_folder(self, folder: str, mode: str = "") -> None:
        """Fill the inputs and the Visualizer tab from an ATPG run.

        *folder* is the run's workarea or any folder of the run; *mode* picks
        one of its ATPG modes, else the most recently written one is used.
        """
        folder = (folder or "").strip()
        if not folder:
            return
        mode = mode or ""
        self._run_request = (folder, mode)
        if self._discovery_sync:
            self._apply_run(folder, mode, discover_run(folder, mode or None))
            return
        self.notify(f"Looking for the ATPG run in {folder}\u2026")
        relay = self._run_relay

        def work() -> None:
            try:
                result = discover_run(folder, mode or None)
            except Exception:  # noqa: BLE001 - a search must never break the form
                logger.exception("Searching for an ATPG run in %s failed", folder)
                result = RunDiscovery(folder=folder)
            try:
                relay.done.emit(folder, mode, result)
            except RuntimeError:
                pass  # the window closed while searching

        threading.Thread(target=work, name="run-discovery", daemon=True).start()

    def _apply_run(self, folder: str, mode: str, result: RunDiscovery) -> List[str]:
        """Put a run's inputs in the boxes; returns what was filled."""
        if (folder, mode) != self._run_request:
            return []
        if not result.mode:
            if getattr(self, "toast", None) is not None:
                self.notify(
                    f"No ATPG run was found in {folder}. Pick the run's "
                    "workarea, its run folder, or the ATPG mode folder that "
                    "holds the fault lists.", "warn", msec=10000)
            return []
        self._run_folder = folder
        self._run_modes = list(result.modes)
        self._run_mode = result.mode
        self.run_mode_btn.setVisible(len(self._run_modes) > 1)
        self._set_inputs_collapsed(False)
        filled: List[str] = []
        missing: List[str] = []
        if result.netlist is not None:
            # The run names its own inputs; the netlist-first search stays out.
            self._discovered_for = result.netlist.path
            self._inputs_netlist = result.netlist.path
        reports = result.constraint_reports
        applied_note = ""
        if reports:
            phases = {r.phase for r in reports if r.phase}
            applied_note = (
                f"The constraints Tessent applied are read from {len(reports)} "
                f"report(s) in {os.path.dirname(reports[0].path)}"
                + (f" ({len(phases)} ATPG phases)" if phases else "") + ".")
        for label, picker, choice, offer in (
                ("netlist", self.netlist_picker, result.netlist, False),
                ("fault list", self.faults_picker, result.faults, True),
                ("constraints", self.constraints_picker, result.constraints,
                 False)):
            extra = applied_note if label == "constraints" else ""
            if choice is None:
                # Whatever was there belongs to another run.
                picker.set_auto("", extra, [])
                if not extra:
                    missing.append(label)
                continue
            if extra:
                extra = " " + extra + " This file says which of them it set."
            picker.set_auto(choice.path, choice.note + extra,
                            choice.alternatives if offer else [])
            filled.append(label)
        self.visualizer_panel.set_run_folder(result.mode)
        name = os.path.basename(result.mode)
        message = f"Run opened (ATPG mode {name}): "
        message += ("filled the " + ", ".join(filled) if filled
                    else "none of its inputs were found")
        if missing:
            message += "; no " + " or ".join(missing) + " was found there"
        message += ". The Tessent Visualizer tab is set to this run."
        if len(self._run_modes) > 1:
            message += (f" It holds {len(self._run_modes)} ATPG modes \u2014 "
                        "'ATPG mode \u25be' opens another.")
        if "netlist" in filled and "fault list" in filled:
            message += "  Press \u25b6 Analyze (Ctrl+R)."
        if getattr(self, "toast", None) is not None:
            self.notify(message, "warn" if "netlist" in missing
                        or "fault list" in missing else "ok", msec=10000)
        return filled

    def run_mode_menu_model(self) -> List[tuple]:
        """``(label, mode folder)`` for every ATPG mode of the opened run."""
        return [(os.path.basename(mode)
                 + ("   (open)" if mode == self._run_mode else ""), mode)
                for mode in self._run_modes]

    def _fill_run_mode_menu(self) -> None:
        self.run_mode_menu.clear()
        for label, mode in self.run_mode_menu_model():
            action = self.run_mode_menu.addAction(label)
            action.setToolTip(mode)
            action.triggered.connect(
                partial(self.open_run_folder, self._run_folder, mode))

    def _restore_paths(self) -> None:
        s = self._settings
        self.autofill_check.blockSignals(True)
        self.autofill_check.setChecked(bool(getattr(s, "auto_fill_inputs", True)))
        self.autofill_check.blockSignals(False)
        # The restored fault list and constraints belong to the restored netlist.
        self._inputs_netlist = s.last_netlist or ""
        if s.last_netlist:
            self.netlist_picker.set_path(s.last_netlist)
        if s.last_faults:
            self.faults_picker.set_path(s.last_faults)
        if s.last_constraints:
            self.constraints_picker.set_path(s.last_constraints)
        if s.last_output_dir:
            self.outdir_picker.set_path(s.last_output_dir)
        self._last_tool_reports = getattr(s, "last_tool_reports", "") or ""
        if s.filter_text:
            self.filter_text.setText(s.filter_text)
        if s.class_filter:
            idx = self.class_filter.findData(s.class_filter)
            if idx >= 0:
                self.class_filter.setCurrentIndex(idx)
        if s.conf_filter:
            idx = self.conf_filter.findText(s.conf_filter)
            if idx >= 0:
                self.conf_filter.setCurrentIndex(idx)
        if s.agent:
            self.agent_panel.import_settings(s.agent)
        if getattr(s, "visualizer", None):
            self.visualizer_panel.import_settings(s.visualizer)
        if getattr(s, "compare_runs", None):
            self.compare_panel.import_settings(s.compare_runs)
        if s.last_faults:
            self.visualizer_panel.set_analysis_faults(s.last_faults)
        if s.custom_skills_dir:
            self.custom_skills_panel.set_custom_dir(s.custom_skills_dir)
        self.autosave_check.setChecked(bool(getattr(s, "auto_save_report", True)))

    def _build_ui(self) -> None:
        central = QWidget(self)
        outer = QVBoxLayout(central)

        # Inputs: shown in full until a report exists, then folded into one
        # summary line so the results get the screen.
        self.inputs_box = QWidget()
        inputs_layout = QVBoxLayout(self.inputs_box)
        inputs_layout.setContentsMargins(0, 0, 0, 0)
        self.netlist_picker = _FilePicker("Netlist (.v / .v.gz):",
                                          check=CHECKS["netlist"])
        self.faults_picker = _FilePicker(
            "Fault list (.mtfi / .mtfi.gz / flat):", check=CHECKS["faults"])
        self.constraints_picker = _FilePicker(
            "Constraints (optional .do):", check=CHECKS["constraints"])
        self.outdir_picker = _FilePicker("Output dir:", directory=True,
                                         check=CHECKS["outdir"])
        # Tessent's own reports are collected live by the agent, or added
        # afterwards via More -> Add Tessent reports.
        self._last_tool_reports = ""
        for picker in (self.netlist_picker, self.faults_picker,
                       self.constraints_picker, self.outdir_picker):
            inputs_layout.addWidget(picker)
            if picker is self.netlist_picker:
                fill_row = QHBoxLayout()
                fill_row.addSpacing(236)
                self.autofill_check = QCheckBox(
                    "Fill the fault list and constraints from a new netlist")
                self.autofill_check.setChecked(True)
                self.autofill_check.setToolTip(
                    "When you enter a netlist for another design, look in its "
                    "ATPG run folder and replace the Fault list and Constraints "
                    "paths with the ones found there. Off: only empty boxes "
                    "are ever filled in.")
                self.autofill_check.toggled.connect(self._on_autofill_toggled)
                fill_row.addWidget(self.autofill_check)
                fill_row.addStretch(1)
                inputs_layout.addLayout(fill_row)
            if picker is self.faults_picker:
                model_row = QHBoxLayout()
                model_row.addSpacing(236)
                model_row.addWidget(QLabel("Fault model:"))
                self.fault_model_combo = QComboBox()
                for label, value in model_choices():
                    self.fault_model_combo.addItem(label, value)
                self.fault_model_combo.setToolTip(
                    "Stuck-at or transition (at-speed). Auto-detect reads the "
                    "fault list header, then the run's dofiles, then the file "
                    "names; stuck-at when nothing says otherwise.")
                self.fault_model_combo.currentIndexChanged.connect(
                    lambda *_: self._update_fault_model_note())
                model_row.addWidget(self.fault_model_combo)
                self.fault_model_note = QLabel("")
                self.fault_model_note.setStyleSheet("color: #555;")
                model_row.addWidget(self.fault_model_note, 1)
                inputs_layout.addLayout(model_row)
        #: The netlist the fault list and constraints boxes currently belong to.
        self._inputs_netlist = ""
        self._discovered_for = ""
        #: Tests run the search inline instead of on a thread.
        self._discovery_sync = False
        self._discovery_relay = _DiscoveryRelay(self)
        self._discovery_relay.done.connect(self._apply_discovery)
        self.netlist_picker.checked.connect(self._on_netlist_checked)
        self.outdir_picker.checked.connect(self._remember_outdir)
        self.faults_picker.checked.connect(
            lambda *_: self._update_fault_model_note())
        #: The run folder last opened, its ATPG modes and the one shown.
        self._run_folder = ""
        self._run_modes: List[str] = []
        self._run_mode = ""
        self._run_request: tuple = ("", "")
        self._run_relay = _RunRelay(self)
        self._run_relay.done.connect(self._apply_run)

        toggle_row = QHBoxLayout()
        self.run_folder_btn = QPushButton("Open run folder\u2026")
        self.run_folder_btn.setToolTip(
            "Pick an ATPG run: its workarea, its run folder or one ATPG mode "
            "folder. The netlist, fault list and constraints above and the "
            "Tessent Visualizer tab are filled in from it.")
        self.run_folder_btn.clicked.connect(self.on_open_run_folder)
        toggle_row.addWidget(self.run_folder_btn)
        self.run_mode_btn = QToolButton()
        self.run_mode_btn.setText("ATPG mode \u25be")
        self.run_mode_btn.setToolTip(
            "The run you opened holds several ATPG modes; open another one.")
        self.run_mode_btn.setPopupMode(QToolButton.InstantPopup)
        self.run_mode_menu = QMenu(self.run_mode_btn)
        self.run_mode_menu.aboutToShow.connect(self._fill_run_mode_menu)
        self.run_mode_btn.setMenu(self.run_mode_menu)
        self.run_mode_btn.hide()
        toggle_row.addWidget(self.run_mode_btn)
        self.recent_btn = QToolButton()
        self.recent_btn.setText("Recent ▾")
        self.recent_btn.setToolTip(
            "Re-fill all the inputs from a design you analysed before.")
        self.recent_btn.setPopupMode(QToolButton.InstantPopup)
        self.recent_menu = QMenu(self.recent_btn)
        self.recent_btn.setMenu(self.recent_menu)
        toggle_row.addWidget(self.recent_btn)
        self.partitions_toggle = QPushButton("+ Analyze several partitions…")
        self.partitions_toggle.setFlat(True)
        self.partitions_toggle.setCheckable(True)
        self.partitions_toggle.setStyleSheet("color: #0b5394; text-align: left;")
        self.partitions_toggle.setToolTip(
            "Show the partition queue, to analyze several netlist / fault-list "
            "sets in one run. Not needed for a single design.")
        self.partitions_toggle.toggled.connect(self._set_partitions_visible)
        toggle_row.addWidget(self.partitions_toggle)
        toggle_row.addWidget(self._help_button(
            "inputs", "What each input box expects, and how they are checked"))
        toggle_row.addStretch(1)
        inputs_layout.addLayout(toggle_row)

        # --- Partition queue (analyze several partitions together) ---
        self.partition_box = QWidget()
        part_bar = QHBoxLayout(self.partition_box)
        part_bar.setContentsMargins(0, 0, 0, 0)
        part_bar.addWidget(QLabel("Partitions:"))
        self.partition_list = QListWidget()
        self.partition_list.setMaximumHeight(78)
        self.partition_list.setToolTip(
            "Partitions queued for analysis. Set the netlist / fault list / "
            "constraints above, click 'Add Partition', then repeat for each "
            "partition. 'Analyze' runs them all; leave empty to analyze the "
            "single file set above.")
        part_bar.addWidget(self.partition_list, 1)
        part_btns = QVBoxLayout()
        self.add_partition_btn = QPushButton("Add Partition")
        self.add_partition_btn.setToolTip(
            "Queue the current netlist / fault list / constraints as a named "
            "partition.")
        self.add_partition_btn.clicked.connect(self.on_add_partition)
        self.remove_partition_btn = QPushButton("Remove")
        self.remove_partition_btn.setToolTip(
            "Remove the selected partition from the queue.")
        self.remove_partition_btn.clicked.connect(self.on_remove_partition)
        self.clear_partitions_btn = QPushButton("Clear Queue")
        self.clear_partitions_btn.clicked.connect(self.on_clear_partitions)
        for b in (self.add_partition_btn, self.remove_partition_btn,
                  self.clear_partitions_btn):
            part_btns.addWidget(b)
        part_btns.addStretch(1)
        part_bar.addLayout(part_btns)
        self.partition_box.setVisible(False)
        inputs_layout.addWidget(self.partition_box)
        outer.addWidget(self.inputs_box)

        # The one-line stand-in for the inputs once a report is shown.
        self.inputs_summary = QWidget()
        summary_row = QHBoxLayout(self.inputs_summary)
        summary_row.setContentsMargins(0, 0, 0, 0)
        self.inputs_summary_label = QLabel("")
        self.inputs_summary_label.setStyleSheet("color: #333;")
        self.inputs_summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        summary_row.addWidget(self.inputs_summary_label, 1)
        self.change_inputs_btn = QPushButton("Change inputs \u25be")
        self.change_inputs_btn.setToolTip(
            "Show the input files again, to pick different ones and re-run "
            "Analyze.")
        self.change_inputs_btn.clicked.connect(self._toggle_inputs)
        summary_row.addWidget(self.change_inputs_btn)
        self.inputs_summary.setVisible(False)
        outer.addWidget(self.inputs_summary)
        self._inputs_expanded = False

        btn_row = QHBoxLayout()
        self.analyze_btn = QPushButton("\u25b6  Analyze")
        self.analyze_btn.setToolTip(
            "Parse the inputs above and build the report. Start here.")
        self.analyze_btn.setStyleSheet(
            "QPushButton { background: #0b5394; color: white; font-weight: bold;"
            " padding: 5px 18px; border-radius: 4px; }"
            "QPushButton:disabled { background: #9fb6cc; }")
        self.analyze_btn.clicked.connect(self.on_analyze)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.on_cancel)
        self.cancel_btn.setEnabled(False)
        self.save_report_btn = QPushButton("Save Report")
        self.save_report_btn.setToolTip(
            "Save the full analysis to a JSON file you can reload later "
            "without re-running Analyze. The per-category fault files are "
            "written into a folder beside it, so the whole session can be "
            "handed to someone else.")
        self.save_report_btn.clicked.connect(self.on_save_report)
        self.load_report_btn = QPushButton("Load Report")
        self.load_report_btn.setToolTip(
            "Load a previously saved report and work on it (tables + Agent Smith) "
            "without re-analyzing.")
        self.load_report_btn.clicked.connect(self.on_load_report)

        self.export_btn = QToolButton()
        self.export_btn.setText("Export \u25be")
        self.export_btn.setToolTip(
            "Write the executive summary, the Markdown report or the CSV table.")
        self.export_btn.setPopupMode(QToolButton.InstantPopup)
        export_menu = QMenu(self.export_btn)
        self.exec_html_action = export_menu.addAction(
            "Executive summary (HTML)…")
        self.exec_html_action.triggered.connect(self.on_export_executive_html)
        self.md_action = export_menu.addAction("Markdown report…")
        self.md_action.triggered.connect(self.on_export_md)
        self.csv_action = export_menu.addAction("CSV table…")
        self.csv_action.triggered.connect(self.on_export_csv)
        self.export_btn.setMenu(export_menu)

        self.more_btn = QToolButton()
        self.more_btn.setText("More \u25be")
        self.more_btn.setToolTip(
            "Compare with a previous report, waive faults, or clear the "
            "results.")
        self.more_btn.setPopupMode(QToolButton.InstantPopup)
        more_menu = QMenu(self.more_btn)
        self.compare_action = more_menu.addAction("Compare with a previous report…")
        self.compare_action.setToolTip(
            "Compare the current analysis (as run B) with a saved report (as "
            "run A) on the Compare Runs tab: why coverage moved and how to "
            "close the gap.")
        self.compare_action.triggered.connect(self.on_compare_report)
        self.compare_runs_action = more_menu.addAction("Compare two runs…")
        self.compare_runs_action.setToolTip(
            "Open the Compare Runs tab to compare any two runs: files, saved "
            "reports or the current analysis.")
        self.compare_runs_action.triggered.connect(
            lambda *_: self._switch_to_tab("Compare Runs"))
        self.edit_action = more_menu.addAction("Edit report (waive faults)…")
        self.edit_action.setToolTip(
            "Waive whole classes (AU/UO/UC), specific subtypes (e.g. "
            "AU.NOFAULTS), or individual faults; coverage recomputes and the "
            "layout is unchanged. Reversible and saved with the report.")
        self.edit_action.triggered.connect(self.on_edit_report)
        self.tool_reports_action = more_menu.addAction(
            "Add Tessent reports to these results…")
        self.tool_reports_action.setToolTip(
            "Read report_statistics / analyze_fault output now and compare it "
            "with the current results; measured verdicts replace estimates.")
        self.tool_reports_action.triggered.connect(self.on_add_tool_reports)
        more_menu.addSeparator()
        self.clear_action = more_menu.addAction("Clear results")
        self.clear_action.triggered.connect(self.on_clear)
        more_menu.setToolTipsVisible(True)
        self.more_btn.setMenu(more_menu)

        for b in (self.analyze_btn, self.cancel_btn, self.load_report_btn,
                  self.save_report_btn, self.export_btn, self.more_btn):
            btn_row.addWidget(b)
        self.autosave_check = QCheckBox("Auto-save report")
        self.autosave_check.setChecked(True)
        self.autosave_check.setToolTip(
            "After Analyze, automatically save the JSON report into the Output "
            "dir (on by default; you are asked for the folder if it is empty). "
            "You'll be asked for a name first (default derived from the "
            "netlist, e.g. my_design.v.gz \u2192 my_design_atpg_report).")
        self.autosave_check.toggled.connect(self._save_settings)
        btn_row.addWidget(self.autosave_check)
        btn_row.addWidget(self._help_button(
            "actions", "What each of these buttons does"))
        btn_row.addStretch(1)
        outer.addLayout(btn_row)
        self._set_export_enabled(False)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        outer.addWidget(self.progress)

        # --- Active-partition selector (shown after a multi-partition run) ---
        sel_row = QHBoxLayout()
        self.partition_selector_label = QLabel("Active partition:")
        self.partition_selector = QComboBox()
        self.partition_selector.setToolTip(
            "Switch the partition shown in every tab below (Summary, table, "
            "Agent Smith, Edit Report). Each partition keeps its own report and "
            "edits.")
        self.partition_selector.currentIndexChanged.connect(
            self._on_partition_selected)
        sel_row.addWidget(self.partition_selector_label)
        sel_row.addWidget(self.partition_selector, 1)
        sel_row.addStretch(1)
        self.partition_selector_label.setVisible(False)
        self.partition_selector.setVisible(False)
        outer.addLayout(sel_row)

        self.tabs = QTabWidget()
        self.tour_bar = _TourBar(self)
        outer.addWidget(self.tour_bar)
        self.update_bar = _UpdateBar(self)
        outer.addWidget(self.update_bar)
        self.find_bar = FindBar()
        outer.addWidget(self.find_bar)
        tab_help = self._help_button(
            "", "Open the User Guide at the section for this tab (F1 opens "
                "it from the top)", slot=self.show_help_for_current_tab)
        corner = QWidget()
        corner_row = QHBoxLayout(corner)
        # Top-aligned so the badge clears the tab bar's bottom border.
        corner_row.setContentsMargins(0, 2, 6, 0)
        corner_row.addWidget(tab_help, 0, Qt.AlignTop)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)
        self._summary_tab = self._build_summary_tab()
        self.tabs.addTab(self._summary_tab, "Summary")
        self.triage_panel = TriagePanel()
        self.triage_panel.empty_action_requested.connect(self._on_empty_action)
        self.triage_panel.fault_referenced.connect(self._focus_fault_in_table)
        self.triage_panel.export_categories_requested.connect(
            self.on_export_category_faults)
        self.tabs.addTab(self.triage_panel, "Triage && Fix Plan")
        self._table_tab = self._build_table_tab()
        self.tabs.addTab(self._table_tab, "Coverage Loss Table")
        self.compare_panel = ComparePanel()
        self.compare_panel.set_current_provider(self._current_for_compare)
        self.compare_panel.set_answer_provider(self._comparison_answer)
        self.compare_panel.config_changed.connect(self._save_settings)
        self.compare_panel.status_message.connect(
            lambda msg: self.statusBar().showMessage(msg))
        self.compare_panel.explain_requested.connect(self.explain_comparison)
        compare_scroll = QScrollArea()
        compare_scroll.setWidgetResizable(True)
        compare_scroll.setFrameShape(QFrame.NoFrame)
        compare_scroll.setWidget(self.compare_panel)
        self.tabs.addTab(compare_scroll, "Compare Runs")
        # The "Repeated Patterns" tab is intentionally not shown; the backing
        # widget is still built so the populate/reset logic keeps working.
        self._build_patterns_tab()
        self._logs_tab = self._build_logs_tab()
        self.tabs.addTab(self._logs_tab, "Logs / Warnings")

        self.skills_panel = SkillsPanel(self._skill_manager)
        self.skills_panel.settings_changed.connect(self._save_settings)
        self.tabs.addTab(self.skills_panel, "Skills")

        self.custom_skills_panel = CustomSkillsPanel(self._skill_manager)
        self.custom_skills_panel.skills_loaded.connect(self._on_custom_skills_loaded)
        self.tabs.addTab(self.custom_skills_panel, "Custom Skills")

        self.agent_panel = AgentPanel()
        self.agent_panel.config_changed.connect(self._save_settings)
        self.agent_panel.fault_referenced.connect(self._focus_fault_in_table)
        self.agent_panel.findings_changed.connect(self._on_agent_findings)
        self.agent_panel.fix_plan_changed.connect(self._on_agent_fix_edits)
        self.agent_panel.tool_evidence_collected.connect(
            self._on_agent_tool_evidence)
        self.agent_panel.signal_inspect_requested.connect(
            self._show_signal_in_visualizer)
        # The agent panel is tall. Placed directly in the tab widget its
        # minimum size propagates to the whole window, which then cannot be
        # shrunk and barely changes when maximised. A scroll area decouples
        # the two, exactly as the Skills tab already does.
        agent_scroll = QScrollArea()
        agent_scroll.setWidgetResizable(True)
        agent_scroll.setFrameShape(QFrame.NoFrame)
        agent_scroll.setWidget(self.agent_panel)
        self._agent_tab = agent_scroll
        self.tabs.addTab(agent_scroll, "Agent Smith")

        self.visualizer_panel = VisualizerPanel()
        self.visualizer_panel.config_changed.connect(self._save_settings)
        self.visualizer_panel.status_message.connect(
            lambda msg: self.statusBar().showMessage(msg))
        # Tall form; scrolled for the same reason as the agent panel.
        vis_scroll = QScrollArea()
        vis_scroll.setWidgetResizable(True)
        vis_scroll.setFrameShape(QFrame.NoFrame)
        vis_scroll.setWidget(self.visualizer_panel)
        self.tabs.addTab(vis_scroll, "Tessent Visualizer")
        self.visualizer_panel.set_analysis_faults(self.faults_picker.path())
        self.faults_picker.edit.textChanged.connect(
            self.visualizer_panel.set_analysis_faults)
        self.triage_panel.signal_inspect_requested.connect(
            self._show_signal_in_visualizer)
        self.compare_panel.signal_inspect_requested.connect(
            self._show_signal_in_visualizer)
        self.agent_panel.set_tessent_provider(self.visualizer_panel.agent_target)
        self.agent_panel.set_tessent_targets_provider(self.tessent_sessions)
        self.agent_panel.baseline_evidence_collected.connect(
            self._on_baseline_evidence)
        self.compare_panel.set_tessent_status_provider(self._tessent_state_for)
        self.compare_panel.set_memory_check(
            lambda paths: self.confirm_memory(
                [machine.estimate_analysis(f, n) for f, n in paths]))
        self.compare_panel.open_tessent_requested.connect(
            self.open_compare_sessions)
        self._staged_launch: Optional[dict] = None
        self._staged_timer = QTimer(self)
        self._staged_timer.setInterval(self.STAGGER_POLL_MS)
        self._staged_timer.timeout.connect(self._poll_staged_launch)
        self.agent_panel.open_visualizer_requested.connect(
            lambda: self.tabs.setCurrentWidget(vis_scroll))
        self.visualizer_panel.status_message.connect(
            lambda *_: self.agent_panel.refresh_readiness())
        self.tabs.currentChanged.connect(
            lambda *_: self.agent_panel.refresh_readiness())
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.triage_panel.tabs.currentChanged.connect(
            self._on_triage_tab_changed)
        self.agent_panel.run_completed.connect(
            lambda: self._gs_mark("agent"))
        self.agent_panel.auto_auth_finished.connect(self._on_auto_auth)
        self.agent_panel.reopen_in_cthai_requested.connect(
            self.on_reopen_in_cthai)
        self.agent_panel.back_to_compare_requested.connect(
            lambda: self._switch_to_tab("Compare Runs"))
        self.agent_panel.idle_warning.connect(self._on_agent_idle)
        self.visualizer_panel.launched.connect(
            lambda: self._gs_mark("visualizer"))
        self._advanced_tabs = [self._logs_tab, self.skills_panel,
                               self.custom_skills_panel]
        self._set_advanced_tabs_visible(
            bool(getattr(self._settings, "show_advanced_tabs", False)))

        outer.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Ready — load files and click Analyze.")

    def _build_summary_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)

        bar = QHBoxLayout()
        self.demo_btn = QPushButton("Try the demo data")
        self.demo_btn.setToolTip(
            "Fill in the bundled example design (netlist, fault list and "
            "constraints) and analyze it, to explore the tool before using "
            "your own files.")
        self.demo_btn.clicked.connect(self.on_try_demo)
        self.demo_btn.setVisible(_demo_inputs() is not None)
        bar.addWidget(self.demo_btn)
        bar.addSpacing(12)
        # Executive view first; the full technical report renders on demand.
        self.summary_mode_exec = QToolButton()
        self.summary_mode_exec.setText("Executive summary")
        self.summary_mode_exec.setCheckable(True)
        self.summary_mode_exec.setChecked(True)
        self.summary_mode_exec.setToolTip(
            "The one-page view: headline coverage numbers, what is losing "
            "coverage in plain words, where it sits and the first actions.")
        self.summary_mode_full = QToolButton()
        self.summary_mode_full.setText("Full technical report")
        self.summary_mode_full.setCheckable(True)
        self.summary_mode_full.setToolTip(
            "The complete evidence-level report Agent Smith works from.")
        self._summary_modes = QButtonGroup(self)
        self._summary_modes.setExclusive(True)
        self._summary_modes.addButton(self.summary_mode_exec)
        self._summary_modes.addButton(self.summary_mode_full)
        self.summary_mode_exec.clicked.connect(
            lambda: self._set_summary_mode("exec"))
        self.summary_mode_full.clicked.connect(
            lambda: self._set_summary_mode("full"))
        self.summary_mode_exec.setEnabled(False)
        self.summary_mode_full.setEnabled(False)
        bar.addWidget(self.summary_mode_exec)
        bar.addWidget(self.summary_mode_full)
        bar.addStretch(1)
        self.open_browser_btn = QToolButton()
        self.open_browser_btn.setText("Open Report in Browser")
        self.open_browser_btn.setToolTip(
            "Open the report shown above in your web browser; use \u25be to "
            "pick the full technical report or the executive summary")
        self.open_browser_btn.setPopupMode(QToolButton.MenuButtonPopup)
        self.open_browser_btn.clicked.connect(
            lambda: self.on_open_report_in_browser())
        browser_menu = QMenu(self.open_browser_btn)
        self.browser_full_action = browser_menu.addAction(
            "Full technical report")
        self.browser_full_action.triggered.connect(
            lambda: self.on_open_report_in_browser("full"))
        self.browser_exec_action = browser_menu.addAction("Executive summary")
        self.browser_exec_action.triggered.connect(
            lambda: self.on_open_report_in_browser("exec"))
        self.open_browser_btn.setMenu(browser_menu)
        self.open_browser_btn.setEnabled(False)
        bar.addWidget(self.open_browser_btn)
        layout.addLayout(bar)

        self.getting_started = GettingStarted()
        self.getting_started.action_requested.connect(self._on_gs_action)
        self.getting_started.hide_requested.connect(
            lambda: self.set_checklist_visible(False))
        layout.addWidget(self.getting_started)

        # At-a-glance results above the full report.
        self.dashboard = QLabel("")
        self.dashboard.setWordWrap(True)
        self.dashboard.setTextFormat(Qt.RichText)
        self.dashboard.setOpenExternalLinks(False)
        self.dashboard.linkActivated.connect(self._on_dashboard_link)
        self.dashboard.setStyleSheet(
            "QLabel { background: #f4f8fc; border: 1px solid #d0e2f2;"
            " border-radius: 6px; padding: 10px; }")
        self.dashboard.setVisible(False)
        layout.addWidget(self.dashboard)

        self.summary_view = QTextBrowser()
        self.summary_view.setOpenExternalLinks(False)
        self.summary_view.setOpenLinks(False)
        self.summary_view.anchorClicked.connect(self._on_summary_link)
        layout.addWidget(self.summary_view, 1)
        self._set_summary_html(_WELCOME_HTML)
        return widget

    def _set_summary_html(self, html: str) -> None:
        theme.set_html(self.summary_view, html)

    def _clear_summary(self) -> None:
        self.dashboard.setVisible(False)
        self._executive = None
        self._exec_html = None
        self.summary_mode = "exec"
        self.summary_mode_exec.setChecked(True)
        self.summary_mode_exec.setEnabled(False)
        self.summary_mode_full.setEnabled(False)
        self._set_summary_html(_WELCOME_HTML)

    # -- Executive summary / full report switching -------------------------
    def _on_summary_link(self, url: QUrl) -> None:
        href = url.toString()
        if href == "mode:full":
            self._set_summary_mode("full")
        elif href == "mode:exec":
            self._set_summary_mode("exec")
        elif href.startswith(("cat:", "tab:")) or href == "browser":
            self._on_dashboard_link(href)
        elif href.startswith("#"):
            self.summary_view.scrollToAnchor(href[1:])
        else:
            QDesktopServices.openUrl(url)

    def _render_executive(self, summary) -> None:
        """Show *summary* (preliminary or final) in the executive view."""
        self._executive = summary
        design = self._design_label() or None
        self._exec_html = build_executive_html(summary, design_name=design)
        self.summary_mode_exec.setEnabled(True)
        if self.summary_mode == "exec":
            self._set_summary_html(self._exec_html)

    def _design_label(self) -> str:
        netlist = self.netlist_picker.path()
        if netlist:
            return _design_name(netlist) or ""
        sources = getattr(self._report, "sources", None) or {}
        return str(sources.get("design") or "")

    def _on_preview_ready(self, summary) -> None:
        """The fault-list-only digest, seconds into the run."""
        if self._worker is None:
            return
        self.summary_mode = "exec"
        self.summary_mode_exec.setChecked(True)
        self.summary_mode_full.setEnabled(False)
        self.dashboard.setVisible(False)
        self._render_executive(summary)
        self.statusBar().showMessage(
            "Quick look ready in the Summary tab — the netlist analysis "
            "continues in the background.")

    def _ensure_full_report_html(self) -> Optional[str]:
        """Render the full technical report on first use and cache it."""
        if self._report_html is None and self._report is not None:
            try:
                self._report_html = self._build_report_html(self._report)
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Failed to build HTML report: %s", exc)
                self._report_html = (
                    f"<body><h2>Report generation failed</h2>"
                    f"<pre>{html_mod.escape(str(exc))}</pre></body>")
        return self._report_html

    def _set_summary_mode(self, mode: str) -> None:
        self.summary_mode = "full" if mode == "full" else "exec"
        if self.summary_mode == "full":
            self.summary_mode_full.setChecked(True)
            html = self._ensure_full_report_html()
            if html is not None:
                self._set_summary_html(html)
            self.dashboard.setVisible(self._report is not None)
        else:
            self.summary_mode_exec.setChecked(True)
            if self._exec_html is not None:
                self._set_summary_html(self._exec_html)
            self.dashboard.setVisible(False)

    def on_export_executive_html(self) -> None:
        if not self._report:
            return
        summary = self._executive_for_export()
        path, _ = QFileDialog.getSaveFileName(
            self, "Save executive summary",
            self._default_path("atpg_executive_summary.html"), "HTML (*.html)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(build_executive_html(
                    summary, design_name=self._design_label() or None,
                    links=False))
        except OSError as exc:
            self._error(f"Could not write the executive summary:\n{exc}")
            return
        self._adopt_outdir(os.path.dirname(path))
        self.statusBar().showMessage(f"Executive summary saved: {path}")


    def _build_table_tab(self) -> QWidget:
        widget = QWidget()
        outer = QVBoxLayout(widget)
        outer.setContentsMargins(0, 0, 0, 0)
        self.table_empty = EmptyState(
            "No faults to show yet",
            "Every coverage-loss fault is listed here, one row each, with its "
            "mapping, connectivity and the root cause this tool derived.")
        self.table_empty.action_requested.connect(self._on_empty_action)
        outer.addWidget(self.table_empty, 1)
        self.table_content = QWidget()
        outer.addWidget(self.table_content, 1)
        self.table_content.setVisible(False)
        layout = QVBoxLayout(self.table_content)
        filt = QHBoxLayout()
        filt.addWidget(QLabel("Filter:"))
        self.filter_text = QLineEdit()
        self.filter_text.setPlaceholderText("substring on object/instance/root-cause…")
        self.filter_text.textChanged.connect(self._apply_filter)
        filt.addWidget(self.filter_text, 1)
        filt.addWidget(QLabel("Class:"))
        self.class_filter = QComboBox()
        for text, code in _CLASS_FILTER_ITEMS:
            self.class_filter.addItem(text, code)
        self.class_filter.currentTextChanged.connect(self._apply_filter)
        filt.addWidget(self.class_filter)
        filt.addWidget(QLabel("Confidence:"))
        self.conf_filter = QComboBox()
        self.conf_filter.addItems(["all", "high", "medium", "low", "unresolved"])
        self.conf_filter.currentTextChanged.connect(self._apply_filter)
        filt.addWidget(self.conf_filter)
        export_filtered_btn = QPushButton("Export Filtered CSV")
        export_filtered_btn.clicked.connect(self.on_export_filtered_csv)
        filt.addWidget(export_filtered_btn)
        layout.addLayout(filt)

        splitter = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, len(_TABLE_HEADERS))
        self.table.setHorizontalHeaderLabels(_TABLE_HEADERS)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        # The end of a hierarchy path is the part that identifies the site.
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setColumnWidth(0, 360)
        root_col = _TABLE_HEADERS.index("Root Cause")
        self.table.setColumnWidth(root_col, 260)
        self.table.setColumnWidth(_TABLE_HEADERS.index("Mapping confidence"), 150)
        # The verdict is what people come for: show it beside the class
        # instead of 10 columns to the right (logical indices are unchanged).
        self.table.horizontalHeader().moveSection(root_col, 2)
        for col, tip in enumerate(_TABLE_HEADER_TIPS):
            self.table.horizontalHeaderItem(col).setToolTip(tip)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        splitter.addWidget(self.table)
        self.details = DetailsPanel()
        splitter.addWidget(self.details)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 3)
        layout.addWidget(splitter, 1)
        return widget

    def _build_patterns_tab(self) -> QWidget:
        self.patterns_table = QTableWidget(0, 4)
        self.patterns_table.setHorizontalHeaderLabels(
            ["Kind", "Key", "Count", "Sample faults"])
        self.patterns_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.patterns_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        return self.patterns_table

    def _build_logs_tab(self) -> QWidget:
        self.logs_view = QPlainTextEdit()
        self.logs_view.setReadOnly(True)
        return self.logs_view

    def _help_button(self, anchor: str, tip: str, slot=None) -> QToolButton:
        """A small round "?" badge that opens the User Guide at *anchor*."""
        btn = QToolButton()
        btn.setText("?")
        btn.setFixedSize(20, 20)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAccessibleName("Help")
        theme.set_css(btn,
            "QToolButton { border: 1px solid #0b5394; border-radius: 10px;"
            " color: #0b5394; font-weight: bold; padding: 0; }"
            "QToolButton:hover { background: #e8f1fb; }"
            "QToolButton:pressed { background: #cfe2f3; }")
        btn.setToolTip(f"Help: {tip}")
        btn.setProperty("help_anchor", anchor)
        btn.clicked.connect(slot or partial(self.show_help, anchor))
        return btn

    def show_help_for_current_tab(self) -> None:
        title = self.tabs.tabText(self.tabs.currentIndex()).replace("&&", "&")
        self.show_help(_TAB_HELP.get(title, ""))

    def show_help(self, anchor: str = "") -> None:
        """Open the user guide in a scrollable dialog, at *anchor* if given."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Help — User Guide")
        dlg.resize(860, 760)
        v = QVBoxLayout(dlg)
        view = QTextBrowser()
        view.setOpenExternalLinks(True)
        theme.set_html(view, _HELP_HTML)
        view.moveCursor(QTextCursor.Start)
        v.addWidget(view, 1)
        if anchor:
            QTimer.singleShot(0, lambda: view.scrollToAnchor(anchor))
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dlg.reject)
        buttons.accepted.connect(dlg.accept)
        v.addWidget(buttons)
        dlg.exec()

    def _action(self, text: str, slot, shortcut_id: str = "",
                menu: Optional[QMenu] = None, extra_keys=()) -> QAction:
        """A window-wide action; keys come from :mod:`shortcuts`."""
        act = QAction(text, self)
        if shortcut_id:
            seqs = [QKeySequence(shortcuts.keys(shortcut_id))]
            seqs += [QKeySequence(k) for k in extra_keys]
            act.setShortcuts(seqs)
            act.setShortcutContext(Qt.WindowShortcut)
        act.triggered.connect(slot)
        if menu is not None:
            menu.addAction(act)
        else:
            self.addAction(act)
        return act

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        self.analyze_action = self._action(
            "Analyze", self.on_analyze, "analyze", file_menu)
        self.cancel_action = self._action(
            "Cancel Analysis", self.on_cancel, "cancel", file_menu)
        self.cancel_action.setEnabled(False)
        file_menu.addSeparator()
        self._action("Open Run Folder\u2026", self.on_open_run_folder,
                     "open_run", file_menu)
        self._action("Load Report…", self.on_load_report, "load_report",
                     file_menu)
        self.save_report_action = self._action(
            "Save Report…", self.on_save_report, "save_report", file_menu)
        self.file_recent_menu = file_menu.addMenu("Recent Analyses")
        file_menu.addSeparator()
        self.md_action.setText("Export Markdown Report…")
        self.md_action.setShortcut(QKeySequence(shortcuts.keys("export_md")))
        file_menu.addAction(self.md_action)
        self.csv_action.setText("Export CSV…")
        self.csv_action.setShortcut(QKeySequence(shortcuts.keys("export_csv")))
        file_menu.addAction(self.csv_action)
        file_menu.addSeparator()
        self._action("Quit", self.close, "quit", file_menu)

        edit_menu = self.menuBar().addMenu("&Edit")
        self.undo_action = self._action(
            "Undo Last Waiver", self.undo_exclusion, "undo", edit_menu)
        self.undo_action.setEnabled(False)
        edit_menu.addSeparator()
        self._action("Find…", self.on_find, "find", edit_menu)
        self.palette_action = self._action(
            "Command Palette…", self.open_command_palette, "palette",
            edit_menu)
        edit_menu.addSeparator()
        edit_menu.addAction(self.edit_action)
        edit_menu.addAction(self.compare_action)
        edit_menu.addAction(self.compare_runs_action)
        edit_menu.addAction(self.tool_reports_action)
        edit_menu.addAction(self.clear_action)
        edit_menu.addSeparator()
        self._action("Preferences…", self.on_preferences, "preferences",
                     edit_menu)

        skills_menu = self.menuBar().addMenu("&Skills")
        enable_all = QAction("Enable All Skills", self)
        enable_all.triggered.connect(self._on_enable_all_skills)
        skills_menu.addAction(enable_all)
        disable_all = QAction("Disable All Skills", self)
        disable_all.triggered.connect(self._on_disable_all_skills)
        skills_menu.addAction(disable_all)
        skills_menu.addSeparator()
        reset_defaults = QAction("Reset Skill Defaults", self)
        reset_defaults.triggered.connect(self._on_reset_skill_defaults)
        skills_menu.addAction(reset_defaults)

        self._build_view_menu()

        help_menu = self.menuBar().addMenu("&Help")
        self._action("User Guide…", self.show_help, "help", help_menu)
        self._action("Keyboard Shortcuts…",
                     partial(self.show_help, "shortcuts"), menu=help_menu)
        self._action("Getting Started Checklist",
                     lambda: self.set_checklist_visible(True), menu=help_menu)
        demo = self._action("Try the Demo Data", self.on_try_demo,
                            menu=help_menu)
        demo.setEnabled(_demo_inputs() is not None)
        self._action("Show the Guided Tour", self.start_tour, menu=help_menu)
        help_menu.addSeparator()
        self.check_updates_action = self._action(
            "Check for Updates…", lambda *_: self.check_for_updates(True),
            menu=help_menu)
        self._action("Machine Check…", self.show_machine_dialog,
                     menu=help_menu)
        self._action("Reopen on a Heavier Machine…", self.open_reopen_dialog,
                     menu=help_menu)

    def _build_view_menu(self) -> None:
        """Tabs, theme, text size and window-sizing actions.

        Some remote X sessions have a window manager whose maximise button
        does nothing. The sizing actions drive the window directly through
        Qt, so they work regardless.
        """
        view_menu = self.menuBar().addMenu("&View")

        goto = view_menu.addMenu("Go to Tab")
        for n, title in enumerate(("Summary", "Triage & Fix Plan",
                                   "Coverage Loss Table", "Agent Smith",
                                   "Tessent Visualizer", "Compare Runs"),
                                  start=1):
            self._action(title.replace("&", "&&"),
                         partial(self._switch_to_tab, title), f"tab{n}", goto)

        theme_menu = view_menu.addMenu("Theme")
        self.theme_group = QActionGroup(self)
        self.theme_actions = {}
        for label, name in (("Light", theme.LIGHT), ("Dark", theme.DARK)):
            act = QAction(label, self, checkable=True)
            act.setChecked(theme.current() == name)
            act.triggered.connect(partial(self.set_theme, name))
            self.theme_group.addAction(act)
            theme_menu.addAction(act)
            self.theme_actions[name] = act
        self._action("Toggle Light / Dark Theme", self.toggle_theme,
                     "toggle_theme", view_menu)
        self._action("Zoom In (larger text)", lambda: self.change_font(+1),
                     "zoom_in", view_menu, extra_keys=("Ctrl++",))
        self._action("Zoom Out (smaller text)", lambda: self.change_font(-1),
                     "zoom_out", view_menu)
        self._action("Reset Zoom", lambda: self.set_font_delta(0),
                     "zoom_reset", view_menu)
        view_menu.addSeparator()

        self.advanced_tabs_action = QAction(
            "Show Advanced Tabs (Logs, Skills, Custom Skills)", self)
        self.advanced_tabs_action.setCheckable(True)
        self.advanced_tabs_action.setChecked(
            bool(getattr(self._settings, "show_advanced_tabs", False)))
        self.advanced_tabs_action.toggled.connect(self._on_advanced_tabs_toggled)
        view_menu.addAction(self.advanced_tabs_action)
        for title in ("Logs / Warnings", "Skills", "Custom Skills"):
            act = QAction(f"Open {title}", self)
            act.triggered.connect(partial(self._switch_to_tab, title))
            view_menu.addAction(act)
        view_menu.addSeparator()
        self._action("Maximize", self.showMaximized, "maximize", view_menu)
        self.fullscreen_action = self._action(
            "Full Screen", self._toggle_full_screen, "fullscreen", view_menu)
        self.fullscreen_action.setCheckable(True)
        self._action("Restore Down", self._restore_window, "restore",
                     view_menu)

    def _toggle_full_screen(self, checked: bool) -> None:
        """Enter or leave full screen, returning to a maximised window."""
        if checked:
            self.showFullScreen()
        else:
            self.showMaximized()

    def _restore_window(self) -> None:
        """Leave full screen or maximised state and show a normal window."""
        self.fullscreen_action.setChecked(False)
        self.showNormal()

    def _on_enable_all_skills(self) -> None:
        self._skill_manager.enable_all()
        self.skills_panel.settings_pane._refresh_all()
        self._save_settings()
        self.statusBar().showMessage("All skills enabled.")

    def _on_disable_all_skills(self) -> None:
        self._skill_manager.disable_all()
        self.skills_panel.settings_pane._refresh_all()
        self._save_settings()
        self.statusBar().showMessage("All skills disabled.")

    def _on_reset_skill_defaults(self) -> None:
        self._skill_manager.reset_defaults()
        self.skills_panel.settings_pane._refresh_all()
        self._save_settings()
        self.statusBar().showMessage("Skill defaults restored.")

    def _on_custom_skills_loaded(self) -> None:
        """Rebuild the Skills tab cards when custom skills are added."""
        self.skills_panel.settings_pane.rebuild()
        self._settings.custom_skills_dir = self.custom_skills_panel.custom_dir()
        self._save_settings()
        self.statusBar().showMessage("Custom skills loaded — see the Skills tab.")

    def on_analyze(self) -> None:
        if self._queued:
            if (self.autosave_check.isChecked()
                    and not self._ensure_autosave_dir(self.netlist_picker.path())):
                return
            self._save_settings()
            if not self.confirm_memory(
                    [machine.estimate_analysis(p.inputs.faults_path,
                                               p.inputs.netlist_path)
                     for p in self._queued]):
                return
            self._start_multi_analysis(list(self._queued))
            return

        netlist = self.netlist_picker.path()
        faults = self.faults_picker.path()
        constraints = self.constraints_picker.path() or None

        problems = []
        for name, picker in (("Netlist", self.netlist_picker),
                             ("Fault list", self.faults_picker),
                             ("Constraints", self.constraints_picker)):
            result = picker.run_check()
            if result is not None and result.state == ERROR:
                problems.append(f"{name}: {result.message}")
        if problems:
            self._error("Please fix the inputs first (see the red marks next "
                        "to the file boxes):\n\n" + "\n".join(problems))
            self._set_inputs_collapsed(False)
            return
        if not netlist or not os.path.isfile(netlist):
            self._error("Please select a valid netlist file.")
            return
        if not faults or not os.path.isfile(faults):
            self._error("Please select a valid fault-list file.")
            return
        if constraints and not os.path.isfile(constraints):
            self._error("The constraint path is set but the file does not exist.")
            return
        if not constraints:
            self.notify("No constraint file selected — constraint-related "
                        "diagnoses are disabled for this run.", "warn")

        self._pending_save_path = None
        if self.autosave_check.isChecked():
            if not self._ensure_autosave_dir(netlist):
                return
            if not self._prompt_autosave_name(netlist):
                return  # user cancelled the name dialog -> cancel Analyze

        self._settings.remember_inputs({
            "netlist": netlist, "faults": faults,
            "constraints": constraints or "",
            "outdir": self.outdir_picker.path()})
        self._refresh_recent_menus()
        self._save_settings()
        if not self.confirm_memory(
                [machine.estimate_analysis(faults, netlist)]):
            return
        inputs = AnalysisInputs(netlist, faults, constraints,
                                fault_model=self.fault_model_choice())
        self._start_analysis(inputs)

    # ------------------------------------------------------------------
    # Recent inputs
    # ------------------------------------------------------------------
    def _refresh_recent_menus(self) -> None:
        menus = [self.recent_menu]
        if getattr(self, "file_recent_menu", None) is not None:
            menus.append(self.file_recent_menu)
        recent = list(self._settings.recent_inputs or [])
        for menu in menus:
            menu.clear()
            if not recent:
                act = menu.addAction("(no recent analyses yet)")
                act.setEnabled(False)
                continue
            for entry in recent:
                netlist = entry.get("netlist", "")
                faults = entry.get("faults", "")
                label = (f"{_design_name(netlist) or os.path.basename(netlist)}"
                         f"  —  {os.path.basename(faults)}")
                act = menu.addAction(label)
                act.setToolTip("\n".join(
                    p for p in (netlist, faults, entry.get("constraints", ""))
                    if p))
                act.triggered.connect(partial(self.apply_recent, dict(entry)))
            menu.setToolTipsVisible(True)
        self.recent_btn.setEnabled(bool(recent))
        self.recent_btn.setToolTip(
            "Re-fill all the inputs from a design you analysed before."
            if recent else
            "Re-fill all the inputs from a design you analysed before. "
            "Available after your first Analyze.")

    def apply_recent(self, entry: dict) -> None:
        """Fill every input box from a remembered analysis."""
        self.netlist_picker.set_path(entry.get("netlist", ""))
        self.faults_picker.set_path(entry.get("faults", ""))
        self.constraints_picker.set_path(entry.get("constraints", ""))
        self._inputs_netlist = self.netlist_picker.path()
        if entry.get("outdir"):
            self.outdir_picker.set_path(entry["outdir"])
        self._set_inputs_collapsed(False)
        self.statusBar().showMessage(
            "Inputs filled from a recent analysis — press ▶ Analyze.")

    # ------------------------------------------------------------------
    # Empty states and the guided tour
    # ------------------------------------------------------------------
    def _on_empty_action(self, action: str) -> None:
        if action == "demo":
            self.on_try_demo()
        elif action == "load":
            self.on_load_report()
        else:
            self._set_inputs_collapsed(False)
            self._switch_to_tab("Summary")
            self.netlist_picker.edit.setFocus()
            self.statusBar().showMessage(
                "Pick a netlist and a fault list at the top, then press "
                "▶ Analyze.")

    def _set_has_report(self, has_report: bool) -> None:
        self.table_empty.setVisible(not has_report)
        self.table_content.setVisible(has_report)

    def start_tour(self) -> None:
        """Walk a new user through the result tabs, one step at a time."""
        if self._report is None:
            self.statusBar().showMessage(
                "The guided tour starts after an analysis — try the demo "
                "data first.")
            return
        self.tour_bar.start()

    def _finish_tour(self) -> None:
        self._settings.tour_done = True
        self._save_settings()

    # ------------------------------------------------------------------
    # Window and splitter layout persistence
    # ------------------------------------------------------------------
    def _splitters(self) -> dict:
        """Every splitter in the window, keyed by owner class and order."""
        keyed = {}
        counts: dict = {}
        for splitter in self.findChildren(QSplitter):
            owner = splitter.parent()
            while owner is not None and not isinstance(
                    owner, (TriagePanel, AgentPanel, VisualizerPanel,
                            MainWindow)):
                owner = owner.parent()
            base = type(owner).__name__ if owner is not None else "window"
            n = counts.get(base, 0)
            counts[base] = n + 1
            keyed[f"{base}.{n}"] = splitter
        return keyed

    def save_layout(self) -> None:
        s = self._settings
        s.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
        s.splitter_states = {
            key: bytes(sp.saveState().toBase64()).decode()
            for key, sp in self._splitters().items()}

    def restore_layout(self) -> bool:
        """Restore splitters and geometry; True when a geometry was restored."""
        s = self._settings
        for key, splitter in self._splitters().items():
            state = (s.splitter_states or {}).get(key)
            if state:
                splitter.restoreState(QByteArray.fromBase64(state.encode()))
        if s.window_geometry:
            return bool(self.restoreGeometry(
                QByteArray.fromBase64(s.window_geometry.encode())))
        return False

    def _default_report_name(self, netlist: str) -> str:
        """Report base name derived from the netlist (``<design>_atpg_report``)."""
        design = _design_name(netlist) or "atpg"
        return f"{design}_atpg_report"

    def _autosave_dir(self, netlist: str = "") -> str:
        """Directory to auto-save into: the Output dir, else the netlist's dir."""
        outdir = self.outdir_picker.path()
        if outdir and os.path.isdir(outdir):
            return outdir
        return os.path.dirname(netlist) or os.getcwd()

    def _ensure_autosave_dir(self, netlist: str) -> bool:
        """Ask for an Output dir when auto-save has none; False if cancelled."""
        outdir = self.outdir_picker.path()
        if outdir and os.path.isdir(outdir):
            return True
        directory = QFileDialog.getExistingDirectory(
            self, "Choose an Output dir for the auto-saved report",
            os.path.dirname(netlist) if netlist else "")
        if not directory:
            self.statusBar().showMessage(
                "Analyze cancelled: pick an Output dir, or untick "
                "Auto-save report.")
            self._set_inputs_collapsed(False)
            return False
        self.outdir_picker.set_path(directory)
        self._remember_outdir()
        return True

    def _remember_outdir(self) -> None:
        """Store the Output dir now, so it survives a GUI that is killed."""
        path = self.outdir_picker.path()
        if path == self._settings.last_output_dir:
            return
        self._settings.last_output_dir = path
        self._settings.save()

    def fault_model_choice(self) -> str:
        return str(self.fault_model_combo.currentData() or "auto")

    def _update_fault_model_note(self) -> None:
        """Say which model Auto-detect would pick for the current fault list."""
        path = self.faults_picker.path()
        if self.fault_model_choice() != "auto" or not os.path.isfile(path):
            self.fault_model_note.setText("")
            return
        try:
            info = detect_fault_model(peek_header(path), path)
        except OSError:
            self.fault_model_note.setText("")
            return
        self.fault_model_note.setText(f"Detected: {info.describe()}")
        self.fault_model_note.setToolTip(info.evidence)

    def _adopt_outdir(self, directory: str) -> None:
        """Fill an empty Output dir with the folder the user just saved into."""
        if directory and not self.outdir_picker.path() and os.path.isdir(directory):
            self.outdir_picker.set_path(directory)

    def _prompt_autosave_name(self, netlist: str) -> bool:
        """Ask for the auto-save report name; store the target path.

        Returns ``False`` if the user cancelled (so Analyze is aborted).
        """
        default = self._default_report_name(netlist)
        name, ok = QInputDialog.getText(
            self, "Auto-save report",
            "Save the analysis report under this name (in the output dir):",
            text=default)
        if not ok:
            return False
        name = (name or "").strip() or default
        if not name.lower().endswith(".json"):
            name += ".json"
        self._pending_save_path = os.path.join(self._autosave_dir(netlist), name)
        return True

    def _auto_save_report(self, report: AnalysisReport, path: str) -> bool:
        """Save *report* to *path*, folding in the current agent investigation."""
        try:
            report.investigation = self.agent_panel.export_investigation()
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            save_report(report, path)
        except OSError as exc:
            self._error(f"Could not auto-save report:\n{exc}")
            return False
        return True

    def _auto_save_partitions(self, results) -> int:
        """Auto-save each partition report to the output dir; return the count."""
        saved = 0
        for name, report in results:
            netlist = ""
            if getattr(report, "sources", None):
                netlist = report.sources.get("netlist", "") or ""
            path = os.path.join(self._autosave_dir(netlist),
                                f"{name}_atpg_report.json")
            try:
                save_report(report, path)
                saved += 1
            except OSError as exc:
                logger.warning("Auto-save failed for partition %s: %s",
                               name, exc)
        return saved

    def _unique_partition_name(self, base: str) -> str:
        """Return *base* made unique against already-queued partition names."""
        existing = {p.name for p in self._queued}
        if base not in existing:
            return base
        i = 2
        while f"{base}_{i}" in existing:
            i += 1
        return f"{base}_{i}"

    def on_add_partition(self) -> None:
        netlist = self.netlist_picker.path()
        faults = self.faults_picker.path()
        constraints = self.constraints_picker.path() or None
        if not netlist or not os.path.isfile(netlist):
            self._error("Select a valid netlist file before adding a partition.")
            return
        if not faults or not os.path.isfile(faults):
            self._error("Select a valid fault-list file before adding a partition.")
            return
        if constraints and not os.path.isfile(constraints):
            self._error("The constraint path is set but the file does not exist.")
            return
        name = self._queue_partition(netlist, faults, constraints,
                                     self.fault_model_choice())
        self.statusBar().showMessage(
            f"Queued partition '{name}'. Set the next partition's files and "
            f"click 'Add Partition' again, or click 'Analyze' to run all "
            f"{len(self._queued)}.")

    def _queue_partition(self, netlist: str, faults: str,
                         constraints: Optional[str],
                         fault_model: Optional[str] = None,
                         name: str = "") -> str:
        base = (name or _design_name(netlist)
                or f"partition_{len(self._queued) + 1}")
        name = self._unique_partition_name(base)
        self._queued.append(
            PartitionInputs(name, AnalysisInputs(
                netlist, faults, constraints, fault_model=fault_model)))
        self.partition_list.addItem(
            f"{name}  —  {os.path.basename(netlist)} / {os.path.basename(faults)}")
        return name

    def on_remove_partition(self) -> None:
        row = self.partition_list.currentRow()
        if row < 0:
            return
        self.partition_list.takeItem(row)
        del self._queued[row]

    def on_clear_partitions(self) -> None:
        self._queued = []
        self.partition_list.clear()
        self.statusBar().showMessage("Partition queue cleared.")

    def _start_analysis(self, inputs: AnalysisInputs) -> None:
        self._set_running(True)
        self._set_export_enabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.statusBar().showMessage("Starting analysis…")
        self._reset_progress_clock()

        self._thread, self._worker = start_worker(inputs, self._skill_manager)
        self._worker.progress.connect(self._on_progress)
        self._worker.preview_ready.connect(self._on_preview_ready)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        self._thread.finished.connect(self._cleanup_thread)
        self._thread.start()

    def _start_multi_analysis(self, partitions) -> None:
        self._set_running(True)
        self._set_export_enabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.statusBar().showMessage(
            f"Analyzing {len(partitions)} partition(s)…")
        self._reset_progress_clock()

        self._thread, self._worker = start_multi_worker(
            partitions, self._skill_manager)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_multi_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        self._thread.finished.connect(self._cleanup_thread)
        self._thread.start()

    def on_cancel(self) -> None:
        if self._thread and self._thread.isRunning():
            self._thread.requestInterruption()
            self.statusBar().showMessage(
                "Cancelling — the analysis stops at its next checkpoint…")
            self.cancel_btn.setEnabled(False)
            self.cancel_action.setEnabled(False)

    def _set_running(self, running: bool) -> None:
        self.analyze_btn.setEnabled(not running)
        self.cancel_btn.setEnabled(running)
        if getattr(self, "analyze_action", None) is not None:
            self.analyze_action.setEnabled(not running)
            self.cancel_action.setEnabled(running)

    def _on_cancelled(self) -> None:
        self.progress.setVisible(False)
        self._set_running(False)
        self._pending_save_path = None
        self._set_export_enabled(self._report is not None)
        self.statusBar().showMessage(
            "Analysis cancelled. Nothing was changed; the previous results "
            "(if any) are still shown.")

    def _reset_progress_clock(self) -> None:
        self._run_started = time.monotonic()
        self._phase_key = None
        self._phase_started = self._run_started

    def progress_text(self, done: int, total: int, msg: str,
                      now: Optional[float] = None) -> str:
        """*msg* with elapsed time and, inside a counted phase, time left."""
        now = time.monotonic() if now is None else now
        started = getattr(self, "_run_started", now)
        key = (total, msg.split(" ")[0] if msg else "")
        if key != getattr(self, "_phase_key", None):
            self._phase_key = key
            self._phase_started = now
        text = f"{msg}  —  {_fmt_secs(now - started)} elapsed"
        phase = now - self._phase_started
        if total > 0 and 0 < done < total and phase >= 3.0:
            left = phase * (total - done) / done
            text += f", about {_fmt_secs(left)} left in this step"
        return text

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        else:
            self.progress.setRange(0, 0)
        self.statusBar().showMessage(self.progress_text(done, total, msg))

    def _on_finished(self, report: AnalysisReport) -> None:
        self.progress.setVisible(False)
        self._set_running(False)
        self._reset_partitions()
        self._clear_undo()
        self._base_report = report
        self._apply_report(report)
        self._after_new_report()
        n_skills = len(report.skill_results) if report.skill_results else 0
        msg = (f"Done. {report.summary.coverage_loss_count} coverage-loss "
               f"faults. {n_skills} skill(s) ran.")
        reuse = (getattr(report, "sources", None) or {}).get("analysis_cache")
        if reuse and reuse.get("reused_mappings"):
            msg += (f"  Reused {reuse['reused_mappings']:,} fault mapping(s) "
                    f"from an earlier run on this netlist.")
        if getattr(report, "tool_evidence", None) is not None:
            msg += (f"  Tessent reports read; "
                    f"{report.tool_evidence.disagreements} disagreement(s).")
        if self._pending_save_path:
            if self._auto_save_report(report, self._pending_save_path):
                msg += f"  Saved: {self._pending_save_path}"
            self._pending_save_path = None
        self.statusBar().showMessage(msg)
        self._notify_done(
            f"Full analysis ready: {report.summary.coverage_loss_count:,} "
            "coverage-loss faults. The executive summary is now final.", "ok")

    def _on_multi_finished(self, results) -> None:
        self.progress.setVisible(False)
        self._set_running(False)
        self._clear_undo()
        self._partitions = [
            {"name": name, "report": rep, "base_report": rep}
            for name, rep in results
        ]
        self._active_idx = -1
        self._populate_partition_selector()
        if self._partitions:
            self._set_active_partition(0)
            self._after_new_report()
        total_loss = sum(
            rep.summary.coverage_loss_count for _, rep in results)
        msg = (f"Done. {len(results)} partition(s), {total_loss} total "
               f"coverage-loss faults. Use 'Active partition' to switch views.")
        if self.autosave_check.isChecked() and results:
            saved = self._auto_save_partitions(results)
            if saved:
                msg += (f"  Auto-saved {saved} report(s) to "
                        f"{self._autosave_dir()}.")
        self.statusBar().showMessage(msg)
        self._notify_done(f"Analysis finished: {len(results)} partition(s).",
                          "ok")

    def _reset_partitions(self) -> None:
        """Clear analyzed-partition state and hide the selector (single run)."""
        self._partitions = []
        self._active_idx = -1
        self.partition_selector.blockSignals(True)
        self.partition_selector.clear()
        self.partition_selector.blockSignals(False)
        self.partition_selector.setVisible(False)
        self.partition_selector_label.setVisible(False)

    def _populate_partition_selector(self) -> None:
        self.partition_selector.blockSignals(True)
        self.partition_selector.clear()
        for p in self._partitions:
            self.partition_selector.addItem(
                f"{p['name']}  "
                f"({p['report'].summary.coverage_loss_count} loss)")
        self.partition_selector.blockSignals(False)
        show = len(self._partitions) >= 1
        self.partition_selector.setVisible(show)
        self.partition_selector_label.setVisible(show)

    def _set_active_partition(self, idx: int) -> None:
        if not (0 <= idx < len(self._partitions)):
            return
        self._active_idx = idx
        self.partition_selector.blockSignals(True)
        self.partition_selector.setCurrentIndex(idx)
        self.partition_selector.blockSignals(False)
        p = self._partitions[idx]
        self._base_report = p["base_report"]
        self._apply_report(p["report"])

    def _on_partition_selected(self, idx: int) -> None:
        self._clear_undo()
        self._set_active_partition(idx)

    def _apply_report(self, report: AnalysisReport) -> None:
        """Populate all views from *report* (shared by Analyze and Load)."""
        self._report = report
        self._results = report.fault_results
        # Keep the active partition's stored report in sync so edits/waivers
        # survive switching between partitions.
        if 0 <= self._active_idx < len(self._partitions):
            p = self._partitions[self._active_idx]
            p["report"] = report
            self.partition_selector.blockSignals(True)
            self.partition_selector.setItemText(
                self._active_idx,
                f"{p['name']}  ({report.summary.coverage_loss_count} loss)")
            self.partition_selector.blockSignals(False)
        self._set_export_enabled(True)
        self._set_has_report(True)
        self._populate(report)
        if report.skill_results:
            self.skills_panel.show_results(report.skill_results)
        self.agent_panel.set_report(report, self._skill_manager)
        self.compare_panel.refresh_current()
        # Restore a saved agent investigation (or clear stale agent output).
        self.agent_panel.import_investigation(getattr(report, "investigation",
                                                      None))
        self._gs_mark("analyze")
        self._update_status_chips()
        if theme.is_dark():
            theme.refresh(self)

    def _on_failed(self, message: str) -> None:
        self.progress.setVisible(False)
        self._set_running(False)
        if not self.isActiveWindow():
            QApplication.alert(self)
        if message == OUT_OF_MEMORY:
            self.notify("The analysis ran out of memory.", "error",
                        action="Heavier machine…",
                        callback=self.open_reopen_dialog, msec=20000)
        self._error(f"Analysis failed:\n{message}")
        self.statusBar().showMessage("Analysis failed.")

    def _on_agent_findings(self, findings: list) -> None:
        """Carry the agent's structured findings into the report.

        The Summary page renders section 9.2 from ``report.investigation``,
        so it is refreshed here; the offline values themselves are untouched.
        """
        report = self._report
        if report is None:
            return
        current = dict(getattr(report, "investigation", None) or {})
        if list(current.get("findings") or []) == list(findings):
            return
        current["findings"] = list(findings)
        report.investigation = current
        self._populate_summary(report)
        if findings:
            self.statusBar().showMessage(
                f"Agent recorded {len(findings)} structured finding(s) — "
                "see Summary section 9.2 and the Agent Tool Trace.")

    def _on_agent_tool_evidence(self, data: dict) -> None:
        """Fold what the agent measured in live Tessent into the report.

        Only the report-side views are refreshed; the agent panel keeps its
        conversation.
        """
        from ..analysis.tool_evidence import (ToolEvidence, apply_tool_evidence,
                                              merge_evidence)
        incoming = ToolEvidence.from_dict(data)
        for report in {id(r): r for r in (self._report, self._base_report)
                       if r is not None}.values():
            current = getattr(report, "tool_evidence", None)
            apply_tool_evidence(report, merge_evidence(
                ToolEvidence.from_dict(current.as_dict()) if current else None,
                ToolEvidence.from_dict(incoming.as_dict())))
        if self._report is None:
            return
        self.triage_panel.set_report(self._report)
        self._populate_summary(self._report)
        self._populate_logs(self._report)
        ev = self._report.tool_evidence
        self.statusBar().showMessage(
            f"Live Tessent measurement folded in: {len(ev.analyses)} "
            f"analyze_fault sample(s); {ev.disagreements} disagreement(s) with "
            "the offline estimate. See Summary and Triage.")

    def _on_agent_fix_edits(self, edits: list) -> None:
        """Overlay the agent's fix-plan edits onto the Triage tab and Summary.

        The offline plan on the report is untouched; the edits live in
        ``report.investigation`` and every renderer applies them on read.
        """
        report = self._report
        if report is None:
            return
        current = dict(getattr(report, "investigation", None) or {})
        if list(current.get("fix_plan_edits") or []) == list(edits):
            return
        current["fix_plan_edits"] = list(edits)
        report.investigation = current
        self.triage_panel.refresh_fix_plan()
        self._populate_summary(report)
        if edits:
            self.statusBar().showMessage(
                f"Agent contributed {len(edits)} fix-plan edit(s) — see "
                "Triage & Fix Plan > Fix Plan and Summary section 5.")

    def _cleanup_thread(self) -> None:
        self._thread = None
        self._worker = None

    def _populate(self, report: AnalysisReport) -> None:
        self._populate_summary(report)
        self.triage_panel.set_report(report)
        self._populate_table(report)
        self._populate_patterns(report)
        self._populate_logs(report)

    def _populate_summary(self, report: AnalysisReport) -> None:
        # The full technical report is rendered lazily (first switch to it,
        # Open in browser): building it synchronously here is what kept the
        # Summary tab blank for so long on large fault lists.
        self._report_html = None
        # Always rebuilt: waivers, tool evidence and agent fix-plan edits all
        # change what the digest should say, and building it is cheap.
        try:
            from ..analysis.executive import build_final
            summary = build_final(report)
            report.executive = summary
        except Exception as exc:  # noqa: BLE001 - fall back to the report
            logger.exception("Executive summary not built: %s", exc)
            summary = getattr(report, "executive", None)
        if summary is not None:
            self._render_executive(summary)
        else:
            self.summary_mode = "full"
        self.summary_mode_full.setEnabled(True)
        self.summary_mode_exec.setEnabled(summary is not None)
        if self.summary_mode == "full":
            html = self._ensure_full_report_html()
            if html is not None:
                self._set_summary_html(html)
        self.open_browser_btn.setEnabled(True)
        try:
            theme.set_label(self.dashboard, self._dashboard_html(report))
            self.dashboard.setVisible(self.summary_mode == "full")
        except Exception:  # noqa: BLE001 - the full report is still shown
            logger.exception("Could not build the summary dashboard")
            self.dashboard.setVisible(False)
        self._update_inputs_summary(report)

    def _build_report_html(self, report: AnalysisReport,
                           category_dumps=None) -> str:
        """Render the HTML report for *report*.

        Args:
            report: The report to render.
            category_dumps: Per-category fault dumps to link from the triage
                section. Only pass these when the dump files sit beside the
                HTML being written, otherwise the links would be dead.
        """
        # Prefer the current file pickers; fall back to source metadata stored
        # in the report (so a loaded report still shows its cover header).
        sources = getattr(report, "sources", None) or {}
        netlist = self.netlist_picker.path() or sources.get("netlist") or ""
        faults = self.faults_picker.path() or sources.get("faults") or ""
        constraints = (self.constraints_picker.path()
                       or sources.get("constraints") or "")
        design = None
        if netlist:
            base = os.path.basename(netlist)
            for ext in (".v.gz", ".gz", ".v"):
                if base.endswith(ext):
                    base = base[: -len(ext)]
                    break
            design = base or None
        if not design:
            design = sources.get("design")
        edits = getattr(report, "edits", None) or {}
        note_parts = []
        banner = report_edit.edit_banner(edits)
        if banner:
            note_parts.append(f"Edits applied — {banner}.")
        if edits.get("note"):
            note_parts.append(edits["note"])
        analyst_note = "\n".join(note_parts) if note_parts else None
        return build_html_report(
            report,
            design_name=design,
            netlist_path=netlist or None,
            faults_path=faults or None,
            constraints_path=constraints or None,
            analyst_note=analyst_note,
            category_dumps=category_dumps,
        )

    #: Fault tables up to this size are filled synchronously; larger ones are
    #: filled in chunks between event-loop turns so the Summary paints first.
    TABLE_SYNC_ROWS = 5000
    TABLE_CHUNK_ROWS = 2000

    def _populate_table(self, report: AnalysisReport) -> None:
        self._table_fill = None
        self._table_fill_gen += 1
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        results = report.fault_results
        if len(results) <= self.TABLE_SYNC_ROWS:
            self._append_table_rows(results, 0, len(results))
            self._finish_table_fill()
            return
        self._table_fill = {"results": results, "next": 0,
                            "message": self.statusBar().currentMessage()}
        gen = self._table_fill_gen
        QTimer.singleShot(0, lambda: self._fill_table_chunk(gen))

    @staticmethod
    def _row_values(r: FaultAnalysisResult) -> List[str]:
        # Unmapped objects have no measured connectivity: show "?" rather
        # than "0", which would read as "proven to have no fan-in/out".
        fan_in = r.fan_in_count
        fan_out = r.fan_out_count
        return [
            r.fault.fault_object, r.fault.fault_class.value,
            r.mapping.instance_name or "—", r.mapping.confidence.value,
            r.instance_name or "—", r.cell_type or "—",
            "?" if fan_in is None else str(fan_in),
            "?" if fan_out is None else str(fan_out),
            "yes" if r.controllability_issue else "no",
            "yes" if r.observability_issue else "no",
            "yes" if r.constraint_related else "no",
            r.scan_boundary_state,
            r.root_cause.value,
        ]

    def _append_table_rows(self, results, start: int, stop: int) -> None:
        table = self.table
        for idx in range(start, stop):
            row = table.rowCount()
            table.insertRow(row)
            for col, val in enumerate(self._row_values(results[idx])):
                item = QTableWidgetItem(val)
                if col == 0:
                    item.setData(Qt.UserRole, row)
                    item.setToolTip(val)
                table.setItem(row, col, item)

    def _fill_table_chunk(self, gen: Optional[int] = None) -> None:
        fill = self._table_fill
        if fill is None or (gen is not None and gen != self._table_fill_gen):
            return
        results = fill["results"]
        start = fill["next"]
        stop = min(start + self.TABLE_CHUNK_ROWS, len(results))
        self._append_table_rows(results, start, stop)
        fill["next"] = stop
        if stop >= len(results):
            self._table_fill = None
            self._finish_table_fill()
            self.statusBar().showMessage(fill["message"] or "")
            return
        self.statusBar().showMessage(
            f"Loading the fault table in the background… "
            f"{stop:,}/{len(results):,} rows")
        QTimer.singleShot(0, lambda: self._fill_table_chunk(gen))

    def _ensure_table_complete(self) -> None:
        """Finish a background fill now; callers need every row present."""
        while self._table_fill is not None:
            self._fill_table_chunk()

    def _finish_table_fill(self) -> None:
        self.table.setSortingEnabled(True)
        self._apply_filter()

    def _populate_patterns(self, report: AnalysisReport) -> None:
        self.patterns_table.setRowCount(0)
        for g in report.pattern_groups:
            row = self.patterns_table.rowCount()
            self.patterns_table.insertRow(row)
            for col, val in enumerate([g.kind, g.key, str(g.count),
                                        ", ".join(g.sample_faults)]):
                self.patterns_table.setItem(row, col, QTableWidgetItem(val))

    def _populate_logs(self, report: AnalysisReport) -> None:
        lines = []
        if report.warnings:
            lines.extend(f"- {w}" for w in report.warnings)
        if report.skill_results:
            skill_warnings = []
            for sr in report.skill_results:
                for msg in sr.warnings:
                    skill_warnings.append(f"[{sr.skill_id}] {msg}")
            if skill_warnings:
                lines.append("")
                lines.append("=== Skill Warnings ===")
                lines.extend(skill_warnings)
        self.logs_view.setPlainText("\n".join(lines) if lines else "No warnings.")

    def _apply_filter(self) -> None:
        self._ensure_table_complete()
        text = self.filter_text.text().strip().lower()
        cls = self.class_filter.currentData() or "all"
        conf = self.conf_filter.currentText()
        for row in range(self.table.rowCount()):
            visible = True
            row_class = self.table.item(row, 1).text()
            row_conf = self.table.item(row, 3).text()
            if cls != "all" and row_class != cls:
                visible = False
            if conf != "all" and row_conf != conf:
                visible = False
            if visible and text:
                joined = " ".join(
                    self.table.item(row, c).text().lower() for c in (0, 4, 12))
                if text not in joined:
                    visible = False
            self.table.setRowHidden(row, not visible)

    def _on_row_selected(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        row = items[0].row()
        idx_item = self.table.item(row, 0)
        idx = idx_item.data(Qt.UserRole) if idx_item is not None else None
        if idx is None or idx >= len(self._results):
            return
        self.details.show_result(self._results[idx])

    def _on_table_context_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        if item is None:
            return
        id_item = self.table.item(item.row(), 0)
        if id_item is None:
            return
        fault_object = id_item.text()
        menu = QMenu(self)
        ask_act = menu.addAction("Ask Agent Smith about this fault")
        inspect_act = menu.addAction("Inspect in Tessent Visualizer")
        show_act = menu.addAction("Open signal in Tessent Visualizer")
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        rows.add(item.row())
        exclude_act = None
        if self._base_report:
            label = ("Exclude selected fault(s) from report" if len(rows) > 1
                     else "Exclude this fault from report")
            exclude_act = menu.addAction(label)
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == ask_act:
            self._switch_to_tab("Agent Smith")
            self.agent_panel.ask_about_fault(fault_object)
        elif chosen == inspect_act:
            self._inspect_fault_in_visualizer(item.row(), fault_object)
        elif chosen == show_act:
            self._show_signal_in_visualizer(fault_object)
        elif exclude_act is not None and chosen == exclude_act:
            if not self.table.selectionModel().isRowSelected(
                    item.row(), self.table.rootIndex()):
                self.table.selectRow(item.row())
            self._exclude_selected_faults()

    def _inspect_fault_in_visualizer(self, row: int, fault_object: str) -> None:
        """Queue this fault's inspection commands on the Visualizer tab."""
        stuck = ""
        idx_item = self.table.item(row, 0)
        idx = idx_item.data(Qt.UserRole) if idx_item is not None else None
        if idx is not None and idx < len(self._results):
            fault = getattr(self._results[idx], "fault", None)
            stuck = str(getattr(fault, "fault_type", "") or "")
        self._switch_to_tab("Tessent Visualizer")
        if self.visualizer_panel.add_fault_commands(fault_object, stuck):
            self.statusBar().showMessage(
                f"Added {fault_object} to the Visualizer command list.")

    def _sync_visualizer_config(self) -> None:
        """Record the viewer form on the report, so it survives a save."""
        config = self.visualizer_panel.export_settings()
        has_paths = any(config.get("paths", {}).values())
        for report in (self._report, self._base_report):
            if report is not None:
                report.visualizer_config = config if has_paths else None

    def _show_signal_in_visualizer(self, obj: str) -> None:
        """Display *obj* in the running viewer, via the live control channel."""
        if not self.visualizer_panel.show_signal(obj, key=self._active_slot()):
            # The panel holds the reason; surface it where the user is looking.
            self._switch_to_tab("Tessent Visualizer")
            self.statusBar().showMessage(
                self.visualizer_panel.status_label.text())

    def _switch_to_tab(self, title: str) -> None:
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i).replace("&&", "&") == title:
                self.tabs.setTabVisible(i, True)
                self.tabs.setCurrentIndex(i)
                return

    # ------------------------------------------------------------------
    # Layout: inputs, partitions, advanced tabs, dashboard
    # ------------------------------------------------------------------
    def _set_partitions_visible(self, visible: bool) -> None:
        self.partition_box.setVisible(visible)
        self.partitions_toggle.setText(
            "− Hide the partition queue" if visible
            else "+ Analyze several partitions…")

    def _set_inputs_collapsed(self, collapsed: bool) -> None:
        """Fold the input files into one summary line (or show them again)."""
        self._inputs_expanded = not collapsed
        has_report = self._report is not None
        self.inputs_summary.setVisible(has_report)
        self.inputs_box.setVisible(not (collapsed and has_report))
        self.change_inputs_btn.setText(
            "Hide inputs \u25b4" if self._inputs_expanded
            else "Change inputs \u25be")

    def _toggle_inputs(self) -> None:
        self._set_inputs_collapsed(self._inputs_expanded)

    def _update_inputs_summary(self, report: AnalysisReport) -> None:
        sources = getattr(report, "sources", None) or {}
        netlist = sources.get("netlist") or self.netlist_picker.path() or ""
        faults = sources.get("faults") or self.faults_picker.path() or ""
        constraints = (sources.get("constraints")
                       or self.constraints_picker.path() or "")
        design = sources.get("design") or _design_name(netlist) or "design"
        parts = [f"<b>{_html_escape(design)}</b>"]
        if netlist:
            parts.append("netlist: " + _html_escape(os.path.basename(netlist)))
        if faults:
            parts.append("faults: " + _html_escape(os.path.basename(faults)))
        parts.append("constraints: " + (
            _html_escape(os.path.basename(constraints)) if constraints
            else "<i>none</i>"))
        parts.append(f"{report.summary.total_faults:,} faults analysed")
        self.inputs_summary_label.setText("  ·  ".join(parts))
        self.inputs_summary_label.setToolTip(
            "\n".join(p for p in (netlist, faults, constraints) if p))

    def _after_new_report(self) -> None:
        """A fresh analysis or a loaded report: give the results the screen."""
        self._set_inputs_collapsed(True)
        self.demo_btn.setVisible(False)
        self._switch_to_tab("Summary")
        if not self._settings.tour_done:
            self.tour_bar.start()

    def _set_advanced_tabs_visible(self, visible: bool) -> None:
        for widget in self._advanced_tabs:
            idx = self.tabs.indexOf(widget)
            if idx >= 0:
                self.tabs.setTabVisible(idx, visible)
        action = getattr(self, "advanced_tabs_action", None)
        if action is not None and action.isChecked() != visible:
            action.setChecked(visible)

    def _on_advanced_tabs_toggled(self, visible: bool) -> None:
        self._set_advanced_tabs_visible(visible)
        self._save_settings()

    def on_try_demo(self) -> None:
        """Fill in the bundled example design and analyze it."""
        demo = self.load_demo_inputs()
        if demo is None:
            self._error("The demo data is not installed with this copy.")
            return
        self._queued = []
        self.partition_list.clear()
        self.on_analyze()

    def load_demo_inputs(self) -> Optional[tuple]:
        demo = _demo_inputs()
        if demo is None:
            return None
        netlist, faults, constraints = demo
        self.netlist_picker.set_path(netlist)
        self.faults_picker.set_path(faults)
        self.constraints_picker.set_path(constraints)
        self.statusBar().showMessage("Demo inputs filled in.")
        return demo

    def _dashboard_html(self, report: AnalysisReport) -> str:
        """The at-a-glance box at the top of the Summary tab."""
        summary = report.summary
        stats = getattr(report, "statistics", None)
        metrics = stats.metrics() if stats is not None else {}

        def _pct(value) -> str:
            return "n/a" if value is None else f"{value:.2f}%"

        def _card(value: str, label: str) -> str:
            return ("<td style='padding:2px 22px 2px 0;'>"
                    f"<span style='font-size:20px; font-weight:bold; "
                    f"color:#0b5394;'>{value}</span><br>"
                    f"<span style='color:#555;'>{label}</span></td>")

        loss = summary.coverage_loss_count
        from ..analysis.tool_evidence import measured_metrics
        measured = measured_metrics(report)
        if measured.get("test_coverage") is not None:
            coverage_cards = [
                _card(_pct(measured["test_coverage"]),
                      "Test coverage <b>(measured by Tessent)</b>"),
                _card(_pct(metrics.get("test_coverage")),
                      "Test coverage computed from the fault list"),
            ]
        else:
            coverage_cards = [
                _card(_pct(metrics.get("test_coverage")), "Test coverage"),
                _card(_pct(metrics.get("fault_coverage")), "Fault coverage"),
            ]
        cards = coverage_cards + [
            _card(f"{loss:,}", f"Coverage-loss faults (of "
                  f"{summary.total_faults:,})"),
            _card(f"{summary.actionable_loss_count:,}",
                  "Actionable loss (mapped, not tied off)"),
        ]
        warnings = len(report.warnings or [])
        if warnings:
            cards.append(_card(
                f"<a href='tab:logs' style='color:#b35900;'>{warnings}</a>",
                "<a href='tab:logs'>warnings &mdash; view</a>"))
        html = ["<table cellspacing='0'><tr>" + "".join(cards) + "</tr></table>"]

        try:
            from ..analysis.fix_plan_edits import effective_plan
            plan, seen = [], set()
            for rec in effective_plan(report):
                if getattr(rec, "superseded", False) or rec.subclass_id in seen:
                    continue
                seen.add(rec.subclass_id)
                plan.append(rec)
                if len(plan) == 3:
                    break
        except Exception:  # noqa: BLE001 - the dashboard must never break a load
            plan = []
        if plan:
            html.append("<p style='margin:10px 0 2px;'><b>Where to start</b> "
                        "&mdash; the biggest categories and the first fix "
                        "the Fix Plan proposes for each:</p><ol "
                        "style='margin:0;'>")
            for rec in plan:
                sub = _html_escape(rec.subclass_id)
                title = _html_escape(getattr(rec.fix, "title", "") or "")
                html.append(
                    f"<li><a href='cat:{sub}'><b>{sub}</b></a> &mdash; "
                    f"{rec.fault_count:,} faults ({rec.pct:.1f}%): {title} "
                    f"<span style='color:#666;'>(worth acting on: "
                    f"{_html_escape(rec.actionable)})</span></li>")
            html.append("</ol>")
        elif loss == 0:
            html.append("<p style='margin:10px 0 2px;'><b>No coverage-loss "
                        "faults</b> in this fault list.</p>")
        html.append(
            "<p style='margin:10px 0 0;'><b>Next:</b> "
            "<a href='tab:triage'>Open Triage &amp; Fix Plan</a> &nbsp;·&nbsp; "
            "<a href='tab:table'>Browse every fault</a> &nbsp;·&nbsp; "
            "<a href='tab:agent'>Ask Agent Smith</a> &nbsp;·&nbsp; "
            "<a href='browser'>Full report in the browser</a>"
            "<br><span style='color:#666;'>The complete report follows "
            "below.</span></p>")
        return "".join(html)

    def _on_dashboard_link(self, href: str) -> None:
        if href == "browser":
            self.on_open_report_in_browser("full")
            return
        if href.startswith("cat:"):
            self._show_category(href[4:])
            return
        target = {"tab:triage": self.triage_panel, "tab:table": self._table_tab,
                  "tab:agent": self._agent_tab,
                  "tab:logs": self._logs_tab}.get(href)
        if target is not None:
            idx = self.tabs.indexOf(target)
            self.tabs.setTabVisible(idx, True)
            self.tabs.setCurrentIndex(idx)

    def _show_category(self, subclass: str) -> None:
        """Open the Triage tab on *subclass*'s row."""
        self.tabs.setCurrentIndex(self.tabs.indexOf(self.triage_panel))
        self.triage_panel.tabs.setCurrentIndex(0)
        table = self.triage_panel.category_table
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is not None and item.text() == subclass:
                table.selectRow(row)
                table.scrollToItem(item)
                return

    def _focus_fault_in_table(self, fault_object: str) -> None:
        """Select and reveal the table row for *fault_object* (from an agent link)."""
        self._switch_to_tab("Coverage Loss Table")
        self._ensure_table_complete()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.text() == fault_object:
                self.table.clearSelection()
                self.table.selectRow(row)
                self.table.scrollToItem(item)
                self.table.setFocus()
                return
        self.statusBar().showMessage(
            f"'{fault_object}' is not a row in the current table.")

    def _default_path(self, name: str) -> str:
        outdir = self.outdir_picker.path()
        if outdir and os.path.isdir(outdir):
            return os.path.join(outdir, name)
        return name

    #: File written for each report kind opened in the browser.
    BROWSER_FILES = {"full": "atpg_coverage_report.html",
                     "exec": "atpg_executive_summary.html"}

    def _executive_for_export(self):
        summary = getattr(self._report, "executive", None)
        if summary is None:
            from ..analysis.executive import build_final
            summary = build_final(self._report)
        return summary

    def _write_browser_report(self, which: str, serve_dir: str
                              ) -> Optional[str]:
        """Write the *which* report into *serve_dir*; its path, or None."""
        path = os.path.join(serve_dir, self.BROWSER_FILES[which])
        if which == "exec":
            if self._report is None:
                return None
            html = build_executive_html(
                self._executive_for_export(),
                design_name=self._design_label() or None, links=False)
        else:
            html = self._ensure_full_report_html()
            if html is None:
                return None
            # Write the per-category fault files alongside the HTML first, so
            # the links the report emits actually resolve for the reader.
            if self._report is not None:
                try:
                    dumps = write_category_dumps(self._report, path)
                    if dumps:
                        html = self._build_report_html(self._report, dumps)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Category dumps not written: %s", exc)
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        return path

    def on_open_report_in_browser(self, which: Optional[str] = None) -> None:
        """Open a report in the browser; default = the one the Summary shows."""
        if which not in self.BROWSER_FILES:
            which = "full" if self.summary_mode == "full" else "exec"
        outdir = self.outdir_picker.path()
        try:
            if outdir and os.path.isdir(outdir):
                serve_dir = outdir
            else:
                serve_dir = tempfile.mkdtemp(prefix="atpg_report_")
            path = self._write_browser_report(which, serve_dir)
        except OSError as exc:
            self._error(f"Could not write the HTML report:\n{exc}")
            return
        if path is None:
            return
        self._publish_in_browser(serve_dir, path)

    def _publish_in_browser(self, serve_dir: str, path: str) -> None:
        name = os.path.basename(path)
        # Publish the report over HTTP so the link can be shared with others.
        try:
            port = self._ensure_report_server(serve_dir)
        except OSError as exc:
            logger.warning("Could not start report server: %s", exc)
            port = None

        if port is not None:
            host = socket.getfqdn()
            share_url = f"http://{host}:{port}/{name}"
        else:
            # Fall back to a local-only file URL if the server failed to start.
            share_url = QUrl.fromLocalFile(path).toString()

        firefox = shutil.which("firefox")
        opened = False
        if firefox:
            try:
                subprocess.Popen(
                    [firefox, share_url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                opened = True
            except OSError:
                pass  # fall back to the default browser below

        if not opened:
            opened = QDesktopServices.openUrl(QUrl(share_url))

        if not opened:
            self._error(
                "Could not open Firefox or any web browser automatically. The "
                f"report is available at:\n{share_url}")
            return

        self.statusBar().showMessage(f"Report opened in browser: {share_url}")
        if port is not None:
            self._show_share_dialog(share_url)
        else:
            self.notify(
                "The report was opened locally, but a shareable network link "
                f"could not be created. Local file: {path}", "warn",
                msec=10000)

    def _ensure_report_server(self, directory: str) -> int:
        """Start (or reuse) a background HTTP server serving ``directory``.

        Returns the TCP port the server is listening on. If a server is
        already running for a different directory it is restarted so the
        shared link always points at the freshest report.
        """
        directory = os.path.abspath(directory)
        if self._report_server is not None:
            if self._report_server_dir == directory:
                return self._report_server.server_address[1]
            self._shutdown_report_server()

        handler = partial(_QuietHTTPRequestHandler, directory=directory)
        # Bind to all interfaces on an ephemeral port so peers can reach it.
        server = ThreadingHTTPServer(("0.0.0.0", 0), handler)
        thread = threading.Thread(
            target=server.serve_forever, name="atpg-report-server", daemon=True)
        thread.start()

        self._report_server = server
        self._report_server_thread = thread
        self._report_server_dir = directory
        return server.server_address[1]

    def _shutdown_report_server(self) -> None:
        if self._report_server is not None:
            try:
                self._report_server.shutdown()
                self._report_server.server_close()
            except Exception:  # pragma: no cover - best-effort cleanup
                pass
        self._report_server = None
        self._report_server_thread = None
        self._report_server_dir = None

    def _show_share_dialog(self, url: str) -> None:
        """Show the shareable report link with a one-click copy button."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Share Report Link")
        layout = QVBoxLayout(dialog)

        label = QLabel(
            "The report is now published on this machine. Share the link "
            "below so other users on the network can view it:")
        label.setWordWrap(True)
        layout.addWidget(label)

        row = QHBoxLayout()
        link_edit = QLineEdit(url)
        link_edit.setReadOnly(True)
        link_edit.selectAll()
        row.addWidget(link_edit, 1)

        copy_btn = QPushButton("Copy Link")

        def _copy() -> None:
            QApplication.clipboard().setText(url)
            copy_btn.setText("Copied!")
            self.statusBar().showMessage(f"Report link copied: {url}")

        copy_btn.clicked.connect(_copy)
        row.addWidget(copy_btn)
        layout.addLayout(row)

        note = QLabel(
            "<i>The link stays active while this application is running.</i>")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)

        dialog.resize(520, dialog.sizeHint().height())
        dialog.exec()

    def on_export_md(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Markdown report", self._default_path("atpg_report.md"), "Markdown (*.md)")
        if not path:
            return
        try:
            write_markdown(self._report, path)
        except OSError as exc:
            self._error(f"Could not write Markdown report:\n{exc}")
            return
        self._adopt_outdir(os.path.dirname(path))
        self.statusBar().showMessage(f"Markdown report saved: {path}")

    def on_export_category_faults(self) -> None:
        """Write one CSV and one JSON per selected category into a folder.

        Operates on the active partition only, like the other exports.
        """
        if not self._report:
            return
        if not (getattr(self._report, "selected_categories", None) or []):
            self._error(
                "This report has no coverage-loss categories selected for "
                "investigation, so there is nothing to export.")
            return
        outdir = self.outdir_picker.path()
        start = outdir if outdir and os.path.isdir(outdir) else ""
        directory = QFileDialog.getExistingDirectory(
            self, "Choose a folder for the category fault files", start)
        if not directory:
            return
        base = os.path.join(directory, "atpg_report")
        try:
            dumps = write_category_dumps(self._report, base)
        except OSError as exc:
            self._error(f"Could not write the category fault files:\n{exc}")
            return
        self._adopt_outdir(directory)
        files = sum(1 for d in dumps for n in (d.csv_name, d.json_name) if n)
        self.statusBar().showMessage(
            f"{len(dumps)} category file set(s), {files} files, written to "
            f"{dump_dir_for(base)}")

    def on_export_csv(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save CSV report", self._default_path("atpg_report.csv"), "CSV (*.csv)")
        if not path:
            return
        try:
            write_csv(self._report, path)
        except OSError as exc:
            self._error(f"Could not write CSV report:\n{exc}")
            return
        self._adopt_outdir(os.path.dirname(path))
        self.statusBar().showMessage(f"CSV report saved: {path}")

    def on_export_filtered_csv(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save filtered CSV", self._default_path("atpg_filtered.csv"), "CSV (*.csv)")
        if not path:
            return
        self._ensure_table_complete()
        visible_results = []
        for row in range(self.table.rowCount()):
            if not self.table.isRowHidden(row):
                idx_item = self.table.item(row, 0)
                idx = idx_item.data(Qt.UserRole)
                if idx is not None and idx < len(self._results):
                    visible_results.append(self._results[idx])
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv_mod.writer(f)
                writer.writerow(_TABLE_HEADERS)
                for r in visible_results:
                    writer.writerow([
                        r.fault.fault_object, r.fault.fault_class.value,
                        r.mapping.instance_name or "", r.mapping.confidence.value,
                        r.instance_name or "", r.cell_type or "",
                        len(r.fan_in), len(r.fan_out),
                        r.controllability_issue, r.observability_issue,
                        r.constraint_related, r.scan_boundary_involved,
                        r.root_cause.value,
                    ])
        except OSError as exc:
            self._error(f"Could not write filtered CSV:\n{exc}")
            return
        self._adopt_outdir(os.path.dirname(path))
        self.statusBar().showMessage(
            f"Filtered CSV saved: {path} ({len(visible_results)} rows)")

    def on_clear(self) -> None:
        self._report = None
        self._base_report = None
        self._results = []
        self._report_html = None
        self._table_fill = None
        self._table_fill_gen += 1
        self._reset_partitions()
        self.table.setRowCount(0)
        self.patterns_table.setRowCount(0)
        self.triage_panel.clear()
        self._clear_summary()
        self.open_browser_btn.setEnabled(False)
        self.logs_view.clear()
        self.details.clear_details()
        self.skills_panel.clear_results()
        self.agent_panel.clear()
        self.compare_panel.refresh_current()
        self._set_export_enabled(False)
        self._set_has_report(False)
        self.tour_bar.stop()
        self._set_inputs_collapsed(False)
        self._clear_undo()
        self._update_status_chips()
        self.statusBar().showMessage("Cleared.")

    def _save_settings(self) -> None:
        s = self._settings
        s.last_netlist = self.netlist_picker.path()
        s.last_faults = self.faults_picker.path()
        s.last_constraints = self.constraints_picker.path()
        s.last_output_dir = self.outdir_picker.path()
        s.last_tool_reports = self._last_tool_reports
        s.filter_text = self.filter_text.text()
        s.class_filter = self.class_filter.currentData() or "all"
        s.conf_filter = self.conf_filter.currentText()
        s.update_skills(self._skill_manager.to_config())
        s.agent = self.agent_panel.export_settings()
        s.visualizer = self.visualizer_panel.export_settings()
        s.compare_runs = self.compare_panel.export_settings()
        self._sync_visualizer_config()
        s.custom_skills_dir = self.custom_skills_panel.custom_dir()
        s.auto_save_report = self.autosave_check.isChecked()
        s.auto_fill_inputs = self.autofill_check.isChecked()
        s.show_advanced_tabs = bool(
            getattr(self, "advanced_tabs_action", None)
            and self.advanced_tabs_action.isChecked())
        s.save()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._chip_timer.stop()
        self._update_timer.stop()
        self._table_fill = None
        self.save_layout()
        self._save_settings()
        self._shutdown_report_server()
        # The agent panel owns background threads (CLI model fetch, agent run,
        # chat turn). Qt aborts the process if one is still running when it is
        # destroyed, so drain them before the window goes away.
        self.agent_panel.shutdown()
        self.compare_panel.shutdown()
        super().closeEvent(event)

    def _set_export_enabled(self, enabled: bool) -> None:
        self.exec_html_action.setEnabled(enabled)
        self.md_action.setEnabled(enabled)
        self.csv_action.setEnabled(enabled)
        self.export_btn.setEnabled(enabled)
        self.save_report_btn.setEnabled(enabled)
        self.compare_action.setEnabled(enabled)
        self.edit_action.setEnabled(enabled)
        self.tool_reports_action.setEnabled(enabled)

    def on_edit_report(self) -> None:
        if not self._base_report:
            return
        current_edits = getattr(self._report, "edits", None) or {}
        ex_classes = set(current_edits.get("excluded_classes", []))
        ex_subtypes = {s.upper() for s in current_edits.get("excluded_subtypes", [])}
        ex_ids = list(current_edits.get("excluded_ids", []))
        note = current_edits.get("note", "")

        # Loss subtypes present in the *base* report, with their fault counts.
        subtype_counts = self._loss_subtype_counts(self._base_report)

        dlg = QDialog(self)
        dlg.setWindowTitle("Edit Report")
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            "Waive coverage-loss faults and/or record an analyst note. Excluded "
            "faults are removed from the totals so the coverage metric recomputes; "
            "the report layout is unchanged. Edits are reversible and saved with "
            "the report."))

        # --- Whole coarse classes -------------------------------------------
        class_box = QGroupBox("Exclude whole fault classes")
        class_layout = QVBoxLayout(class_box)
        class_checks = {}
        for cls in ("AU", "UO", "UC"):
            cb = QCheckBox(f"Exclude all {cls} faults")
            cb.setChecked(cls in ex_classes)
            class_layout.addWidget(cb)
            class_checks[cls] = cb
        v.addWidget(class_box)

        # --- Specific subtypes (e.g. AU.NOFAULTS) ---------------------------
        subtype_checks = {}
        if subtype_counts:
            sub_box = QGroupBox("Exclude specific fault subtypes")
            sub_outer = QVBoxLayout(sub_box)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            inner = QWidget()
            inner_layout = QVBoxLayout(inner)
            for token, count in subtype_counts:
                cb = QCheckBox(f"{token}  ({count} fault{'s' if count != 1 else ''})")
                cb.setChecked(token.upper() in ex_subtypes)
                inner_layout.addWidget(cb)
                subtype_checks[token] = cb
            inner_layout.addStretch(1)
            scroll.setWidget(inner)
            scroll.setMinimumHeight(120)
            sub_outer.addWidget(scroll)
            v.addWidget(sub_box, 1)

        # --- Specific faults by id / path -----------------------------------
        v.addWidget(QLabel("Exclude specific faults by object path (one per line):"))
        ids_edit = QPlainTextEdit()
        ids_edit.setPlainText("\n".join(ex_ids))
        ids_edit.setPlaceholderText("/top/u_seq/u_opt_900/o")
        ids_edit.setMaximumHeight(80)
        v.addWidget(ids_edit)

        v.addWidget(QLabel("Analyst note / annotation:"))
        note_edit = QPlainTextEdit()
        note_edit.setPlainText(note)
        note_edit.setPlaceholderText(
            "e.g. AU.NOFAULTS reviewed and waived as legitimately untestable "
            "(black-box RAM boundary).")
        note_edit.setMaximumHeight(80)
        v.addWidget(note_edit, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        v.addWidget(buttons)
        dlg.resize(560, 560)
        if dlg.exec() != QDialog.Accepted:
            return

        excluded = [cls for cls, cb in class_checks.items() if cb.isChecked()]
        excluded_subtypes = [tok for tok, cb in subtype_checks.items()
                             if cb.isChecked()]
        excluded_ids = [ln.strip() for ln in ids_edit.toPlainText().splitlines()
                        if ln.strip()]
        new_note = note_edit.toPlainText().strip()
        edited = report_edit.apply_exclusions(
            self._base_report, excluded_classes=excluded,
            excluded_subtypes=excluded_subtypes, excluded_ids=excluded_ids,
            note=new_note)
        self._push_undo()
        self._apply_report(edited)
        banner = report_edit.edit_banner(edited.edits)
        self.statusBar().showMessage(
            "Report edited" + (f": {banner}" if banner else " (note updated).")
            + f"  {edited.summary.coverage_loss_count} coverage-loss faults remain.")
        self._offer_undo("Report edited.")

    @staticmethod
    def _loss_subtype_counts(report: AnalysisReport) -> List[tuple]:
        """Return ``[(subtype_token, count), ...]`` for coverage-loss subtypes.

        Only dotted subtypes whose coarse class is a coverage-loss class
        (``AU`` / ``UO`` / ``UC``) are offered for waiving; they are sorted by
        descending count so the biggest contributors surface first.
        """
        from collections import Counter
        counts: Counter = Counter()
        for r in report.fault_results:
            cls = r.fault.fault_class.value
            if cls not in ("AU", "UO", "UC"):
                continue
            token = r.fault.raw_class_token or cls
            if "." in token:
                counts[token] += 1
        return counts.most_common()

    def _exclude_selected_faults(self) -> None:
        """Waive the faults selected in the Coverage Loss Table."""
        if not self._base_report:
            return
        self._ensure_table_complete()
        objects = set()
        for item in self.table.selectedItems():
            if item.column() == 0:
                objects.add(item.text())
        if not objects:
            return
        current_edits = getattr(self._report, "edits", None) or {}
        ex_ids = set(current_edits.get("excluded_ids", [])) | objects
        edited = report_edit.apply_exclusions(
            self._base_report,
            excluded_classes=current_edits.get("excluded_classes", []),
            excluded_subtypes=current_edits.get("excluded_subtypes", []),
            excluded_ids=sorted(ex_ids),
            note=current_edits.get("note", ""))
        self._push_undo()
        self._apply_report(edited)
        self.statusBar().showMessage(
            f"Excluded {len(objects)} fault(s).  "
            f"{edited.summary.coverage_loss_count} coverage-loss faults remain.")
        self._offer_undo(f"Excluded {len(objects)} fault(s).")

    # ------------------------------------------------------------------
    # Undo for waivers
    # ------------------------------------------------------------------
    MAX_UNDO = 20

    def _push_undo(self) -> None:
        if self._report is None:
            return
        self._undo_stack.append(self._report)
        del self._undo_stack[:-self.MAX_UNDO]
        self.undo_action.setEnabled(True)

    def _clear_undo(self) -> None:
        self._undo_stack = []
        self.undo_action.setEnabled(False)

    def _offer_undo(self, text: str) -> None:
        self.notify(text, "ok", action="Undo", callback=self.undo_exclusion,
                    status=False)

    def undo_exclusion(self) -> bool:
        """Put back the report as it was before the last waiver."""
        if not self._undo_stack:
            self.notify("Nothing to undo.")
            return False
        previous = self._undo_stack.pop()
        self._apply_report(previous)
        self.undo_action.setEnabled(bool(self._undo_stack))
        self.notify(f"Waiver undone — {previous.summary.coverage_loss_count:,} "
                    "coverage-loss faults.", "ok")
        return True

    def on_compare_report(self) -> None:
        """Compare the current analysis (B) with a saved report (A)."""
        if not self._report:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Load the baseline report (run A) to compare with",
            self._default_path("atpg_report.json"),
            "ATPG report (*.json);;All files (*)")
        if not path:
            return
        self.compare_with_saved_report(path)

    def compare_with_saved_report(self, path: str, sync: bool = False) -> bool:
        """Fill the Compare Runs tab with A = *path*, B = current; compare."""
        panel = self.compare_panel
        panel.side_a.set_spec({"source": "report", "report": path,
                               "label": os.path.basename(path)})
        panel.side_b.set_spec({"source": "current", "label": ""})
        self._switch_to_tab("Compare Runs")
        return panel.run_sync() if sync else panel.on_compare()

    def _current_for_compare(self):
        report = getattr(self, "_report", None)
        if report is None:
            return "", None
        sources = getattr(report, "sources", None) or {}
        label = sources.get("design") or os.path.basename(
            sources.get("netlist") or "") or "current analysis"
        return label, report

    def _comparison_answer(self) -> str:
        """The agent's answer, when it is about the comparison on screen."""
        comp = self.compare_panel.comparison()
        if comp is None or getattr(self._report, "comparison", None) is not comp:
            return ""
        return self.agent_panel._last_response or ""

    def explain_comparison(self, comp, report_a, report_b, b_source: str
                           ) -> None:
        """Open run B in the main tabs and hand the comparison to the agent."""
        if self.agent_panel.is_busy():
            self.notify("Agent Smith is busy; try again when it finishes.",
                        "warn")
            return
        gaps = self.agent_panel.blocking_gaps()
        if gaps:
            missing = "; ".join(f"{label}: {detail}" for label, detail in gaps)
            text = (f"Agent Smith is not ready ({missing}). Fix it on the "
                    "Agent Smith tab, then press “Ask Agent Smith” again.")
            self.compare_panel.show_message(text, error=True)
            self.notify(text, "warn", action="Open agent settings",
                        callback=self._open_agent_settings, msec=10000)
            return
        if self.agent_panel.should_suggest_visualizer():
            choice = self.agent_panel.ask_open_visualizer()
            if choice == "cancel":
                return
            if choice == "open":
                self.agent_panel.open_visualizer_requested.emit()
                self.compare_panel.show_message(
                    "Launch run B's design in the Tessent Visualizer tab; once "
                    "it has loaded, come back and press “Ask Agent Smith” "
                    "again.")
                return
        if report_b is not self._report:
            self._reset_partitions()
            self._clear_undo()
            self._base_report = report_b
            self._apply_report(report_b)
            self._after_new_report()
        report_b.comparison = comp
        self.agent_panel.set_compare(
            investigate.serialize_comparison(comp, report_a))
        self._switch_to_tab("Agent Smith")
        self.agent_panel.start_comparison_run(comp.a_label, comp.b_label)
        self.statusBar().showMessage(
            f"Agent Smith is explaining A ({comp.a_label}) → B "
            f"({comp.b_label}); run B is open in the main tabs.")

    def _open_agent_settings(self) -> None:
        self._switch_to_tab("Agent Smith")
        self.agent_panel.set_connection_collapsed(False)

    def on_add_tool_reports(self) -> None:
        """Fold Tessent's own reports into the current results."""
        if not self._report:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Tessent report_statistics / analyze_fault output",
            self._last_tool_reports,
            "Tool reports (*.log *.txt *.rpt *.out *.gz);;All files (*)")
        if not path:
            return
        self.apply_tool_reports(path)

    def apply_tool_reports(self, path: str) -> None:
        from ..analysis.tool_evidence import (apply_tool_evidence,
                                              load_tool_evidence)
        evidence = load_tool_evidence(path)
        if not evidence.statistics and not evidence.analyses:
            self._error("No report_statistics table or analyze_fault entry "
                        "was recognised in:\n" + path)
            return
        self._last_tool_reports = path
        apply_tool_evidence(self._report, evidence)
        self._apply_report(self._report)
        self.statusBar().showMessage(
            f"Tessent reports added: {len(evidence.statistics)} statistics "
            f"table(s), {len(evidence.analyses)} analyze_fault sample(s); "
            f"{evidence.disagreements} disagreement(s) with this analysis.")

    def on_save_report(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save report (JSON)",
            self._default_path("atpg_report.json"), "ATPG report (*.json)")
        if not path:
            return
        # Capture the current agent investigation (diagnosis, chat, trace).
        self._report.investigation = self.agent_panel.export_investigation()
        try:
            save_report(self._report, path)
        except OSError as exc:
            self._error(f"Could not save report:\n{exc}")
            return
        self._adopt_outdir(os.path.dirname(path))
        self.statusBar().showMessage(f"Report saved: {path}")

    def on_load_report(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load report (JSON)",
            self._default_path("atpg_report.json"),
            "ATPG report (*.json);;All files (*)")
        if not path:
            return
        self.load_report_path(path)

    def load_report_path(self, path: str) -> bool:
        try:
            report = load_report(path)
        except (OSError, ValueError) as exc:
            self._error(f"Could not load report:\n{exc}")
            return False
        self._reset_partitions()
        self._clear_undo()
        self._base_report = report
        self._apply_report(report)
        self._after_new_report()
        self.statusBar().showMessage(
            f"Report loaded: {path} — "
            f"{report.summary.coverage_loss_count} coverage-loss faults. "
            "Work on it without re-analyzing.")
        return True

    # ------------------------------------------------------------------
    # Start-up sign-in check
    # ------------------------------------------------------------------
    def auto_check_sign_in(self) -> bool:
        """Confirm the saved GitHub token works, so the agent is ready."""
        started = self.agent_panel.auto_check_auth()
        if started:
            self.statusBar().showMessage(
                "Checking Copilot sign-in with the saved GitHub token…")
            self._update_status_chips()
        return started

    def _open_auth_tab(self) -> None:
        self._switch_to_tab("Agent Smith")
        self.agent_panel.tabs.setCurrentIndex(self.agent_panel.tabs.count() - 1)

    def _on_agent_chip(self) -> None:
        """Open the agent tab; when something is missing, go straight to it."""
        self._switch_to_tab("Agent Smith")
        try:
            ready = self.agent_panel.readiness_summary()[0]
        except Exception:  # noqa: BLE001 - a shortcut must never break the UI
            return
        if not ready and not self.agent_panel.readiness_btn.isHidden():
            self.agent_panel.readiness_btn.click()

    def _on_auto_auth(self, ok: bool, message: str) -> None:
        self._update_status_chips()
        if ok:
            self.notify(message, "ok")
        else:
            self.notify(message, "error", action="Fix sign-in",
                        callback=self._open_auth_tab, msec=15000)

    # ------------------------------------------------------------------
    # Notices
    # ------------------------------------------------------------------
    def notify(self, text: str, kind: str = "info", action: Optional[str] = None,
               callback=None, msec: int = 5000, status: bool = True) -> None:
        """A corner notice that fades by itself (errors still use a dialog)."""
        if status:
            self.statusBar().showMessage(text)
        self.toast.show_message(text, kind, action, callback, msec)

    def _notify_done(self, text: str, kind: str = "ok") -> None:
        """A long run ended: notice, and flash the task bar when unfocused."""
        self.notify(text, kind, status=False)
        if not self.isActiveWindow():
            QApplication.alert(self)

    # ------------------------------------------------------------------
    # Machine check
    # ------------------------------------------------------------------
    def _poll_machine(self, info: Optional[machine.MachineInfo] = None) -> None:
        """Refresh the Machine chip; warn once when memory runs out."""
        info = info or machine.probe()
        verdict = machine.assess(info)
        self.machine_chip.setText(machine_check.chip_text(info))
        self.machine_chip.setToolTip(machine_check.chip_tip(info, verdict))
        theme.set_css(self.machine_chip, "" if verdict.ok else
                      f"color: {theme.color('warn')};")
        alarm = machine.watchdog_alarm(info)
        if alarm is None:
            self._mem_alarmed = False
        elif not self._mem_alarmed:
            self._mem_alarmed = True
            self.notify(alarm + " Running work may fail; consider reopening "
                        "on a heavier machine.", "warn",
                        action="Heavier machine…",
                        callback=self.open_reopen_dialog, msec=20000,
                        status=False)

    def _host_skipped(self, host: str) -> bool:
        return host in (self._settings.machine_warning_skipped_hosts or [])

    def _set_host_skipped(self, host: str, skipped: bool) -> None:
        hosts = [h for h in (self._settings.machine_warning_skipped_hosts
                             or []) if h != host]
        if skipped:
            hosts.append(host)
        self._settings.machine_warning_skipped_hosts = hosts
        self._save_settings()

    def show_machine_dialog(self) -> None:
        info = machine.probe()
        dialog = machine_check.MachineDialog(
            self, self._host_skipped(info.host), self.open_reopen_dialog)
        dialog.exec()
        self._set_host_skipped(dialog.info.host, dialog.skip_check.isChecked())

    def check_machine_at_startup(self, info: Optional[machine.MachineInfo]
                                 = None) -> Optional[str]:
        """Once after start-up: warn on a low-memory host."""
        if not machine.enabled():
            return None
        info = info or machine.probe()
        text = machine_check.startup_notice(
            info, machine.assess(info),
            self._settings.machine_warning_skipped_hosts)
        if text:
            self.notify(text, "warn", action="Details",
                        callback=self.show_machine_dialog, msec=15000)
        return text

    def confirm_memory(self, estimates: List[machine.Estimate],
                       keep_all: bool = True,
                       info: Optional[machine.MachineInfo] = None) -> bool:
        """True to go ahead; asks first when the work may not fit."""
        if not machine.enabled():
            return True
        info = info or machine.probe()
        fit = machine.check_fit(machine.combine(estimates, keep_all), info)
        if fit.fits:
            return True
        choice = self._ask_memory(fit.message)
        if choice == "reopen":
            self.open_reopen_dialog()
        return choice == "continue"

    def _ask_memory(self, message: str) -> str:
        """"continue", "reopen" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Not enough memory?")
        box.setText(message)
        go = box.addButton("Continue anyway", QMessageBox.AcceptRole)
        heavy = box.addButton("Reopen on a heavier machine…",
                              QMessageBox.ActionRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        clicked = box.clickedButton()
        return ("continue" if clicked is go
                else "reopen" if clicked is heavy else "cancel")

    def _on_agent_idle(self, minutes: int) -> None:
        """The agent has been silent for a while: say so, never stop it."""
        self.notify(
            f"Agent Smith has shown no output for {minutes} min. It may still "
            "be thinking; if you believe it is stuck, open the agent tab and "
            "press Stop.", "warn", action="Open Agent Smith",
            callback=lambda: self._switch_to_tab("Agent Smith"), msec=15000,
            status=False)
        if not self.isActiveWindow():
            QApplication.alert(self)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        toast = getattr(self, "toast", None)
        if toast is not None and toast.isVisible():
            toast.reposition()

    # ------------------------------------------------------------------
    # Status bar
    # ------------------------------------------------------------------
    def _build_status_chips(self) -> None:
        bar = self.statusBar()

        def _chip(tip: str, slot) -> QToolButton:
            btn = QToolButton()
            btn.setAutoRaise(True)
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            bar.addPermanentWidget(btn)
            return btn

        self.report_chip = _chip("The loaded report \u2014 click for the "
                                 "Summary", lambda: self._switch_to_tab("Summary"))
        self.agent_chip = _chip("", self._on_agent_chip)
        self.vis_chip = _chip("", lambda: self._switch_to_tab("Tessent Visualizer"))
        self.machine_chip = _chip("", self.show_machine_dialog)
        self.machine_chip.setVisible(machine.enabled())
        self._mem_alarmed = False
        self._machine_timer = QTimer(self)
        self._machine_timer.setInterval(self.MACHINE_POLL_MS)
        self._machine_timer.timeout.connect(self._poll_machine)
        if machine.enabled():
            self._machine_timer.start()
            self._poll_machine()
        self.theme_btn = _chip("Switch between the Light and Dark theme "
                               "(Ctrl+K, Ctrl+T)", self.toggle_theme)
        self.update_chip = _chip("A newer version of the app is available "
                                 "\u2014 click for details",
                                 self.show_update_dialog)
        self.update_chip.hide()
        self._chip_timer = QTimer(self)
        self._chip_timer.setInterval(3000)
        self._chip_timer.timeout.connect(self._update_status_chips)
        self._chip_timer.start()
        self.visualizer_panel.status_message.connect(
            lambda *_: self._update_status_chips())
        self.agent_panel.config_changed.connect(self._update_status_chips)
        self._update_status_chips()

    def _update_status_chips(self) -> None:
        if getattr(self, "report_chip", None) is None:
            return
        report = self._report
        if report is None:
            self.report_chip.setText("No report loaded")
        else:
            sources = getattr(report, "sources", None) or {}
            design = (sources.get("design")
                      or _design_name(sources.get("netlist") or "") or "report")
            if len(design) > 22:
                design = design[:21] + "\u2026"
            text = f"{design} \u00b7 {report.summary.coverage_loss_count:,} loss"
            stats = getattr(report, "statistics", None)
            tc = stats.metrics().get("test_coverage") if stats is not None else None
            if tc is not None:
                text += f" \u00b7 TC {tc:.2f}%"
            self.report_chip.setText(text)
        try:
            ready, text, tip = self.agent_panel.readiness_summary()
        except Exception:  # noqa: BLE001 - a status hint must never break the UI
            ready, text, tip = False, "Agent", ""
        self.agent_chip.setText(("\u2713 " if ready else "\u25cb ") + text)
        self.agent_chip.setToolTip(
            tip + "\n\nClick to open the Agent Smith tab"
            + ("." if ready else " at the first thing to fix."))
        live = self.visualizer_panel.live_count()
        starting = self.visualizer_panel.starting_count()
        if live:
            text = ("\u25cf Visualizer: live" if live == 1
                    else f"\u25cf Visualizers: {live} live")
            if starting:
                text += f" (+{starting} opening)"
            tip = (f"Connected to {live} open Tessent Visualizer "
                   + ("session" if live == 1 else "sessions")
                   + "; the agent can run commands in it"
                   + ("." if live == 1 else " (one per run).")
                   + " Right-click a signal to show it there.")
        elif starting:
            text = "\u25cc Visualizer: opening\u2026"
            tip = ("Tessent is starting or still loading the design. Wait "
                   "for this to turn green before the agent uses it.")
        else:
            text = "\u25cb Visualizer: not open"
            tip = "No Tessent Visualizer session \u2014 click to launch one."
        self.vis_chip.setText(text)
        self.vis_chip.setToolTip(tip)
        self.compare_panel.refresh_tessent()
        theme.set_css(self.vis_chip,
                      f"color: {theme.color('ok')};" if live else "")
        theme.set_css(self.agent_chip,
                      f"color: {theme.color('ok')};" if ready else "")
        self.theme_btn.setText("\u2600 Light" if theme.is_dark()
                               else "\u263e Dark")

    # ------------------------------------------------------------------
    # Theme and text size
    # ------------------------------------------------------------------
    def set_theme(self, name: str, *_args) -> None:
        name = theme.apply_app(QApplication.instance(), name)
        self._settings.theme = name
        for key, act in getattr(self, "theme_actions", {}).items():
            act.setChecked(key == name)
        self._refresh_theme_views()
        self._settings.save()
        self.statusBar().showMessage(
            f"{name.title()} theme. View \u2192 Theme or Ctrl+K, Ctrl+T "
            "switches back.")

    def toggle_theme(self, *_args) -> None:
        self.set_theme(theme.LIGHT if theme.is_dark() else theme.DARK)

    def _refresh_theme_views(self) -> None:
        theme.refresh(self)
        if self._report is not None:
            self.triage_panel.set_report(self._report)
            self._on_row_selected()
        self.agent_panel.refresh_theme()
        self.visualizer_panel.refresh_health()
        self.getting_started.restyle()
        self.toast.hide()
        self._update_status_chips()

    def set_font_delta(self, delta: int) -> int:
        delta = theme.apply_font(QApplication.instance(), delta)
        self._settings.font_delta = delta
        self._settings.save()
        self.statusBar().showMessage(
            "Text size: default" if delta == 0 else
            f"Text size: {delta:+d} pt (Ctrl+0 resets)")
        return delta

    def change_font(self, step: int) -> int:
        return self.set_font_delta(theme.font_delta() + step)

    # ------------------------------------------------------------------
    # Find, command palette, preferences
    # ------------------------------------------------------------------
    def on_find(self) -> None:
        current = self.tabs.currentWidget()
        if current is self._table_tab and self._report is not None:
            self.filter_text.setFocus()
            self.filter_text.selectAll()
            return
        target, where = None, ""
        if current is self._summary_tab:
            target, where = self.summary_view, "Summary"
        elif current is self.triage_panel:
            inner = self.triage_panel.tabs.currentIndex()
            if inner == 0:
                target, where = self.triage_panel.category_detail, "Category details"
            elif inner == 2:
                target, where = self.triage_panel.fix_detail, "Fix details"
        elif current is self._agent_tab:
            target, where = self.agent_panel.response_view, "Agent response"
        if target is None:
            self.notify("Find works on the Summary, the Triage Categories and "
                        "Fix Plan details, the Coverage Loss Table and the AI "
                        "agent's answer.")
            return
        self.find_bar.open_for(target, where)

    def open_command_palette(self) -> None:
        self.command_palette.open()

    def _menu_entries(self, menu: QMenu, path: str) -> List[PaletteEntry]:
        entries = []
        for act in menu.actions():
            if act.isSeparator() or not act.isVisible():
                continue
            text = act.text().replace("&&", "\0").replace("&", "").replace("\0", "&")
            if act.menu() is not None:
                entries.extend(self._menu_entries(act.menu(), f"{path} \u203a {text}"))
                continue
            if not act.isEnabled() or act is getattr(self, "palette_action", None):
                continue
            keys = act.shortcut().toString(QKeySequence.NativeText)
            entries.append(PaletteEntry(f"{path} \u203a {text}", act.trigger, keys))
        return entries

    def palette_entries(self, query: str) -> List[PaletteEntry]:
        """What the command palette lists for *query*."""
        if query.startswith(FAULT_PREFIX):
            needle = query[len(FAULT_PREFIX):].strip()
            if not self._results:
                return [PaletteEntry("No report is loaded \u2014 run Analyze "
                                     "first", lambda: None)]
            low = needle.lower()
            faults = []
            for r in self._results:
                fo = r.fault.fault_object
                if not low or low in fo.lower():
                    faults.append(PaletteEntry(
                        fo, partial(self._focus_fault_in_table, fo),
                        r.fault.fault_class.value))
                    if len(faults) >= 500:
                        break
            return rank_entries(needle, faults)
        commands: List[PaletteEntry] = []
        for act in self.menuBar().actions():
            if act.menu() is not None:
                name = act.text().replace("&", "")
                commands.extend(self._menu_entries(act.menu(), name))
        commands.append(PaletteEntry(
            f"Search faults \u2014 type {FAULT_PREFIX} and part of a path",
            lambda: QTimer.singleShot(0, self._reopen_palette_for_faults)))
        return rank_entries(query, commands)

    def _reopen_palette_for_faults(self) -> None:
        self.command_palette.open()
        self.command_palette.edit.setText(FAULT_PREFIX)

    def preference_values(self) -> dict:
        s = self._settings
        return {
            "theme": theme.current(),
            "font_delta": theme.font_delta(),
            "auto_save_report": self.autosave_check.isChecked(),
            "show_advanced_tabs": self.advanced_tabs_action.isChecked(),
            "show_checklist": not s.getting_started_hidden,
            "tour_done": bool(s.tour_done),
        }

    def apply_preferences(self, values: dict) -> None:
        if values.get("theme", theme.current()) != theme.current():
            self.set_theme(values["theme"])
        if "font_delta" in values and \
                theme.clamp_font_delta(values["font_delta"]) != theme.font_delta():
            self.set_font_delta(values["font_delta"])
        self.autosave_check.setChecked(bool(values.get("auto_save_report")))
        self.advanced_tabs_action.setChecked(
            bool(values.get("show_advanced_tabs")))
        self.set_checklist_visible(bool(values.get("show_checklist", True)))
        self._settings.tour_done = bool(values.get("tour_done",
                                                   self._settings.tour_done))
        self._save_settings()

    def on_preferences(self) -> None:
        dlg = PreferencesDialog(self.preference_values(), self)
        if dlg.exec() == QDialog.Accepted:
            self.apply_preferences(dlg.values())
            self.notify("Preferences saved.", "ok", status=False)

    # ------------------------------------------------------------------
    # Getting Started checklist
    # ------------------------------------------------------------------
    def _init_getting_started(self) -> None:
        s = self._settings
        self.getting_started.set_done(s.getting_started_done or [])
        # Once the user has analysed something the steps fold to one line.
        self.getting_started.set_expanded(
            not self.getting_started.is_done("analyze"))
        self.getting_started.setVisible(not s.getting_started_hidden)
        for picker in (self.netlist_picker, self.faults_picker):
            picker.checked.connect(self._check_inputs_step)
        self._check_inputs_step()

    def _check_inputs_step(self) -> None:
        good = (OK, WARN)
        if all(p.last_check is not None and p.last_check.state in good
               for p in (self.netlist_picker, self.faults_picker)):
            self._gs_mark("inputs")

    def _gs_mark(self, step: str) -> None:
        gs = getattr(self, "getting_started", None)
        if gs is None or not gs.mark(step):
            return
        if step == "analyze":
            gs.set_expanded(False)
        self._settings.getting_started_done = gs.done_steps()
        self._settings.save()
        if gs.all_done() and gs.isVisible():
            self.notify("Getting Started complete \u2014 you have used every "
                        "part of the tool.", "ok", status=False)

    def set_checklist_visible(self, visible: bool) -> None:
        self._settings.getting_started_hidden = not visible
        self.getting_started.setVisible(visible)
        self._settings.save()
        if visible:
            self._switch_to_tab("Summary")
        else:
            self.notify("Checklist hidden. Help \u2192 Getting Started "
                        "Checklist brings it back.", status=False)

    def _on_gs_action(self, step: str) -> None:
        if step == "inputs":
            self._on_empty_action("inputs")
        elif step == "analyze":
            self.on_analyze()
        elif step == "triage":
            self._switch_to_tab("Triage & Fix Plan")
        elif step == "agent":
            self._switch_to_tab("Agent Smith")
        elif step == "visualizer":
            self._switch_to_tab("Tessent Visualizer")

    def _on_tab_changed(self, _index: int) -> None:
        title = self.tabs.tabText(self.tabs.currentIndex()).replace("&&", "&")
        if self._report is not None and \
                self.tabs.currentWidget() is self.triage_panel:
            self._gs_mark("triage")
        if self.tabs.currentWidget() is self._table_tab:
            self._ensure_table_complete()
        if not self.find_bar.isHidden():
            self.find_bar.hide()
        inner = (self.triage_panel.tabs.currentIndex()
                 if self.tabs.currentWidget() is self.triage_panel else -1)
        self.tour_bar.follow(title, inner)

    def _on_triage_tab_changed(self, index: int) -> None:
        if self.tabs.currentWidget() is self.triage_panel:
            self.tour_bar.follow("Triage & Fix Plan", index)

    # ------------------------------------------------------------------
    # Drag and drop
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt override
        mime = event.mimeData()
        if mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt override
        paths = [u.toLocalFile() for u in event.mimeData().urls()
                 if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.handle_dropped_paths(paths)

    def handle_dropped_paths(self, paths: List[str]) -> dict:
        """Put each dropped file in the box it belongs to; load a report."""
        pickers = {"netlist": self.netlist_picker, "faults": self.faults_picker,
                   "constraints": self.constraints_picker,
                   "outdir": self.outdir_picker}
        names = {"netlist": "Netlist", "faults": "Fault list",
                 "constraints": "Constraints", "outdir": "Output dir"}
        assigned, unknown, report_path = {}, [], None
        run_folder = ""
        for path in paths:
            if (not run_folder and os.path.isdir(path)
                    and find_run_modes(path, climb=False)):
                # An ATPG run, not somewhere to write reports.
                run_folder = path
                continue
            kind = classify_file(path)
            if kind == "report":
                report_path = report_path or path
            elif kind in pickers:
                pickers[kind].set_path(path)
                assigned[kind] = path
            else:
                unknown.append(path)
        if "faults" in assigned or "constraints" in assigned:
            # Dropped together with the netlist: the user's files, not a guess.
            self._inputs_netlist = self.netlist_picker.path()
        parts = [f"{names[k]} \u2190 {os.path.basename(p)}"
                 for k, p in assigned.items()]
        if unknown:
            parts.append("not recognised: " + ", ".join(
                os.path.basename(p) for p in unknown))
        if assigned:
            self._set_inputs_collapsed(False)
        if report_path and self.load_report_path(report_path):
            parts.insert(0, f"Report loaded \u2190 {os.path.basename(report_path)}")
        if parts:
            ready = "netlist" in assigned and "faults" in assigned
            self.notify("; ".join(parts) + (".  Press \u25b6 Analyze (Ctrl+R)."
                                            if ready else "."),
                        "warn" if unknown else "ok", msec=8000)
        result = dict(assigned)
        if run_folder:
            result["run"] = run_folder
            self.open_run_folder(run_folder)
        if report_path:
            result["report"] = report_path
        if unknown:
            result["unknown"] = unknown
        return result

    # ------------------------------------------------------------------
    # Updates
    # ------------------------------------------------------------------
    def _init_updates(self) -> None:
        self._update_check: Optional[updater.UpdateCheck] = None
        self._update_checking = False
        self._update_progress: Optional[QProgressDialog] = None
        #: The work saved before the download, to open on the new version.
        self._update_handoff: Optional[dict] = None
        #: Tests run checks and updates on the GUI thread.
        self._update_sync = False
        self._update_relay = _UpdateRelay(self)
        self._update_relay.checked.connect(self._on_update_checked)
        self._update_relay.applied.connect(self._on_update_applied)
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(updater.CHECK_INTERVAL_MS)
        self._update_timer.timeout.connect(self.check_for_updates)
        if updater.enabled():
            self._update_timer.start()
            QTimer.singleShot(updater.FIRST_CHECK_DELAY_MS,
                              self.check_for_updates)

    @staticmethod
    def _run_update_check() -> "updater.UpdateCheck":
        try:
            return updater.check()
        except Exception as exc:  # noqa: BLE001 - a check must never break the GUI
            logger.exception("Update check failed")
            return updater.UpdateCheck(updater.UNKNOWN, __version__,
                                       reason=f"{type(exc).__name__}: {exc}")

    def check_for_updates(self, manual: bool = False) -> None:
        if self._update_checking:
            if manual:
                self.statusBar().showMessage("Already checking for updates…")
            return
        self._update_checking = True
        if manual:
            self.statusBar().showMessage("Checking for updates…")
        if self._update_sync:
            self._on_update_checked(self._run_update_check(), manual)
            return
        relay = self._update_relay

        def work() -> None:
            result = self._run_update_check()
            try:
                relay.checked.emit(result, manual)
            except RuntimeError:
                pass  # the window closed while checking

        # git fetch goes to GitHub; keep the window responsive.
        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _on_update_checked(self, check, manual: bool) -> None:
        self._update_checking = False
        self._update_check = check
        self._refresh_update_chip()
        if manual:
            self.statusBar().clearMessage()
            self.show_update_dialog()
            return
        s = self._settings
        if not check.actionable or check.target in (
                s.update_skipped_version, s.update_notified_version):
            return
        s.update_notified_version = check.target
        s.save()
        self.notify(update_headline(check), "info", action="What's new…",
                    callback=self.show_update_dialog, msec=15000)

    def _refresh_update_chip(self) -> None:
        check = self._update_check
        skipped = self._settings.update_skipped_version
        show = bool(check and check.actionable and check.target != skipped)
        if show:
            self.update_chip.setText(
                f"\u2b06 Restart for v{check.target}"
                if check.kind == updater.RESTART else
                f"\u2b06 Update v{check.target} available")
        self.update_chip.setVisible(show)
        self.update_bar.refresh(check, skipped)

    def show_update_dialog(self) -> None:
        model = update_dialog_model(self._update_check,
                                    current_release_notes())
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle(model["title"])
        box.setText(model["text"])
        box.setInformativeText(model["info"])
        actions = {}
        for action, label in model["buttons"]:
            role = (QMessageBox.AcceptRole if action in ("update", "restart")
                    else QMessageBox.RejectRole if action in ("later", "close")
                    else QMessageBox.ActionRole)
            actions[box.addButton(label, role)] = action
        box.exec()
        self.run_update_action(actions.get(box.clickedButton(), "close"))

    def _work_running(self) -> bool:
        return ((self._thread is not None and self._thread.isRunning())
                or self.agent_panel.is_busy()
                or self.compare_panel.is_busy()
                or getattr(self, "_reopen_state", None) is not None)

    def run_update_action(self, action: str) -> None:
        check = self._update_check
        if action in ("update", "restart") and self._work_running():
            QMessageBox.information(
                self, "Update",
                "An analysis, comparison or agent run is still going. Wait "
                "for it to finish (or stop it), then try again.")
            return
        if action == "update":
            self._start_update()
        elif action == "restart":
            self._start_handoff("update")
        elif action == "skip" and check is not None:
            self._settings.update_skipped_version = check.target
            self._settings.save()
            self._refresh_update_chip()
            self.statusBar().showMessage(
                f"Version {check.target} skipped. Help \u2192 Check for "
                "Updates shows it again.")
        elif action == "copy" and check is not None:
            QApplication.clipboard().setText(check.command)
            self.notify("Update command copied.", "ok")

    @staticmethod
    def _run_update_apply() -> "updater.UpdateResult":
        try:
            return updater.apply_update()
        except Exception as exc:  # noqa: BLE001 - reported in a dialog
            logger.exception("Update failed")
            return updater.UpdateResult(False, f"{type(exc).__name__}: {exc}")

    def _start_update(self) -> None:
        # Saved before the download: if the work cannot be saved, the files
        # on disk stay the version this window is running.
        prepared = self._prepare_handoff("update")
        if prepared is None:
            return
        self._update_handoff = prepared
        dialog = QProgressDialog("Downloading the update…", "", 0, 0, self)
        dialog.setCancelButton(None)
        dialog.setWindowTitle("Update")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.show()
        self._update_progress = dialog
        if self._update_sync:
            self._on_update_applied(self._run_update_apply())
            return
        relay = self._update_relay

        def work() -> None:
            result = self._run_update_apply()
            try:
                relay.applied.emit(result)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="update-apply", daemon=True).start()

    def _on_update_applied(self, result) -> None:
        if self._update_progress is not None:
            self._update_progress.close()
            self._update_progress = None
        prepared, self._update_handoff = self._update_handoff, None
        if not result.ok:
            if prepared is not None:
                reopen.discard(prepared["manifest"])
            self._error(result.message
                        + (f"\n\n{result.details}" if result.details else "")
                        + "\n\nThis window keeps running the version it "
                        "started with.")
            self.check_for_updates()
            return
        if result.details:
            logger.warning("Update notes: %s", result.details)
        # Old code is still in memory; open the new version right away.
        if prepared is not None:
            self._launch_handoff(prepared)
        else:
            self._start_handoff("update")

    # ------------------------------------------------------------------
    # Reopen inside Cth.ai (free models without the per-call setup)
    # ------------------------------------------------------------------
    REOPEN_POLL_MS = 1000
    MACHINE_POLL_MS = 5000
    STAGGER_POLL_MS = 3000

    # ------------------------------------------------------------------
    # Tessent sessions per compared run
    # ------------------------------------------------------------------
    def _active_run_keys(self) -> set:
        sources = dict(getattr(self._report, "sources", None) or {})
        return run_keys("", sources.get("faults") or "")

    def _active_slot(self) -> str:
        """The session of the run open in the main tabs, else the shown one."""
        keys = self._active_run_keys()
        vp = self.visualizer_panel
        return (vp.slot_for_run(keys) if keys else None) or vp.selected_slot()

    def tessent_sessions(self) -> dict:
        """Every open session, which one is the active run's, and A/B."""
        vp = self.visualizer_panel
        targets = vp.agent_targets()
        keys = self._active_run_keys()
        active = (vp.slot_for_run(keys, live_only=False) if keys else None)
        if active not in targets:
            active = MAIN_SLOT if MAIN_SLOT in targets else next(iter(targets), "")
        aliases = {}
        if self.compare_panel.comparison() is not None:
            for tag in ("a", "b"):
                slot = vp.slot_for_run(self.compare_panel.run_keys(tag),
                                       live_only=False)
                if slot in targets:
                    aliases[tag] = slot
        return {"targets": targets, "active": active, "aliases": aliases}

    def _tessent_state_for(self, keys: set) -> str:
        slot = self.visualizer_panel.slot_for_run(keys, live_only=False)
        return self.visualizer_panel.slot_state(slot) if slot else ""

    def _main_side(self) -> str:
        """The side whose session is the main one: the analysed run, else A."""
        for tag in ("a", "b"):
            if self.compare_panel.run_info(tag)["source"] == "current":
                return tag
        return "a"

    def _slot_for_side(self, tag: str) -> str:
        vp = self.visualizer_panel
        existing = vp.slot_for_run(self.compare_panel.run_keys(tag),
                                   live_only=False)
        if existing:
            return existing
        if tag == self._main_side() and not vp.slot_state(MAIN_SLOT):
            return MAIN_SLOT
        if not vp.slot_state(MAIN_SLOT) and not vp.slot_run_keys(MAIN_SLOT):
            return MAIN_SLOT
        return OTHER_SLOT

    def open_compare_sessions(self, tags: List[str]) -> None:
        """Open Tessent Visualizer for compared run(s) *tags* ("a", "b")."""
        tags = [t for t in tags if t in ("a", "b")]
        if not tags:
            return
        stagger = False
        if len(tags) == 2:
            choice = self._ask_launch_both()
            if choice == "cancel":
                return
            stagger = choice == "stagger"
            # The main session first: the analysed run, else A.
            tags.sort(key=lambda t: t != self._main_side())
        first = tags[0]
        slot = self._slot_for_side(first)
        if not self._launch_side(first, slot):
            return
        if len(tags) == 1:
            return
        second = tags[1]
        other = OTHER_SLOT if slot == MAIN_SLOT else MAIN_SLOT
        if stagger:
            self._staged_launch = {"tag": second, "slot": other,
                                   "after": slot}
            self._staged_timer.start()
            self.notify(f"Run {second.upper()}'s Tessent session starts once "
                        f"run {first.upper()}'s has loaded.", "info",
                        msec=10000)
        else:
            self._launch_side(second, other)

    def _launch_side(self, tag: str, slot: str) -> bool:
        info = self.compare_panel.run_info(tag)
        label = f"Run {tag.upper()} — {info['label'] or tag.upper()}"
        vp = self.visualizer_panel
        vp.prepare_slot(slot, label, info["run_dir"], info["faults"],
                        info["netlist"])
        if vp.on_launch():
            self.compare_panel.refresh_tessent()
            return True
        self._switch_to_tab("Tessent Visualizer")
        self.notify(f"Could not open Tessent for run {tag.upper()} yet: "
                    + vp.status_label.text(), "warn", msec=15000)
        return False

    def _poll_staged_launch(self) -> None:
        staged = self._staged_launch
        if staged is None:
            self._staged_timer.stop()
            return
        state = self.visualizer_panel.slot_state(staged["after"])
        if state == "starting":
            return
        self._staged_timer.stop()
        self._staged_launch = None
        self._launch_side(staged["tag"], staged["slot"])

    def _ask_launch_both(self) -> str:
        """"together", "stagger" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Open Tessent for both runs")
        box.setText("Open a Tessent Visualizer session for run A and for "
                    "run B?")
        box.setInformativeText(
            "Loading two designs at the same time doubles the memory and load "
            "on this machine. One after another starts the second session "
            "once the first has loaded (recommended).")
        stagger = box.addButton("One after another", QMessageBox.AcceptRole)
        together = box.addButton("Both now", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(stagger)
        box.exec()
        clicked = box.clickedButton()
        return ("stagger" if clicked is stagger
                else "together" if clicked is together else "cancel")

    def _on_baseline_evidence(self, data: dict) -> None:
        """Run A's measurement: kept with the comparison, never in B's plan."""
        report = self._report
        if report is None:
            return
        current = dict(getattr(report, "investigation", None) or {})
        current["compare_tool_evidence"] = dict(data)
        report.investigation = current
        self.notify("Tessent measured run A (baseline); kept with the "
                    "comparison.", "ok", status=False)

    # ------------------------------------------------------------------
    # Reopen on a heavier machine
    # ------------------------------------------------------------------
    def _work_estimate(self) -> machine.Estimate:
        """Memory the open work needs: the analysed run(s) and the compared."""
        paths = []
        reports = [p.get("report") for p in self._partitions] or [self._report]
        reports += [r for r in self.compare_panel.reports()
                    if r is not None and all(r is not x for x in reports)]
        for rep in reports:
            sources = dict(getattr(rep, "sources", None) or {})
            if sources.get("faults"):
                paths.append((sources["faults"], sources.get("netlist", "")))
        if not paths and self.faults_picker.path():
            paths.append((self.faults_picker.path(),
                          self.netlist_picker.path()))
        return machine.combine([machine.estimate_analysis(f, n)
                                for f, n in paths])

    def _snapshot_parents(self) -> List[str]:
        runs = []
        for rep in [self._report, *self.compare_panel.reports()]:
            sources = dict(getattr(rep, "sources", None) or {})
            runs += [sources.get("faults") or "", sources.get("netlist") or ""]
        runs += [self.faults_picker.path(), self.netlist_picker.path()]
        return relocate.snapshot_parents([p for p in runs if p], _REPO_ROOT)

    def open_reopen_dialog(self) -> None:
        """Ask where to reopen, then hand the work over to that machine."""
        if self._work_running():
            QMessageBox.information(
                self, "Reopen on a heavier machine",
                "Wait for the running analysis, comparison or agent turn to "
                "finish (or stop it) first, so nothing is lost.")
            return
        from .reopen_dialog import ReopenDialog
        dialog = ReopenDialog(self, machine.probe(), self._work_estimate(),
                              self._snapshot_parents(),
                              self._settings.reopen_target)
        if dialog.exec() != QDialog.Accepted:
            return
        target = dialog.target()
        if target["method"] == "ssh" and not target["host"]:
            self._error("Enter the host to reopen on.")
            return
        self._settings.reopen_target = dict(target)
        self._save_settings()
        self._start_handoff("heavy", target)

    def on_reopen_in_cthai(self) -> None:
        if self._work_running():
            QMessageBox.information(
                self, "Reopen in Cth.ai",
                "An analysis, comparison or agent run is still going. Wait "
                "for it to finish (or stop it), then try again.")
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Reopen in Cth.ai")
        box.setText("Reopen the app inside Cth.ai so free models answer "
                    "faster?")
        box.setInformativeText(
            "A new window opens inside the Cth.ai setup. This takes about a "
            "minute and shows the CTH.ai splash screen once. This window "
            "stays open until the new one has loaded your work, then it "
            "closes.\n\n"
            "Carried over: the report and all partitions, the partitions "
            "still queued, your edits and "
            "waivers, the agent's diagnosis, chat, trace, findings and "
            "fix-plan edits, a question typed but not sent, the compared "
            "runs, the input files, settings, window layout, the "
            "selected model, your sign-in, the open tab, and the connection "
            "to a running "
            "Tessent Visualizer session (it stays open).\n\n"
            "Not carried over: undo history. The agent continues the "
            "conversation in a new session with the earlier chat as "
            "context.")
        go = box.addButton("Reopen in Cth.ai", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() is not go:
            return
        self._start_reopen()

    def _start_reopen(self) -> None:
        self._start_handoff("cthai")

    def suggest_cthai(self) -> bool:
        """Once at start-up: offer to reopen inside Cth.ai for free models."""
        if not self.agent_panel.should_suggest_cthai():
            return False
        if self.agent_panel.ask_reopen_in_cthai():
            self._start_reopen()
        return True

    def _handoff_queue(self) -> List[dict]:
        return [{"name": p.name, "netlist": p.inputs.netlist_path,
                 "faults": p.inputs.faults_path,
                 "constraints": p.inputs.constraints_path or "",
                 "fault_model": p.inputs.fault_model or ""}
                for p in self._queued]

    def _start_handoff(self, reason: str,
                       target: Optional[dict] = None) -> None:
        """Open a new window on the saved work; this one closes once it has
        loaded. *reason* is "cthai" (inside the Cth.ai setup), "update", or
        "heavy" (on another machine, *target* from the reopen dialog)."""
        prepared = self._prepare_handoff(reason, target)
        if prepared is not None:
            self._launch_handoff(prepared)

    def _prepare_handoff(self, reason: str,
                         target: Optional[dict] = None) -> Optional[dict]:
        """Save the open work and build the new window's command, without
        starting it. None, after telling the user, when that failed; then
        nothing is left behind and this window carries on."""
        text = _HANDOFF_TEXT[reason]
        manifest = None
        job = None
        try:
            if self._report is not None:
                self._report.investigation = (
                    self.agent_panel.export_investigation())
            self.save_layout()
            self._save_settings()
            # The GitHub token and the API key are never written into the
            # snapshot; they travel to the new process in memory (the token
            # also into the store when remembered). Another machine cannot
            # inherit memory: there each is a 0600 file.
            token = self.agent_panel.handoff_token()
            api_key = self.agent_panel.handoff_api_key()
            if reason == "heavy":
                ward = Path((target or {}).get("folder") or "")
                if not str(ward):
                    raise ValueError("no folder was chosen for the saved work")
            else:
                ward = (updater.handoff_dir() if reason == "update"
                        else cth_models.ward_dir())
            manifest = reopen.write_snapshot(
                ward, self._partitions, self._active_idx, self._report,
                self._base_report,
                self.tabs.tabText(self.tabs.currentIndex()).replace("&&", "&"),
                visualizer=self.visualizer_panel.export_live_session(),
                reason=reason, compare=self.compare_panel.export_state(),
                vis_forms=self.visualizer_panel.export_launch_forms(),
                token=token if reason == "heavy" else "",
                queue=self._handoff_queue(),
                chat_draft=self.agent_panel.chat_draft(),
                api_key=api_key if reason == "heavy" else "")
            cwd = None
            if reason == "heavy":
                folder = manifest.parent
                extra = {"COPILOT_HOME": os.environ.get("COPILOT_HOME", "")}
                if token:
                    extra[credentials.HANDOFF_FILE_ENV] = str(
                        folder / reopen.TOKEN_FILE)
                if api_key:
                    extra[credentials.HANDOFF_API_KEY_FILE_ENV] = str(
                        folder / reopen.API_KEY_FILE)
                script = relocate.write_reopen_script(
                    str(folder), str(manifest), sys.executable, _REPO_ROOT,
                    environ=extra)
                if target.get("method") == "ssh":
                    argv = relocate.ssh_argv(target.get("host", ""), script)
                    log_path = folder / "ssh.out"
                else:
                    argv = relocate.netbatch_argv(
                        script, int(target.get("memory_gb") or 64),
                        int(target.get("cores") or 1))
                    log_path = folder / relocate.REOPEN_JOB_FILE
                    job = {"file": str(log_path), "id": "", "seen": False,
                           "status": None, "last": 0.0, "busy": False}
                env = dict(os.environ)
                credentials.handoff_env(env, "")
            elif reason == "update":
                argv, env = updater.restart_command(
                    str(manifest), sys.executable, _REPO_ROOT)
                cwd = _REPO_ROOT
            else:
                argv = cth_models.reopen_argv(
                    str(manifest), sys.executable, _REPO_ROOT,
                    os.environ.get("COPILOT_HOME", ""))
                env = cth_models.route_env(dict(os.environ),
                                           cth_models.Route(cth_models.SETUP))
            if reason != "heavy":
                credentials.handoff_env(env, token, api_key)
                log_path = ward / "reopen.log"
        except Exception as exc:  # noqa: BLE001 - this window must carry on
            logger.exception("Could not prepare the hand-off (%s)", reason)
            if manifest is not None:
                reopen.discard(manifest)
            self._error(f"{text['start_failed']}:\n{exc}\n\n"
                        "Nothing was lost: keep working here.")
            return None
        return {"reason": reason, "text": text, "manifest": manifest,
                "argv": argv, "env": env, "cwd": cwd, "log_path": log_path,
                "job": job}

    def _launch_handoff(self, prepared: dict) -> bool:
        """Start the new window on a prepared snapshot and wait for it."""
        text = prepared["text"]
        manifest = prepared["manifest"]
        log_path = prepared["log_path"]
        try:
            with open(log_path, "wb") as log:
                proc = subprocess.Popen(
                    prepared["argv"], stdin=subprocess.DEVNULL, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=True,
                    env=prepared["env"], cwd=prepared["cwd"])
        except (OSError, ValueError) as exc:
            reopen.discard(manifest)
            self._error(f"{text['start_failed']}:\n{exc}\n\n"
                        "Nothing was lost: keep working here.")
            return False
        dialog = QProgressDialog(text["opening"], "Cancel", 0, 0, self)
        dialog.setWindowTitle(text["title"])
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumDuration(0)
        timer = QTimer(self)
        timer.setInterval(self.REOPEN_POLL_MS)
        self._reopen_state = {"proc": proc, "manifest": manifest,
                              "log": log_path, "dialog": dialog,
                              "timer": timer, "start": time.monotonic(),
                              "text": text, "job": prepared["job"]}
        dialog.canceled.connect(self._cancel_reopen)
        timer.timeout.connect(self._poll_reopen)
        timer.start()
        dialog.show()
        return True

    def _end_reopen(self) -> Optional[dict]:
        st = getattr(self, "_reopen_state", None)
        self._reopen_state = None
        if st is None:
            return None
        st["timer"].stop()
        st["dialog"].canceled.disconnect(self._cancel_reopen)
        st["dialog"].close()
        return st

    @staticmethod
    def _stop_reopen_proc(proc) -> None:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def _cancel_reopen(self) -> None:
        st = self._end_reopen()
        if st is None:
            return
        self._stop_reopen_proc(st["proc"])
        job = st.get("job") or {}
        if job.get("id"):
            try:
                subprocess.Popen(job_remove_argv(job["id"]),
                                 stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            except (OSError, LaunchInputError):
                logger.warning("Could not remove Netbatch job %s", job["id"])
        reopen.discard(st["manifest"])
        self.statusBar().showMessage(st["text"]["cancelled"])

    def _poll_reopen_job(self, st: dict, rc: Optional[int]) -> Optional[str]:
        """Track the queued Netbatch job; a failure message, or None."""
        job = st["job"]
        if not job["id"]:
            job["id"] = read_job_id(job["file"])
        if not job["id"]:
            if rc is not None:
                return ("Netbatch did not accept the job:\n"
                        + reopen.log_tail(Path(job["file"])))
            return None
        found = job["status"]
        if found is not None:
            job["seen"] = True
        elif job["seen"]:
            return (f"Netbatch job {job['id']} ended before the new window "
                    "opened.")
        now = time.monotonic()
        if not job["busy"] and now - job["last"] >= 30.0:
            job["busy"], job["last"] = True, now

            def _query(job_id: str = job["id"]) -> None:
                try:
                    out = subprocess.run(job_status_argv(job_id),
                                         capture_output=True, text=True,
                                         timeout=60).stdout
                    job["status"] = parse_job_status(out, job_id)
                except (OSError, subprocess.TimeoutExpired, LaunchInputError):
                    pass
                job["busy"] = False

            threading.Thread(target=_query, daemon=True).start()
        return None

    def _poll_reopen(self) -> None:
        st = getattr(self, "_reopen_state", None)
        if st is None:
            return
        manifest = st["manifest"]
        if reopen.is_ready(manifest):
            self._end_reopen()
            reopen.discard(manifest)
            self.close()
            return
        failed = reopen.failure(manifest)
        rc = st["proc"].poll()
        waited = time.monotonic() - st["start"]
        started = reopen.is_started(manifest)
        if st.get("job") is not None and failed is None and not started:
            why = self._poll_reopen_job(st, rc)
            if why is None:
                job = st["job"]
                status, detail = job["status"] or ("submitted", "")
                st["dialog"].setLabelText(
                    (f"Netbatch job {job['id']}: {status}"
                     + (f" ({detail})" if detail else "")
                     if job["id"] else "Submitting to Netbatch…")
                    + f" — {int(waited // 60)} min\nThe new window opens "
                    "once the job starts; this one closes when it has "
                    "loaded your work. Cancel removes the job.")
                return
            failed = why
        # A Netbatch submission exits once queued; the job runs the window.
        running = rc is None or st.get("job") is not None
        if failed is None and running and (started
                                           or waited < reopen.TIMEOUT_S):
            st["dialog"].setLabelText(
                (f"The new window is open and loading your work… "
                 f"{int(waited)}s\nLarge reports can take a few minutes."
                 if started else
                 f"{st['text']['opening']} {int(waited)}s")
                + "\nThis window closes once the new one has loaded your "
                "work.")
            return
        self._end_reopen()
        self._stop_reopen_proc(st["proc"])
        reopen.discard(manifest)
        if failed is not None:
            why = "The new window could not load your work:\n" + failed
        elif rc is not None:
            why = (f"The new window closed (exit status {rc}) before it had "
                   "loaded your work." if started else
                   f"{st['text']['ended']} (exit status {rc}) before the "
                   "new window opened.")
        else:
            why = (f"The new window did not open within "
                   f"{reopen.TIMEOUT_S // 60} minutes.")
        self._error(why + "\n\nNothing was lost: keep working here.\n\n"
                    f"Log: {st['log']}\n" + reopen.log_tail(st["log"]))

    def restore_snapshot(self, manifest: str) -> bool:
        """Load the work the previous window handed over, then tell it."""
        t0 = time.monotonic()
        try:
            reopen.note("loading the saved work")
            snap = reopen.read_snapshot(manifest)
            reopen.note(f"read {len(snap['partitions'])} report(s) in "
                        f"{time.monotonic() - t0:.1f}s")
            self._restore_work(snap)
        except Exception as exc:  # noqa: BLE001 - the old window must hear
            logger.exception("Could not restore the handed-over work")
            reopen.mark_failed(manifest, f"{type(exc).__name__}: {exc}")
            QTimer.singleShot(0, self.close)
            return False
        reopen.note(f"restored in {time.monotonic() - t0:.1f}s")
        if not reopen.mark_ready(manifest):
            # It cancelled or timed out, removed the snapshot and stays open.
            reopen.note("the previous window is no longer waiting")
            self.notify("Your work is loaded here, but the previous window "
                        "stopped waiting and is still open. Close the one "
                        "you do not need.", "warn", msec=20000)
            return True
        if snap.get("reason") == "update":
            self.notify(f"Updated to version {__version__}.", "ok",
                        action="What's new", callback=self.show_update_dialog,
                        msec=10000)
        elif snap.get("reason") == "heavy":
            info = machine.probe()
            text = (f"Reopened on {info.host} ({machine.gb(info.limit)} of "
                    "memory).")
            if snap.get("visualizer"):
                text += (" Tessent sessions from the previous machine stay "
                         "open there but cannot be reached from here; "
                         "relaunch them from the Tessent Visualizer tab.")
            self.notify(text, "ok", msec=15000)
        elif cth_models.find_wrapper():
            self.notify("Reopened inside Cth.ai — free models now answer "
                        "without the extra setup delay.", "ok", msec=8000)
        else:
            self.notify("Reopened, but the Cth.ai 'copilot' command was not "
                        "found, so free models still enter the setup on "
                        "each call.", "warn", msec=12000)
        return True

    def _restore_work(self, snap: dict) -> None:
        parts = snap["partitions"]
        if parts:
            self._clear_undo()
            if snap["multi"]:
                self._partitions = parts
                self._active_idx = -1
                self._populate_partition_selector()
                self._set_active_partition(min(snap["active"], len(parts) - 1))
            else:
                self._reset_partitions()
                self._base_report = parts[0]["base_report"]
                self._apply_report(parts[0]["report"])
            self._after_new_report()
        for entry in snap.get("queue") or []:
            if entry.get("netlist") and entry.get("faults"):
                self._queue_partition(
                    str(entry["netlist"]), str(entry["faults"]),
                    str(entry.get("constraints") or "") or None,
                    str(entry.get("fault_model") or "") or None,
                    str(entry.get("name") or ""))
        if snap.get("queue"):
            reopen.note(f"restored {len(self._queued)} queued partition(s)")
        if snap.get("chat_draft"):
            self.agent_panel.set_chat_draft(snap["chat_draft"])
        if snap.get("vis_forms"):
            self.visualizer_panel.restore_launch_forms(snap["vis_forms"])
        if snap.get("compare"):
            self.compare_panel.restore_state(snap["compare"])
            reopen.note("restored the run comparison")
        vis = snap.get("visualizer")
        # A session listens only to the machine that launched it.
        if vis and snap.get("reason") != "heavy":
            attached = self.visualizer_panel.attach_live_session(vis)
            reopen.note("re-attached to the running Tessent session"
                        if attached else
                        "could not re-attach to the Tessent session")
        if snap["tab"]:
            # Snapshots from versions before the rename use the old title.
            self._switch_to_tab({"AI Debug Agent": "Agent Smith"}.get(
                snap["tab"], snap["tab"]))

    def sweep_handoffs(self, keep: Optional[str] = None) -> None:
        """Remove snapshot folders that a crashed hand-off left behind."""
        try:
            parents = [updater.handoff_dir(), cth_models.ward_dir(),
                       *self._snapshot_parents()]
            folder = (self._settings.reopen_target or {}).get("folder")
            if folder:
                parents.append(folder)
            reopen.sweep(parents, keep=keep)
        except Exception:  # noqa: BLE001 - housekeeping must never matter
            logger.exception("Could not clean up old hand-off folders")

    def _error(self, message: str) -> None:
        QMessageBox.critical(self, "Error", message)


def run(restore: Optional[str] = None) -> int:
    if restore and not os.path.isfile(restore):
        # The window that asked for this one cancelled or gave up meanwhile.
        reopen.note("the saved work is gone (the hand-off was cancelled); "
                    "not opening a window")
        return 0
    app = QApplication.instance() or QApplication([])
    # The whole UI is English text; never mirror it because of an RTL locale.
    app.setLayoutDirection(Qt.LeftToRight)
    if restore:
        reopen.note("building the window")
    window = MainWindow()
    # Reopen where the user left it; first launch starts maximised because on
    # remote displays a broken title-bar maximise button leaves it small.
    if window.restore_layout():
        window.show()
    else:
        window.showMaximized()
    if restore:
        reopen.note("window shown")
        reopen.mark_started(restore)
        QTimer.singleShot(0, lambda: window.restore_snapshot(restore))
    else:
        QTimer.singleShot(1500, window.suggest_cthai)
    QTimer.singleShot(800, window.auto_check_sign_in)
    QTimer.singleShot(2500, window.check_machine_at_startup)
    QTimer.singleShot(6000, partial(window.sweep_handoffs, restore))
    return app.exec()
