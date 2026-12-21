"""The Compare Runs tab: two runs side by side and why coverage moved.

Run A (baseline) and run B (new) are each either a set of files analysed
here, a saved report, or the analysis open in the main window. The panel
runs the deterministic comparison off the GUI thread and shows it in
sub-tabs; the main window hands the result to the AI agent on request.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..analysis import run_compare
from ..analysis.run_compare import CAUSES, PrefixRename, RunSide
from ..reporting import compare_report
from . import theme

logger = logging.getLogger(__name__)

SOURCE_FILES = "files"
SOURCE_REPORT = "report"
SOURCE_CURRENT = "current"
SOURCES = (SOURCE_FILES, SOURCE_REPORT, SOURCE_CURRENT)

#: The fault-moves table shows at most this many rows; filters narrow it.
MAX_MOVE_ROWS = 2000

_DIRECTION_LABELS = {"worse": "Became loss", "better": "Stopped being loss",
                     "reclassified": "Changed category"}


class CompareCancelled(Exception):
    """Raised from the progress callback when the user cancels."""


class _Relay(QObject):
    discovered = Signal(str, str, object)


class _CompareWorker(QObject):
    """Loads/analyses both sides, then compares them."""

    progress = Signal(str)
    finished = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, specs: Dict[str, Dict[str, Any]],
                 reports: Dict[str, Any],
                 renames: Optional[List[PrefixRename]]) -> None:
        super().__init__()
        self._specs = specs
        self._reports = dict(reports)
        self._renames = renames
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()

    def _check(self) -> None:
        if self._stop.is_set():
            raise CompareCancelled()

    def _load(self, tag: str, spec: Dict[str, Any]) -> Any:
        if tag in self._reports and self._reports[tag] is not None:
            return self._reports[tag]
        source = spec["source"]
        if source == SOURCE_REPORT:
            from ..reporting.session_report import load_report
            self.progress.emit(f"Run {tag.upper()}: loading the saved report")
            return load_report(spec["report"])
        from ..app import AnalysisInputs, analyze_paths

        def progress(_done, _total, msg):
            self._check()
            self.progress.emit(f"Run {tag.upper()}: {msg}")
        return analyze_paths(AnalysisInputs(spec["netlist"], spec["faults"],
                                            spec.get("constraints") or None),
                             progress=progress)

    def run(self) -> None:
        try:
            reports = {}
            for tag in ("a", "b"):
                self._check()
                report = self._load(tag, self._specs[tag])
                self._check()
                if getattr(report, "netlist_digest", None) is None:
                    self.progress.emit(f"Run {tag.upper()}: summarising the "
                                       "netlist")
                    run_compare.ensure_digest(report)
                reports[tag] = report
            self._check()
            comp = run_compare.compare_runs(
                RunSide(self._specs["a"]["label"], reports["a"],
                        self._specs["a"]["source"],
                        self._specs["a"].get("report", "")),
                RunSide(self._specs["b"]["label"], reports["b"],
                        self._specs["b"]["source"],
                        self._specs["b"].get("report", "")),
                renames=self._renames,
                progress=lambda m: self.progress.emit(m))
        except CompareCancelled:
            self.cancelled.emit()
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("Run comparison failed")
            self.failed.emit(str(exc))
            return
        self.finished.emit({"comparison": comp, "a": reports["a"],
                            "b": reports["b"]})


# ---------------------------------------------------------------------------
# One side
# ---------------------------------------------------------------------------
class CompareSide(QGroupBox):
    """Inputs for one run: files, a saved report, or the current analysis."""

    changed = Signal()

    def __init__(self, tag: str, title: str, parent=None) -> None:
        super().__init__(title, parent)
        self.tag = tag
        self._current_label = ""
        self._auto: Dict[str, str] = {}
        self._relay = _Relay()
        self._relay.discovered.connect(self._apply_discovery)
        #: Tests set this to run the input search on the calling thread.
        self.discovery_sync = False

        v = QVBoxLayout(self)
        row = QHBoxLayout()
        self.source_group = QButtonGroup(self)
        self.source_buttons: Dict[str, QRadioButton] = {}
        for source, label, tip in (
                (SOURCE_FILES, "Analyze files",
                 "Netlist + fault list + constraints of this run; they are "
                 "analysed when you press Compare."),
                (SOURCE_REPORT, "Saved report",
                 "A report saved earlier with Save Report (.json)."),
                (SOURCE_CURRENT, "Current analysis",
                 "The analysis open in the main window right now.")):
            btn = QRadioButton(label)
            btn.setToolTip(tip)
            self.source_group.addButton(btn)
            self.source_buttons[source] = btn
            row.addWidget(btn)
            btn.toggled.connect(self._on_source_toggled)
        row.addStretch(1)
        v.addLayout(row)

        form = QFormLayout()
        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText("a short name, e.g. the run folder")
        self.label_edit.textChanged.connect(lambda *_: self.changed.emit())
        form.addRow("Name:", self.label_edit)
        v.addLayout(form)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_files_page())
        self.stack.addWidget(self._build_report_page())
        self.stack.addWidget(self._build_current_page())
        v.addWidget(self.stack)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        self.source_buttons[SOURCE_FILES].setChecked(True)

    # -- pages -------------------------------------------------------------
    def _path_row(self, form: QFormLayout, label: str, key: str,
                  caption: str, filt: str) -> QLineEdit:
        edit = QLineEdit()
        edit.textChanged.connect(lambda *_: self.changed.emit())
        btn = QToolButton()
        btn.setText("…")
        btn.setToolTip(f"Browse for the {label.lower().rstrip(':')}")
        btn.clicked.connect(lambda: self._browse(edit, caption, filt))
        note = QLabel("")
        note.setWordWrap(True)
        note.setStyleSheet("color: #666666; font-size: small;")
        note.setVisible(False)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        h = QHBoxLayout()
        h.addWidget(edit, 1)
        h.addWidget(btn)
        hv.addLayout(h)
        hv.addWidget(note)
        form.addRow(label, holder)
        setattr(self, f"{key}_note", note)
        return edit

    def _build_files_page(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        self.netlist_edit = self._path_row(
            form, "Netlist:", "netlist", "Netlist of this run",
            "Verilog (*.v *.v.gz *.vg *.gz);;All files (*)")
        self.faults_edit = self._path_row(
            form, "Fault list:", "faults", "Fault list of this run",
            "Fault lists (*.mtfi *.mtfi.gz *.faults *.gz *.txt);;"
            "All files (*)")
        self.constraints_edit = self._path_row(
            form, "Constraints:", "constraints",
            "Constraint dofile of this run (optional)",
            "Dofiles (*.do *.tcl *.dofile);;All files (*)")
        self.netlist_edit.editingFinished.connect(self._on_netlist_set)
        for key, edit in (("faults", self.faults_edit),
                          ("constraints", self.constraints_edit)):
            edit.textEdited.connect(lambda *_a, k=key: self._clear_auto(k))
        return page

    def _build_report_page(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(0, 0, 0, 0)
        self.report_edit = self._path_row(
            form, "Report:", "report", "Saved report of this run",
            "ATPG report (*.json);;All files (*)")
        hint = QLabel("A saved report stores only its coverage-loss faults, "
                      "so faults it detected show as \u201cnot loss\u201d "
                      "without a class.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #666666; font-size: small;")
        form.addRow("", hint)
        return page

    def _build_current_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        self.current_info = QLabel("")
        self.current_info.setWordWrap(True)
        v.addWidget(self.current_info)
        v.addStretch(1)
        return page

    # -- behaviour -----------------------------------------------------------
    def _browse(self, edit: QLineEdit, caption: str, filt: str) -> None:
        start = edit.text().strip() or os.getcwd()
        path, _ = QFileDialog.getOpenFileName(self, caption, start, filt)
        if path:
            edit.setText(path)
            if edit is self.netlist_edit:
                self._on_netlist_set()
            elif edit is self.report_edit and not self.label_edit.text():
                self.label_edit.setText(_label_from_path(path))

    def _on_source_toggled(self, *_args) -> None:
        self.stack.setCurrentIndex(SOURCES.index(self.source()))
        self.changed.emit()

    def source(self) -> str:
        for source, btn in self.source_buttons.items():
            if btn.isChecked():
                return source
        return SOURCE_FILES

    def set_source(self, source: str) -> None:
        if source in self.source_buttons:
            self.source_buttons[source].setChecked(True)

    def set_current_label(self, label: str) -> None:
        self._current_label = label
        self.current_info.setText(
            f"Uses the analysis open now: <b>{label}</b>." if label else
            "No analysis is open in the main window. Analyze or load one "
            "first, or pick another source.")

    def _clear_auto(self, key: str) -> None:
        self._auto.pop(key, None)
        getattr(self, f"{key}_note").setVisible(False)

    def _on_netlist_set(self) -> None:
        path = self.netlist_edit.text().strip()
        if not self.label_edit.text().strip() and path:
            self.label_edit.setText(_label_from_path(path))
        if (not path or not os.path.isfile(path)
                or os.environ.get("ATPG_INPUT_DISCOVERY", "1").strip() == "0"):
            return
        from ..analysis.input_discovery import discover_inputs
        if self.discovery_sync:
            self._apply_discovery(self.tag, path, discover_inputs(path))
            return
        relay = self._relay
        tag = self.tag

        def work() -> None:
            try:
                result = discover_inputs(path)
                relay.discovered.emit(tag, path, result)
            except Exception:  # noqa: BLE001 - a search must never break the form
                logger.exception("Searching for inputs next to %s failed", path)

        threading.Thread(target=work, name="compare-discovery",
                         daemon=True).start()

    def _apply_discovery(self, _tag: str, netlist: str, result: Any) -> None:
        if netlist != self.netlist_edit.text().strip():
            return
        for key, edit, choice in (("faults", self.faults_edit, result.faults),
                                  ("constraints", self.constraints_edit,
                                   result.constraints)):
            if choice is None:
                continue
            if edit.text().strip() and key not in self._auto:
                continue
            edit.setText(choice.path)
            self._auto[key] = choice.path
            note = getattr(self, f"{key}_note")
            note.setText("Found next to the netlist"
                         + (f" \u2014 {choice.note}" if choice.note else "")
                         + ". Change it if it is not this run's file.")
            note.setVisible(True)

    def spec(self) -> Dict[str, Any]:
        return {
            "source": self.source(),
            "label": self.label_edit.text().strip(),
            "netlist": self.netlist_edit.text().strip(),
            "faults": self.faults_edit.text().strip(),
            "constraints": self.constraints_edit.text().strip(),
            "report": self.report_edit.text().strip(),
        }

    def set_spec(self, spec: Dict[str, Any]) -> None:
        self.set_source(spec.get("source", SOURCE_FILES))
        self.label_edit.setText(spec.get("label", ""))
        for key in ("netlist", "faults", "constraints", "report"):
            getattr(self, f"{key}_edit").setText(spec.get(key, ""))
        self._auto.clear()
        for key in ("netlist", "faults", "constraints", "report"):
            getattr(self, f"{key}_note").setVisible(False)

    def problem(self, current_available: bool) -> str:
        """Why this side cannot be compared yet, or ''."""
        s = self.spec()
        name = f"Run {self.tag.upper()}"
        if s["source"] == SOURCE_CURRENT:
            return "" if current_available else (
                f"{name}: no analysis is open in the main window.")
        if s["source"] == SOURCE_REPORT:
            if not s["report"]:
                return f"{name}: choose a saved report."
            if not os.path.isfile(s["report"]):
                return f"{name}: report not found: {s['report']}"
            return ""
        for key, label in (("netlist", "netlist"), ("faults", "fault list")):
            if not s[key]:
                return f"{name}: choose the {label}."
            if not os.path.exists(s[key]):
                return f"{name}: {label} not found: {s[key]}"
        if s["constraints"] and not os.path.isfile(s["constraints"]):
            return f"{name}: constraint file not found: {s['constraints']}"
        return ""

    def resolved_label(self) -> str:
        s = self.spec()
        if s["label"]:
            return s["label"]
        if s["source"] == SOURCE_CURRENT:
            return self._current_label or f"run {self.tag.upper()}"
        path = s["report"] if s["source"] == SOURCE_REPORT else s["netlist"]
        return _label_from_path(path) or f"run {self.tag.upper()}"


def _label_from_path(path: str) -> str:
    if not path:
        return ""
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))
    base = os.path.basename(path)
    for ext in (".json", ".v.gz", ".gz", ".v"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return f"{parent}/{base}" if parent else base


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------
class ComparePanel(QWidget):
    """Inputs for two runs, the comparison, and its results."""

    config_changed = Signal()
    status_message = Signal(str)
    #: (comparison, A report, B report, B source)
    explain_requested = Signal(object, object, object, str)
    signal_inspect_requested = Signal(str)
    #: Open Tessent Visualizer for these sides ("a", "b"), in this order.
    open_tessent_requested = Signal(list)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._current: Callable[[], Tuple[str, Any]] = lambda: ("", None)
        self._answer: Callable[[], str] = lambda: ""
        self._comparison: Optional[run_compare.Comparison] = None
        self._reports: Dict[str, Any] = {"a": None, "b": None}
        self._loaded_specs: Dict[str, Dict[str, Any]] = {}
        self._thread: Optional[QThread] = None
        self._worker: Optional[_CompareWorker] = None
        self._move_rows: List[run_compare.FaultMove] = []
        self._tessent_status: Callable[[set], str] = lambda _keys: ""
        self._memory_check: Callable[[List[Tuple[str, str]]], bool] = (
            lambda _paths: True)
        self._build()

    # -- layout --------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        intro = QLabel(
            "Find out why coverage dropped or rose between two ATPG runs and "
            "what to do about it. Follow the steps: <b>1</b> choose the "
            "earlier run, <b>2</b> choose the new run, <b>3</b> compare, "
            "<b>4</b> ask Agent Smith. You do not need to run the agent "
            "first.")
        intro.setWordWrap(True)
        outer.addWidget(intro)

        sides = QHBoxLayout()
        self.side_a = CompareSide("a", "1 \u00b7 Run A \u2014 Baseline (before)")
        self.side_b = CompareSide("b", "2 \u00b7 Run B \u2014 New (after)")
        self.swap_btn = QPushButton("\u21c4")
        self.swap_btn.setToolTip("Swap A and B")
        self.swap_btn.setFixedWidth(36)
        self.swap_btn.clicked.connect(self.swap_sides)
        sides.addWidget(self.side_a, 1)
        sides.addWidget(self.swap_btn, 0, Qt.AlignVCenter)
        sides.addWidget(self.side_b, 1)
        outer.addLayout(sides)
        for side in (self.side_a, self.side_b):
            side.changed.connect(self._on_inputs_changed)
        outer.addWidget(self._build_tessent_box())
        self.hint_label = QLabel("")
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: #0b5394;")
        self.hint_label.setVisible(False)
        outer.addWidget(self.hint_label)

        self.matching_box = self._build_matching_box()
        self.matching_box.setVisible(False)
        outer.addWidget(self.matching_box)

        row = QHBoxLayout()
        self.compare_btn = QPushButton("3 \u00b7 \u25b6 Compare")
        self.compare_btn.setToolTip(
            "Analyse whatever needs analysing, then compare A with B.")
        self.compare_btn.clicked.connect(self.on_compare)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.on_cancel)
        self.explain_btn = QPushButton("4 \u00b7 Ask Agent Smith")
        self.explain_btn.setToolTip(
            "Available after step 3. Opens run B in the main tabs and starts "
            "Agent Smith on the comparison: why coverage changed and how to "
            "close the gap. Ask follow-up questions in its chat.")
        self.explain_btn.setEnabled(False)
        self.explain_btn.clicked.connect(self.on_explain)
        self.export_btn = QToolButton()
        self.export_btn.setText("Export \u25be")
        self.export_btn.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.export_btn)
        self.export_html_action = menu.addAction("HTML comparison report…")
        self.export_html_action.triggered.connect(
            lambda *_: self.on_export("html"))
        self.export_md_action = menu.addAction("Markdown comparison report…")
        self.export_md_action.triggered.connect(
            lambda *_: self.on_export("md"))
        self.export_btn.setMenu(menu)
        self.export_btn.setEnabled(False)
        for w in (self.compare_btn, self.cancel_btn, self.explain_btn,
                  self.export_btn):
            row.addWidget(w)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        self.progress.setMaximumWidth(140)
        row.addWidget(self.progress)
        self.state_label = QLabel("")
        self.state_label.setWordWrap(True)
        row.addWidget(self.state_label, 1)
        outer.addLayout(row)

        self.results = QTabWidget()
        self.overview_view = QTextBrowser()
        self.overview_view.setOpenLinks(False)
        self.overview_view.anchorClicked.connect(self._on_overview_link)
        self.results.addTab(self.overview_view, "Overview")
        self.results.addTab(self._build_gap_page(), "Gap plan")
        self.results.addTab(self._build_moves_page(), "Fault moves")
        self.categories_table = self._table(
            ["Category", "Role", "A", "B", "Change", "Moved in",
             "Moved out", "Main cause in", "Main cause out"])
        self.results.addTab(self.categories_table, "Categories")
        self.constraints_table = self._table(
            ["Status", "Directive", "Signal / option", "In A", "In B",
             "Faults made worse", "Faults made better"])
        self.results.addTab(self.constraints_table, "Constraints")
        self.netlist_view = QTextBrowser()
        self.results.addTab(self.netlist_view, "Netlist")
        self.hotspots_table = self._table(
            ["Hierarchy", "Loss in A", "Loss in B", "Change"])
        self.results.addTab(self.hotspots_table, "Hotspots")
        outer.addWidget(self.results, 1)
        self._show_empty()

    def _build_tessent_box(self) -> QWidget:
        box = QGroupBox("Tessent Visualizer for each run (optional)")
        box.setToolTip(
            "A Tessent session per run lets you look at both, and lets Agent "
            "Smith run the same command in both to see where coverage was "
            "lost or gained.")
        row = QHBoxLayout(box)
        self.tessent_labels: Dict[str, QLabel] = {}
        self.tessent_btns: Dict[str, QPushButton] = {}
        for tag in ("a", "b"):
            label = QLabel("")
            btn = QPushButton(f"Open for run {tag.upper()}")
            btn.clicked.connect(lambda _c=False, t=tag:
                                self.open_tessent_requested.emit([t]))
            self.tessent_labels[tag] = label
            self.tessent_btns[tag] = btn
            row.addWidget(label, 1)
            row.addWidget(btn)
        self.tessent_both_btn = QPushButton("Open both…")
        self.tessent_both_btn.clicked.connect(
            lambda: self.open_tessent_requested.emit(["a", "b"]))
        row.addWidget(self.tessent_both_btn)
        self.refresh_tessent()
        return box

    def set_tessent_status_provider(self, provider: Callable[[set], str]
                                    ) -> None:
        """*provider(run keys)* -> "live", "starting" or ""."""
        self._tessent_status = provider
        self.refresh_tessent()

    def set_memory_check(self, check: Callable[[List[Tuple[str, str]]], bool]
                         ) -> None:
        """*check([(faults, netlist), ...])* -> go ahead?"""
        self._memory_check = check

    def run_info(self, tag: str) -> Dict[str, str]:
        """Label, fault list, netlist and run folder of side *tag*."""
        side = self.side_a if tag == "a" else self.side_b
        spec = side.spec()
        report = self._reports.get(tag)
        if report is None and spec["source"] == SOURCE_CURRENT:
            report = self._current()[1]
        sources = dict(getattr(report, "sources", None) or {})
        faults = sources.get("faults") or (
            spec["faults"] if spec["source"] == SOURCE_FILES else "")
        netlist = sources.get("netlist") or (
            spec["netlist"] if spec["source"] == SOURCE_FILES else "")
        vis = getattr(report, "visualizer_config", None) or {}
        run_dir = str(vis.get("run_dir", "") or "") if isinstance(vis, dict) else ""
        return {"label": side.resolved_label(), "faults": faults or "",
                "netlist": netlist or "", "run_dir": run_dir,
                "source": spec["source"]}

    def run_keys(self, tag: str) -> set:
        from .visualizer_panel import run_keys
        info = self.run_info(tag)
        return run_keys(info["run_dir"], info["faults"])

    def refresh_tessent(self) -> None:
        """Offer a session for each run that has none."""
        states = {}
        for tag in ("a", "b"):
            keys = self.run_keys(tag)
            state = self._tessent_status(keys) if keys else ""
            states[tag] = state
            label = self.tessent_labels[tag]
            btn = self.tessent_btns[tag]
            if not keys:
                label.setText(f"Run {tag.upper()}: set its files (or compare "
                              "first) to open Tessent")
            elif state == "live":
                label.setText(f"Run {tag.upper()}: ● Tessent open")
            elif state:
                label.setText(f"Run {tag.upper()}: Tessent {state}…")
            else:
                label.setText(f"Run {tag.upper()}: ○ no Tessent session")
            btn.setEnabled(bool(keys) and not state)
        self.tessent_both_btn.setEnabled(
            all(self.tessent_btns[t].isEnabled() for t in ("a", "b")))

    def _table(self, headers: List[str]) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSortingEnabled(True)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    def _build_matching_box(self) -> QWidget:
        box = QGroupBox("Hierarchy matching")
        v = QVBoxLayout(box)
        top = QHBoxLayout()
        self.auto_rename_check = QCheckBox(
            "Detect renamed / wrapped hierarchy automatically")
        self.auto_rename_check.setChecked(True)
        self.auto_rename_check.setToolTip(
            "When B's netlist renames or wraps hierarchy (top/core -> "
            "top/core_wrap/core), the same fault has a different path. The "
            "tool finds such prefix renames and maps A's paths onto B's.")
        self.auto_rename_check.toggled.connect(self._on_inputs_changed)
        top.addWidget(self.auto_rename_check)
        top.addStretch(1)
        self.renames_toggle = QToolButton()
        self.renames_toggle.setText("Edit renames \u25be")
        self.renames_toggle.setCheckable(True)
        self.renames_toggle.toggled.connect(self._toggle_renames)
        top.addWidget(self.renames_toggle)
        v.addLayout(top)
        self.renames_note = QLabel("")
        self.renames_note.setWordWrap(True)
        v.addWidget(self.renames_note)
        self.renames_holder = QWidget()
        hv = QVBoxLayout(self.renames_holder)
        hv.setContentsMargins(0, 0, 0, 0)
        self.renames_table = QTableWidget(0, 4)
        self.renames_table.setHorizontalHeaderLabels(
            ["Use", "A path prefix", "B path prefix", "Faults matched"])
        self.renames_table.horizontalHeader().setStretchLastSection(True)
        self.renames_table.setMaximumHeight(130)
        hv.addWidget(self.renames_table)
        brow = QHBoxLayout()
        self.add_rename_btn = QPushButton("Add rename")
        self.add_rename_btn.clicked.connect(lambda: self.add_rename("", ""))
        self.remove_rename_btn = QPushButton("Remove selected")
        self.remove_rename_btn.clicked.connect(self.remove_selected_renames)
        self.apply_renames_btn = QPushButton("Re-compare with these renames")
        self.apply_renames_btn.setToolTip(
            "Re-match the faults with the table above. The runs are not "
            "analysed again.")
        self.apply_renames_btn.clicked.connect(self.on_apply_renames)
        for b in (self.add_rename_btn, self.remove_rename_btn,
                  self.apply_renames_btn):
            brow.addWidget(b)
        brow.addStretch(1)
        hv.addLayout(brow)
        self.renames_holder.setVisible(False)
        v.addWidget(self.renames_holder)
        return box

    def _build_moves_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.direction_filter = QComboBox()
        self.direction_filter.addItem("All changes", "")
        for key, label in _DIRECTION_LABELS.items():
            self.direction_filter.addItem(label, key)
        self.cause_filter = QComboBox()
        self.cause_filter.addItem("All causes", "")
        for key, info in CAUSES.items():
            self.cause_filter.addItem(info["label"], key)
        self.path_filter = QLineEdit()
        self.path_filter.setPlaceholderText("filter by path or category…")
        for w in (self.direction_filter, self.cause_filter):
            w.currentIndexChanged.connect(self._fill_moves)
        self.path_filter.textChanged.connect(self._fill_moves)
        row.addWidget(QLabel("Show:"))
        row.addWidget(self.direction_filter)
        row.addWidget(self.cause_filter)
        row.addWidget(self.path_filter, 1)
        v.addLayout(row)
        self.moves_note = QLabel("")
        v.addWidget(self.moves_note)
        self.moves_table = self._table(
            ["Fault", "Stuck", "Change", "A", "B", "Cause", "Detail"])
        self.moves_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.moves_table.customContextMenuRequested.connect(
            self._on_moves_menu)
        v.addWidget(self.moves_table, 1)
        return page

    def _build_gap_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        split = QSplitter(Qt.Vertical)
        self.gap_view = QTextBrowser()
        split.addWidget(self.gap_view)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.addWidget(QLabel(
            "<b>Did A's fixes work?</b> For each fix A's plan proposed, how "
            "its category changed in B. Tick the fixes you applied and save: "
            "future fix plans rank fixes by these measured outcomes."))
        self.outcomes_table = QTableWidget(0, 7)
        self.outcomes_table.setHorizontalHeaderLabels(
            ["Applied?", "Category", "Fix", "Before", "After",
             "Left the loss", "Moved to another category"])
        self.outcomes_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hv.addWidget(self.outcomes_table, 1)
        brow = QHBoxLayout()
        self.save_outcomes_btn = QPushButton(
            "Save ticked outcomes to fix history")
        self.save_outcomes_btn.clicked.connect(self.save_fix_outcomes)
        self.outcomes_note = QLabel("")
        brow.addWidget(self.save_outcomes_btn)
        brow.addWidget(self.outcomes_note, 1)
        hv.addLayout(brow)
        split.addWidget(holder)
        split.setSizes([400, 200])
        v.addWidget(split)
        return page

    # -- wiring from the main window -------------------------------------------
    def set_current_provider(self, provider: Callable[[], Tuple[str, Any]]
                             ) -> None:
        self._current = provider
        self.refresh_current()

    def set_answer_provider(self, provider: Callable[[], str]) -> None:
        self._answer = provider

    def refresh_current(self) -> None:
        label, report = self._current()
        text = label if report is not None else ""
        for side in (self.side_a, self.side_b):
            side.set_current_label(text)
        if report is not None and _is_empty(self.side_a.spec()) \
                and _is_empty(self.side_b.spec()):
            # A new user with an analysis open is comparing it to an older run.
            self.side_b.set_source(SOURCE_CURRENT)
            self.side_a.set_source(SOURCE_REPORT)
        self._update_hint()

    def _update_hint(self) -> None:
        a, b = self.side_a.spec(), self.side_b.spec()
        hint = ""
        if self._comparison is None:
            if (b["source"] == SOURCE_CURRENT and a["source"] == SOURCE_REPORT
                    and not a["report"]):
                hint = ("Run B is the analysis open now. In step 1 pick the "
                        "earlier run's saved report (or choose \u201cAnalyze "
                        "files\u201d to use its files), then press Compare.")
            elif not self._validate():
                hint = "Both runs are set \u2014 press \u201c3 \u00b7 \u25b6 Compare\u201d."
        self.hint_label.setText(hint)
        self.hint_label.setVisible(bool(hint))

    def show_message(self, text: str, error: bool = False) -> None:
        self._set_state(text, error=error)

    def comparison(self) -> Optional[run_compare.Comparison]:
        return self._comparison

    def reports(self) -> Tuple[Any, Any]:
        return self._reports["a"], self._reports["b"]

    def is_busy(self) -> bool:
        return self._thread is not None

    # -- settings --------------------------------------------------------------
    def export_settings(self) -> Dict[str, Any]:
        return {"a": self.side_a.spec(), "b": self.side_b.spec(),
                "auto_renames": self.auto_rename_check.isChecked()}

    def import_settings(self, data: Optional[Dict[str, Any]]) -> None:
        data = data or {}
        for side, key in ((self.side_a, "a"), (self.side_b, "b")):
            if data.get(key):
                side.blockSignals(True)
                side.set_spec(data[key])
                side.blockSignals(False)
        self.auto_rename_check.setChecked(bool(data.get("auto_renames", True)))

    def export_state(self) -> Optional[Dict[str, Any]]:
        """The inputs and loaded reports, to carry into a reopened window."""
        if self._reports["a"] is None and self._reports["b"] is None:
            return None
        settings = self.export_settings()
        settings["renames"] = [[r.from_prefix, r.to_prefix, r.enabled]
                               for r in self.renames()]
        settings["loaded_specs"] = dict(self._loaded_specs)
        return {"settings": settings, "reports": dict(self._reports)}

    def restore_state(self, state: Optional[Dict[str, Any]],
                      compare_now: bool = True) -> bool:
        """Put back :meth:`export_state`; re-compare the loaded reports."""
        if not state:
            return False
        settings = dict(state.get("settings") or {})
        self.import_settings(settings)
        reports = dict(state.get("reports") or {})
        self._reports = {"a": reports.get("a"), "b": reports.get("b")}
        self._loaded_specs = dict(settings.get("loaded_specs") or {})
        renames = [PrefixRename(str(src), str(dst), enabled=bool(on))
                   for src, dst, on in settings.get("renames") or []]
        self.refresh_tessent()
        if (compare_now and self._reports["a"] is not None
                and self._reports["b"] is not None):
            specs = self._specs()
            self._start(specs, dict(self._reports),
                        renames if renames else
                        (None if self.auto_rename_check.isChecked() else []))
        return True

    # -- actions ---------------------------------------------------------------
    def swap_sides(self) -> None:
        a, b = self.side_a.spec(), self.side_b.spec()
        self.side_a.set_spec(b)
        self.side_b.set_spec(a)
        self._reports = {"a": self._reports["b"], "b": self._reports["a"]}
        self._loaded_specs = {"a": self._loaded_specs.get("b"),
                              "b": self._loaded_specs.get("a")}
        self._on_inputs_changed()

    def _on_inputs_changed(self, *_args) -> None:
        self._update_hint()
        self.refresh_tessent()
        self.config_changed.emit()

    def _toggle_renames(self, shown: bool) -> None:
        self.renames_holder.setVisible(shown)
        self.renames_toggle.setText("Hide renames \u25b4" if shown
                                    else "Edit renames \u25be")

    def add_rename(self, src: str, dst: str, count: int = 0,
                   enabled: bool = True) -> None:
        t = self.renames_table
        row = t.rowCount()
        t.insertRow(row)
        use = QTableWidgetItem("")
        use.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
        use.setCheckState(Qt.Checked if enabled else Qt.Unchecked)
        t.setItem(row, 0, use)
        t.setItem(row, 1, QTableWidgetItem(src))
        t.setItem(row, 2, QTableWidgetItem(dst))
        n = QTableWidgetItem(f"{count:,}" if count else "")
        n.setFlags(Qt.ItemIsEnabled)
        t.setItem(row, 3, n)
        if not self.renames_toggle.isChecked():
            self.renames_toggle.setChecked(True)

    def remove_selected_renames(self) -> None:
        rows = sorted({i.row() for i in self.renames_table.selectedIndexes()},
                      reverse=True)
        for row in rows:
            self.renames_table.removeRow(row)

    def renames(self) -> List[PrefixRename]:
        out = []
        t = self.renames_table
        for row in range(t.rowCount()):
            src = (t.item(row, 1).text() if t.item(row, 1) else "").strip()
            dst = (t.item(row, 2).text() if t.item(row, 2) else "").strip()
            if not src:
                continue
            out.append(PrefixRename(
                src.strip("/"), dst.strip("/"),
                enabled=t.item(row, 0).checkState() == Qt.Checked))
        return out

    def _set_renames(self, renames: List[PrefixRename]) -> None:
        self.renames_table.setRowCount(0)
        shown = self.renames_toggle.isChecked()
        for r in renames:
            self.add_rename(r.from_prefix, r.to_prefix, r.count, r.enabled)
        self.renames_toggle.setChecked(shown)

    def _validate(self) -> str:
        _label, current = self._current()
        for side in (self.side_a, self.side_b):
            problem = side.problem(current is not None)
            if problem:
                return problem
        sa, sb = self.side_a.spec(), self.side_b.spec()
        if sa["source"] == sb["source"] == SOURCE_CURRENT:
            return "A and B cannot both be the current analysis."
        return ""

    def _specs(self) -> Dict[str, Dict[str, Any]]:
        specs = {}
        for tag, side in (("a", self.side_a), ("b", self.side_b)):
            spec = side.spec()
            spec["label"] = side.resolved_label()
            specs[tag] = spec
        return specs

    def _preloaded(self, specs: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """Reports that need no new analysis: current, or unchanged inputs."""
        _label, current = self._current()
        out: Dict[str, Any] = {}
        for tag, spec in specs.items():
            if spec["source"] == SOURCE_CURRENT:
                out[tag] = current
            elif (self._reports.get(tag) is not None
                  and _same_inputs(self._loaded_specs.get(tag), spec)):
                out[tag] = self._reports[tag]
        return out

    def on_compare(self) -> bool:
        if self.is_busy():
            return False
        problem = self._validate()
        if problem:
            self._set_state(problem, error=True)
            return False
        specs = self._specs()
        renames = None if self.auto_rename_check.isChecked() else []
        preloaded = self._preloaded(specs)
        fresh = [(s["faults"], s["netlist"]) for t, s in specs.items()
                 if t not in preloaded and s["source"] == SOURCE_FILES]
        if fresh and not self._memory_check(fresh):
            return False
        self._start(specs, preloaded, renames)
        return True

    def on_apply_renames(self) -> bool:
        if self.is_busy() or self._reports["a"] is None:
            self._set_state("Compare the runs first.", error=True)
            return False
        specs = self._specs()
        self._start(specs, dict(self._reports), self.renames())
        return True

    def _start(self, specs, reports, renames) -> None:
        self._pending_specs = specs
        self._worker = _CompareWorker(specs, reports, renames)
        self._thread = QThread()
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        for sig in (self._worker.finished, self._worker.failed,
                    self._worker.cancelled):
            sig.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup)
        self._set_busy(True)
        self._set_state("Comparing…")
        self._thread.start()

    def run_sync(self, renames: Optional[List[PrefixRename]] = None) -> bool:
        """Run the comparison on the calling thread (tests, scripting)."""
        problem = self._validate()
        if problem:
            self._set_state(problem, error=True)
            return False
        specs = self._specs()
        self._pending_specs = specs
        if renames is None and not self.auto_rename_check.isChecked():
            renames = []
        worker = _CompareWorker(specs, self._preloaded(specs), renames)
        results: List[Any] = []
        worker.finished.connect(results.append)
        worker.failed.connect(lambda msg: self._set_state(msg, error=True))
        worker.run()
        if results:
            self._on_finished(results[0])
        return bool(results)

    def on_cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._set_state("Cancelling…")

    def _on_progress(self, msg: str) -> None:
        self._set_state(msg)

    def _on_finished(self, result: Dict[str, Any]) -> None:
        self._set_busy(False)
        self._reports = {"a": result["a"], "b": result["b"]}
        self._loaded_specs = dict(getattr(self, "_pending_specs", {}) or {})
        self.show_comparison(result["comparison"])
        self.refresh_tessent()
        c = result["comparison"].counts
        msg = (f"Compared: {c['worse']:,} fault(s) became loss, "
               f"{c['better']:,} recovered, {c['reclassified']:,} changed "
               "category.")
        comp = result["comparison"]
        if getattr(comp, "model_mismatch", False):
            self._set_state(next((w for w in comp.warnings
                                  if "different fault models" in w),
                                 comp.headlines[0]), error=True)
        else:
            self._set_state(msg)
        self.status_message.emit(msg)

    def _on_failed(self, msg: str) -> None:
        self._set_busy(False)
        self._set_state(f"Comparison failed: {msg}", error=True)

    def _on_cancelled(self) -> None:
        self._set_busy(False)
        self._set_state("Comparison cancelled.")

    def _cleanup(self) -> None:
        self._thread = None
        self._worker = None

    def shutdown(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(3000)

    def _set_busy(self, busy: bool) -> None:
        self.compare_btn.setEnabled(not busy)
        self.apply_renames_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)
        self.progress.setVisible(busy)
        has = self._comparison is not None and not busy
        self.explain_btn.setEnabled(has)
        self.export_btn.setEnabled(has)

    def _set_state(self, text: str, error: bool = False) -> None:
        self.state_label.setText(text)
        self.state_label.setStyleSheet("color: #b00020;" if error else "")

    def on_explain(self) -> None:
        comp = self._comparison
        if comp is None:
            return
        if getattr(comp, "model_mismatch", False) \
                and not self.confirm_mixed_models():
            return
        self.explain_requested.emit(comp, self._reports["a"],
                                    self._reports["b"],
                                    self.side_b.spec()["source"])

    def confirm_mixed_models(self) -> bool:
        """Ask before explaining a stuck-at vs at-speed comparison."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Different fault models")
        box.setText("Run A and run B use different fault models.")
        box.setInformativeText(
            "One is stuck-at and the other transition (at-speed). Their "
            "faults and coverage are not comparable, so the explanation "
            "will mostly describe the model difference.\n\nAsk Agent Smith "
            "anyway?")
        go = box.addButton("Ask anyway", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return box.clickedButton() is go

    def on_export(self, fmt: str) -> Optional[str]:
        if self._comparison is None:
            return None
        ext = "html" if fmt == "html" else "md"
        name = f"run_comparison.{ext}"
        filt = ("HTML (*.html)" if ext == "html" else "Markdown (*.md)")
        path, _ = QFileDialog.getSaveFileName(self, "Export the comparison",
                                              name, filt)
        if not path:
            return None
        return self.export_to(path)

    def export_to(self, path: str) -> str:
        compare_report.write_compare_report(self._comparison, path,
                                            answer_md=self._answer() or None)
        self.status_message.emit(f"Comparison written to {path}")
        self._set_state(f"Comparison written to {path}")
        return path

    # -- rendering ---------------------------------------------------------------
    def _show_empty(self) -> None:
        theme.set_html(self.overview_view, (
            "<h3>How to compare two runs</h3><ol>"
            "<li><b>Step 1 \u2014 Run A</b> (the earlier run) and <b>step 2 "
            "\u2014 Run B</b> (the new run): pick where each comes from "
            "\u2014 its files, a saved report, or the analysis open now. "
            "Choosing a netlist fills in the fault list and constraints "
            "found next to it.</li>"
            "<li><b>Step 3</b> \u2014 press <b>\u25b6 Compare</b>. The result "
            "appears here: coverage A \u2192 B, the faults that moved and "
            "why, and what to do next.</li>"
            "<li><b>Step 4</b> \u2014 press <b>Ask Agent Smith</b>. The "
            "agent starts by itself and explains the difference; ask "
            "follow-up questions in its chat.</li></ol>"
            "<p>You do not need to run Agent Smith before comparing.</p>"))

    def _what_next_html(self, comp: run_compare.Comparison) -> str:
        gap = len(comp.gap_plan)
        return (
            "<h3>What next?</h3><ul>"
            "<li><a href=\"next:explain\"><b>Ask Agent Smith</b></a> "
            "\u2014 a written explanation of the key differences and how to "
            "close the gap; you can ask follow-up questions.</li>"
            f"<li><a href=\"next:gap\">See the gap plan</a> \u2014 {gap} "
            "step(s) to close the gap, with commands.</li>"
            "<li>Export the comparison as <a href=\"next:export_html\">HTML"
            "</a> or <a href=\"next:export_md\">Markdown</a>.</li>"
            "<li><a href=\"next:matching\">Hierarchy matching options</a> "
            "\u2014 only if the same blocks have different paths in the two "
            "runs.</li></ul>")

    def _on_overview_link(self, url) -> None:
        self.run_next_action(url.toString())

    def run_next_action(self, target: str) -> None:
        action = target.partition(":")[2]
        if action == "explain":
            self.on_explain()
        elif action == "gap":
            self.results.setCurrentIndex(1)
        elif action in ("export_html", "export_md"):
            self.on_export("html" if action == "export_html" else "md")
        elif action == "matching":
            self.matching_box.setVisible(True)
            self.renames_toggle.setChecked(True)

    def show_comparison(self, comp: run_compare.Comparison) -> None:
        self._comparison = comp
        theme.set_html(self.overview_view, self._what_next_html(comp)
                       + compare_report.overview_html(comp))
        theme.set_html(self.netlist_view, compare_report.netlist_html(comp))
        theme.set_html(self.gap_view, compare_report.gap_plan_html(comp))
        self._fill_categories(comp)
        self._fill_constraints(comp)
        self._fill_hotspots(comp)
        self._fill_outcomes(comp)
        self._fill_moves()
        self._set_renames(comp.renames if comp.renames or not
                          self.auto_rename_check.isChecked()
                          else comp.detected_renames)
        active = [r for r in comp.renames if r.enabled]
        if active:
            self.renames_note.setText(
                "Renames in use: " + "; ".join(
                    f"<code>{r.from_prefix}</code> \u2192 "
                    f"<code>{r.to_prefix}</code> ({r.count:,} faults)"
                    for r in active)
                + ". Untick or edit them under <i>Edit renames</i> if wrong.")
        else:
            self.renames_note.setText(
                "No hierarchy rename in use: faults are matched by their "
                "exact path." if comp.detected_renames or not
                self.auto_rename_check.isChecked() else
                "No renamed hierarchy detected: faults are matched by their "
                "exact path.")
        if active or not self.auto_rename_check.isChecked():
            self.matching_box.setVisible(True)
        self._update_hint()
        self._set_busy(False)

    def _fill_table(self, table: QTableWidget, rows: List[List[Any]],
                    decorate: Optional[Callable[[int], None]] = None) -> None:
        table.setSortingEnabled(False)
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                item = QTableWidgetItem()
                if isinstance(value, int):
                    item.setData(Qt.DisplayRole, value)
                else:
                    item.setText("" if value is None else str(value))
                table.setItem(r, c, item)
            if decorate is not None:
                decorate(r)
        table.setSortingEnabled(True)
        table.resizeColumnsToContents()

    def _fill_categories(self, comp) -> None:
        label = compare_report.cause_label
        t = self.categories_table

        def colour(row: int) -> None:
            data = comp.categories[row]
            if data["delta"]:
                worse = (data["delta"] > 0) == data["loss"]
                t.item(row, 4).setForeground(theme.qcolor(
                    "#b00020" if worse else "#1b7f3b"))

        self._fill_table(t, [
            [r["subclass"], r["role"], r["a"], r["b"], r["delta"],
             r["moved_in"], r["moved_out"],
             label(r["main_cause_in"]) if r["main_cause_in"] else "",
             label(r["main_cause_out"]) if r["main_cause_out"] else ""]
            for r in comp.categories], colour)

    def _fill_constraints(self, comp) -> None:
        rows = comp.constraints.get("rows", [])
        self._fill_table(self.constraints_table, [
            [r["status"], r["directive"], r["signal"], r["a_text"] or "-",
             r["b_text"] or "-", r["faults_worse"], r["faults_better"]]
            for r in rows])

    def _fill_hotspots(self, comp) -> None:
        self._fill_table(self.hotspots_table, [
            [r["path"], r["a"], r["b"], r["delta"]] for r in comp.hotspots])

    def _fill_outcomes(self, comp) -> None:
        t = self.outcomes_table
        t.setRowCount(len(comp.fix_outcomes))
        for row, o in enumerate(comp.fix_outcomes):
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Unchecked)
            t.setItem(row, 0, check)
            for col, value in enumerate(
                    [o.subclass, o.title, f"{o.before:,}", f"{o.after:,}",
                     f"{o.recovered:,} ({o.recovered_share:.0%})",
                     f"{o.moved:,}"], start=1):
                t.setItem(row, col, QTableWidgetItem(value))
        t.resizeColumnsToContents()
        self.save_outcomes_btn.setEnabled(bool(comp.fix_outcomes))
        self.outcomes_note.setText(
            "" if comp.fix_outcomes else
            "Run A has no fix plan to measure (no coverage-loss categories "
            "were selected).")

    def save_fix_outcomes(self) -> int:
        from ..analysis import fix_history
        comp = self._comparison
        if comp is None:
            return 0
        t = self.outcomes_table
        chosen = [o for row, o in enumerate(comp.fix_outcomes)
                  if t.item(row, 0).checkState() == Qt.Checked]
        design = (comp.sides.get("b", {}).get("design") or "")
        n = fix_history.record_outcomes(chosen, design=design)
        self.outcomes_note.setText(
            f"Saved {n} outcome(s) to {fix_history.history_path()}." if n
            else "Tick at least one fix you applied.")
        return n

    def filtered_moves(self) -> List[run_compare.FaultMove]:
        comp = self._comparison
        if comp is None:
            return []
        direction = self.direction_filter.currentData() or ""
        cause = self.cause_filter.currentData() or ""
        text = self.path_filter.text().strip().lower()
        out = []
        for m in comp.moves:
            if direction and m.direction != direction:
                continue
            if cause and m.cause != cause:
                continue
            if text and not (text in m.path.lower()
                             or text in (m.a_class or "").lower()
                             or text in (m.b_class or "").lower()):
                continue
            out.append(m)
        return out

    def _fill_moves(self, *_args) -> None:
        moves = self.filtered_moves()
        shown = moves[:MAX_MOVE_ROWS]
        self._move_rows = shown
        label = compare_report.cause_label
        t = self.moves_table

        def decorate(row: int) -> None:
            t.item(row, 0).setData(Qt.UserRole, shown[row].path)
            t.item(row, 2).setForeground(theme.qcolor(
                "#1b7f3b" if shown[row].direction == "better"
                else "#b00020"))

        self._fill_table(t, [
            [m.path, m.stuck or "-", _DIRECTION_LABELS[m.direction],
             m.a_class or _status_text(m.a_status),
             m.b_class or _status_text(m.b_status), label(m.cause),
             m.detail] for m in shown], decorate)
        total = len(self._comparison.moves) if self._comparison else 0
        if len(moves) > MAX_MOVE_ROWS:
            self.moves_note.setText(
                f"Showing the first {MAX_MOVE_ROWS:,} of {len(moves):,} "
                "matching faults; narrow the filters or export the report.")
        else:
            self.moves_note.setText(f"{len(moves):,} of {total:,} moved "
                                    "faults.")

    def move_menu_model(self, path: str) -> List[Tuple[str, str]]:
        """(label, action id) entries for the fault-moves context menu."""
        if not path:
            return []
        return [("Copy fault path", f"copy:{path}"),
                ("Open signal in Tessent Visualizer", f"show:{path}")]

    def run_move_action(self, action_id: str) -> None:
        kind, _sep, path = action_id.partition(":")
        if kind == "copy":
            QGuiApplication.clipboard().setText(path)
        elif kind == "show":
            self.signal_inspect_requested.emit(path)

    def _on_moves_menu(self, pos) -> None:
        item = self.moves_table.itemAt(pos)
        if item is None:
            return
        path_item = self.moves_table.item(item.row(), 0)
        path = path_item.data(Qt.UserRole) or path_item.text()
        menu = QMenu(self)
        for label, action_id in self.move_menu_model(path):
            act = menu.addAction(label)
            act.triggered.connect(
                lambda _c=False, a=action_id: self.run_move_action(a))
        menu.exec(self.moves_table.viewport().mapToGlobal(pos))


def _status_text(status: str) -> str:
    return {"absent": "not in fault list", "unknown": "not loss",
            "not_loss": "not loss", "loss": "loss"}.get(status, status)


def _is_empty(spec: Dict[str, Any]) -> bool:
    return spec["source"] == SOURCE_FILES and not any(
        spec[k] for k in ("netlist", "faults", "constraints", "report"))


def _same_inputs(a: Optional[Dict[str, Any]], b: Dict[str, Any]) -> bool:
    if not a:
        return False
    keys = ("source", "netlist", "faults", "constraints", "report")
    return all(a.get(k) == b.get(k) for k in keys)
