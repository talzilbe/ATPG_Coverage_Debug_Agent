"""Tab that opens the vendor viewer on the design the analysis just examined.

The offline analysis is structural and conservative; the viewer owns the
authoritative answer.  This panel turns a finding into a loaded viewer session
in one click, and shows the exact commands it will run so the user can check or
edit them first -- or paste them by hand if the launch is not available.

The launch is *detached*: the vendor shell must outlive this application.
"""

from __future__ import annotations

import html
import logging
import os
import shutil
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QProcess, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QRadioButton, QSizePolicy, QVBoxLayout,
    QWidget,
)

from ..launcher import (
    InspectAction, LaunchInputError, LiveSession, LiveSessionError,
    ProfileError, ToolProfile, VisualizerInputs, build_dofile, find_terminal,
    list_profiles, signal_inspect_actions, write_launch_bundle,
)
from ..launcher.visualizer import (
    ConfigFileError, config_file_stem, default_config_dir,
    derive_paths_from_run_dir, fault_inspect_commands, guess_run_dir,
    heavy_command, job_remove_argv, job_status_argv, launch_health,
    match_profile, missing_inputs, parse_job_status, phases_in_run,
    profile_licence, read_job_id, read_launch_config, read_ward_setup,
    write_launch_config,
)
from ..launcher.profiles import (
    KIND_DIR, PHASE_PLACEHOLDER, import_profile_file, user_profile_dir,
)
from ..launcher.live_session import (
    PING_DOWN, PING_READY, TOKEN_FILE, LiveSession as _LiveSession)
from ..analysis.input_discovery import find_run_modes
from .. import machine
from . import theme

logger = logging.getLogger(__name__)

#: How often the vendor log is re-read while a session is open.
LOG_POLL_MS = 1500

#: How often the control channel is re-checked while waiting for it to appear.
SESSION_POLL_MS = 2000

#: How often a live session is checked for still being there.
ALIVE_POLL_MS = 4000
#: Consecutive failed checks before a session is declared closed.
ALIVE_MISSES = 2

#: Heavy mode: how often the job file is checked for the Netbatch job id.
JOB_POLL_MS = 5000
#: Heavy mode: minimum gap between two Netbatch status queries.
JOB_STATUS_EVERY_S = 30.0
#: Cap on one nbstatus / nbjob call.
NB_TIMEOUT_MS = 90_000

#: Cap on the log text kept in the view, in characters.
MAX_LOG_CHARS = 400_000

#: Shown in the saved-configuration combo when the form matches no saved entry.
_UNSAVED_LABEL = "(current form — not saved)"

#: The session of the run analysed here (or, comparing, loaded first).
MAIN_SLOT = "main"
#: The session of the other run of a comparison.
OTHER_SLOT = "other"

#: Per-session state; the panel's attributes of these names follow the
#: session being shown (or polled).
_SLOT_DEFAULTS: Dict[str, Any] = {
    "_session": None, "_session_ready": False, "_bundle": None,
    "_launch_form": None, "_alive_misses": 0, "_job_id": "", "_job_file": "",
    "_job_seen": False, "_job_since": 0.0, "_job_last_query": 0.0,
    "_job_busy": False, "_log_path": "", "_log_offset": 0, "_script_dir": "",
    "_extra_commands": [], "_dofile_edited": False,
    "_ping": None, "_ping_down": 0,
}


def run_keys(run_dir: str = "", faults: str = "") -> set:
    """Paths that identify one ATPG run, for matching sessions to runs."""
    from ..analysis.fault_model import find_mode_dir
    keys = set()
    if run_dir:
        keys.add(os.path.realpath(run_dir))
    if faults:
        keys.add(os.path.realpath(faults))
        mode = find_mode_dir(faults)
        if mode:
            keys.add(os.path.realpath(mode))
    return keys


class _Slot:
    """One Tessent session the panel tracks, and its launch form."""

    def __init__(self, key: str, label: str) -> None:
        self.key = key
        self.label = label
        self.run_keys: set = set()
        self.form: Optional[Dict[str, Any]] = None
        self.edited_text = ""
        self.session_text = ""
        self.cancel_visible = False
        self.state = {k: (list(v) if isinstance(v, list) else v)
                      for k, v in _SLOT_DEFAULTS.items()}


class _PathRow(QWidget):
    """A labelled line edit with a Browse button."""

    changed = Signal()

    def __init__(self, directory: bool = False,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._directory = directory
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(self)
        self.edit.textChanged.connect(lambda _t: self.changed.emit())
        layout.addWidget(self.edit, 1)
        browse = QPushButton("Browse…", self)
        browse.clicked.connect(self._browse)
        layout.addWidget(browse, 0)

    def _browse(self) -> None:
        if self._directory:
            path = QFileDialog.getExistingDirectory(self, "Select directory")
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Select file")
        if path:
            self.edit.setText(path)

    def path(self) -> str:
        return self.edit.text().strip()

    def set_path(self, value: str) -> None:
        self.edit.setText(value or "")


class VisualizerPanel(QWidget):
    """Collects the launch inputs, previews the commands, and starts the viewer."""

    config_changed = Signal()
    status_message = Signal(str)
    #: A launch chain was started in a terminal.
    launched = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._slots: Dict[str, _Slot] = {MAIN_SLOT: _Slot(MAIN_SLOT,
                                                          "Current run")}
        self._selected = MAIN_SLOT
        self._cur = self._slots[MAIN_SLOT]
        self._profiles: List[ToolProfile] = []
        self._path_rows: Dict[str, _PathRow] = {}
        self._presets: Dict[str, Dict[str, Any]] = {}
        self._preset_files: Dict[str, str] = {}
        self._extra_commands: List[str] = []
        self._analysis_faults = ""
        self._dofile_edited = False
        self._last_generated = ""
        self._auto_run_dir = ""
        self._option_checks: Dict[str, QCheckBox] = {}
        self._atpg_modes: List[str] = []
        #: Setup wrapper recorded by the run's workarea; "" = the profile's.
        self._setup_executable = ""
        #: proj/cfg last filled in from a workarea, so a new run may replace them.
        self._auto_setup: Dict[str, str] = {}
        self._profile_defaults: Dict[str, str] = {}
        self._last_profile = ""
        self._restoring = False
        self._filling = False
        self._script_dir = ""
        self._log_path = ""
        self._log_offset = 0
        self._session: Optional[LiveSession] = None
        self._session_ready = False
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(LOG_POLL_MS)
        self._log_timer.timeout.connect(self._poll_log)
        self._session_timer = QTimer(self)
        self._session_timer.setInterval(SESSION_POLL_MS)
        self._session_timer.timeout.connect(self._tick_sessions)
        self._alive_timer = QTimer(self)
        self._alive_timer.setInterval(ALIVE_POLL_MS)
        self._alive_timer.timeout.connect(self._tick_alive)
        self._alive_misses = 0
        self._job_id = ""
        self._job_file = ""
        self._job_seen = False
        self._job_since = 0.0
        self._job_last_query = 0.0
        self._job_busy = False
        self._job_timer = QTimer(self)
        self._job_timer.setInterval(JOB_POLL_MS)
        self._job_timer.timeout.connect(self._tick_jobs)
        self._build()
        self.reload_profiles()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)

        intro = QLabel(
            "Open the vendor viewer on this same design, to confirm a "
            "structural finding in the tool that owns the authoritative "
            "answer. To see or change the Tessent commands before they run, "
            "click 'Edit Tessent commands'.")
        intro.setWordWrap(True)
        outer.addWidget(intro)

        self.slot_row = QWidget()
        slot_layout = QHBoxLayout(self.slot_row)
        slot_layout.setContentsMargins(0, 0, 0, 0)
        slot_layout.addWidget(QLabel("<b>Session:</b>"))
        self.slot_combo = QComboBox()
        self.slot_combo.setToolTip(
            "Comparing two runs, each run can have its own Tessent session. "
            "Pick which one this tab shows and launches.")
        self.slot_combo.currentIndexChanged.connect(self._on_slot_picked)
        slot_layout.addWidget(self.slot_combo, 1)
        self.slot_row.setVisible(False)
        outer.addWidget(self.slot_row)

        # Readiness and Launch first, so neither needs scrolling to find;
        # the form that feeds them follows.
        self.commands_dialog = self._build_commands_dialog()
        outer.addWidget(self._build_health_box())
        outer.addLayout(self._build_button_row())

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        outer.addWidget(self.status_label)

        outer.addWidget(self._build_profile_box())
        outer.addWidget(self._build_setup_box())
        outer.addWidget(self._build_inputs_box())

        outer.addWidget(self._build_log_box(), 1)

    def _build_profile_box(self) -> QGroupBox:
        box = QGroupBox("Project profile")
        form = QFormLayout(box)

        row = QHBoxLayout()
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        row.addWidget(self.profile_combo, 1)
        self.load_profile_btn = QPushButton("Load profile…")
        self.load_profile_btn.setToolTip(
            "Pick a profile JSON file anywhere on disk. It is checked, copied "
            f"into {user_profile_dir()} so it is found again next time, and "
            "selected.")
        self.load_profile_btn.clicked.connect(self.on_load_profile)
        row.addWidget(self.load_profile_btn, 0)
        reload_btn = QPushButton("Reload")
        reload_btn.setToolTip(
            "Re-read the profile files. Use after editing or adding one.")
        reload_btn.clicked.connect(self.reload_profiles)
        row.addWidget(reload_btn, 0)
        holder = QWidget()
        holder.setLayout(row)
        form.addRow("Profile:", holder)

        self.profile_note = QLabel("")
        self.profile_note.setWordWrap(True)
        form.addRow("", self.profile_note)

        preset_row = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.setToolTip(
            "Named launch configurations. Selecting one fills the whole form "
            "below, so a design you open often is two clicks away.")
        self.preset_combo.currentIndexChanged.connect(self._on_preset_selected)
        preset_row.addWidget(self.preset_combo, 1)

        self.save_preset_btn = QPushButton("Save as…")
        self.save_preset_btn.setToolTip(
            "Write the current project setup, licence server, workarea and "
            "design paths to a JSON file you choose. The file is also listed "
            "here under its name.")
        self.save_preset_btn.clicked.connect(self.on_save_preset)
        preset_row.addWidget(self.save_preset_btn, 0)

        self.load_preset_btn = QPushButton("Load…")
        self.load_preset_btn.setToolTip(
            "Open a configuration file saved earlier (by you or a colleague) "
            "and fill the form from it.")
        self.load_preset_btn.clicked.connect(self.on_load_preset)
        preset_row.addWidget(self.load_preset_btn, 0)

        self.delete_preset_btn = QPushButton("Delete")
        self.delete_preset_btn.setToolTip(
            "Forget the selected configuration in this list. The file on disk "
            "is left alone.")
        self.delete_preset_btn.setEnabled(False)
        self.delete_preset_btn.clicked.connect(self.on_delete_preset)
        preset_row.addWidget(self.delete_preset_btn, 0)

        preset_holder = QWidget()
        preset_holder.setLayout(preset_row)
        form.addRow("Saved configuration:", preset_holder)
        self._refresh_preset_combo()
        return box

    def _build_setup_box(self) -> QGroupBox:
        box = QGroupBox("Project setup")
        form = QFormLayout(box)

        self.proj_edit = QLineEdit()
        self.proj_edit.setPlaceholderText("project name passed to -proj")
        self.proj_edit.textChanged.connect(self._on_input_changed)
        form.addRow("Project (-proj):", self.proj_edit)

        self.cfg_edit = QLineEdit()
        self.cfg_edit.setPlaceholderText("config file passed to -cfg")
        self.cfg_edit.textChanged.connect(self._on_input_changed)
        form.addRow("Config (-cfg):", self.cfg_edit)

        self.setup_note = QLabel("")
        self.setup_note.setWordWrap(True)
        self.setup_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        theme.set_css(self.setup_note, "color: #777;")
        self.setup_note.setVisible(False)
        form.addRow("", self.setup_note)
        self._setup_form = form

        self.ward_row = _PathRow(directory=True)
        self.ward_row.edit.setPlaceholderText(
            "optional — defaults to the working directory of the setup shell")
        self.ward_row.changed.connect(self._on_input_changed)
        form.addRow("Workarea (-ward):", self.ward_row)

        lic_row = QHBoxLayout()
        self.licence_edit = QLineEdit()
        self.licence_edit.setPlaceholderText(
            "port@host[:port@host…] — blank uses the profile's value")
        self.licence_edit.setToolTip(
            "Pre-filled with the site licence list from the profile. "
            "Change it only if you were told to use different servers.")
        self.licence_edit.textChanged.connect(self._on_input_changed)
        lic_row.addWidget(self.licence_edit, 1)
        self.licence_reset_btn = QPushButton("Use site default")
        self.licence_reset_btn.setToolTip(
            "Put the profile's licence server list back in the field.")
        self.licence_reset_btn.clicked.connect(self.reset_licence)
        lic_row.addWidget(self.licence_reset_btn, 0)
        lic_holder = QWidget()
        lic_holder.setLayout(lic_row)
        form.addRow("Licence server:", lic_holder)

        self.heavy_check = QCheckBox("Heavy machine (Netbatch)")
        self.heavy_check.setToolTip(
            "Run Tessent on a large Netbatch machine instead of this one. "
            "Project setup submits the job; Tessent opens in its own window "
            "on that machine once the job starts.")
        self.heavy_check.toggled.connect(self._on_heavy_toggled)
        form.addRow("Run on:", self.heavy_check)
        self.heavy_note = QLabel("Submitted with: " + heavy_command())
        self.heavy_note.setWordWrap(True)
        self.heavy_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        theme.set_css(self.heavy_note, "color: #777;")
        self.heavy_note.setVisible(False)
        form.addRow("", self.heavy_note)
        return box

    def _on_heavy_toggled(self, checked: bool) -> None:
        profile = self.current_profile()
        self.heavy_note.setVisible(
            checked and (profile is None or profile.heavy_enabled))
        self._on_input_changed()

    def reset_licence(self) -> None:
        """Fill the licence field with the selected profile's site default."""
        profile = self.current_profile()
        if profile is not None:
            self.licence_edit.setText(profile_licence(profile))

    def _fill_licence_default(self) -> None:
        if not self.licence_edit.text().strip():
            self.reset_licence()

    def _build_inputs_box(self) -> QGroupBox:
        box = QGroupBox("Design inputs")
        layout = QVBoxLayout(box)

        mode_row = QHBoxLayout()
        self.mode_individual = QRadioButton("Enter each path")
        self.mode_run_dir = QRadioButton("Derive from an ATPG run directory")
        self.mode_run_dir.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.mode_individual)
        self.mode_group.addButton(self.mode_run_dir)
        self.mode_individual.toggled.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_individual)
        mode_row.addWidget(self.mode_run_dir)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        self.run_dir_widget = QWidget()
        run_form = QFormLayout(self.run_dir_widget)
        run_form.setContentsMargins(0, 0, 0, 0)
        run_row = QHBoxLayout()
        self.run_dir_row = _PathRow(directory=True)
        self.run_dir_row.edit.setPlaceholderText(
            "the run's workarea, run folder or ATPG mode folder")
        run_row.addWidget(self.run_dir_row, 1)
        self.fill_btn = QPushButton("Fill paths")
        self.fill_btn.setToolTip(
            "Find the ATPG run under this folder, then fill in the project "
            "setup and the paths below from it. Each one stays editable.")
        self.fill_btn.clicked.connect(self.on_fill_from_run_dir)
        run_row.addWidget(self.fill_btn, 0)
        run_holder = QWidget()
        run_holder.setLayout(run_row)
        run_form.addRow("Run directory:", run_holder)

        self.atpg_mode_combo = QComboBox()
        self.atpg_mode_combo.setToolTip(
            "This run holds several ATPG modes; pick the one to open.")
        self.atpg_mode_combo.currentIndexChanged.connect(self._on_atpg_mode_picked)
        run_form.addRow("ATPG mode:", self.atpg_mode_combo)

        self.phase_combo = QComboBox()
        self.phase_combo.setToolTip(
            "The ATPG phase whose flat model (and patterns, when loaded) "
            "is opened.")
        self.phase_combo.currentIndexChanged.connect(self._on_phase_picked)
        run_form.addRow("ATPG phase:", self.phase_combo)
        self.run_form = run_form
        run_form.setRowVisible(self.atpg_mode_combo, False)
        run_form.setRowVisible(self.phase_combo, False)
        layout.addWidget(self.run_dir_widget)

        self.paths_widget = QWidget()
        self.paths_form = QFormLayout(self.paths_widget)
        self.paths_form.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.paths_widget)

        self.options_widget = QWidget()
        self.options_layout = QVBoxLayout(self.options_widget)
        self.options_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.options_widget)

        self.use_analysis_faults = QCheckBox(
            "Use the fault list from the analysis inputs")
        self.use_analysis_faults.setChecked(True)
        self.use_analysis_faults.toggled.connect(self._on_use_analysis_faults)
        layout.addWidget(self.use_analysis_faults)
        return box

    def _build_health_box(self) -> QGroupBox:
        box = QGroupBox("Ready to launch?")
        layout = QVBoxLayout(box)
        self.health_label = QLabel("")
        self.health_label.setWordWrap(True)
        self.health_label.setTextFormat(Qt.RichText)
        layout.addWidget(self.health_label)
        row = QHBoxLayout()
        recheck = QPushButton("Re-check")
        recheck.setToolTip(
            "Check the setup wrapper, tool, terminal, display, licence and "
            "design files again. Nothing is run.")
        recheck.clicked.connect(self.refresh_health)
        row.addWidget(recheck)
        row.addStretch(1)
        layout.addLayout(row)
        return box

    def refresh_health(self) -> List[Any]:
        """Re-run the pre-launch checks; Launch is enabled only when they pass."""
        profile = self.current_profile()
        if profile is None:
            self.health_label.setText("No launch profile is selected.")
            return []
        checks = launch_health(profile, self.current_inputs())
        lines = []
        for c in checks:
            if c.ok:
                mark = "<span style='color:#1a7f37'>&#10003;</span>"
            elif c.blocking:
                mark = "<span style='color:#c62828'>&#10007;</span>"
            else:
                mark = "<span style='color:#a05000'>!</span>"
            detail = html.escape(c.detail)
            lines.append(f"{mark} <b>{html.escape(c.label)}</b> — {detail}")
        blockers = [c for c in checks if not c.ok and c.blocking]
        head = ("<b style='color:#1a7f37'>All checks pass — ready to "
                "launch.</b>" if not blockers else
                f"<b style='color:#c62828'>{len(blockers)} thing(s) to fix "
                f"before Launch:</b>")
        theme.set_label(self.health_label, head + "<br>" + "<br>".join(lines))
        if not profile.is_template:
            self.launch_btn.setToolTip(
                "Fix first: " + "; ".join(f"{c.label}: {c.detail}"
                                          for c in blockers)
                if blockers else
                "Open a terminal running the whole chain. The session is "
                "detached, so it keeps running if this window closes.")
        return checks

    def _build_commands_dialog(self) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle("Tessent commands (dofile)")
        dialog.resize(800, 500)
        layout = QVBoxLayout(dialog)

        note = QLabel(
            "These are the commands Tessent runs when you press Launch "
            "(the dofile). You only need to change them for something "
            "special — an edited dofile is used exactly as written and is "
            "not re-checked against the form. Your edits are kept when you "
            "close this window.")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.commands_view = QPlainTextEdit()
        self.commands_view.setMinimumHeight(140)
        self.commands_view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.commands_view.textChanged.connect(self._on_commands_edited)
        layout.addWidget(self.commands_view, 1)

        row = QHBoxLayout()
        regen = QPushButton("Undo my edits")
        regen.setToolTip("Rebuild the dofile from the form, discarding edits.")
        regen.clicked.connect(self.refresh_preview)
        row.addWidget(regen)
        copy_btn = QPushButton("Copy commands")
        copy_btn.setToolTip(
            "Copy the whole chain — setup, environment, tool, commands — so it "
            "can be run by hand.")
        copy_btn.clicked.connect(self.on_copy_commands)
        row.addWidget(copy_btn)
        clear_extra = QPushButton("Clear added faults")
        clear_extra.setToolTip(
            "Remove the commands added by 'Inspect in Visualizer'.")
        clear_extra.clicked.connect(self.clear_extra_commands)
        row.addWidget(clear_extra)
        row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dialog.close)
        row.addWidget(close_btn)
        layout.addLayout(row)
        return dialog

    def on_edit_commands(self) -> None:
        self.commands_dialog.show()
        self.commands_dialog.raise_()
        self.commands_dialog.activateWindow()

    def _update_edit_button(self) -> None:
        self.edit_commands_btn.setText(
            "Edit Tessent commands… (edited)" if self._dofile_edited
            else "Edit Tessent commands…")

    def _build_button_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.launch_btn = QPushButton("Launch Visualizer")
        self.launch_btn.setToolTip(
            "Open a terminal running the whole chain. The session is detached, "
            "so it keeps running if this window closes.")
        self.launch_btn.clicked.connect(self.on_launch)
        row.addWidget(self.launch_btn)

        self.edit_commands_btn = QPushButton("Edit Tessent commands…")
        self.edit_commands_btn.setToolTip(
            "Optional. See or change the commands Tessent runs on launch "
            "(the dofile), or copy them to run by hand.")
        self.edit_commands_btn.clicked.connect(self.on_edit_commands)
        row.addWidget(self.edit_commands_btn)

        self.open_dir_btn = QPushButton("Open script folder")
        self.open_dir_btn.setEnabled(False)
        self.open_dir_btn.clicked.connect(self.on_open_script_folder)
        row.addWidget(self.open_dir_btn)

        self.session_label = QLabel("No live session")
        self.session_label.setToolTip(
            "A live session accepts 'Open signal in Tessent Visualizer' from "
            "the other tabs.")
        row.addWidget(self.session_label)

        self.cancel_job_btn = QPushButton("Cancel Netbatch job")
        self.cancel_job_btn.setToolTip(
            "Remove the queued heavy-mode job (nbjob remove), so Tessent "
            "does not open later on its own.")
        self.cancel_job_btn.setVisible(False)
        self.cancel_job_btn.clicked.connect(self.on_cancel_job)
        row.addWidget(self.cancel_job_btn)
        row.addStretch(1)
        return row

    def _build_log_box(self) -> QGroupBox:
        box = QGroupBox("Tool log")
        layout = QVBoxLayout(box)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText(
            "The vendor tool's log appears here once a session is launched.")
        layout.addWidget(self.log_view)
        return box

    # ------------------------------------------------------------------
    # Profiles
    # ------------------------------------------------------------------
    def reload_profiles(self) -> None:
        current = self.current_profile_name()
        self._profiles = list_profiles()
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for profile in self._profiles:
            label = profile.title
            if profile.is_template:
                label += "  (template — placeholder paths, cannot launch)"
            self.profile_combo.addItem(label, profile.name)
        self.profile_combo.blockSignals(False)
        if current:
            self.select_profile(current)
        elif self._profiles:
            # Never default to the shipped template just because it sorts
            # first; a real profile is what the user came here to launch.
            self.select_profile(self._first_real_profile_name())
        if not self._profiles:
            self.profile_note.setText(
                "No launch profiles were found. Add a JSON profile to the "
                "profiles directory, or set $ATPG_TOOL_PROFILES.")
            self.launch_btn.setEnabled(False)
            return
        self.launch_btn.setEnabled(True)
        self._on_profile_changed()

    def _first_real_profile_name(self) -> str:
        """The first non-template profile, else whatever is first."""
        for profile in self._profiles:
            if not profile.is_template:
                return profile.name
        return self._profiles[0].name if self._profiles else ""

    def _template_message(self, profile: ToolProfile) -> str:
        real = [p.title for p in self._profiles if not p.is_template]
        hint = (f"Pick your site profile instead: {', '.join(real)}." if real
                else "Copy it to <site>.json in the profiles directory and "
                     "fill in the real executables.")
        return (f"'{profile.title}' is the sanitised template shipped with "
                f"the repository; its executables are placeholders. {hint}")

    def current_profile(self) -> Optional[ToolProfile]:
        name = self.current_profile_name()
        for profile in self._profiles:
            if profile.name == name:
                return profile
        return None

    def current_profile_name(self) -> str:
        data = self.profile_combo.currentData()
        return str(data) if data else ""

    def select_profile(self, name: str) -> None:
        index = self.profile_combo.findData(name)
        if index >= 0:
            self.profile_combo.setCurrentIndex(index)

    def import_profile(self, path: str) -> bool:
        """Validate *path*, copy it into the user profile directory, select it."""
        try:
            profile, target, warnings = import_profile_file(path)
        except ProfileError as exc:
            self._set_status(f"Cannot load profile: {exc}", True)
            return False
        self.reload_profiles()
        self.select_profile(profile.name)
        message = f"Loaded profile '{profile.title}' (copied to {target})."
        if profile.is_template:
            message += "  " + self._template_message(profile)
        if warnings:
            message += "  " + "  ".join(warnings)
        self._set_status(message, bool(warnings) or profile.is_template)
        return True

    def on_load_profile(self) -> None:
        """Ask for a profile file and import it."""
        start = str(user_profile_dir()) if user_profile_dir().is_dir() else ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Load launch profile", start, "Profile JSON (*.json);;All files (*)")
        if path:
            self.import_profile(path)

    def _on_profile_changed(self, *_args: Any) -> None:
        profile = self.current_profile()
        if profile is None:
            return
        note = profile.description or ""
        if profile.source_path:
            note = (note + "  ") if note else ""
            note += f"Defined in {profile.source_path}"
        if profile.is_template:
            note = self._template_message(profile) + "  " + note
        self.profile_note.setText(note)
        self.launch_btn.setEnabled(not profile.is_template)
        self.launch_btn.setToolTip(
            self._template_message(profile) if profile.is_template else "")
        previous, auto = self._profile_defaults, self._auto_setup
        changed = bool(self._last_profile) and self._last_profile != profile.name
        licence = profile_licence(profile)
        self._set_if_default(self.proj_edit, profile.psetup.proj,
                             [previous.get("proj", ""), auto.get("proj", "")])
        self._set_if_default(self.cfg_edit, profile.psetup.cfg,
                             [previous.get("cfg", ""), auto.get("cfg", "")])
        self._set_if_default(self.licence_edit, licence,
                             [previous.get("licence", "")])
        self._profile_defaults = {"proj": profile.psetup.proj,
                                  "cfg": profile.psetup.cfg, "licence": licence}
        self._last_profile = profile.name
        if changed:
            # The other project's workarea record does not apply to this one.
            self._clear_ward_setup()
        self._setup_form.setRowVisible(self.heavy_check, profile.heavy_enabled)
        self.heavy_note.setVisible(
            profile.heavy_enabled and self.heavy_check.isChecked())
        self._rebuild_options(profile)
        self._rebuild_path_rows(profile)
        self._set_phases(profile, self.run_dir_row.path())
        self.refresh_preview()
        self._notify_config_changed()
        if (changed and not self._restoring and self.mode_run_dir.isChecked()
                and self.run_dir_row.path()):
            self.on_fill_from_run_dir(match=False)

    @staticmethod
    def _set_if_default(edit: QLineEdit, value: str, defaults: List[str]) -> None:
        """Put *value* in *edit* unless the user typed something of their own."""
        text = edit.text().strip()
        if not text or text in [d for d in defaults if d]:
            edit.setText(value)

    def _rebuild_options(self, profile: ToolProfile) -> None:
        previous = {k: c.isChecked() for k, c in self._option_checks.items()}
        while self.options_layout.count():
            widget = self.options_layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
        self._option_checks = {}
        for option in profile.options:
            check = QCheckBox(option.label)
            check.setToolTip(option.tooltip)
            check.setChecked(previous.get(option.key, option.default))
            check.toggled.connect(self._on_option_toggled)
            self.options_layout.addWidget(check)
            self._option_checks[option.key] = check

    def current_options(self) -> Dict[str, bool]:
        return {key: check.isChecked()
                for key, check in self._option_checks.items()}

    def _on_option_toggled(self, _checked: bool) -> None:
        self._sync_option_rows()
        if not self._restoring:
            self._fill_rows(only_empty=True)
        self.refresh_preview()
        self._notify_config_changed()

    def _sync_option_rows(self) -> None:
        profile = self.current_profile()
        if profile is None:
            return
        options = self.current_options()
        for entry in profile.commands.load:
            row = self._path_rows.get(entry.key)
            if row is not None and entry.option:
                self.paths_form.setRowVisible(
                    row, bool(options.get(entry.option, False)))

    def _rebuild_path_rows(self, profile: ToolProfile) -> None:
        """Rebuild the path form for this profile, keeping values by key."""
        previous = {key: row.path() for key, row in self._path_rows.items()}
        while self.paths_form.rowCount():
            self.paths_form.removeRow(0)
        self._path_rows = {}
        for entry in profile.commands.load:
            if not entry.takes_path:
                continue
            row = _PathRow(directory=entry.kind == KIND_DIR)
            row.changed.connect(self._on_input_changed)
            row.set_path(previous.get(entry.key, ""))
            label = entry.label or entry.key
            if not entry.required:
                label += " (optional)"
            self.paths_form.addRow(f"{label}:", row)
            self._path_rows[entry.key] = row
        self._sync_option_rows()
        self._apply_analysis_faults()

    # ------------------------------------------------------------------
    # Inputs
    # ------------------------------------------------------------------
    def set_analysis_faults(self, path: str) -> None:
        """Tell the panel which fault list the analysis ran on."""
        self._analysis_faults = (path or "").strip()
        self._apply_analysis_faults()
        run_dir = self.run_dir_row.path()
        if (self._analysis_faults and self.mode_run_dir.isChecked()
                and (not run_dir or run_dir == self._auto_run_dir)):
            self.prefill_run_dir()

    def _apply_analysis_faults(self) -> None:
        row = self._path_rows.get("faults")
        if row is None:
            return
        linked = self.use_analysis_faults.isChecked() and bool(self._analysis_faults)
        if linked:
            row.set_path(self._analysis_faults)
        row.setEnabled(not linked)

    def _on_use_analysis_faults(self, checked: bool) -> None:
        self._apply_analysis_faults()
        self.refresh_preview()
        self._notify_config_changed()

    def _on_mode_changed(self, _checked: bool) -> None:
        self.run_dir_widget.setVisible(self.mode_run_dir.isChecked())
        if self.mode_run_dir.isChecked() and not self.run_dir_row.path():
            self.prefill_run_dir()
        self._notify_config_changed()

    def _fault_list_for_run_dir(self) -> str:
        row = self._path_rows.get("faults")
        return self._analysis_faults or (row.path() if row is not None else "")

    def prefill_run_dir(self) -> bool:
        """Start the run directory at the one the fault list came from.

        Returns True when every required design file was found there.
        """
        profile = self.current_profile()
        faults = self._fault_list_for_run_dir()
        if profile is None or not faults:
            self._set_status(
                "Enter the ATPG run directory and press Fill paths.")
            self.run_dir_row.edit.setFocus()
            return False
        guess = guess_run_dir(profile, faults)
        self.run_dir_row.set_path(guess)
        self._auto_run_dir = guess
        return self.on_fill_from_run_dir(from_guess=True)

    def _on_input_changed(self, *_args: Any) -> None:
        self.refresh_preview()
        self._notify_config_changed()

    def _on_commands_edited(self) -> None:
        self._dofile_edited = self.commands_view.toPlainText() != self._generated_text
        self._update_edit_button()

    def current_inputs(self) -> VisualizerInputs:
        paths = {key: row.path() for key, row in self._path_rows.items()
                 if row.path()}
        profile = self.current_profile()
        return VisualizerInputs(
            proj=self.proj_edit.text().strip(),
            cfg=self.cfg_edit.text().strip(),
            ward=self.ward_row.path(),
            licence_server=self.licence_edit.text().strip(),
            paths=paths,
            extra_commands=list(self._extra_commands),
            heavy=(self.heavy_check.isChecked()
                   and (profile is None or profile.heavy_enabled)),
            setup_executable=self._setup_executable,
            run_dir=self.run_dir_row.path(),
            phase=self.current_phase(),
            options=self.current_options(),
            fault_model=self.run_fault_model(
                self.run_dir_row.path(), paths.get("faults", "")),
        )

    def run_fault_model(self, run_dir: str, faults: str = "") -> str:
        """``transition`` when the run is at-speed, else ``""``."""
        key = (run_dir, faults)
        cache = self.__dict__.setdefault("_model_cache", {})
        if key not in cache:
            from ..analysis.fault_model import (TRANSITION, model_from_path,
                                                read_run_evidence)
            model = ""
            if run_dir and os.path.isdir(run_dir):
                model = read_run_evidence(run_dir).get("model", "")
            model = model or model_from_path(faults or run_dir)
            cache[key] = model if model == TRANSITION else ""
        return cache[key]

    # -- the run directory ------------------------------------------------
    def current_phase(self) -> str:
        profile = self.current_profile()
        if profile is None or not profile.phases.glob:
            return ""
        return self.phase_combo.currentText().strip()

    def _set_phases(self, profile: ToolProfile, run_dir: str,
                    wanted: str = "") -> None:
        spec = profile.phases
        self.run_form.setRowVisible(self.phase_combo, bool(spec.glob))
        phases = phases_in_run(profile, run_dir) if spec.glob else []
        if spec.glob and not phases and spec.default:
            phases = [spec.default]
        current = wanted or self.phase_combo.currentText() or spec.default
        self.phase_combo.blockSignals(True)
        self.phase_combo.clear()
        self.phase_combo.addItems(phases)
        for choice in (current, spec.default):
            if choice in phases:
                self.phase_combo.setCurrentIndex(phases.index(choice))
                break
        self.phase_combo.blockSignals(False)

    def _on_phase_picked(self, _index: int) -> None:
        profile = self.current_profile()
        if profile is None or self._restoring or self._filling:
            return
        keys = [e.key for e in profile.commands.load
                if any(PHASE_PLACEHOLDER in g for g in e.run_dir_globs)]
        self._fill_rows(keys=keys)
        self.refresh_preview()
        self._notify_config_changed()

    def _set_atpg_modes(self, modes: List[str], current: str) -> None:
        self._atpg_modes = list(modes)
        self.atpg_mode_combo.blockSignals(True)
        self.atpg_mode_combo.clear()
        for mode in modes:
            self.atpg_mode_combo.addItem(os.path.basename(mode), mode)
        index = self.atpg_mode_combo.findData(current)
        if index >= 0:
            self.atpg_mode_combo.setCurrentIndex(index)
        self.atpg_mode_combo.blockSignals(False)
        self.run_form.setRowVisible(self.atpg_mode_combo, len(modes) > 1)

    def _on_atpg_mode_picked(self, _index: int) -> None:
        mode = self.atpg_mode_combo.currentData()
        if not mode or self._filling or mode == self.run_dir_row.path():
            return
        self.run_dir_row.set_path(str(mode))
        self.on_fill_from_run_dir(match=False)

    def _resolve_run_dir(self, from_guess: bool) -> str:
        """Turn whatever folder was entered into the ATPG mode folder."""
        run_dir = self.run_dir_row.path()
        modes = find_run_modes(run_dir) if run_dir else []
        if modes:
            here = os.path.abspath(run_dir)
            if modes == [here]:
                # Offer the other modes of the same run as well.
                siblings = find_run_modes(os.path.dirname(here))
                if here in siblings:
                    modes = siblings
            if here not in modes:
                picked = self.atpg_mode_combo.currentData()
                here = picked if picked in modes else modes[0]
            if here != run_dir:
                automatic = from_guess or run_dir == self._auto_run_dir
                run_dir = here
                self.run_dir_row.set_path(run_dir)
                if automatic:
                    self._auto_run_dir = run_dir
        self._set_atpg_modes(modes, run_dir)
        return run_dir

    def _clear_ward_setup(self) -> None:
        self._setup_executable = ""
        self._auto_setup = {}
        self.setup_note.setVisible(False)

    def _apply_ward_setup(self, profile: ToolProfile, run_dir: str) -> None:
        """Take the project, config and setup version the workarea recorded."""
        setup = read_ward_setup(profile, run_dir) if run_dir else None
        if setup is None:
            self._clear_ward_setup()
            return
        previous = self._auto_setup
        for edit, value, key in ((self.proj_edit, setup.proj, "proj"),
                                 (self.cfg_edit, setup.cfg, "cfg")):
            if value:
                self._set_if_default(
                    edit, value,
                    [self._profile_defaults.get(key, ""), previous.get(key, "")])
        self._setup_executable = setup.executable
        self._auto_setup = {"proj": setup.proj, "cfg": setup.cfg}
        note = f"Project setup taken from the workarea's own record: {setup.path}."
        if setup.executable and setup.executable != profile.psetup.executable:
            note += f"  Setup wrapper: {setup.executable}."
        if setup.note:
            note += f"  Note: {setup.note}."
        typed = self.proj_edit.text().strip()
        if typed != setup.proj:
            note += (f"  The form's project ({typed}) is not the workarea's "
                     f"({setup.proj}).")
        self.setup_note.setText(note)
        self.setup_note.setVisible(True)

    def _fill_rows(self, keys: Optional[List[str]] = None,
                   only_empty: bool = False) -> None:
        """Fill some path rows from the run directory, quietly."""
        profile = self.current_profile()
        run_dir = self.run_dir_row.path()
        if profile is None or not run_dir or not os.path.isdir(run_dir):
            return
        found, _warnings = derive_paths_from_run_dir(
            profile, run_dir, self.current_phase(), self.current_options())
        for key, path in found.items():
            row = self._path_rows.get(key)
            if row is None or not row.isEnabled():
                continue
            if (keys is not None and key not in keys) or (only_empty and row.path()):
                continue
            row.set_path(path)

    def set_run_folder(self, folder: str) -> bool:
        """Point the form at an ATPG run and fill it from there."""
        folder = (folder or "").strip()
        if not folder:
            return False
        self.mode_run_dir.setChecked(True)
        self.run_dir_row.set_path(folder)
        self._auto_run_dir = folder
        return self.on_fill_from_run_dir()

    def on_fill_from_run_dir(self, from_guess: bool = False,
                             match: bool = True) -> bool:
        """Fill the project setup and the design paths from the run directory.

        The directory may be the run's workarea or any folder of the run; it
        is replaced by the ATPG mode folder found there. With *match*, the
        profile follows the project the workarea was set up for.

        Returns True when every required design file was found.
        """
        profile = self.current_profile()
        if profile is None or self._filling:
            return False
        self._filling = True
        try:
            return self._fill_from_run_dir(profile, bool(from_guess), match)
        finally:
            self._filling = False

    def _fill_from_run_dir(self, profile: ToolProfile, from_guess: bool,
                           match: bool) -> bool:
        notes: List[str] = []
        run_dir = self._resolve_run_dir(from_guess)
        if match and run_dir:
            matched = match_profile(self._profiles, run_dir)
            if matched is not None and matched.name != profile.name:
                self.select_profile(matched.name)
                profile = self.current_profile() or profile
                notes.append(f"Profile set to {profile.title}, the project "
                             "this workarea was set up for.")
        self._apply_ward_setup(profile, run_dir)
        self._set_phases(profile, run_dir)
        options = self.current_options()
        found, warnings = derive_paths_from_run_dir(
            profile, run_dir, self.current_phase(), options)
        for key, path in found.items():
            row = self._path_rows.get(key)
            if row is not None and row.isEnabled():
                row.set_path(path)
        missing = [e.label or e.key for e in profile.commands.load
                   if e.takes_path and e.required and e.key not in found
                   and (not e.option or options.get(e.option, False))
                   and not (self._path_rows.get(e.key) is not None
                            and self._path_rows[e.key].path())]
        filled = ", ".join(sorted(found)) or "nothing"
        if missing:
            where = ("the fault list's run directory" if from_guess
                     else "this run directory")
            message = (f"No {', '.join(missing)} found in {where} "
                       f"({run_dir or 'not set'}). Enter the ATPG run "
                       "directory that holds them under 'Run directory' and "
                       "press Fill paths.")
            if found:
                message += f"  Filled: {filled}."
            self.run_dir_row.edit.setFocus()
            self.run_dir_row.edit.selectAll()
        else:
            message = f"Filled: {filled}."
            if from_guess:
                message = (f"Run directory taken from the fault list: "
                           f"{run_dir}.  {message}")
        if warnings:
            message += "  " + "  ".join(warnings)
        if notes:
            message = "  ".join(notes) + "  " + message
        self._set_status(message, bool(missing or warnings))
        self.refresh_preview()
        return not missing

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------
    @property
    def _generated_text(self) -> str:
        return self._last_generated

    def refresh_preview(self) -> None:
        """Rebuild the dofile preview, discarding any hand edits."""
        profile = self.current_profile()
        if profile is None:
            return
        try:
            text = build_dofile(profile, self.current_inputs())
        except LaunchInputError as exc:
            text = f"# Cannot build the commands yet:\n# {exc}\n"
        self._last_generated = text
        self.commands_view.blockSignals(True)
        self.commands_view.setPlainText(text)
        self.commands_view.blockSignals(False)
        self._dofile_edited = False
        self._update_edit_button()
        self.refresh_health()

    def add_fault_commands(self, fault_path: str, stuck_value: str = "") -> bool:
        """Append the profile's inspection commands for one fault."""
        profile = self.current_profile()
        if profile is None:
            self._set_status("No launch profile is selected.", True)
            return False
        if not profile.commands.fault_inspect:
            self._set_status(
                f"Profile '{profile.title}' defines no fault-inspection commands.",
                True)
            return False
        try:
            commands = fault_inspect_commands(profile, fault_path, stuck_value)
        except LaunchInputError as exc:
            self._set_status(str(exc), True)
            return False
        if not commands:
            self._set_status(
                "That fault has no stuck-at value recorded, and every "
                "inspection command in this profile needs one.", True)
            return False
        added = [c for c in commands if c not in self._extra_commands]
        self._extra_commands.extend(added)
        self.refresh_preview()
        self._set_status(
            f"Added {len(added)} command(s) for {fault_path}. "
            "They run after the viewer opens." if added
            else f"{fault_path} is already in the command list.")
        return True

    def clear_extra_commands(self) -> None:
        self._extra_commands = []
        self.refresh_preview()
        self._set_status("Cleared the added fault commands.")

    def on_copy_commands(self) -> None:
        profile = self.current_profile()
        if profile is None:
            return
        from ..launcher.visualizer import describe_chain
        try:
            steps = describe_chain(profile, self.current_inputs())
        except LaunchInputError as exc:
            self._set_status(f"Cannot build the chain: {exc}", True)
            return
        header = [
            "# Run these in order. The first line starts a new shell;",
            "# everything after 'tessent -shell' is typed at the tool prompt.",
        ]
        QApplication.clipboard().setText("\n".join(header + steps))
        self._set_status("The whole chain was copied to the clipboard.")

    # ------------------------------------------------------------------
    # Launching
    # ------------------------------------------------------------------
    def on_launch(self) -> bool:
        profile = self.current_profile()
        if profile is None:
            self._set_status("No launch profile is selected.", True)
            return False
        if profile.is_template:
            self._set_status("Cannot launch: " + self._template_message(profile),
                             True)
            return False
        inputs = self.current_inputs()
        missing = missing_inputs(profile, inputs)
        if missing:
            self._set_status("Still needed: " + ", ".join(missing), True)
            return False
        if find_terminal(profile.terminal_preference) is None:
            self._set_status(
                "No supported terminal emulator was found. Use 'Copy commands' "
                "and run the chain by hand.", True)
            return False
        blockers = [c for c in self.refresh_health()
                    if not c.ok and c.blocking and c.label != "Terminal emulator"]
        if blockers:
            self._set_status(
                "Cannot launch yet — see 'Ready to launch?': "
                + "; ".join(f"{c.label}: {c.detail}" for c in blockers), True)
            return False
        if self.has_pending_job():
            choice = self._ask_pending_job()
            if choice == "abort":
                return False
            if choice == "cancel":
                self.cancel_job()
        if not inputs.heavy and machine.enabled():
            others = sum(1 for k in self._slots
                         if k != self._selected and self.has_live_session(k))
            alarm = machine.visualizer_alarm(machine.probe(), others)
            if alarm:
                choice = self._ask_memory_launch(
                    alarm, profile.heavy_enabled)
                if choice == "cancel":
                    return False
                if choice == "heavy":
                    self.heavy_check.setChecked(True)
                    inputs = self.current_inputs()

        override = self.commands_view.toPlainText() if self._dofile_edited else None
        try:
            bundle = write_launch_bundle(profile, inputs, dofile_text=override)
        except (LaunchInputError, ProfileError, OSError) as exc:
            self._set_status(f"Cannot launch: {exc}", True)
            return False

        ok, pid = QProcess.startDetached(bundle.argv[0], bundle.argv[1:])
        if not ok:
            self._set_status(
                f"The terminal ({bundle.terminal}) could not be started. "
                f"The scripts are in {bundle.directory} and can be run by hand.",
                True)
            self._enable_script_folder(bundle.directory)
            return False

        self._cur.run_keys |= run_keys(inputs.run_dir,
                                       inputs.paths.get("faults", ""))

        self._enable_script_folder(bundle.directory)
        self._start_log_tail(bundle.log_path)
        self._begin_session(bundle)
        if bundle.heavy:
            message = (f"Submitting to Netbatch from {bundle.terminal} (pid "
                       f"{pid}). Tessent opens in its own window on the heavy "
                       f"machine once the job starts and the design loads.")
        else:
            message = (f"Launched in {bundle.terminal} (pid {pid}). "
                       f"Loading the design takes a while; the viewer opens "
                       f"when the commands finish.")
        if bundle.setup_reused:
            message = ("Already inside the project setup, so it was reused "
                       "rather than entered again.  " + message)
        if bundle.warnings:
            message += "  " + "  ".join(bundle.warnings)
        self._set_status(message, bool(bundle.warnings))
        self.status_message.emit("Tessent Visualizer launching…")
        self.launched.emit()
        return True

    def _ask_memory_launch(self, message: str, heavy_ok: bool) -> str:
        """"launch", "heavy" or "cancel" when memory is short here."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Low memory for Tessent")
        box.setText(message)
        go = box.addButton("Launch anyway", QMessageBox.AcceptRole)
        heavy = (box.addButton("Use heavy mode (Netbatch)",
                               QMessageBox.ActionRole) if heavy_ok else None)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is go:
            return "launch"
        if heavy is not None and clicked is heavy:
            return "heavy"
        return "cancel"

    # ------------------------------------------------------------------
    # Sessions (one per compared run)
    # ------------------------------------------------------------------
    def slot_keys(self) -> List[str]:
        return list(self._slots)

    def selected_slot(self) -> str:
        return self._selected

    def slot_label(self, key: str) -> str:
        slot = self._slots.get(key)
        return slot.label if slot is not None else ""

    def set_slot_label(self, key: str, label: str) -> None:
        slot = self._slots.get(key)
        if slot is not None and label:
            slot.label = label
            self._refresh_slot_combo()

    def ensure_slot(self, key: str, label: str = "") -> _Slot:
        """The session slot *key*; a new one starts from the main form."""
        slot = self._slots.get(key)
        if slot is None:
            slot = _Slot(key, label or "Compared run")
            main = self._slots[MAIN_SLOT]
            base = (self._form_config() if self._selected == MAIN_SLOT
                    else dict(main.form or {}))
            # Same project and licence; the run's own paths are filled later.
            slot.form = {k: v for k, v in base.items()
                         if k not in ("paths", "run_dir", "phase")}
            self._slots[key] = slot
        elif label:
            slot.label = label
        self._refresh_slot_combo()
        return slot

    def _refresh_slot_combo(self) -> None:
        self.slot_combo.blockSignals(True)
        self.slot_combo.clear()
        for key, slot in self._slots.items():
            live = slot.state["_session_ready"] and slot.state["_session"]
            self.slot_combo.addItem(
                slot.label + ("  — live" if live else ""), key)
        self.slot_combo.setCurrentIndex(
            max(0, self.slot_combo.findData(self._selected)))
        self.slot_combo.blockSignals(False)
        self.slot_row.setVisible(len(self._slots) > 1)

    def _on_slot_picked(self, index: int) -> None:
        key = self.slot_combo.itemData(index)
        if key:
            self.select_slot(str(key))

    def select_slot(self, key: str) -> bool:
        """Show (and launch into) session *key*."""
        if key not in self._slots or key == self._selected:
            return key in self._slots
        old = self._slots[self._selected]
        old.form = self._form_config()
        old.edited_text = (self.commands_view.toPlainText()
                           if self._dofile_edited else "")
        self._selected = key
        self._cur = self._slots[key]
        slot = self._cur
        edited, text = self._dofile_edited, slot.edited_text
        if slot.form:
            self._apply_form_config(slot.form)
        if edited and text:
            self.commands_view.setPlainText(text)
            self._dofile_edited = True
        self.session_label.setText(slot.session_text)
        theme.set_css(self.session_label, "color: #1a7f37;"
                      if self._session_ready else "color: #777;")
        self.cancel_job_btn.setVisible(slot.cancel_visible)
        self.open_dir_btn.setEnabled(bool(self._script_dir))
        self._reload_log_view()
        self._refresh_slot_combo()
        self.refresh_health()
        return True

    def _main_form(self) -> Dict[str, Any]:
        if self._selected == MAIN_SLOT:
            return self._form_config()
        return dict(self._slots[MAIN_SLOT].form or self._form_config())

    def prepare_slot(self, key: str, label: str, run_dir: str = "",
                     faults: str = "", netlist: str = "") -> bool:
        """Select session *key* and fill its form for one run.

        Returns True when every required design file was found.
        """
        slot = self.ensure_slot(key, label)
        self.select_slot(key)
        slot.run_keys = run_keys(run_dir, faults)
        folder = run_dir
        if not folder and faults:
            from ..analysis.fault_model import find_mode_dir
            folder = find_mode_dir(faults) or os.path.dirname(faults)
        if folder:
            if key != MAIN_SLOT:
                self.use_analysis_faults.setChecked(False)
            ok = self.set_run_folder(folder)
        else:
            ok = False
        for name, path in (("faults", faults), ("netlist", netlist)):
            row = self._path_rows.get(name)
            if row is not None and path and row.isEnabled() and not row.path():
                row.set_path(path)
        slot.form = self._form_config()
        return ok

    def slot_for_run(self, keys: set, live_only: bool = True) -> Optional[str]:
        """The session that belongs to the run identified by *keys*."""
        for key, slot in self._slots.items():
            if keys and slot.run_keys & keys and (
                    not live_only or self.has_live_session(key)):
                return key
        return None

    def slot_run_keys(self, key: str) -> set:
        slot = self._slots.get(key)
        return set(slot.run_keys) if slot is not None else set()

    def live_count(self) -> int:
        return sum(1 for key in self._slots if self.has_live_session(key))

    def starting_count(self) -> int:
        return sum(1 for key in self._slots
                   if self.slot_state(key) == "starting")

    def slot_state(self, key: str) -> str:
        """"live", "starting" (launched, not up yet) or "" (no session)."""
        slot = self._slots.get(key)
        if slot is None or slot.state["_session"] is None:
            return ""
        return "live" if slot.state["_session_ready"] else "starting"

    def _tick(self, method: Callable[[], Any], timer: QTimer,
              wanted: Callable[[_Slot], bool]) -> None:
        """Run a poller once for every session that needs it."""
        for slot in list(self._slots.values()):
            if not wanted(slot):
                continue
            self._cur = slot
            try:
                method()
            finally:
                self._cur = self._slots[self._selected]
        if any(wanted(s) for s in self._slots.values()):
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()

    def _tick_sessions(self) -> None:
        self._tick(self._poll_session, self._session_timer,
                   lambda s: s.state["_session"] is not None
                   and not s.state["_session_ready"])
        self._refresh_slot_combo()

    def _tick_alive(self) -> None:
        self._tick(self._check_alive, self._alive_timer,
                   lambda s: s.state["_session"] is not None
                   and s.state["_session_ready"])

    def _tick_jobs(self) -> None:
        self._tick(self._poll_job, self._job_timer,
                   lambda s: bool(s.state["_job_file"])
                   and not s.state["_session_ready"]
                   and s.state["_session"] is not None)

    def _is_shown(self) -> bool:
        return self._cur is self._slots.get(self._selected)

    def _show_cancel_job(self, visible: bool) -> None:
        self._cur.cancel_visible = visible
        if self._is_shown():
            self.cancel_job_btn.setVisible(visible)

    def _reload_log_view(self) -> None:
        """Show the tail of the selected session's log."""
        self.log_view.clear()
        path = self._log_path
        if not path:
            return
        self.log_view.appendPlainText(f"[watching {path}]")
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(0, os.SEEK_END)
                end = fh.tell()
                fh.seek(max(0, end - MAX_LOG_CHARS))
                chunk = fh.read()
                self._log_offset = fh.tell()
        except OSError:
            return
        if chunk:
            self.log_view.appendPlainText(chunk.rstrip("\n"))
        self._log_timer.start()

    # ------------------------------------------------------------------
    # The live control channel
    # ------------------------------------------------------------------
    def _begin_session(self, bundle) -> None:
        self._session_ready = False
        self._ping = None
        self._ping_down = 0
        self._bundle = bundle
        self._launch_form = self._form_config()
        self._reset_job()
        if getattr(bundle, "heavy", False) and getattr(bundle, "job_file", ""):
            self._job_file = bundle.job_file
            self._job_since = time.monotonic()
            self._job_timer.start()
        if not bundle.token or not bundle.port_file:
            self._session = None
            self._set_session_label(
                "No control channel (this profile disables it)")
            return
        self._session = LiveSession(bundle.port_file, bundle.token)
        self._set_session_label(
            "Queued on Netbatch — waiting for the remote session…"
            if getattr(bundle, "heavy", False) else "Session starting…")
        self._session_timer.start()

    def _poll_session(self) -> None:
        if self._session is None:
            self._session_timer.stop()
            return
        endpoint = self._session.endpoint
        if endpoint is None:
            return
        # The listener is up from the top of the dofile, but the tool answers
        # only once the design is loaded and the Visualizer has opened.
        if self._ping is None:
            self._ping = self._start_ping(self._session)
            if not self._ping["done"] and self._ping_down == 0:
                self._set_session_label(
                    "Tessent is loading the design — waiting for the "
                    "Visualizer to open…")
        ping = self._ping
        if not ping["done"]:
            return
        self._ping = None
        if ping["result"] != PING_READY:
            self._ping_down = (self._ping_down + 1
                               if ping["result"] == PING_DOWN else 0)
            if self._ping_down >= ALIVE_MISSES and not self._job_id:
                self._session_timer.stop()
                self._session = None
                self._set_session_label(
                    "No live session (the Tessent session is not running)")
                self.status_message.emit("Tessent Visualizer session closed.")
            return
        self._session_timer.stop()
        self._session_ready = True
        self._alive_misses = 0
        self._alive_timer.start()
        self._job_timer.stop()
        self._show_cancel_job(False)
        if getattr(getattr(self, "_bundle", None), "heavy", False):
            self._set_session_label(
                f"Live session on {endpoint[0]}:{endpoint[1]} (heavy)")
        else:
            self._set_session_label(f"Live session on port {endpoint[1]}")
        self.status_message.emit("Tessent Visualizer is open and connected.")

    @staticmethod
    def _start_ping(session: _LiveSession) -> Dict[str, Any]:
        """Ping off the GUI thread; the dict fills in when it returns."""
        ping: Dict[str, Any] = {"done": False, "result": PING_DOWN}

        def run() -> None:
            try:
                ping["result"] = session.ping()
            finally:
                ping["done"] = True

        threading.Thread(target=run, name="atpg-vis-ping", daemon=True).start()
        return ping

    def _check_alive(self) -> bool:
        """Drop the session once its listener stops answering.

        The port file outlives the tool, so only a connection proves it is up.
        """
        session = self._session
        if session is None or not self._session_ready:
            self._alive_timer.stop()
            return False
        if session.is_listening():
            self._alive_misses = 0
            return True
        self._alive_misses += 1
        if self._alive_misses < ALIVE_MISSES:
            return True
        self._alive_timer.stop()
        self._session = None
        self._session_ready = False
        self._set_session_label(
            "No live session (the Tessent session was closed)")
        self.status_message.emit("Tessent Visualizer session closed.")
        return False

    def _set_session_label(self, text: str) -> None:
        self._cur.session_text = text
        if not self._is_shown():
            self._refresh_slot_combo()
            return
        self.session_label.setText(text)
        theme.set_css(self.session_label,
                      "color: #1a7f37;" if self._session_ready else "color: #777;")

    # ------------------------------------------------------------------
    # Heavy mode: the Netbatch job
    # ------------------------------------------------------------------
    def _reset_job(self) -> None:
        self._job_timer.stop()
        self._job_id = ""
        self._job_file = ""
        self._job_seen = False
        self._job_last_query = 0.0
        self._show_cancel_job(False)

    def job_id(self) -> str:
        return self._job_id

    def has_pending_job(self) -> bool:
        """A heavy job was submitted and its Tessent session is not up yet."""
        return bool(self._job_id) and not self._session_ready

    def _start_nb(self, argv: List[str],
                  on_done: Callable[[int, str], None]) -> bool:
        """Run a Netbatch command without blocking; *on_done(rc, output)*."""
        program = shutil.which(argv[0]) or argv[0]
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        timer = QTimer(proc)
        timer.setSingleShot(True)
        timer.timeout.connect(proc.kill)
        reported = [False]

        def finished(code: int, _status: Any) -> None:
            if reported[0]:
                return
            reported[0] = True
            timer.stop()
            text = bytes(proc.readAll()).decode("utf-8", "replace")
            proc.deleteLater()
            on_done(code, text)

        def failed(error: Any) -> None:
            if error == QProcess.FailedToStart:
                finished(-1, proc.errorString())

        proc.finished.connect(finished)
        proc.errorOccurred.connect(failed)
        proc.start(program, argv[1:])
        timer.start(NB_TIMEOUT_MS)
        return True

    def _poll_job(self) -> None:
        if self._session_ready:
            self._job_timer.stop()
            return
        if not self._job_id:
            self._job_id = read_job_id(self._job_file)
            if not self._job_id:
                return
            self._show_cancel_job(True)
            self.cancel_job_btn.setEnabled(True)
            self._set_session_label(
                f"Netbatch job {self._job_id} submitted — waiting for its "
                "status…")
        now = time.monotonic()
        if self._job_busy or now - self._job_last_query < JOB_STATUS_EVERY_S:
            return
        self._job_last_query = now
        self._job_busy = True
        job = self._job_id

        def done(_rc: int, text: str) -> None:
            self._job_busy = False
            if job == self._job_id:
                self._on_job_status(text)

        self._start_nb(job_status_argv(job), done)

    def _on_job_status(self, text: str) -> None:
        if self._session_ready or not self._job_id:
            return
        found = parse_job_status(text, self._job_id)
        if found is None:
            # Netbatch reports a fresh job only after a short lag.
            if self._job_seen:
                self._set_session_label(
                    f"Netbatch job {self._job_id} is no longer queued or "
                    "running, and Tessent never reported in. Check the "
                    "Netbatch job log.")
                self._end_job()
            return
        self._job_seen = True
        status, reason = found
        minutes = int((time.monotonic() - self._job_since) // 60)
        if status.lower().startswith("run"):
            self._set_session_label(
                f"Netbatch job {self._job_id} is running — waiting for "
                "Tessent to start…")
        else:
            detail = f" ({reason})" if reason else ""
            self._set_session_label(
                f"Netbatch job {self._job_id}: {status}{detail} — submitted "
                f"{minutes} min ago")

    def _end_job(self) -> None:
        self._job_timer.stop()
        self._job_id = ""
        self._show_cancel_job(False)
        if not self._session_ready:
            self._session_timer.stop()
            self._session = None

    def on_cancel_job(self) -> None:
        if not self._job_id:
            return
        answer = QMessageBox.question(
            self, "Cancel Netbatch job",
            f"Remove Netbatch job {self._job_id}? Tessent will not open "
            "for it.")
        if answer == QMessageBox.Yes:
            self.cancel_job()

    def cancel_job(self) -> bool:
        """Remove the pending heavy job.  Returns True when removal started."""
        job = self._job_id
        if not job:
            return False
        self.cancel_job_btn.setEnabled(False)
        self._set_session_label(f"Cancelling Netbatch job {job}…")

        def done(rc: int, text: str) -> None:
            ok = rc == 0 or "removed successfully" in text
            if ok:
                self._set_status(f"Netbatch job {job} was removed.")
                self.status_message.emit(f"Netbatch job {job} cancelled.")
            else:
                self._set_status(
                    f"Could not remove Netbatch job {job}: "
                    f"{text.strip() or 'nbjob remove failed'}", True)
            if job != self._job_id:
                return
            if ok:
                self._set_session_label(f"Netbatch job {job} cancelled")
                self._end_job()
            else:
                self.cancel_job_btn.setEnabled(True)

        return self._start_nb(job_remove_argv(job), done)

    def _ask_pending_job(self) -> str:
        """'cancel', 'keep' or 'abort' for a launch while a job is pending."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Netbatch job still pending")
        box.setText(
            f"Netbatch job {self._job_id} has not started Tessent yet. If it "
            "starts later, Tessent opens in a window of its own.")
        cancel = box.addButton("Cancel it and launch", QMessageBox.AcceptRole)
        keep = box.addButton("Keep it and launch", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is cancel:
            return "cancel"
        if clicked is keep:
            return "keep"
        return "abort"

    def has_live_session(self, key: Optional[str] = None) -> bool:
        slot = self._cur if key is None else self._slots.get(key)
        if slot is None:
            return False
        return (slot.state["_session"] is not None
                and bool(slot.state["_session_ready"]))

    def export_live_session(self) -> Optional[Dict[str, Any]]:
        """Where another window can re-attach to the sessions (no secrets).

        The main session is the top level; others are under ``"slots"``.
        """
        main = self._export_slot(self._slots[MAIN_SLOT])
        others = [d for d in (self._export_slot(s) for k, s in
                              self._slots.items() if k != MAIN_SLOT) if d]
        if main is None and not others:
            return None
        data = dict(main or {})
        if others:
            data["slots"] = others
        return data

    def _export_slot(self, slot: _Slot) -> Optional[Dict[str, Any]]:
        state = slot.state
        bundle = state["_bundle"]
        if state["_session"] is None or bundle is None or not bundle.port_file:
            return None
        return {"directory": bundle.directory,
                "port_file": bundle.port_file,
                "log_path": bundle.log_path or "",
                "heavy": bool(getattr(bundle, "heavy", False)),
                "agent_eval": bool(getattr(bundle, "agent_eval", False)),
                "job_file": getattr(bundle, "job_file", "") or "",
                "launch_form": dict(state["_launch_form"] or {}),
                "slot": slot.key, "label": slot.label,
                "run_keys": sorted(slot.run_keys)}

    def export_launch_forms(self) -> Dict[str, Dict[str, Any]]:
        """Every session's form, to relaunch them elsewhere."""
        out = {}
        for key, slot in self._slots.items():
            form = (self._form_config() if key == self._selected
                    else dict(slot.form or {}))
            out[key] = {"label": slot.label, "form": form,
                        "run_keys": sorted(slot.run_keys)}
        return out

    def restore_launch_forms(self, forms: Dict[str, Any]) -> None:
        """Recreate the sessions' forms (not the sessions) from an export."""
        for key, entry in (forms or {}).items():
            if not isinstance(entry, dict) or key == MAIN_SLOT:
                continue
            slot = self.ensure_slot(str(key), str(entry.get("label", "")))
            slot.form = dict(entry.get("form") or {})
            slot.run_keys = set(entry.get("run_keys") or [])
        main = (forms or {}).get(MAIN_SLOT)
        if isinstance(main, dict):
            self._slots[MAIN_SLOT].run_keys = set(main.get("run_keys") or [])

    def attach_live_session(self, data: Dict[str, Any]) -> bool:
        """Take over the sessions another window launched (see export)."""
        attached = False
        if data.get("port_file"):
            attached = self._attach_slot(
                str(data.get("slot") or MAIN_SLOT), data)
        for entry in data.get("slots") or []:
            if isinstance(entry, dict):
                attached = self._attach_slot(
                    str(entry.get("slot") or OTHER_SLOT), entry) or attached
        return attached

    def _attach_slot(self, key: str, data: Dict[str, Any]) -> bool:
        directory = str(data.get("directory") or "")
        port_file = str(data.get("port_file") or "")
        try:
            with open(os.path.join(directory, TOKEN_FILE), "r",
                      encoding="utf-8") as fh:
                token = fh.read().strip()
        except OSError:
            return False
        if not token or not port_file:
            return False
        heavy = bool(data.get("heavy"))
        bundle = SimpleNamespace(
            directory=directory, port_file=port_file, token=token,
            log_path=str(data.get("log_path") or ""), heavy=heavy,
            agent_eval=bool(data.get("agent_eval")),
            job_file=str(data.get("job_file") or "") if heavy else "")
        slot = self.ensure_slot(key, str(data.get("label") or ""))
        slot.run_keys |= set(data.get("run_keys") or [])
        self._cur = slot
        try:
            self._begin_session(bundle)
            if data.get("launch_form"):
                self._launch_form = dict(data["launch_form"])
                if key != self._selected:
                    slot.form = dict(data["launch_form"])
            self._enable_script_folder(directory)
            if bundle.log_path:
                self._start_log_tail(bundle.log_path)
            self._set_session_label(
                "Re-attaching to the session the previous window launched…")
        finally:
            self._cur = self._slots[self._selected]
        return True

    def agent_target(self, key: str = MAIN_SLOT) -> Optional[Dict[str, Any]]:
        """What the AI agent may reach: the session, its log and its inputs."""
        slot = self._slots.get(key)
        if slot is None or slot.state["_session"] is None:
            return None
        session = slot.state["_session"]
        bundle = slot.state["_bundle"]
        form = slot.state["_launch_form"] or {}
        return {
            "session": session,
            "live": session.port is not None,
            "agent_eval": bool(getattr(bundle, "agent_eval", False)),
            "log_path": getattr(bundle, "log_path", "") or "",
            "profile": form.get("profile", ""),
            "design_inputs": {k: v for k, v in (form.get("paths") or {}).items()
                              if v},
            "slot": key,
            "label": slot.label,
            "run_keys": sorted(slot.run_keys),
        }

    def agent_targets(self) -> Dict[str, Dict[str, Any]]:
        """Every session the agent may reach, by slot."""
        out = {}
        for key in self._slots:
            target = self.agent_target(key)
            if target is not None:
                out[key] = target
        return out

    def signal_actions(self) -> List[InspectAction]:
        """The profile's 'show this object' actions, for building a menu."""
        profile = self.current_profile()
        if profile is None:
            return []
        try:
            return signal_inspect_actions(profile)
        except Exception as exc:
            logger.warning("profile %s has a bad signal_inspect entry: %s",
                           profile.name, exc)
            return []

    def show_signal(self, obj: str, action: Optional[InspectAction] = None,
                    key: Optional[str] = None) -> bool:
        """Display *obj* in a running viewer (session *key*, default the
        one shown).  Returns True on success."""
        actions = self.signal_actions()
        if action is None:
            if not actions:
                self._set_status(
                    "This profile defines no way to show an object in the "
                    "viewer (commands.signal_inspect is empty).", True)
                return False
            action = actions[0]
        slot = self._slots.get(key) if key else self._cur
        session = slot.state["_session"] if slot is not None else None
        if session is None:
            self._set_status(
                f"No live session. Launch the viewer first, then '{obj}' can "
                f"be shown in it. The command would be: "
                f"{action.rendered(obj)}", True)
            return False
        try:
            reply = session.send(action, obj)
        except LiveSessionError as exc:
            self._set_status(f"Could not show {obj}: {exc}", True)
            return False
        self._set_status(
            f"Showing {obj} in the viewer ({action.label})."
            + (f" Tool said: {reply}" if reply else ""))
        self.status_message.emit(f"Sent {obj} to Tessent Visualizer.")
        return True

    def on_open_script_folder(self) -> None:
        if self._script_dir and os.path.isdir(self._script_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._script_dir))

    def _enable_script_folder(self, directory: str) -> None:
        self._script_dir = directory
        if not self._is_shown():
            return
        self.open_dir_btn.setEnabled(True)
        self.open_dir_btn.setToolTip(f"Generated scripts are in {directory}")

    # ------------------------------------------------------------------
    # Log tailing
    # ------------------------------------------------------------------
    def _start_log_tail(self, path: str) -> None:
        self._log_path = path
        self._log_offset = 0
        if not self._is_shown():
            return
        self.log_view.clear()
        self.log_view.appendPlainText(f"[watching {path}]")
        self._log_timer.start()

    def _poll_log(self) -> None:
        if not self._log_path or not os.path.isfile(self._log_path):
            return
        try:
            with open(self._log_path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(self._log_offset)
                chunk = fh.read()
                self._log_offset = fh.tell()
        except OSError:
            return
        if not chunk:
            return
        self.log_view.appendPlainText(chunk.rstrip("\n"))
        document = self.log_view.toPlainText()
        if len(document) > MAX_LOG_CHARS:
            self.log_view.setPlainText(document[-MAX_LOG_CHARS:])

    def stop_log_tail(self) -> None:
        self._log_timer.stop()
        self._session_timer.stop()
        self._alive_timer.stop()

    # ------------------------------------------------------------------
    # Status and settings
    # ------------------------------------------------------------------
    def _set_status(self, text: str, warning: bool = False) -> None:
        if text and len(self._slots) > 1:
            text = f"[{self._cur.label}] {text}"
        self.status_label.setText(text)
        theme.set_css(self.status_label, "color: #a05000;" if warning else "")
        if text:
            logger.debug("visualizer panel: %s", text)

    def _notify_config_changed(self, *_args: Any) -> None:
        self.config_changed.emit()

    # ------------------------------------------------------------------
    # Saved configurations
    # ------------------------------------------------------------------
    def preset_names(self) -> List[str]:
        """Every saved configuration name, in display order."""
        return sorted(self._presets, key=str.lower)

    def save_preset(self, name: str) -> bool:
        """Store the current form under *name*, replacing any existing one."""
        name = (name or "").strip()
        if not name:
            return False
        self._presets[name] = self._form_config()
        self._refresh_preset_combo(select=name)
        self._set_status(f"Saved configuration '{name}'.")
        self._notify_config_changed()
        return True

    def load_preset(self, name: str) -> bool:
        """Apply the saved configuration *name* to the form."""
        cfg = self._presets.get((name or "").strip())
        if cfg is None:
            return False
        self._apply_form_config(cfg)
        self._refresh_preset_combo(select=name)
        self._set_status(f"Loaded configuration '{name}'.")
        self._notify_config_changed()
        return True

    def delete_preset(self, name: str) -> bool:
        """Forget the saved configuration *name* (its file, if any, is kept)."""
        if (name or "").strip() not in self._presets:
            return False
        del self._presets[name.strip()]
        self._preset_files.pop(name.strip(), None)
        self._refresh_preset_combo()
        self._set_status(f"Deleted configuration '{name}'.")
        self._notify_config_changed()
        return True

    def current_preset_name(self) -> str:
        """The saved configuration currently selected, or ``""``."""
        return str(self.preset_combo.currentData() or "")

    def save_preset_to_file(self, path: str, name: str = "") -> bool:
        """Write the current form to *path* and list it under *name*.

        The name defaults to the file stem, so a file called ``fuse_hf.json``
        shows up as ``fuse_hf`` in the list.
        """
        name = (name or "").strip() or os.path.splitext(os.path.basename(path))[0]
        try:
            write_launch_config(path, name, self._form_config())
        except OSError as exc:
            self._set_status(f"Cannot save configuration: {exc}", True)
            return False
        self._presets[name] = self._form_config()
        self._preset_files[name] = path
        self._refresh_preset_combo(select=name)
        self._set_status(f"Saved configuration '{name}' to {path}.")
        self._notify_config_changed()
        return True

    def load_preset_from_file(self, path: str) -> bool:
        """Read a configuration file, apply it, and list it by its name."""
        try:
            name, cfg = read_launch_config(path)
        except ConfigFileError as exc:
            self._set_status(f"Cannot load configuration: {exc}", True)
            return False
        self._presets[name] = dict(cfg)
        self._preset_files[name] = path
        self._apply_form_config(cfg)
        self._refresh_preset_combo(select=name)
        self._set_status(f"Loaded configuration '{name}' from {path}.")
        self._notify_config_changed()
        return True

    def preset_file(self, name: str) -> str:
        """The file a listed configuration came from or was saved to, or ""."""
        return self._preset_files.get((name or "").strip(), "")

    def _refresh_preset_combo(self, select: str = "") -> None:
        keep = select or self.current_preset_name()
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem(_UNSAVED_LABEL, "")
        for name in self.preset_names():
            self.preset_combo.addItem(name, name)
        index = self.preset_combo.findData(keep)
        self.preset_combo.setCurrentIndex(index if index >= 0 else 0)
        self.preset_combo.blockSignals(False)
        has_selection = bool(self.current_preset_name())
        self.delete_preset_btn.setEnabled(has_selection)

    def _on_preset_selected(self, *_args: Any) -> None:
        name = self.current_preset_name()
        if name:
            self.load_preset(name)

    def on_save_preset(self) -> None:
        """Ask where to write the current form, then save and list it."""
        current = self.current_preset_name()
        suggested = self.preset_file(current) if current else ""
        if not suggested:
            stem = config_file_stem(current or self.proj_edit.text().strip()
                                    or self.current_profile_name())
            suggested = os.path.join(default_config_dir(), stem + ".json")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save launch configuration", suggested,
            "Launch configuration (*.json);;All files (*)")
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        self.save_preset_to_file(path)

    def on_load_preset(self) -> None:
        """Ask for a configuration file and apply it."""
        start = default_config_dir() if os.path.isdir(default_config_dir()) else ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Load launch configuration", start,
            "Launch configuration (*.json);;All files (*)")
        if path:
            self.load_preset_from_file(path)

    def on_delete_preset(self) -> None:
        """Delete the selected saved configuration, after confirming."""
        name = self.current_preset_name()
        if not name:
            return
        confirm = QMessageBox.question(
            self, "Delete configuration",
            f"Delete the saved configuration '{name}'?")
        if confirm == QMessageBox.StandardButton.Yes:
            self.delete_preset(name)

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def _form_config(self) -> Dict[str, Any]:
        """The launch form on its own, without the saved-configuration store."""
        return {
            "profile": self.current_profile_name(),
            "proj": self.proj_edit.text().strip(),
            "cfg": self.cfg_edit.text().strip(),
            "ward": self.ward_row.path(),
            "licence_server": self.licence_edit.text().strip(),
            "paths": {key: row.path() for key, row in self._path_rows.items()},
            "run_dir": self.run_dir_row.path(),
            "mode": "run_dir" if self.mode_run_dir.isChecked() else "individual",
            "use_analysis_faults": self.use_analysis_faults.isChecked(),
            "heavy_mode": self.heavy_check.isChecked(),
            "phase": self.phase_combo.currentText().strip(),
            "options": self.current_options(),
            "setup_executable": self._setup_executable,
            "auto_setup": dict(self._auto_setup),
        }

    def _apply_form_config(self, cfg: Dict[str, Any]) -> None:
        if not isinstance(cfg, dict):
            return
        self._restoring = True
        try:
            self._restore_form(cfg)
        finally:
            self._restoring = False
        self.refresh_preview()

    def _restore_form(self, cfg: Dict[str, Any]) -> None:
        name = str(cfg.get("profile", ""))
        if name:
            # A saved selection of the template is a stale default from before
            # templates were told apart; fall back to the real profile.
            chosen = next((p for p in self._profiles if p.name == name), None)
            if chosen is not None and chosen.is_template:
                real = self._first_real_profile_name()
                if real and real != name:
                    name = real
                    self._set_status(
                        f"The saved profile was the template; switched to "
                        f"'{real}'.")
            # Selecting the profile rebuilds the path rows, so it must happen
            # before the saved paths are written into them.
            self.select_profile(name)
        self.proj_edit.setText(str(cfg.get("proj", "")))
        self.cfg_edit.setText(str(cfg.get("cfg", "")))
        self.ward_row.set_path(str(cfg.get("ward", "")))
        self.licence_edit.setText(str(cfg.get("licence_server", "")))
        self._fill_licence_default()
        self.run_dir_row.set_path(str(cfg.get("run_dir", "")))
        if str(cfg.get("mode", "")) == "individual":
            self.mode_individual.setChecked(True)
        else:
            self.mode_run_dir.setChecked(True)
        self.use_analysis_faults.setChecked(
            bool(cfg.get("use_analysis_faults", True)))
        self.heavy_check.setChecked(bool(cfg.get("heavy_mode", False)))
        for key, value in dict(cfg.get("options") or {}).items():
            check = self._option_checks.get(str(key))
            if check is not None:
                check.setChecked(bool(value))
        self._setup_executable = str(cfg.get("setup_executable", ""))
        self._auto_setup = {str(k): str(v) for k, v in
                            dict(cfg.get("auto_setup") or {}).items()}
        profile = self.current_profile()
        if profile is not None:
            self._set_phases(profile, self.run_dir_row.path(),
                             wanted=str(cfg.get("phase", "")))
        for key, value in dict(cfg.get("paths") or {}).items():
            row = self._path_rows.get(str(key))
            if row is not None:
                row.set_path(str(value))

    def export_settings(self) -> Dict[str, Any]:
        """Serialise the form and the saved configurations for persistence.

        Both live in the same blob so the existing per-user settings file
        carries them with no extra wiring; the panel itself does no file IO.
        """
        payload = self._main_form()
        payload["presets"] = {name: dict(cfg)
                              for name, cfg in self._presets.items()}
        payload["preset_files"] = dict(self._preset_files)
        payload["last_preset"] = self.current_preset_name()
        return payload

    def import_settings(self, cfg: Dict[str, Any]) -> None:
        if not isinstance(cfg, dict):
            return
        self._presets = {
            str(name): dict(value)
            for name, value in dict(cfg.get("presets") or {}).items()
            if isinstance(value, dict)
        }
        self._preset_files = {
            str(name): str(path)
            for name, path in dict(cfg.get("preset_files") or {}).items()
            if name in self._presets and path
        }
        self._apply_form_config(cfg)
        # The form was just restored from the last session, so the remembered
        # configuration is only marked as selected, never re-applied over it.
        self._refresh_preset_combo(select=str(cfg.get("last_preset", "")))


def _slot_property(name: str) -> property:
    def get(self: VisualizerPanel) -> Any:
        return self._cur.state[name]

    def put(self: VisualizerPanel, value: Any) -> None:
        self._cur.state[name] = value

    return property(get, put)


for _name in _SLOT_DEFAULTS:
    setattr(VisualizerPanel, _name, _slot_property(_name))
