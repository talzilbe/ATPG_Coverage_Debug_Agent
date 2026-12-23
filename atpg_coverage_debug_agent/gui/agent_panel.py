"""AI Debug Agent tab — runs the strict ATPG/DFT system prompt via an LLM."""

from __future__ import annotations

import html
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime
from typing import List, Optional, Tuple
from urllib.parse import quote, unquote

from PySide6.QtCore import (
    QEvent,
    QObject,
    QProcess,
    QProcessEnvironment,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..agent.debug_agent import (
    AgentCancelled,
    AgentConfig,
    AGENTIC_SYSTEM_PROMPT,
    COMPACT_INSTRUCTION,
    CancelToken,
    DebugAgent,
    SYSTEM_PROMPT,
    build_user_payload,
    conversation_seed,
    follow_up_message,
    is_cli_auth_error,
)
from ..agent import answer_format
from ..agent import cli_models
from ..agent import cth_models
from ..analysis import investigate
from ..config import credentials
from ..launcher import agent_bridge
from ..launcher import terminals
from ..launcher.live_session import LiveSessionError
from ..skills.base import AnalysisContext
from . import theme

logger = logging.getLogger(__name__)

# Default location of the bundled GitHub Copilot CLI (repo tools/ dir) and its
# relocated config/state home (kept off the quota-limited user home).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_CLI_DIR = os.path.join(_REPO_ROOT, "tools", "copilot-cli")
#: Where a copy inside the clone sits: unpacked by hand, put there by the
#: vendor's install script (PREFIX), or by ``npm install --prefix``.
_CLI_CANDIDATES = (
    os.path.join(_CLI_DIR, "copilot"),
    os.path.join(_CLI_DIR, "bin", "copilot"),
    os.path.join(_CLI_DIR, "node_modules", ".bin", "copilot"),
)


def default_cli_path() -> str:
    """The Copilot CLI installed inside this clone, or ``""``."""
    return next((p for p in _CLI_CANDIDATES if os.path.isfile(p)), "")


_DEFAULT_CLI_HOME = (os.environ.get("COPILOT_HOME", "").strip()
                     or os.path.join(_REPO_ROOT, "copilot-home"))

#: Animation frames and tick rate for the "agent is working" status line.
#: Plain ASCII so the indicator renders on any font the session provides.
_BUSY_FRAMES = ("|", "/", "-", "\\")
_BUSY_TICK_MS = 200

# Suggested model ids for the GitHub Copilot CLI --model flag. This is only a
# seed for the very first launch: the real list is pulled from the CLI itself
# on every start (see ``agent.cli_models``) and cached, because any list
# hard-coded here goes stale as soon as a new model ships. The combo stays
# editable so an id the CLI has not advertised can still be typed in.
_CLI_MODEL_CHOICES = ["auto"]

#: How often, and for how long, the token file is looked for after Log in….
_LOGIN_POLL_MS = 2000
_LOGIN_POLL_LIMIT = 450

#: Context meter: a rough characters-per-token ratio, and the window assumed
#: when the model does not advertise one.
_CHARS_PER_TOKEN = 4
_DEFAULT_CONTEXT_TOKENS = 128_000
#: Meter colours: green below the first share, orange below the second.
_CONTEXT_WARN = 0.6
_CONTEXT_FULL = 0.85


def _start_detached(argv: List[str]) -> bool:
    result = QProcess.startDetached(argv[0], argv[1:])
    return bool(result[0] if isinstance(result, tuple) else result)


def _tokens_k(n: int) -> str:
    return f"{n / 1000:.1f}k" if n < 10_000 else f"{n // 1000:,}k"

# Inline style for every chat paragraph. Chat content is English technical
# text, so the direction and alignment are pinned rather than inherited from
# the system locale (an RTL locale would otherwise mirror "You: question"
# into "question :You").
_LTR_STYLE = "margin:6px 0; text-align:left; direction:ltr;"

#: How often the agent's Tessent requests are looked for while it works.
_BRIDGE_POLL_MS = 400

#: Characters of a Tessent result shown in the chat (the agent gets it all).
_CHAT_OUTPUT_CHARS = 4000


class _ModelListWorker(QObject):
    """Re-reads both model lists off the GUI thread: the Copilot CLI's own
    list and the free Cth.ai catalogue (a JSON file on a network share)."""

    finished = Signal(list, list)

    def __init__(self, cli_path: str, cli_home: str, token: str) -> None:
        super().__init__()
        self._cli_path = cli_path
        self._cli_home = cli_home
        self._token = token

    def run(self) -> None:
        try:
            free = cth_models.load_free_models()
        except Exception:  # noqa: BLE001
            logger.exception("Free model catalogue refresh failed")
            free = []
        models: list = []
        if self._cli_path:
            try:
                models = cli_models.fetch_models(self._cli_path, self._cli_home,
                                                 self._token)
            except Exception:  # noqa: BLE001
                logger.exception("Model list refresh failed")
                models = []
        self.finished.emit(models, free)


class _AgentWorker(QObject):
    """Runs the LLM call off the GUI thread."""

    finished = Signal(str)
    failed = Signal(str)
    cancelled = Signal(str)
    token = Signal(str)

    def __init__(self, agent: DebugAgent, report, session_id=None) -> None:
        super().__init__()
        self._agent = agent
        self._report = report
        self._session_id = session_id

    def cancel(self) -> None:
        self._agent.cancel.cancel()

    def run(self) -> None:
        try:
            text = self._agent.run(self._report, session_id=self._session_id,
                                   on_chunk=lambda c: self.token.emit(c))
        except AgentCancelled as exc:
            self.cancelled.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("AI debug agent failed")
            self.failed.emit(str(exc))
            return
        self.finished.emit(text)


class _AgenticWorker(QObject):
    """Runs the tool-using agentic loop off the GUI thread."""

    finished = Signal(str)
    failed = Signal(str)
    cancelled = Signal(str)
    trace = Signal(str)
    token = Signal(str)

    def __init__(self, agent: DebugAgent, report, skill_manager, ctx,
                 session_id=None) -> None:
        super().__init__()
        self._agent = agent
        self._report = report
        self._skill_manager = skill_manager
        self._ctx = ctx
        self._session_id = session_id

    def cancel(self) -> None:
        self._agent.cancel.cancel()

    def run(self) -> None:
        try:
            text = self._agent.run_agentic(
                self._report,
                self._skill_manager,
                self._ctx,
                on_event=lambda msg: self.trace.emit(msg),
                session_id=self._session_id,
                on_chunk=lambda c: self.token.emit(c),
            )
        except AgentCancelled as exc:
            self.cancelled.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("Agentic AI debug agent failed")
            self.failed.emit(str(exc))
            return
        self.finished.emit(text)


class _PopoutWindow(QDialog):
    """A detached panel window that behaves like an ordinary desktop window.

    Two things a plain ``QDialog`` gets wrong here:

    * It asks the window manager for a dialog frame, which on many managers
      carries no maximise button. The flags below request a real window, and
      the in-window buttons drive Qt directly so they still work on a manager
      that ignores the title bar (this session's does).
    * Escape rejects a dialog. In a full-screen pop-out that would throw the
      panel back into the main window instead of merely leaving full screen,
      which is not what Escape does in any other application, so it is
      intercepted while full screen and passed through otherwise.
    """

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setWindowFlags(Qt.Window
                            | Qt.WindowMinMaxButtonsHint
                            | Qt.WindowCloseButtonHint)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(4, 4, 4, 4)

        self.max_btn = QPushButton()
        self.max_btn.setFlat(True)
        self.max_btn.setToolTip(
            "Fill the screen, keeping the title bar (Ctrl+M).")
        self.max_btn.clicked.connect(self.toggle_maximized)
        self.full_btn = QPushButton()
        self.full_btn.setFlat(True)
        self.full_btn.setToolTip(
            "Use the whole screen with no title bar (F11; Esc to leave).")
        self.full_btn.clicked.connect(self.toggle_full_screen)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.max_btn)
        row.addWidget(self.full_btn)
        row.addStretch(1)
        self._layout.addLayout(row)
        self._sync_labels()

        for seq, slot in (("Ctrl+M", self.toggle_maximized),
                          ("F11", self.toggle_full_screen)):
            QShortcut(QKeySequence(seq), self).activated.connect(slot)

    def add_content(self, widget) -> None:
        self._layout.addWidget(widget)

    def _sync_labels(self) -> None:
        self.max_btn.setText("\u2750  Restore down" if self.isMaximized()
                             else "\u2b1c  Maximize")
        self.full_btn.setText("\u26f6  Leave full screen" if self.isFullScreen()
                              else "\u26f6  Full screen")

    def toggle_maximized(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_labels()

    def toggle_full_screen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self._sync_labels()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.key() == Qt.Key_Escape and self.isFullScreen():
            self.showNormal()
            self._sync_labels()
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt override
        # The window manager can maximise us without going through our
        # buttons, so keep the labels honest either way.
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self._sync_labels()


class _ChatWorker(QObject):
    """Runs a single follow-up chat turn off the GUI thread."""

    finished = Signal(str)
    failed = Signal(str)
    cancelled = Signal(str)
    token = Signal(str)
    trace = Signal(str)

    def __init__(self, agent: DebugAgent, message, session_id, history,
                 report=None, skill_manager=None, ctx=None, seed=None,
                 wrap=True, check=True) -> None:
        super().__init__()
        self._agent = agent
        self._message = message
        self._session_id = session_id
        self._history = history
        self._report = report
        self._skill_manager = skill_manager
        self._ctx = ctx
        self._seed = seed
        self._wrap = wrap
        self._check = check

    def cancel(self) -> None:
        self._agent.cancel.cancel()

    def run(self) -> None:
        try:
            text = self._agent.chat(
                self._message, session_id=self._session_id,
                history=self._history,
                on_chunk=lambda c: self.token.emit(c),
                report=self._report,
                skill_manager=self._skill_manager, ctx=self._ctx,
                on_event=lambda m: self.trace.emit(m),
                seed=self._seed, wrap=self._wrap, check=self._check)
        except AgentCancelled as exc:
            self.cancelled.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("Follow-up chat failed")
            self.failed.emit(str(exc))
            return
        self.finished.emit(text)


class AgentPanel(QWidget):
    """Full 'AI Debug Agent' tab: LLM config + run + prompt/response views."""

    #: Emitted when the LLM connection settings change (for persistence).
    config_changed = Signal()

    #: Emitted with a fault-object id when the user clicks a fault link in the
    #: agent output — the main window focuses that row in the results table.
    fault_referenced = Signal(str)

    #: Emitted with the full list of structured findings (dicts) whenever the
    #: agent records new ones, so other views can annotate their rows.
    findings_changed = Signal(list)

    #: Emitted with the full list of fix-plan edits (dicts) whenever the agent
    #: records one, so the Triage tab and the Summary re-render the plan.
    fix_plan_changed = Signal(list)

    #: Emitted with a ``ToolEvidence`` dict when the agent measured something
    #: in the live Tessent session (tessent_collect_evidence).
    tool_evidence_collected = Signal(dict)
    #: A measurement of the comparison's baseline run (run A's session).
    baseline_evidence_collected = Signal(dict)

    #: Emitted with a design object path the user right-clicked in the agent's
    #: text and asked to see in the running Tessent Visualizer session.
    signal_inspect_requested = Signal(str)

    #: The user asked to open the Tessent Visualizer tab (before a run).
    open_visualizer_requested = Signal()

    #: Internal: a Tessent script finished on its worker thread.
    _tessent_done = Signal(dict)
    #: A full agent run delivered its answer.
    run_completed = Signal()
    #: The start-up sign-in check finished: (ok, message).
    auto_auth_finished = Signal(bool, str)
    #: The user asked to reopen the app inside Cth.ai (free models faster).
    reopen_in_cthai_requested = Signal()
    #: The user asked to go back to the Compare Runs tab.
    back_to_compare_requested = Signal()
    #: The running turn has produced nothing for a while: (minutes idle).
    #: Advisory only — the run is never stopped on the user's behalf.
    idle_warning = Signal(int)

    #: Default minutes of silence before the idle notice (0 = never).
    DEFAULT_IDLE_WARN_MINUTES = 15

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._report = None
        self._path_registry = None
        self._skill_manager = None
        self._last_activity = 0.0
        self._idle_warned = False
        # Answers of earlier runs on the current report, newest first.
        self._runs: List[dict] = []
        self._viewing_run = 0
        self._thread: Optional[QThread] = None
        self._worker = None
        self._auth_proc = None
        self._auth_auto = False
        self._auth_buf: list = []
        self._session_id: Optional[str] = None
        self._chat_messages: list = []
        self._chat_backend: str = "cli"
        self._chat_thread: Optional[QThread] = None
        self._chat_worker = None
        self._model_thread: Optional[QThread] = None
        self._model_worker = None
        self._last_response: str = ""
        self._answer: Optional[answer_format.StructuredAnswer] = None
        self._answer_expanded: set = set()
        self._answer_raw: bool = False
        # The chat points at the response pane instead of repeating the diagnosis.
        self._chat_stub: bool = False
        self._chat_turns: list = []
        self._compare = None
        self._stream_buf: str = ""
        self._chat_stream_buf: str = ""
        # Hand-off state of the current conversation: the on-disk MCP session
        # (CLI backend) so follow-ups can re-attach the tool server, the
        # in-process findings sink (HTTP backend), the tool context a chat
        # turn investigates with, and the structured findings collected so
        # far. Reset by _begin_session, closed by shutdown.
        self._mcp_session = None
        self._findings_sink = None
        self._fix_edits_sink = None
        self._chat_ctx = None
        self._chat_agentic: bool = False
        self._findings: list = []
        self._fix_edits: list = []
        self._tool_log_offset: int = 0
        self._tool_log_calls: int = 0
        self._live_agent = None
        self._busy_chat: bool = False
        # A conversation carried into a fresh session on the next message
        # (restored or compacted), the session id that message starts, and
        # the estimated size of what the model holds.
        self._chat_seed: Optional[str] = None
        self._pending_session: Optional[str] = None
        self._compacting: bool = False
        self._ctx_chars: int = 0
        # Tessent bridge: who provides the live session, requests already
        # handled, those waiting for the user, and the one on screen.
        self._tessent_provider = None
        self._bridge_seen: set = set()
        self._bridge_queue: list = []
        self._bridge_current = None
        self._bridge_running: Optional[str] = None
        self._skip_visualizer_hint: bool = False
        self._skip_visualizer_once: bool = False
        self._skip_cthai_hint: bool = False
        # Pop-out ("open in window") state: maps a docked panel box to its open
        # dialog + header button, so the same widget can be detached/re-docked.
        self._popouts: dict = {}
        self._popout_btns: dict = {}
        self._build()

    # -- UI ------------------------------------------------------------------

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)

        agent_tab = QWidget()
        layout = QVBoxLayout(agent_tab)

        # --- Shown while the agent explains a run comparison ---
        self.compare_banner = QFrame()
        self.compare_banner.setStyleSheet(
            "QFrame { background: #fff8e1; border: 1px solid #f0c36d;"
            " border-radius: 4px; }")
        banner_row = QHBoxLayout(self.compare_banner)
        banner_row.setContentsMargins(8, 4, 8, 4)
        self.compare_banner_label = QLabel("")
        self.compare_banner_label.setWordWrap(True)
        self.compare_banner_label.setStyleSheet("border: none;")
        banner_row.addWidget(self.compare_banner_label, 1)
        self.back_to_compare_btn = QPushButton("\u2190 Back to Compare Runs")
        self.back_to_compare_btn.clicked.connect(
            self.back_to_compare_requested.emit)
        banner_row.addWidget(self.back_to_compare_btn)
        self.stop_comparing_btn = QPushButton("Stop comparing")
        self.stop_comparing_btn.setToolTip(
            "Detach the comparison: the agent works on run B alone again.")
        self.stop_comparing_btn.clicked.connect(self.stop_comparing)
        banner_row.addWidget(self.stop_comparing_btn)
        self.compare_banner.setVisible(False)
        layout.addWidget(self.compare_banner)

        # --- One-line readiness check: what is missing before Run works ---
        ready_row = QHBoxLayout()
        self.readiness_label = QLabel("")
        self.readiness_label.setTextFormat(Qt.RichText)
        self.readiness_label.setWordWrap(True)
        self.readiness_label.setStyleSheet(
            "QLabel { background: #f4f8fc; border: 1px solid #d0e2f2;"
            " border-radius: 4px; padding: 6px; }")
        ready_row.addWidget(self.readiness_label, 1)
        self.readiness_btn = QPushButton("Check sign-in")
        self.readiness_btn.clicked.connect(self._on_readiness_fix)
        ready_row.addWidget(self.readiness_btn, 0)
        layout.addLayout(ready_row)
        self._auth_state = "unknown"
        self._readiness_action = ""

        # --- LLM connection settings ---
        cfg_box = QGroupBox("LLM Backend")
        form = QFormLayout(cfg_box)

        self.backend_combo = QComboBox()
        self.backend_combo.addItem("GitHub Copilot CLI (local subprocess)", "cli")
        self.backend_combo.addItem("OpenAI-compatible HTTP endpoint", "http")
        self.backend_combo.currentIndexChanged.connect(self._on_backend_changed)
        form.addRow("Backend:", self.backend_combo)

        # -- Copilot CLI fields --
        self.cli_path_edit = QLineEdit(default_cli_path())
        self.cli_path_edit.setPlaceholderText(
            "Path to the 'copilot' executable")
        self.cli_path_edit.textChanged.connect(self._notify_config_changed)
        cli_path_row = QHBoxLayout()
        cli_path_row.addWidget(self.cli_path_edit, 1)
        self.cli_browse_btn = QPushButton("Browse…")
        self.cli_browse_btn.clicked.connect(self._on_browse_cli)
        cli_path_row.addWidget(self.cli_browse_btn)
        self.cli_path_row_widget = self._wrap(cli_path_row)
        form.addRow("Copilot CLI:", self.cli_path_row_widget)

        self.cli_home_edit = QLineEdit(_DEFAULT_CLI_HOME)
        self.cli_home_edit.setPlaceholderText(
            "COPILOT_HOME — config/state dir (kept off your quota-limited home)")
        self.cli_home_edit.textChanged.connect(self._notify_config_changed)
        form.addRow("CLI home:", self.cli_home_edit)

        self.cli_model_combo = QComboBox()
        self.cli_model_combo.setEditable(True)
        self._free_models = cth_models.load_free_models()
        self._cth_wrapper = cth_models.find_wrapper()
        self._cth_broken = cth_models.broken_reason()
        self._copilot_models: list = []
        # Token mtime when a free-model call last reported the login invalid.
        self._cth_stale_mtime: Optional[float] = None
        self._login_timer = QTimer(self)
        self._login_timer.setInterval(_LOGIN_POLL_MS)
        self._login_timer.timeout.connect(self._poll_cthai_login)
        self._login_polls = 0
        self._fill_model_combo(self.default_cli_model())
        self.cli_model_combo.lineEdit().setPlaceholderText(
            "Model id for the CLI ('auto' lets Copilot choose)")
        self.cli_model_combo.setToolTip(
            "Pick a model for the GitHub Copilot CLI, or type any model id your "
            "account supports. 'auto' lets Copilot choose automatically.\n"
            "Models in the Free group run through Cth.ai and are not counted "
            "toward your Copilot premium budget.")
        self.cli_model_combo.currentTextChanged.connect(
            self._on_cli_model_changed)
        model_row = QHBoxLayout()
        model_row.setContentsMargins(0, 0, 0, 0)
        model_row.addWidget(self.cli_model_combo, 1)
        self.cli_model_refresh_btn = QPushButton("Refresh")
        self.cli_model_refresh_btn.setToolTip(
            "Re-read the model list from the Copilot CLI and the free Cth.ai "
            "catalogue. This also happens automatically each time the GUI "
            "starts.")
        self.cli_model_refresh_btn.clicked.connect(self.refresh_models)
        model_row.addWidget(self.cli_model_refresh_btn)
        model_box = QVBoxLayout()
        model_box.setContentsMargins(0, 0, 0, 0)
        model_box.addWidget(self._wrap(model_row))
        self.cli_model_note = QLabel("")
        self.cli_model_note.setTextFormat(Qt.RichText)
        self.cli_model_note.setWordWrap(True)
        self.cli_model_note.setVisible(False)
        model_box.addWidget(self.cli_model_note)
        self.cthai_reopen_btn = QPushButton("Reopen in Cth.ai (faster)…")
        self.cthai_reopen_btn.setToolTip(
            "Close this window and reopen the app inside Cth.ai, so free "
            "models answer without entering the Cth.ai setup each time.\n"
            "Your report, partitions and agent work are carried over.")
        self.cthai_reopen_btn.clicked.connect(
            self.reopen_in_cthai_requested.emit)
        self.cthai_reopen_btn.setVisible(False)
        reopen_row = QHBoxLayout()
        reopen_row.setContentsMargins(0, 0, 0, 0)
        reopen_row.addWidget(self.cthai_reopen_btn)
        reopen_row.addStretch(1)
        model_box.addLayout(reopen_row)
        self.cli_model_row_widget = self._wrap(model_box)
        form.addRow("CLI model:", self.cli_model_row_widget)

        self.cli_mcp_check = QCheckBox(
            "Let the agent drive investigation tools (MCP)")
        self.cli_mcp_check.setChecked(True)
        self.cli_mcp_check.setToolTip(
            "In agentic mode, expose the investigative tools (list_faults, "
            "get_fault_detail, why_blocked, list_constraints, trace_path) to "
            "the Copilot CLI via a local MCP server so the model calls them "
            "itself and iterates.\n\n"
            "UNCHECKED IS NOT AGENTIC: the enabled skills run once locally, "
            "their findings are folded into a single prompt, and the model "
            "gets one pass with no way to ask for anything further.")
        self.cli_mcp_check.toggled.connect(self._notify_config_changed)
        # Driven by the Mode selector; kept as state, not shown.
        self.cli_mcp_check.setParent(self)
        self.cli_mcp_check.setVisible(False)

        # -- HTTP endpoint fields --
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText(
            "Internal Intel OpenAI-compatible endpoint, e.g. https://<internal-host>/v1")
        self.base_url_edit.textChanged.connect(self._notify_config_changed)
        self.base_url_row = form.rowCount()
        form.addRow("Base URL:", self.base_url_edit)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText(
            "Model id served by your internal endpoint")
        self.model_edit.textChanged.connect(self._notify_config_changed)
        form.addRow("Model:", self.model_edit)

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText(
            "Bearer token — kept in memory only, never written to disk")
        form.addRow("API Key:", self.api_key_edit)

        self._form = form

        knobs = QHBoxLayout()
        self.temp_spin = QDoubleSpinBox()
        self.temp_spin.setRange(0.0, 2.0)
        self.temp_spin.setSingleStep(0.1)
        self.temp_spin.setValue(0.0)
        self.temp_spin.valueChanged.connect(self._notify_config_changed)
        knobs.addWidget(QLabel("Temperature:"))
        knobs.addWidget(self.temp_spin)

        self.maxtok_spin = QSpinBox()
        self.maxtok_spin.setRange(256, 32000)
        self.maxtok_spin.setValue(4000)
        self.maxtok_spin.valueChanged.connect(self._notify_config_changed)
        knobs.addWidget(QLabel("Max tokens:"))
        knobs.addWidget(self.maxtok_spin)

        self.maxfaults_spin = QSpinBox()
        self.maxfaults_spin.setRange(10, 5000)
        self.maxfaults_spin.setValue(200)
        self.maxfaults_spin.setToolTip(
            "How many coverage-loss fault rows are written into the prompt.\n"
            "Each row costs roughly 26 tokens, so a large design cannot be "
            "sent whole.\n"
            "This caps the per-fault TABLE only. The summary, the evidence "
            "basis and the\ntriage are computed over every fault and are not "
            "governed by this knob,\nso it does not bound the whole prompt "
            "(the category census has its own cap).\n"
            "In Agentic mode the agent can fetch any fault it wants on demand "
            "through\nthe list_faults / list_category_faults / "
            "get_fault_detail tools, so the cap\ndoes not hide evidence from "
            "it.")
        self.maxfaults_spin.valueChanged.connect(self._notify_config_changed)
        self.maxfaults_spin.valueChanged.connect(self._update_maxfaults_hint)
        knobs.addWidget(QLabel("Fault rows in prompt:"))
        knobs.addWidget(self.maxfaults_spin)

        self.idle_warn_spin = QSpinBox()
        self.idle_warn_spin.setRange(0, 180)
        self.idle_warn_spin.setValue(self.DEFAULT_IDLE_WARN_MINUTES)
        self.idle_warn_spin.setSpecialValueText("off")
        self.idle_warn_spin.setSuffix(" min")
        self.idle_warn_spin.setToolTip(
            "Show a notice when the agent has produced no output and no tool "
            "call for this long.\nIt is only a notice: the run keeps going. "
            "Free models and deep investigations can\nlegitimately take 10 "
            "minutes or more, so keep this generous. 0 turns it off.")
        self.idle_warn_spin.valueChanged.connect(self._notify_config_changed)
        knobs.addWidget(QLabel("Idle notice after:"))
        knobs.addWidget(self.idle_warn_spin)

        # Truncation is silent in the payload ("... N more faults omitted"),
        # which is easy to miss. Say so next to the knob instead.
        self.maxfaults_hint = QLabel("")
        self.maxfaults_hint.setStyleSheet("color: #555;")
        knobs.addWidget(self.maxfaults_hint)
        knobs.addStretch(1)
        form.addRow("", self._wrap(knobs))

        hide_row = QHBoxLayout()
        hide_row.addStretch(1)
        self.hide_connection_btn = QPushButton("Done — hide these settings \u25b4")
        self.hide_connection_btn.setToolTip(
            "Fold the connection settings into one line. 'Edit connection' "
            "brings them back.")
        self.hide_connection_btn.clicked.connect(
            lambda: self.set_connection_collapsed(True))
        hide_row.addWidget(self.hide_connection_btn)
        form.addRow("", self._wrap(hide_row))

        layout.addWidget(cfg_box)
        self._cfg_box = cfg_box

        self.connection_summary = QWidget()
        conn_row = QHBoxLayout(self.connection_summary)
        conn_row.setContentsMargins(0, 0, 0, 0)
        self.connection_label = QLabel("")
        self.connection_label.setStyleSheet("color: #333;")
        conn_row.addWidget(self.connection_label, 1)
        self.summary_slow_note = QLabel(
            "<span style='color:#a05000;'>\u26a0 Slower here: not opened "
            "from Cth.ai</span>")
        self.summary_slow_note.setToolTip(cth_models.SLOW_NOTE)
        self.summary_slow_note.setVisible(False)
        conn_row.addWidget(self.summary_slow_note)
        self.summary_reopen_btn = QPushButton("Reopen in Cth.ai\u2026")
        self.summary_reopen_btn.setToolTip(self.cthai_reopen_btn.toolTip())
        self.summary_reopen_btn.clicked.connect(
            self.reopen_in_cthai_requested.emit)
        self.summary_reopen_btn.setVisible(False)
        conn_row.addWidget(self.summary_reopen_btn)
        self.edit_connection_btn = QPushButton("Edit connection \u25be")
        self.edit_connection_btn.setToolTip(
            "Show the LLM backend settings (CLI path, model, endpoint, "
            "limits).")
        self.edit_connection_btn.clicked.connect(
            lambda: self.set_connection_collapsed(False))
        conn_row.addWidget(self.edit_connection_btn)
        self.connection_summary.setVisible(False)
        layout.addWidget(self.connection_summary)
        self._connection_collapsed = False
        # A found CLI needs no attention; saved settings may still expand it.
        if self._cli_found():
            self.set_connection_collapsed(True)

        # --- Mode selector ---
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Mode:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(
            "Deep investigation — the agent queries the design with "
            "analysis tools (recommended, slower)", "agentic")
        self.mode_combo.addItem(
            "Quick summary — one LLM call over the report, no tools "
            "(faster)", "quick")
        self.mode_combo.setToolTip(
            "Deep investigation: the model decides which deterministic "
            "analysis tools to call, reads their results and iterates; "
            "follow-up questions keep the tools (and Tessent commands, with "
            "the Copilot CLI).\n"
            "Quick summary: one pass over the report with no way to fetch "
            "more evidence.")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_combo_changed)
        mode_row.addWidget(self.mode_combo)
        self.agentic_check = QCheckBox("Agentic mode (let the agent call skills as tools)")
        self.agentic_check.setToolTip(
            "When on, the LLM decides which analysis skills to invoke, sees "
            "their findings, and iterates before writing its diagnosis.\n"
            "Requires an LLM endpoint that supports tool/function calling.")
        self.agentic_check.toggled.connect(self._on_mode_toggled)
        # Driven by the Mode selector; kept as state, not shown.
        self.agentic_check.setParent(self)
        self.agentic_check.setVisible(False)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        # --- Action buttons ---
        btns = QHBoxLayout()
        self.run_btn = QPushButton("Run Agent Smith (quick)")
        self.run_btn.setToolTip(
            "Send the report to the model and get a written diagnosis. "
            "Start here once the line above says Ready.")
        self.run_btn.setStyleSheet(
            "QPushButton { background: #0b5394; color: white; font-weight: bold;"
            " padding: 5px 18px; border-radius: 4px; }"
            "QPushButton:disabled { background: #9fb6cc; }")
        self.run_btn.clicked.connect(self.on_run)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setToolTip(
            "Stop the turn in progress. Whatever has streamed so far is kept "
            "as a partial answer; the conversation and its tools survive, so "
            "you can ask a follow-up or run again.")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.on_stop)
        self.build_btn = QAction("Build Prompt Only", self)
        self.build_btn.triggered.connect(self.on_build_prompt)
        self.copy_prompt_btn = QAction("Copy Prompt", self)
        self.copy_prompt_btn.triggered.connect(self.on_copy_prompt)
        self.save_prompt_btn = QAction("Save Prompt…", self)
        self.save_prompt_btn.triggered.connect(self.on_save_prompt)
        self.copy_resp_btn = QAction("Copy Response", self)
        self.copy_resp_btn.triggered.connect(self.on_copy_response)
        self.save_resp_btn = QAction("Save Response…", self)
        self.save_resp_btn.triggered.connect(self.on_save_response)
        self.verify_btn = QPushButton("Verify")
        self.verify_btn.setToolTip(
            "Cross-check the agent's answer against the deterministic report: "
            "confirm every fault it references exists and show its true "
            "class / root-cause, and flag any invented fault paths.")
        self.verify_btn.clicked.connect(self.on_verify)
        self.suggest_btn = QAction("Suggest Fixes (no LLM)", self)
        self.suggest_btn.setToolTip(
            "Deterministically rank coverage-loss faults by impact and propose "
            "concrete DFT fixes (observation/control points, constraint "
            "relaxation, scan insertion) — no LLM used.")
        self.suggest_btn.triggered.connect(self.on_suggest_fixes)
        self.agent_more_btn = QToolButton()
        self.agent_more_btn.setText("\u22ef More")
        self.agent_more_btn.setToolTip(
            "Preview, copy or save the prompt and the answer, or get "
            "deterministic fix suggestions.")
        self.agent_more_btn.setPopupMode(QToolButton.InstantPopup)
        more_menu = QMenu(self.agent_more_btn)
        more_menu.setToolTipsVisible(True)
        for act in (self.suggest_btn, None, self.build_btn,
                    self.copy_prompt_btn, self.save_prompt_btn, None,
                    self.copy_resp_btn, self.save_resp_btn):
            if act is None:
                more_menu.addSeparator()
            else:
                more_menu.addAction(act)
        self.agent_more_btn.setMenu(more_menu)
        self.details_btn = QPushButton("Show prompt && tool trace")
        self.details_btn.setCheckable(True)
        self.details_btn.setToolTip(
            "Show the two expert panes: the exact prompt sent to the model and "
            "the log of every tool the agent called.")
        self.details_btn.toggled.connect(self._set_details_visible)
        for b in (self.run_btn, self.stop_btn, self.verify_btn,
                  self.agent_more_btn, self.details_btn):
            btns.addWidget(b)
        btns.addStretch(1)
        layout.addLayout(btns)

        self.status_label = QLabel("Run an analysis first, then run Agent Smith.")
        self.status_label.setStyleSheet("color: #555;")
        layout.addWidget(self.status_label)

        # Busy indicator. A model call can run for minutes with nothing to
        # show while it thinks, which is indistinguishable from a hang, so the
        # status line animates and counts up for as long as work is in flight.
        self._busy_timer = QTimer(self)
        self._busy_timer.setInterval(_BUSY_TICK_MS)
        self._busy_timer.timeout.connect(self._tick_busy)
        self._busy_started = 0.0
        self._busy_message = ""
        self._busy_frame = 0

        self._bridge_timer = QTimer(self)
        self._bridge_timer.setInterval(_BRIDGE_POLL_MS)
        self._bridge_timer.timeout.connect(self._poll_bridge)
        self._tessent_done.connect(self._on_tessent_done)

        # --- Prompt / response split ---
        splitter = QSplitter(Qt.Horizontal)

        prompt_box = QGroupBox("Assembled Prompt (system + structural evidence)")
        prompt_layout = QVBoxLayout(prompt_box)
        self.prompt_view = QPlainTextEdit()
        self.prompt_view.setReadOnly(True)
        self.prompt_view.setPlaceholderText(
            "Click 'Build Prompt Only' to preview what will be sent to the LLM.")
        prompt_layout.addWidget(self.prompt_view)
        splitter.addWidget(prompt_box)

        trace_box = QGroupBox("Agent Tool Trace / Verification")
        trace_layout = QVBoxLayout(trace_box)
        self.trace_view = QPlainTextEdit()
        self.trace_view.setReadOnly(True)
        self.trace_view.setPlaceholderText(
            "In agentic mode, each skill/tool the agent calls is logged here "
            "as it runs. 'Verify' results also appear here.")
        trace_layout.addWidget(self.trace_view)
        splitter.addWidget(trace_box)

        resp_box = QGroupBox(
            "Agent Response (click a fault to focus it in the table; "
            "right-click a path to open it in Tessent Visualizer)")
        resp_layout = QVBoxLayout(resp_box)
        runs_row = QHBoxLayout()
        self.runs_label = QLabel("Showing:")
        self.runs_combo = QComboBox()
        self.runs_combo.setToolTip(
            "Earlier runs on this report. Pick one to read its answer again; "
            "the follow-up chat always continues from the latest run.")
        self.runs_combo.currentIndexChanged.connect(self._on_run_selected)
        runs_row.addWidget(self.runs_label)
        runs_row.addWidget(self.runs_combo, 1)
        self.runs_label.setVisible(False)
        self.runs_combo.setVisible(False)
        resp_layout.addLayout(runs_row)
        self.response_view = QTextBrowser()
        self.response_view.setLayoutDirection(Qt.LeftToRight)
        self.response_view.setOpenLinks(False)
        self.response_view.setOpenExternalLinks(False)
        self.response_view.anchorClicked.connect(self._on_anchor_clicked)
        self.response_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.response_view.customContextMenuRequested.connect(
            lambda pos: self._on_text_context_menu(self.response_view, pos))
        self.response_view.setPlaceholderText(
            "The agent's diagnosis appears here: the verdict and next actions "
            "first, then one line per section — click ▸ to unfold findings, "
            "corrections and their evidence. Fault ids are clickable; "
            "right-click a hierarchy path to open it in the running Tessent "
            "Visualizer.")
        resp_layout.addWidget(self.response_view)
        splitter.addWidget(resp_box)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 3)
        layout.addWidget(splitter, 1)

        # --- Follow-up chat ---
        chat_box = QGroupBox("Follow-up Chat with the Agent")
        chat_layout = QVBoxLayout(chat_box)
        self.chat_view = QTextBrowser()
        # The transcript is always English/technical text: pin it to
        # left-to-right so an RTL system locale cannot mirror the layout.
        self.chat_view.setLayoutDirection(Qt.LeftToRight)
        self.chat_view.document().setDefaultStyleSheet(
            "p { text-align: left; }")
        self.chat_view.setOpenLinks(False)
        self.chat_view.setOpenExternalLinks(False)
        self.chat_view.anchorClicked.connect(self._on_anchor_clicked)
        self.chat_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.chat_view.customContextMenuRequested.connect(
            lambda pos: self._on_text_context_menu(self.chat_view, pos))
        self.chat_view.setPlaceholderText(
            "After you run the agent, ask follow-up questions about its "
            "diagnosis here — the conversation keeps the full analysis context. "
            "Right-click a hierarchy path in a reply to open it in the running "
            "Tessent Visualizer.")
        chat_layout.addWidget(self.chat_view, 1)

        chat_layout.addWidget(self._build_tessent_box())

        meter_row = QHBoxLayout()
        meter_row.setContentsMargins(0, 0, 0, 0)
        self.context_title = QLabel("Context:")
        meter_row.addWidget(self.context_title)
        self.context_bar = QProgressBar()
        self.context_bar.setRange(0, 100)
        self.context_bar.setTextVisible(True)
        self.context_bar.setMaximumHeight(16)
        meter_row.addWidget(self.context_bar, 1)
        self.compact_btn = QPushButton("Compact")
        self.compact_btn.setToolTip(
            "Ask the agent to summarise the conversation, then continue in a "
            "fresh session that starts from the report and that summary. "
            "Frees context when the meter fills up. Same as typing /compact.")
        self.compact_btn.clicked.connect(self.compact_chat)
        meter_row.addWidget(self.compact_btn)
        self.context_row_widget = self._wrap(meter_row)
        self.context_row_widget.setVisible(False)
        chat_layout.addWidget(self.context_row_widget)

        chat_row = QHBoxLayout()
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText(
            "Run the agent first, then ask a follow-up question…")
        self.chat_input.returnPressed.connect(self.on_send_chat)
        self.chat_send_btn = QPushButton("Send")
        self.chat_send_btn.clicked.connect(self.on_send_chat)
        # A second Stop lives in the chat row so it is reachable when the chat
        # box is popped out into its own window.
        self.chat_stop_btn = QPushButton("Stop")
        self.chat_stop_btn.setToolTip("Stop the reply in progress.")
        self.chat_stop_btn.setEnabled(False)
        self.chat_stop_btn.clicked.connect(self.on_stop)
        self.chat_clear_btn = QPushButton("Clear chat")
        self.chat_clear_btn.clicked.connect(self.on_clear_chat)
        self.chat_save_btn = QPushButton("Save chat…")
        self.chat_save_btn.setToolTip(
            "Save the whole conversation as Markdown: the initial diagnosis "
            "and every follow-up turn, including turns removed from view by "
            "'Clear chat'.")
        self.chat_save_btn.clicked.connect(self.on_save_chat)
        chat_row.addWidget(self.chat_input, 1)
        chat_row.addWidget(self.chat_send_btn)
        chat_row.addWidget(self.chat_stop_btn)
        chat_row.addWidget(self.chat_clear_btn)
        chat_row.addWidget(self.chat_save_btn)
        self.tessent_allow_all_check = QCheckBox("Allow all Tessent commands")
        self.tessent_allow_all_check.setToolTip(
            "Run every script the agent sends to the live Tessent session "
            "without asking. Each one is still logged in the chat. Turn it "
            "off at any time to go back to approving one by one.")
        self.tessent_allow_all_check.toggled.connect(self._on_allow_all_toggled)
        chat_row.addWidget(self.tessent_allow_all_check)
        chat_layout.addLayout(chat_row)

        # The chat box can be popped out into its own window, where the main
        # status line is out of sight. It gets its own copy of the busy
        # indicator so a reply that takes a minute does not look like a hang.
        self.chat_status_label = QLabel("")
        self.chat_status_label.setStyleSheet("color: #555;")
        self.chat_status_label.setVisible(False)
        chat_layout.addWidget(self.chat_status_label)
        layout.addWidget(chat_box, 1)

        # Enable "open in window" (pop-out) on the four content panels. Store
        # the containers so a detached panel can be docked back in place.
        self._agent_layout = layout
        self._splitter = splitter
        self._splitter_boxes = [prompt_box, trace_box, resp_box]
        self._splitter_stretch = [3, 2, 3]
        self._chat_box = chat_box
        self._attach_popout(prompt_box, prompt_layout, "Assembled Prompt")
        self._attach_popout(trace_box, trace_layout,
                            "Agent Tool Trace / Verification")
        self._attach_popout(resp_box, resp_layout, "Agent Response")
        self._attach_popout(chat_box, chat_layout,
                            "Follow-up Chat with the Agent")

        self._set_chat_enabled(False)
        self._update_button_state()
        self._on_backend_changed()
        self._on_mode_combo_changed()
        self._set_details_visible(False)
        self.status_label.setText("Run an analysis first, then run Agent Smith.")

        self.tabs.addTab(agent_tab, "Agent Smith")
        self.tabs.addTab(self._build_auth_tab(), "Authentication")
        self._built = True
        self.refresh_readiness()

        # Show the last known models immediately, then go ask the CLI for the
        # current list — models are added and retired between releases, so a
        # list baked into the source is wrong within weeks.
        self._apply_models(cli_models.load_cached_models())
        QTimer.singleShot(0, self.refresh_models)

    # -- Pop-out / dock panels ----------------------------------------------

    def _attach_popout(self, box, box_layout, title: str) -> None:
        """Add an 'Open in window' button to *box* that detaches it.

        The header button, inserted at the top of ``box_layout``, opens *box*
        in a large resizable window (the real widget is re-parented, so live
        streaming, fault links and chat input keep working) and docks it back
        when that window is closed.
        """
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        btn = QPushButton("\u2922  Open in window")
        btn.setToolTip(
            "Open this panel in a large, resizable window that is easier to "
            "read and type in. Close the window (or click 'Dock back') to "
            "return it here.")
        btn.setFlat(True)
        btn.clicked.connect(
            lambda _=False, b=box, t=title: self._toggle_popout(b, t))
        row.addWidget(btn)
        box_layout.insertLayout(0, row)
        self._popout_btns[box] = btn

    def _toggle_popout(self, box, title: str) -> None:
        # Already detached -> closing the window docks it back.
        if box in self._popouts:
            dlg, _ = self._popouts[box]
            dlg.close()
            return
        btn = self._popout_btns.get(box)
        dlg = _PopoutWindow(f"{title} \u2014 Agent Smith", self)
        dlg.add_content(box)
        box.show()
        if btn is not None:
            btn.setText("\u29c9  Dock back")
        dlg.finished.connect(lambda _=0, b=box: self._dock_back(b))
        self._popouts[box] = (dlg, btn)
        dlg.resize(1000, 720)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _dock_back(self, box) -> None:
        entry = self._popouts.pop(box, None)
        if entry is None:
            return
        dlg, btn = entry
        self._restore_placement(box)
        if btn is not None:
            btn.setText("\u2922  Open in window")
        dlg.deleteLater()

    def _restore_placement(self, box) -> None:
        """Return a detached *box* to its original spot in the layout."""
        if box is self._chat_box:
            self._agent_layout.addWidget(box, 1)
            box.show()
            return
        order = self._splitter_boxes
        pos = 0
        for w in order:
            if w is box:
                break
            if self._splitter.indexOf(w) != -1:
                pos += 1
        self._splitter.insertWidget(pos, box)
        if box in self._splitter_boxes[:2] and not self.details_visible():
            box.setVisible(False)
        for i, w in enumerate(order):
            idx = self._splitter.indexOf(w)
            if idx != -1:
                self._splitter.setStretchFactor(idx, self._splitter_stretch[i])
        box.show()

    def _build_auth_tab(self) -> QWidget:
        """Authentication tab for the GitHub Copilot CLI backend."""
        tab = QWidget()
        v = QVBoxLayout(tab)

        info = QLabel(
            "The GitHub Copilot CLI backend needs GitHub authentication. Use "
            "<b>either</b> option below. A pasted token can be remembered for "
            "the next launch (see the checkbox); the device login stores its "
            "token in the CLI home shown on the Agent Smith tab.")
        info.setWordWrap(True)
        v.addWidget(info)

        # -- Option A: token --
        tok_box = QGroupBox("Option A — GitHub token (headless)")
        tok_form = QFormLayout(tok_box)
        self.auth_token_edit = QLineEdit()
        self.auth_token_edit.setEchoMode(QLineEdit.Password)
        self.auth_token_edit.setPlaceholderText(
            "Fine-grained PAT with 'Copilot Requests' permission, or an OAuth token")
        self.auth_token_edit.textChanged.connect(self._notify_config_changed)
        self.auth_token_edit.editingFinished.connect(self._persist_token)
        tok_form.addRow("GitHub token:", self.auth_token_edit)

        remember_row = QHBoxLayout()
        self.auth_remember_check = QCheckBox(
            "Remember this token for my account on this machine")
        self.auth_remember_check.setChecked(True)
        self.auth_remember_check.setToolTip(
            "When checked, the token is stored outside the normal settings "
            "file and re-filled automatically the next time the GUI starts. "
            "The store belongs to your account, so other users running this "
            "GUI never see it \u2014 and it does not depend on which directory "
            "you launch from.")
        self.auth_remember_check.toggled.connect(self._on_remember_toggled)
        self.auth_forget_btn = QPushButton("Forget saved token")
        self.auth_forget_btn.clicked.connect(self.on_forget_token)
        remember_row.addWidget(self.auth_remember_check)
        remember_row.addWidget(self.auth_forget_btn)
        remember_row.addStretch(1)
        tok_form.addRow("", self._wrap(remember_row))

        tok_note = QLabel(
            "Injected as COPILOT_GITHUB_TOKEN for CLI runs. Classic ghp_ tokens "
            "are not supported.<br>Remembered tokens are kept in "
            f"<code>{html.escape(credentials.storage_description())}</code> — "
            "your account only, independent of the launch directory, never in "
            "settings.json, and never in a saved report.")
        tok_note.setWordWrap(True)
        tok_note.setStyleSheet("color: #666;")
        tok_form.addRow("", tok_note)
        v.addWidget(tok_box)

        # -- Option B: device login --
        dev_box = QGroupBox("Option B — Sign in with a browser (device code)")
        dev_layout = QVBoxLayout(dev_box)
        dev_desc = QLabel(
            "Runs 'copilot login'. A one-time code and URL will appear below — "
            "open the URL in a browser and enter the code to authorize.")
        dev_desc.setWordWrap(True)
        dev_layout.addWidget(dev_desc)
        dev_warn = QLabel(
            "Note: on a headless host with no system keychain, the browser login "
            "can succeed but fail to <b>save</b> the token (it can't answer the "
            "plaintext-storage prompt). If that happens, use Option A instead.")
        dev_warn.setWordWrap(True)
        dev_warn.setStyleSheet("color: #8a5a00;")
        dev_layout.addWidget(dev_warn)
        v.addWidget(dev_box)

        # -- Buttons --
        btns = QHBoxLayout()
        self.auth_check_btn = QPushButton("Check authentication")
        self.auth_check_btn.clicked.connect(self.on_check_auth)
        self.auth_login_btn = QPushButton("Sign in with device code…")
        self.auth_login_btn.clicked.connect(self.on_device_login)
        self.auth_cancel_btn = QPushButton("Cancel sign-in")
        self.auth_cancel_btn.clicked.connect(self.on_cancel_login)
        self.auth_cancel_btn.setEnabled(False)
        for b in (self.auth_check_btn, self.auth_login_btn, self.auth_cancel_btn):
            btns.addWidget(b)
        btns.addStretch(1)
        v.addLayout(btns)

        self.auth_status_label = QLabel("")
        self.auth_status_label.setWordWrap(True)
        self.auth_status_label.setStyleSheet("color: #555;")
        v.addWidget(self.auth_status_label)

        self.auth_log = QPlainTextEdit()
        self.auth_log.setReadOnly(True)
        self.auth_log.setPlaceholderText(
            "Authentication output (device code, URL, results) appears here.")
        v.addWidget(self.auth_log, 1)

        self._restore_saved_token()
        self._restore_handed_api_key()
        return tab

    # -- remembered GitHub token ---------------------------------------------

    def _restore_saved_token(self) -> None:
        """Pre-fill the token field: the one the previous window handed over
        (an update or reopen) wins, else the credential store."""
        handed = credentials.take_handoff_token()
        token = handed
        if not token:
            try:
                token = credentials.load_github_token()
            except Exception:  # noqa: BLE001
                logger.exception("Could not read the saved GitHub token")
                return
        if not token:
            return
        # Block signals so restoring does not re-write the store.
        self.auth_token_edit.blockSignals(True)
        self.auth_token_edit.setText(token)
        self.auth_token_edit.blockSignals(False)
        if handed:
            self.auth_status_label.setText(
                "GitHub token carried over from the previous window.")
            return
        self.auth_remember_check.setChecked(True)
        self.auth_status_label.setText(
            "Saved GitHub token loaded — press 'Check authentication' to "
            "confirm it is still valid.")

    def handoff_token(self) -> str:
        """The token for a window that takes over this one.

        Saves it first when the user asked to remember it, so a token that
        was pasted but never committed (no Enter, no focus change) is not
        lost; the value itself travels in memory either way.
        """
        self._persist_token(announce=False)
        return self.auth_token_edit.text().strip()

    def _restore_handed_api_key(self) -> None:
        key = credentials.take_handoff_api_key()
        if key:
            self.api_key_edit.blockSignals(True)
            self.api_key_edit.setText(key)
            self.api_key_edit.blockSignals(False)

    def handoff_api_key(self) -> str:
        """The HTTP endpoint's API key for a window that takes over this one
        (it is never stored, so it travels the way the token does)."""
        return self.api_key_edit.text().strip()

    def chat_draft(self) -> str:
        """The follow-up question typed but not sent."""
        return self.chat_input.text()

    def set_chat_draft(self, text: str) -> None:
        self.chat_input.setText(text or "")

    def _persist_token(self, announce: bool = True) -> None:
        """Save (or clear) the token according to the 'remember' checkbox."""
        if not self.auth_remember_check.isChecked():
            return
        token = self.auth_token_edit.text().strip()
        if not token:
            return
        saved = credentials.save_github_token(token)
        if not saved:
            self.auth_status_label.setText(
                "Could not save the token (see the log); it stays in memory "
                "for this session only.")
        elif announce:
            self.auth_status_label.setText(
                "Token saved — it will be filled in automatically next time.")

    def _on_remember_toggled(self, checked: bool) -> None:
        if checked:
            self._persist_token()
        else:
            credentials.clear_github_token()
            self.auth_status_label.setText(
                "Saved token removed — it will not be restored next time.")
        self.config_changed.emit()

    def on_forget_token(self) -> None:
        """Clear the token field and delete anything held in the store."""
        credentials.clear_github_token()
        self.auth_token_edit.clear()
        self.auth_remember_check.setChecked(False)
        self.auth_status_label.setText("Saved GitHub token deleted.")

    # -- CLI model list ------------------------------------------------------

    def _apply_models(self, models: list) -> None:
        """Repopulate the model combo from *models*, keeping the selection."""
        if not models:
            return
        self._copilot_models = list(models)
        self._refill_model_combo()

    def _apply_free_models(self, free: list) -> bool:
        """Replace the free Cth.ai group; True when the catalogue changed.

        An empty list is kept as-is only when the previous read also found
        nothing, so a catalogue that disappears (or fails to read) does not
        wipe a group the user may be using mid-session.
        """
        free = list(free or [])
        if not free and self._free_models:
            return False
        if [m.model_id for m in free] == [m.model_id for m in self._free_models] \
                and [m.name for m in free] == [m.name for m in self._free_models]:
            self._free_models = free
            return False
        self._free_models = free
        self._refill_model_combo()
        self._update_model_note()
        self.refresh_readiness()
        return True

    def _refill_model_combo(self) -> None:
        current = self.cli_model_selection()
        self.cli_model_combo.blockSignals(True)
        self._fill_model_combo(current or "auto")
        self.cli_model_combo.blockSignals(False)

    def default_cli_model(self) -> str:
        """The newest free Gemini when the catalogue has one, else 'auto'."""
        if cth_models.newest_gemini(self._free_models) is not None:
            return cth_models.NEWEST_GEMINI
        return "auto"

    def _fill_model_combo(self, selection: str) -> None:
        """Free Cth.ai group first, then the Copilot models; select *selection*."""
        combo = self.cli_model_combo
        combo.clear()
        slow = not self._cth_wrapper
        newest = cth_models.newest_gemini(self._free_models)
        if cth_models.is_newest_gemini(selection) and newest is None:
            selection = "auto"
        if self._free_models:
            header = ("\u2500\u2500 Free \u00b7 Cth.ai \u2014 not counted "
                      "toward your Copilot budget"
                      + (" (slower: enters the Cth.ai setup on every request)"
                         if slow else "") + " \u2500\u2500")
            self._add_model_header(header)
            if newest is not None:
                combo.addItem(f"Newest free Gemini \u2014 now {newest.name}  "
                              "(free)", cth_models.NEWEST_GEMINI)
                tip = ("Always uses the newest Gemini in the Cth.ai "
                       "catalogue: when a newer one is added, the agent moves "
                       "to it by itself. Pick a model below to stay on one."
                       "\n\n" + newest.tooltip()
                       + ("\n\n" + cth_models.SLOW_NOTE if slow else ""))
                combo.setItemData(combo.count() - 1, tip, Qt.ToolTipRole)
            for m in self._free_models:
                combo.addItem(f"{m.name}  (free)", m.selection)
                tip = m.tooltip() + ("\n\n" + cth_models.SLOW_NOTE
                                     if slow else "")
                combo.setItemData(combo.count() - 1, tip, Qt.ToolTipRole)
            self._add_model_header(
                "\u2500\u2500 GitHub Copilot \u00b7 premium requests "
                "\u2500\u2500")
        by_id = {m.model_id: m for m in self._copilot_models}
        ids = (cli_models.model_ids(self._copilot_models)
               if self._copilot_models else list(_CLI_MODEL_CHOICES))
        for mid in ids:
            combo.addItem(mid)
            info = by_id.get(mid)
            if info is not None and info.name:
                combo.setItemData(combo.count() - 1, info.label(),
                                  Qt.ToolTipRole)
        # A model the user picked earlier may have been retired; keep the text
        # anyway (the combo is editable) so nothing silently switches models.
        self.set_cli_model_selection(selection)

    def _add_model_header(self, text: str) -> None:
        combo = self.cli_model_combo
        combo.addItem(text)
        item = combo.model().item(combo.count() - 1)
        if item is not None:
            item.setEnabled(False)
            item.setSelectable(False)

    def cli_model_selection(self) -> str:
        """The model value for AgentConfig (``cth.ai:<id>`` for a free one)."""
        combo = self.cli_model_combo
        text = combo.currentText().strip()
        idx = combo.currentIndex()
        if idx >= 0 and combo.itemText(idx).strip() == text:
            data = combo.itemData(idx)
            if isinstance(data, str) and data:
                return data
        return text

    def set_cli_model_selection(self, value: str) -> None:
        combo = self.cli_model_combo
        idx = combo.findData(value) if value else -1
        if idx < 0 and value:
            idx = combo.findText(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.setCurrentText(value or "auto")

    def selected_free_model(self):
        """The selected :class:`cth_models.FreeModel`, or None."""
        if self._current_backend() != "cli":
            return None
        mid = cth_models.free_model_id(self.cli_model_selection(),
                                       self._free_models)
        if mid is None:
            return None
        for m in self._free_models:
            if m.model_id == mid:
                return m
        return cth_models.FreeModel(model_id=mid, name=mid)

    def _model_display(self) -> str:
        free = self.selected_free_model()
        if free is not None:
            if cth_models.is_newest_gemini(self.cli_model_selection()):
                return f"{free.name} (free, Cth.ai, newest Gemini)"
            return f"{free.name} (free, Cth.ai)"
        return self.cli_model_combo.currentText().strip() or "auto"

    def _on_cli_model_changed(self, *args) -> None:
        self._update_model_note()
        self._update_context_meter()
        self._notify_config_changed()

    def _update_model_note(self) -> None:
        free = self.selected_free_model()
        if hasattr(self, "summary_slow_note"):
            self._update_connection_summary()
        self.cthai_reopen_btn.setVisible(
            free is not None and not self._cth_wrapper
            and bool(cth_models.setup_command()))
        if free is None:
            self.cli_model_note.setVisible(False)
            return
        parts = ["<b>Free model via Cth.ai</b> \u2014 not counted toward "
                 "your Copilot premium budget. "
                 + html.escape(cth_models.LIMITS_NOTE)]
        if not self._cth_wrapper:
            parts.append("<span style='color:#a05000;'>"
                         + html.escape(cth_models.SLOW_NOTE
                                       + self._cth_broken_note()) + "</span>")
        if not self.cthai_login_ok(free):
            parts.append("<span style='color:#c62828;'><b>One-time login "
                         "needed</b> \u2014 click <b>Log in\u2026</b> on the "
                         "readiness line above.</span>")
        theme.set_label(self.cli_model_note, "<br>".join(parts))
        self.cli_model_note.setVisible(True)

    # -- free Cth.ai models: one-time login ------------------------------------

    def _cth_broken_note(self) -> str:
        reason = cth_models.broken_reason()
        return (f" The 'copilot' command found here did not work ({reason})."
                if reason else "")

    def sync_cthai_route(self) -> None:
        """After a call: a wrapper that just failed is no longer the route."""
        reason = cth_models.broken_reason()
        if reason == self._cth_broken:
            return
        self._cth_broken = reason
        self._cth_wrapper = cth_models.find_wrapper()
        self._refill_model_combo()
        self._update_model_note()
        self.refresh_readiness()

    def cthai_login_ok(self, free=None) -> bool:
        """True when the Autobots token for *free* (or the selection) exists
        and was not reported invalid by the last call."""
        free = free or self.selected_free_model()
        scope = free.scope_group if free else cth_models.DEFAULT_SCOPE
        path = cth_models.token_path(scope)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return False
        return self._cth_stale_mtime is None or mtime != self._cth_stale_mtime

    def start_cthai_login(self) -> None:
        """Open a terminal that runs the one-time ``autobots login``."""
        command = cth_models.login_command_text()
        term = terminals.find_terminal()
        started = False
        if term is not None and terminals.display_available():
            argv = term.wrap(cth_models.login_argv(),
                             title="Cth.ai one-time login")
            started = _start_detached(argv)
        if started:
            self.status_label.setText(
                "A terminal opened for the one-time Cth.ai login: open the link "
                "it shows, enter the code and sign in. This line turns green "
                "by itself when the login is done.")
        else:
            QApplication.clipboard().setText(command)
            self.status_label.setText(
                "Could not open a terminal. The login command was copied to "
                "the clipboard; paste it into any terminal: " + command)
        self._login_polls = 0
        self._login_timer.start()

    def _poll_cthai_login(self) -> None:
        self._login_polls += 1
        if self.cthai_login_ok():
            self._login_timer.stop()
            self._cth_stale_mtime = None
            self.status_label.setText(
                "Cth.ai login done \u2014 the free models are ready to use.")
            self._update_model_note()
            self.refresh_readiness()
        elif self._login_polls >= _LOGIN_POLL_LIMIT:
            self._login_timer.stop()

    def _note_cthai_failure(self, message: str) -> bool:
        """Flag the login as needed when *message* says so; True if it did."""
        if cth_models.LOGIN_NEEDED not in (message or ""):
            return False
        free = self.selected_free_model()
        path = cth_models.token_path(
            free.scope_group if free else cth_models.DEFAULT_SCOPE)
        try:
            self._cth_stale_mtime = path.stat().st_mtime
        except OSError:
            self._cth_stale_mtime = None
        self._update_model_note()
        self.refresh_readiness()
        self.status_label.setText(
            "The free Cth.ai model needs the one-time login \u2014 click "
            "Log in\u2026 on the readiness line.")
        return True

    def refresh_models(self) -> None:
        """Re-read both model lists in the background: the Copilot CLI's and
        the free Cth.ai catalogue. Works without a CLI path (free list only)."""
        if self._model_thread is not None:
            return
        cli_path = self.cli_path_edit.text().strip()
        if not cli_path or not os.path.isfile(cli_path):
            cli_path = ""
        self.cli_model_refresh_btn.setEnabled(False)
        self.status_label.setText(
            "Reading the model list from the Copilot CLI and the free Cth.ai "
            "catalogue\u2026" if cli_path else
            "Reading the free Cth.ai model catalogue\u2026 (set a valid Copilot "
            "CLI path to refresh the Copilot models too)")
        self._model_thread = QThread()
        self._model_worker = _ModelListWorker(
            cli_path, self.cli_home_edit.text().strip(),
            self.auth_token_edit.text().strip())
        self._model_worker.moveToThread(self._model_thread)
        self._model_thread.started.connect(self._model_worker.run)
        self._model_worker.finished.connect(self._on_models_fetched)
        self._model_worker.finished.connect(self._model_thread.quit)
        self._model_thread.finished.connect(self._model_cleanup)
        self._model_thread.start()

    @staticmethod
    def _free_diff(before: list, after: list) -> str:
        old = {m.model_id: m.name for m in before}
        new = {m.model_id: m.name for m in after}
        parts = []
        added = [new[k] for k in new if k not in old]
        gone = [old[k] for k in old if k not in new]
        if added:
            parts.append("new: " + ", ".join(added))
        if gone:
            parts.append("no longer offered: " + ", ".join(gone))
        return "; ".join(parts)

    def _on_models_fetched(self, models: list, free=None) -> None:
        notes = []
        if free is not None:
            before = list(self._free_models)
            if self._apply_free_models(free):
                diff = self._free_diff(before, self._free_models)
                notes.append(f"{len(self._free_models)} free Cth.ai models"
                             + (f" ({diff})" if diff else ""))
                old = cth_models.newest_gemini(before)
                new = cth_models.newest_gemini(self._free_models)
                if new is not None and (old is None
                                        or old.model_id != new.model_id):
                    notes.append(f"newest free Gemini is now {new.name}")
            elif self._free_models and not free:
                notes.append(f"kept the {len(self._free_models)} free Cth.ai "
                             "models (catalogue not readable right now)")
            elif self._free_models:
                notes.append(f"{len(self._free_models)} free Cth.ai models "
                             "(unchanged)")
            elif cth_models.setup_command():
                notes.append("no free Cth.ai models (catalogue not readable "
                             "on this host)")
        if not models:
            head = ("Could not read the Copilot model list \u2014 keeping the "
                    "last known one. Check the CLI path and authentication.")
            self.status_label.setText(head + (" " + "; ".join(notes) + "."
                                              if notes else ""))
            return
        self._apply_models(models)
        cli_models.save_cached_models(models)
        self.status_label.setText(
            f"Model list updated: {len(models)} Copilot models"
            + (", " + "; ".join(notes) if notes else "") + ".")

    def _model_cleanup(self) -> None:
        self._model_thread = None
        self._model_worker = None
        self.cli_model_refresh_btn.setEnabled(True)

    @staticmethod
    def _wrap(inner_layout) -> QWidget:
        w = QWidget()
        w.setLayout(inner_layout)
        return w

    def _notify_config_changed(self, *args) -> None:
        """Zero-arg-safe relay for widget signals to ``config_changed``."""
        self.config_changed.emit()
        self.refresh_readiness()

    def readiness_items(self) -> list:
        """[(label, state, detail, fix_action)] with state ok|fail|unknown."""
        items = []
        free = self.selected_free_model()
        if free is not None:
            if self._cth_wrapper:
                items.append(("Cth.ai", "ok", "direct (no setup delay)", ""))
            elif os.path.isfile(cth_models.setup_command()):
                problem = cth_models.version_problem()
                items.append(("Cth.ai", "ok",
                              "entered per request (slower)"
                              + self._cth_broken_note()
                              + (" " + problem if problem else ""), ""))
            else:
                items.append(("Cth.ai", "fail",
                              "Cth setup command not found on this host", ""))
            login = self.cthai_login_ok(free)
            items.append(("Cth.ai login", "ok" if login else "fail",
                          "done" if login else "one-time login needed",
                          "cthai_login"))
            items.append(("Model", "ok", self._model_display(), ""))
        elif self._current_backend() == "cli":
            found = self._cli_found()
            items.append(("Copilot CLI", "ok" if found else "fail",
                          "found" if found else "not found", "browse_cli"))
            state = self._auth_state
            detail = {"ok": "signed in", "fail": "not signed in",
                      "unknown": "not checked yet"}[state]
            if self._auth_auto and self._auth_proc is not None:
                detail = "checking…"
            items.append(("Sign-in", state, detail,
                          "auth_tab" if state == "fail" else "check_auth"))
            model = self.cli_model_combo.currentText().strip() or "auto"
            items.append(("Model", "ok", model, ""))
        else:
            for label, widget in (("Endpoint URL", self.base_url_edit),
                                  ("Model", self.model_edit),
                                  ("API key", self.api_key_edit)):
                ok = bool(widget.text().strip())
                items.append((label, "ok" if ok else "fail",
                              "set" if ok else "missing", "edit_connection"))
        has_report = self._report is not None
        items.append(("Report", "ok" if has_report else "fail",
                      "loaded" if has_report else "run Analyze first",
                      "need_report"))
        if self._can_measure_in_tessent():
            refusal = self._tessent_refusal(self._tessent_target())
            if refusal is None:
                state, text = "ok", "live — the agent can measure"
            elif refusal[0] == "disabled":
                state, text = ("optional", "live, but this session does not "
                               "accept agent commands (relaunch to enable)")
            else:
                state, text = ("optional", "not open (optional — lets the "
                               "agent measure)")
            items.append(("Tessent session", state, text, "open_visualizer"))
        return items

    def _can_measure_in_tessent(self) -> bool:
        """Only the CLI agent with MCP tools can drive the live session."""
        return (self._current_backend() == "cli"
                and self.cli_mcp_check.isChecked()
                and self.agentic_check.isChecked())

    def refresh_readiness(self) -> None:
        """Re-render the readiness line and point its button at the first gap."""
        if not getattr(self, "_built", False):
            return
        marks = {"ok": ("&#10003;", "#1a7f37"), "fail": ("&#10007;", "#c62828"),
                 "unknown": ("?", "#a05000"), "optional": ("&#9675;", "#1565c0")}
        parts = []
        first_gap = None
        first_hint = None
        for label, state, detail, action in self.readiness_items():
            sym, colour = marks[state]
            parts.append(f"<span style='color:{colour}; font-weight:bold;'>"
                         f"{sym}</span> {html.escape(label)}: "
                         f"{html.escape(detail)}")
            if state == "optional":
                first_hint = first_hint or action
            elif state != "ok" and first_gap is None and action:
                first_gap = action
        head = ("<b style='color:#1a7f37'>Ready to run.</b> " if first_gap is None
                else "<b>Before you run:</b> ")
        theme.set_label(self.readiness_label,
                        head + " &nbsp;·&nbsp; ".join(parts))
        labels = {"browse_cli": "Find the CLI…", "check_auth": "Check sign-in",
                  "auth_tab": "Sign in…", "edit_connection": "Edit connection",
                  "need_report": "How?", "cthai_login": "Log in…",
                  "open_visualizer": "Open Tessent Visualizer…"}
        self._readiness_action = first_gap or first_hint or "check_auth"
        self.readiness_btn.setText(labels.get(self._readiness_action,
                                              "Check sign-in"))
        self.readiness_btn.setVisible(
            first_gap is not None or first_hint is not None
            or self._current_backend() == "cli")

    def _on_readiness_fix(self) -> None:
        action = self._readiness_action
        if action == "browse_cli":
            self.set_connection_collapsed(False)
            self._on_browse_cli()
        elif action == "check_auth":
            self.on_check_auth()
            self.status_label.setText(
                "Checking sign-in with the Copilot CLI… (the Authentication "
                "tab shows the details)")
        elif action == "auth_tab":
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
        elif action == "edit_connection":
            self.set_connection_collapsed(False)
        elif action == "need_report":
            self.status_label.setText(
                "Pick a netlist and fault list at the top of the window and "
                "press ▶ Analyze (or Help → Try the Demo Data). The agent "
                "works on that report.")
        elif action == "open_visualizer":
            self.open_visualizer_requested.emit()
        elif action == "cthai_login":
            self.start_cthai_login()

    def _current_backend(self) -> str:
        return self.backend_combo.currentData() or "http"

    def _cli_found(self) -> bool:
        exe = self.cli_path_edit.text().strip()
        return bool(exe) and os.path.isfile(exe) and os.access(exe, os.X_OK)

    def _on_backend_changed(self, *args) -> None:
        """Show only the fields relevant to the selected backend."""
        is_cli = self._current_backend() == "cli"
        for w in (self.cli_path_row_widget, self.cli_home_edit,
                  self.cli_model_row_widget):
            self._form.setRowVisible(w, is_cli)
        for w in (self.base_url_edit, self.model_edit, self.api_key_edit):
            self._form.setRowVisible(w, not is_cli)
        # Temperature / max-tokens are only honored by the HTTP backend; the
        # Copilot CLI manages its own sampling and output limits.
        na_tip = ("Not used by the GitHub Copilot CLI backend — the CLI manages "
                  "this itself. Applies to the HTTP endpoint backend only.")
        for w in (self.temp_spin, self.maxtok_spin):
            w.setEnabled(not is_cli)
            w.setToolTip(na_tip if is_cli else "")
        self._update_model_note()
        self.config_changed.emit()
        self.refresh_readiness()

    def _on_browse_cli(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select the copilot executable")
        if path:
            self.cli_path_edit.setText(path)

    # -- state ---------------------------------------------------------------

    def set_report(self, report, skill_manager=None) -> None:
        """Provide the latest analysis report (and skill manager) to the panel."""
        self._report = report
        self._path_registry = None
        if skill_manager is not None:
            self._skill_manager = skill_manager
        if getattr(report, "comparison", None) is None:
            self.compare_banner.setVisible(False)
        self._update_button_state()
        self._update_maxfaults_hint()
        self.refresh_readiness()
        if report is not None:
            self.status_label.setText(
                f"Report ready: {report.summary.coverage_loss_count} "
                "coverage-loss faults available for the agent.")

    def _update_maxfaults_hint(self) -> None:
        """Say whether the per-fault table in the prompt is being truncated."""
        if self._report is None:
            self.maxfaults_hint.setText("")
            self.maxfaults_hint.setToolTip("")
            return
        total = len(self._report.fault_results)
        cap = int(self.maxfaults_spin.value())
        if cap >= total:
            self.maxfaults_hint.setText(f"(all {total:,} rows included)")
            self.maxfaults_hint.setToolTip(
                "The prompt carries every coverage-loss fault row.")
            return
        omitted = total - cap
        self.maxfaults_hint.setText(
            f"⚠ {omitted:,} of {total:,} rows omitted")
        self.maxfaults_hint.setToolTip(
            f"The prompt carries {cap:,} of {total:,} coverage-loss fault "
            f"rows.\nThe summary, evidence basis and triage still cover all "
            f"{total:,}.\nIn Agentic mode the agent can fetch any of the "
            f"omitted rows on demand.")

    def set_compare(self, compare) -> None:
        """Attach (or clear) a baseline report payload for regression tools."""
        self._compare = compare
        if not compare:
            self.compare_banner.setVisible(False)
        if compare and compare.get("comparison"):
            comp = compare["comparison"]
            self.status_label.setText(
                f"Run comparison loaded: A '{comp.get('a_label')}' vs B "
                f"'{comp.get('b_label')}'. Press Run and the agent explains "
                "the difference and how to close the gap.")
        elif compare:
            label = compare.get("label") or "baseline"
            n = len(compare.get("faults", []) or [])
            self.status_label.setText(
                f"Regression mode: baseline '{label}' ({n} faults) loaded — "
                "ask the agent what changed, or run agentic mode.")

    def blocking_gaps(self) -> list:
        """[(label, detail)] that stop a run, the report itself excepted."""
        return [(label, detail) for label, state, detail, _a
                in self.readiness_items()
                if state == "fail" and label != "Report"]

    def start_comparison_run(self, a_label: str, b_label: str) -> None:
        """Show the comparison banner and run the agent straight away."""
        self.compare_banner_label.setText(
            f"<b>Explaining the comparison:</b> A <i>{html.escape(a_label)}"
            f"</i> \u2192 B <i>{html.escape(b_label)}</i>. Ask follow-up "
            "questions in the chat below.")
        self.compare_banner.setVisible(True)
        self._skip_visualizer_once = True
        self.on_run()

    def stop_comparing(self) -> None:
        """Detach the comparison; the agent works on run B alone again."""
        if self._report is not None and hasattr(self._report, "comparison"):
            self._report.comparison = None
        self.set_compare(None)
        self.status_label.setText(
            "Comparison detached: the agent now works on this report alone.")

    def refresh_theme(self) -> None:
        """Re-render the answer, the chat and the readiness line."""
        if self._last_response:
            self._render_response(keep_scroll=True)
        if self._chat_turns or self._chat_stub:
            self._rebuild_chat_view()
        self.refresh_readiness()

    def readiness_summary(self) -> tuple:
        """(ready, short text, tooltip) for the status bar."""
        items = self.readiness_items()
        tip = "\n".join(f"{label}: {detail}" for label, _s, detail, _a in items)
        gaps = [label for label, state, _d, _a in items
                if state in ("fail", "unknown")]
        if not gaps:
            return True, "Agent Smith: ready", tip
        return False, f"Agent Smith: check {gaps[0].lower()}", tip

    def clear(self) -> None:
        self._report = None
        self._path_registry = None
        self.prompt_view.clear()
        self.trace_view.clear()
        self.response_view.clear()
        self.chat_view.clear()
        self._last_response = ""
        self._answer = None
        self._set_runs([])
        self._chat_stub = False
        self._chat_turns = []
        self._compare = None
        self.compare_banner.setVisible(False)
        self._session_id = None
        self._chat_messages = []
        self._chat_seed = None
        self._pending_session = None
        self._compacting = False
        self._ctx_reset(0)
        self._findings = []
        self._fix_edits = []
        self._chat_ctx = None
        self._close_mcp_session()
        self.findings_changed.emit([])
        self.fix_plan_changed.emit([])
        self._set_chat_enabled(False)
        self.status_label.setText("Run an analysis first, then run Agent Smith.")
        self._update_button_state()
        self.refresh_readiness()

    # -- run history ---------------------------------------------------------

    #: Earlier answers kept per report.
    MAX_RUNS = 10

    def _record_run(self, answer: str, elapsed: float) -> None:
        """Keep the finished run's answer so it can be read again later."""
        parsed = answer_format.parse_answer(answer)
        verdict = parsed.sections.get("verdict")
        headline = (verdict.body if verdict is not None else answer).strip()
        headline = headline.splitlines()[0][:160] if headline else ""
        self._runs.insert(0, {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "mode": str(self.mode_combo.currentText()),
            "model": (self.cli_model_selection()
                      if self._chat_backend == "cli"
                      else self.model_edit.text().strip() or "http"),
            "backend": str(self._chat_backend or ""),
            "answer": answer,
            "headline": headline,
            "duration_s": round(float(elapsed), 1),
        })
        del self._runs[self.MAX_RUNS:]
        self._viewing_run = 0
        self._refresh_runs_combo()

    def _set_runs(self, runs: List[dict]) -> None:
        self._runs = [dict(r) for r in runs][: self.MAX_RUNS]
        self._viewing_run = 0
        self._refresh_runs_combo()

    def _refresh_runs_combo(self) -> None:
        combo = self.runs_combo
        combo.blockSignals(True)
        combo.clear()
        for i, run in enumerate(self._runs):
            label = ("Latest run" if i == 0 else f"Run {len(self._runs) - i}")
            label += f" — {run.get('time', '')} · {run.get('mode', '')}"
            if run.get("model"):
                label += f" · {run['model']}"
            combo.addItem(label, i)
        combo.setCurrentIndex(0 if self._runs else -1)
        combo.blockSignals(False)
        show = len(self._runs) >= 2
        self.runs_label.setVisible(show)
        combo.setVisible(show)

    def _on_run_selected(self, index: int) -> None:
        if index < 0 or index >= len(self._runs):
            return
        self._viewing_run = index
        if index == 0:
            self._render_response()
            return
        # An earlier answer is shown read-only: the chat, the export and the
        # fault links keep working from the latest run's state.
        run = self._runs[index]
        parsed = answer_format.parse_answer(run.get("answer", ""))
        if parsed.structured:
            body = answer_format.render_answer_html(
                parsed, answer_format.default_expanded(parsed), self._linkify)
        else:
            body = answer_format.markdown_to_html(run.get("answer", ""),
                                                  self._linkify)
        banner = (
            '<p style="background:#fff8e1;border:1px solid #f0c36d;'
            'padding:4px 8px;"><b>Showing an earlier run</b> '
            f"({html.escape(run.get('time', ''))}, "
            f"{html.escape(run.get('mode', ''))}). The follow-up chat "
            "continues from the latest run.</p>")
        theme.set_html(
            self.response_view,
            f'<div dir="ltr" style="text-align:left;direction:ltr;">'
            f'{banner}{body}</div>')

    # -- investigation persistence (save/load with the report) ---------------

    def export_investigation(self) -> Optional[dict]:
        """Return the current diagnosis + chat transcript + trace + findings."""
        diagnosis = getattr(self, "_last_response", "") or ""
        chat = [{"role": r, "text": t} for r, t in self._chat_turns]
        trace = self.trace_view.toPlainText()
        findings = list(self._findings)
        fix_edits = list(self._fix_edits)
        if (not diagnosis and not chat and not trace.strip() and not findings
                and not fix_edits):
            return None
        return {"diagnosis": diagnosis, "chat": chat, "trace": trace,
                "findings": findings, "fix_plan_edits": fix_edits,
                "runs": [dict(r) for r in self._runs]}

    def import_investigation(self, data: Optional[dict]) -> None:
        """Restore a saved investigation (view-only), or clear if *data* is None."""
        self.response_view.clear()
        self.chat_view.clear()
        self.trace_view.clear()
        self._chat_turns = []
        self._chat_stub = False
        self._last_response = ""
        self._answer = None
        self._findings = []
        self._fix_edits = []
        self._set_runs([])
        self._set_chat_enabled(False)
        if not data:
            self.findings_changed.emit([])
            self.fix_plan_changed.emit([])
            return
        diagnosis = data.get("diagnosis", "") or ""
        if diagnosis:
            self._set_response(diagnosis)
        self._set_runs(list(data.get("runs") or []))
        for turn in data.get("chat", []):
            self._append_chat(turn.get("role", "Agent"), turn.get("text", ""))
        trace = data.get("trace", "")
        if trace:
            self.trace_view.setPlainText(trace)
        self._findings = [dict(f) for f in (data.get("findings") or [])]
        self.findings_changed.emit(list(self._findings))
        self._fix_edits = [dict(e) for e in (data.get("fix_plan_edits") or [])]
        self.fix_plan_changed.emit(list(self._fix_edits))
        if (diagnosis or data.get("chat")) and self._report is not None:
            self._seed_from_transcript(diagnosis, list(self._chat_turns))
            self._set_chat_enabled(True)
            self.status_label.setText(
                "Loaded the saved investigation. Ask a follow-up: the agent "
                "continues in a new session with this conversation as "
                "context.")
        elif diagnosis or data.get("chat"):
            self.status_label.setText(
                "Loaded saved investigation (view-only transcript). Press Run "
                "to continue the conversation on this report.")

    def _on_mode_toggled(self, checked: bool) -> None:
        idx = self.mode_combo.findData("agentic" if checked else "quick")
        if idx >= 0 and idx != self.mode_combo.currentIndex():
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(idx)
            self.mode_combo.blockSignals(False)
        self.run_btn.setText(
            "Run Agent Smith" if checked else "Run Agent Smith (quick)")
        if checked:
            n = (len(self._skill_manager.enabled_skills())
                 if self._skill_manager else 0)
            if (self._current_backend() == "cli"
                    and not self.cli_mcp_check.isChecked()):
                self.status_label.setText(
                    f"Agentic mode ON, but 'Agentic tools' is off — the {n} "
                    "enabled skill(s) run once locally and the CLI gets a "
                    "single pass. It cannot investigate further.")
            else:
                self.status_label.setText(
                    f"Agentic mode ON — the agent uses {n} enabled skill(s) "
                    "and calls them as tools, iterating as needed.")
        else:
            self.status_label.setText("Agentic mode OFF — single-shot diagnosis.")

    def _update_button_state(self) -> None:
        has_report = self._report is not None
        for b in (self.run_btn, self.build_btn):
            b.setEnabled(has_report)

    # -- layout: mode, connection box, detail panes --------------------------

    def _on_mode_combo_changed(self, *args) -> None:
        agentic = self.mode_combo.currentData() == "agentic"
        if agentic:
            self.cli_mcp_check.setChecked(True)
        if self.agentic_check.isChecked() != agentic:
            self.agentic_check.setChecked(agentic)
        self.config_changed.emit()
        self.refresh_readiness()

    def set_connection_collapsed(self, collapsed: bool) -> None:
        """Fold the LLM backend box into one summary line, or show it again."""
        self._connection_collapsed = collapsed
        self._cfg_box.setVisible(not collapsed)
        self.connection_summary.setVisible(collapsed)
        self._update_connection_summary()
        self.config_changed.emit()

    def _update_connection_summary(self) -> None:
        if self._current_backend() == "cli":
            text = f"Connection: GitHub Copilot CLI · model {self._model_display()}"
        else:
            model = self.model_edit.text().strip() or "(unset)"
            url = self.base_url_edit.text().strip() or "(no URL)"
            text = f"Connection: HTTP endpoint {url} · model {model}"
        self.connection_label.setText(text)
        slow = (self._current_backend() == "cli"
                and self.selected_free_model() is not None
                and not self._cth_wrapper)
        self.summary_slow_note.setVisible(slow)
        self.summary_reopen_btn.setVisible(
            slow and bool(cth_models.setup_command()))

    def _set_details_visible(self, visible: bool) -> None:
        """Show or hide the Assembled Prompt and Agent Tool Trace panes."""
        self._details_visible = visible
        for box in self._splitter_boxes[:2]:
            if box not in self._popouts:
                box.setVisible(visible)
        if self.details_btn.isChecked() != visible:
            self.details_btn.setChecked(visible)
        self.details_btn.setText(
            "Hide prompt && tool trace" if visible
            else "Show prompt && tool trace")
        self.config_changed.emit()

    def details_visible(self) -> bool:
        return getattr(self, "_details_visible", False)

    def current_config(self) -> AgentConfig:
        return AgentConfig(
            backend=self._current_backend(),
            base_url=self.base_url_edit.text().strip(),
            model=self.model_edit.text().strip() or "gpt-4",
            api_key=self.api_key_edit.text(),
            temperature=float(self.temp_spin.value()),
            max_tokens=int(self.maxtok_spin.value()),
            max_faults=int(self.maxfaults_spin.value()),
            cli_path=self.cli_path_edit.text().strip(),
            cli_home=self.cli_home_edit.text().strip(),
            cli_model=self.cli_model_selection(),
            cli_token=self.auth_token_edit.text(),
            cli_use_mcp=self.cli_mcp_check.isChecked(),
        )

    # -- settings persistence (no secrets) -----------------------------------

    def export_settings(self) -> dict:
        """Return persistable settings (API key intentionally excluded)."""
        return {
            "backend": self._current_backend(),
            "base_url": self.base_url_edit.text().strip(),
            "model": self.model_edit.text().strip(),
            "cli_path": self.cli_path_edit.text().strip(),
            "cli_home": self.cli_home_edit.text().strip(),
            "cli_model": self.cli_model_selection(),
            "cli_model_default": cth_models.NEWEST_GEMINI,
            "cli_use_mcp": self.cli_mcp_check.isChecked(),
            "temperature": float(self.temp_spin.value()),
            "max_tokens": int(self.maxtok_spin.value()),
            "max_faults": int(self.maxfaults_spin.value()),
            "remember_token": self.auth_remember_check.isChecked(),
            "agent_mode": self.mode_combo.currentData(),
            "idle_warn_minutes": int(self.idle_warn_spin.value()),
            "connection_collapsed": self._connection_collapsed,
            "show_details": self.details_visible(),
            "skip_visualizer_hint": self._skip_visualizer_hint,
            "skip_cthai_hint": self._skip_cthai_hint,
        }

    def import_settings(self, cfg: dict) -> None:
        if not cfg:
            return
        backend = cfg.get("backend", "cli")
        idx = self.backend_combo.findData(backend)
        if idx >= 0:
            self.backend_combo.setCurrentIndex(idx)
        saved_cli = cfg.get("cli_path") or ""
        # A path saved for a copy that is gone must not hide the one found here.
        if saved_cli and (os.path.isfile(saved_cli)
                          or not self.cli_path_edit.text().strip()):
            self.cli_path_edit.setText(saved_cli)
        if cfg.get("cli_home"):
            self.cli_home_edit.setText(cfg["cli_home"])
        saved_model = (cfg.get("cli_model") or "").strip()
        # 'auto' was the default before 0.6.0: move it once to the newest
        # free Gemini; an 'auto' picked after that is kept.
        if not saved_model or (saved_model == "auto"
                               and "cli_model_default" not in cfg):
            saved_model = self.default_cli_model()
        if (cth_models.is_newest_gemini(saved_model)
                and saved_model != self.default_cli_model()):
            saved_model = "auto"
        self.set_cli_model_selection(saved_model)
        self.cli_mcp_check.setChecked(bool(cfg.get("cli_use_mcp", True)))
        self.base_url_edit.setText(cfg.get("base_url", ""))
        self.model_edit.setText(cfg.get("model", "") or "")
        self.temp_spin.setValue(float(cfg.get("temperature", 0.0)))
        self.maxtok_spin.setValue(int(cfg.get("max_tokens", 4000)))
        self.maxfaults_spin.setValue(int(cfg.get("max_faults", 200)))
        if "idle_warn_minutes" in cfg:
            self.idle_warn_spin.setValue(int(cfg["idle_warn_minutes"]))
        if "remember_token" in cfg:
            self.auth_remember_check.blockSignals(True)
            self.auth_remember_check.setChecked(bool(cfg["remember_token"]))
            self.auth_remember_check.blockSignals(False)
        self._on_backend_changed()
        mode_idx = self.mode_combo.findData(cfg.get("agent_mode", "agentic"))
        if mode_idx >= 0:
            self.mode_combo.setCurrentIndex(mode_idx)
        self._on_mode_combo_changed()
        if "connection_collapsed" in cfg:
            self.set_connection_collapsed(bool(cfg["connection_collapsed"]))
        else:
            self.set_connection_collapsed(self._cli_found())
        self._set_details_visible(bool(cfg.get("show_details")))
        self._skip_visualizer_hint = bool(cfg.get("skip_visualizer_hint"))
        self._skip_cthai_hint = bool(cfg.get("skip_cthai_hint"))

    # -- actions -------------------------------------------------------------

    def on_build_prompt(self) -> None:
        if self._report is None:
            return
        self._set_details_visible(True)
        config = self.current_config()
        agentic = self.agentic_check.isChecked()
        system = AGENTIC_SYSTEM_PROMPT if agentic else SYSTEM_PROMPT
        payload = build_user_payload(self._report, config.max_faults,
                                     agentic=agentic)
        full = (
            "===== SYSTEM PROMPT =====\n"
            + system
            + "\n\n===== USER PAYLOAD =====\n"
            + payload
        )
        self.prompt_view.setPlainText(full)
        note = ("Agentic prompt built (skills exposed as tools). "
                if agentic else "Prompt built. ")
        self.status_label.setText(
            note + "Copy it into your LLM, or click Run if an endpoint is "
            "configured.")

    def _build_context(self) -> Optional[AnalysisContext]:
        """Assemble an AnalysisContext from the current report for skill tools."""
        r = self._report
        if r is None:
            return None
        return AnalysisContext(
            netlist=getattr(r, "netlist", None),
            faults=getattr(r, "faults", None),
            constraints=getattr(r, "constraints", None),
            fault_results=r.fault_results,
            pattern_groups=r.pattern_groups,
            summary=r.summary,
            adjacency=getattr(r, "adjacency", None),
            compare=getattr(self, "_compare", None),
            triage=investigate.serialize_triage(
                getattr(r, "statistics", None),
                getattr(r, "selected_categories", None),
                getattr(r, "recommendations", None)),
            context=investigate.serialize_context(r),
            design=investigate.serialize_design(getattr(r, "netlist", None), r),
            findings=self._findings_sink,
            fix_edits=self._fix_edits_sink,
            skills=investigate.serialize_skills(
                getattr(r, "skill_results", None),
                self._skill_manager.skills if self._skill_manager else None),
        )

    def on_run(self) -> None:
        if self._report is None:
            return
        config = self.current_config()
        if not config.configured:
            if config.backend == "cli":
                msg = ("Copilot CLI path is not set or not found — showing prompt "
                       "instead. Set a valid Copilot CLI path to run live.")
            else:
                msg = ("No LLM endpoint configured — showing prompt instead. "
                       "Set a Base URL + Model to run live.")
            self.status_label.setText(msg)
            self.on_build_prompt()
            return

        if self._skip_visualizer_once:
            self._skip_visualizer_once = False
        elif self._should_suggest_visualizer():
            choice = self._ask_open_visualizer()
            if choice == "open":
                self.open_visualizer_requested.emit()
                self.status_label.setText(
                    "Launch the design in the Tessent Visualizer tab; once it "
                    "has loaded, come back and press Run again.")
                return
            if choice == "cancel":
                return

        self.on_build_prompt()  # show the prompt that is being sent
        if self.agentic_check.isChecked():
            self._run_agentic(config)
        else:
            self._run_single_shot(config)

    def _should_suggest_visualizer(self) -> bool:
        return (not self._skip_visualizer_hint
                and self._can_measure_in_tessent()
                and self._tessent_refusal(self._tessent_target()) is not None)

    def should_suggest_visualizer(self) -> bool:
        """True when a run would benefit from a live Tessent session it lacks."""
        return self._should_suggest_visualizer()

    def ask_open_visualizer(self) -> str:
        """'open', 'run' or 'cancel' (the same question Run asks)."""
        return self._ask_open_visualizer()

    def should_suggest_cthai(self) -> bool:
        """A free model is selected but the app runs outside Cth.ai."""
        return (not self._skip_cthai_hint
                and self.selected_free_model() is not None
                and not self._cth_wrapper
                and bool(cth_models.setup_command()))

    def ask_reopen_in_cthai(self) -> bool:
        """True to reopen now; remembers "Don't ask again"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Use the free models inside Cth.ai")
        box.setText(f"Agent Smith uses {self._model_display()} by default.")
        box.setInformativeText(
            "Free models are not counted toward your Copilot budget. The "
            "Cth.ai 'copilot' command cannot be run directly from this "
            "window, so every answer "
            "first enters the Cth.ai setup (5-15 seconds more each time).\n\n"
            "Reopen the app inside Cth.ai now? A new window opens (about a "
            "minute) and this one closes. You can do it later with "
            "'Reopen in Cth.ai (faster)\u2026' under the model list.")
        reopen_btn = box.addButton("Reopen now", QMessageBox.AcceptRole)
        box.addButton("Later", QMessageBox.RejectRole)
        never_btn = box.addButton("Don't ask again", QMessageBox.DestructiveRole)
        box.setDefaultButton(reopen_btn)
        box.exec()
        if box.clickedButton() is never_btn:
            self._skip_cthai_hint = True
            self.config_changed.emit()
        return box.clickedButton() is reopen_btn

    def _ask_open_visualizer(self) -> str:
        """'open', 'run' or 'cancel'; remembers "Don't ask again"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Let the agent measure in Tessent?")
        box.setText("No Tessent Visualizer session is open.")
        box.setInformativeText(
            "With a live session the agent can run report_statistics and "
            "analyze_fault on sampled faults and use Tessent's measurements "
            "instead of structural estimates before recommending fixes. "
            "Each command still asks for your approval.\n\n"
            "Open the Tessent Visualizer tab and launch the design first?")
        open_btn = box.addButton("Open Tessent Visualizer",
                                 QMessageBox.AcceptRole)
        run_btn = box.addButton("Run without it", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(open_btn)
        dont_ask = QCheckBox("Don't ask again")
        box.setCheckBox(dont_ask)
        box.exec()
        clicked = box.clickedButton()
        if dont_ask.isChecked() and clicked in (open_btn, run_btn):
            self._skip_visualizer_hint = True
            self.config_changed.emit()
        if clicked is open_btn:
            return "open"
        if clicked is run_btn:
            return "run"
        return "cancel"

    def _run_single_shot(self, config: AgentConfig) -> None:
        self.run_btn.setEnabled(False)
        self._start_busy("Calling the LLM, streaming the response below")
        self._begin_session(config, agentic=False)
        self.response_view.clear()
        self._stream_buf = ""

        agent = DebugAgent(config)
        self._live_agent = agent
        self._thread = QThread()
        self._worker = _AgentWorker(agent, self._report,
                                    session_id=self._session_id)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.token.connect(self._on_response_token)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._worker.cancelled.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup)
        self._set_stop_enabled(True)
        self._thread.start()

    def _run_agentic(self, config: AgentConfig) -> None:
        if self._skill_manager is None:
            self.status_label.setText(
                "Agentic mode needs the skill manager — run an analysis first.")
            return
        ctx = self._build_context()
        if ctx is None:
            self.status_label.setText("No analysis context available.")
            return

        n = len(self._skill_manager.enabled_skills())
        self.trace_view.clear()
        self._append_trace(f"Starting agentic run with {n} enabled skill(s)…")
        self.run_btn.setEnabled(False)
        self._start_busy("Agent running, calling tools")
        self._begin_session(config, agentic=True)
        # The context is built AFTER _begin_session so it carries this
        # conversation's findings sink; it is kept for follow-up turns.
        ctx = self._build_context()
        self._chat_ctx = ctx
        self.response_view.clear()
        self._stream_buf = ""

        agent = DebugAgent(config)
        self._live_agent = agent
        self._thread = QThread()
        self._worker = _AgenticWorker(agent, self._report,
                                      self._skill_manager, ctx,
                                      session_id=self._session_id)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.trace.connect(self._append_trace)
        self._worker.token.connect(self._on_response_token)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._worker.cancelled.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup)
        self._set_stop_enabled(True)
        self._thread.start()

    def _on_response_token(self, chunk: str) -> None:
        self._mark_activity()
        self._stream_buf += chunk
        self.response_view.moveCursor(QTextCursor.End)
        self.response_view.insertPlainText(chunk)
        self.response_view.moveCursor(QTextCursor.End)

    # -- idle watchdog (advisory) -------------------------------------------

    def _mark_activity(self) -> None:
        """Something arrived from the agent: output, a tool call, a script."""
        self._last_activity = time.monotonic()
        self._idle_warned = False

    def idle_seconds(self) -> float:
        """Seconds since the running turn last showed any sign of life."""
        if not self._busy_started:
            return 0.0
        return time.monotonic() - (self._last_activity or self._busy_started)

    def _check_idle(self) -> None:
        minutes = int(self.idle_warn_spin.value())
        if minutes <= 0 or self._idle_warned or not self._busy_started:
            return
        if self.idle_seconds() < minutes * 60:
            return
        # Warn exactly once per silent stretch; the next sign of life re-arms
        # it. Nothing is stopped here — a free model or a deep investigation
        # can be quiet for a long time and still deliver.
        self._idle_warned = True
        idle = int(self.idle_seconds() // 60)
        self._append_trace(
            f"⚠ No output or tool call from the agent for {idle} min. It may "
            "still be thinking (free models and deep investigations can take "
            "10+ min); if you believe it is stuck, press Stop.")
        self.idle_warning.emit(idle)

    # -- busy indicator ------------------------------------------------------

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        """Render a duration the way a stopwatch would."""
        total = int(seconds)
        if total >= 3600:
            return f"{total // 3600}h {(total % 3600) // 60:02d}m {total % 60:02d}s"
        if total >= 60:
            return f"{total // 60}m {total % 60:02d}s"
        return f"{total}s"

    def _start_busy(self, message: str, chat: bool = False) -> None:
        """Show *message* with a spinner and a running elapsed count.

        With ``chat=True`` the same line is mirrored into the chat box, which
        may be popped out into its own window where the status line is out
        of sight.
        """
        self._busy_message = message
        self._busy_started = time.monotonic()
        self._busy_frame = 0
        self._busy_chat = chat
        self._last_activity = self._busy_started
        self._idle_warned = False
        self.chat_status_label.setVisible(chat)
        self._tick_busy()
        self._busy_timer.start()
        self._bridge_timer.start()

    def _tick_busy(self) -> None:
        frame = _BUSY_FRAMES[self._busy_frame % len(_BUSY_FRAMES)]
        self._busy_frame += 1
        elapsed = self._format_elapsed(time.monotonic() - self._busy_started)
        text = f"{frame}  {self._busy_message}… {elapsed}"
        self.status_label.setText(text)
        if self._busy_chat:
            self.chat_status_label.setText(text)
        # Every second, show the tool calls the MCP server has logged so far.
        if self._busy_frame % 5 == 0:
            self._poll_tool_log()
            self._check_idle()

    def _stop_busy(self) -> float:
        """Stop the animation and return how long the work took, in seconds."""
        self._busy_timer.stop()
        self._poll_tool_log()
        self._poll_bridge()
        self._bridge_timer.stop()
        self.chat_status_label.setVisible(False)
        self.chat_status_label.setText("")
        self._busy_chat = False
        self.sync_cthai_route()
        if not self._busy_started:
            return 0.0
        elapsed = time.monotonic() - self._busy_started
        self._busy_started = 0.0
        return elapsed

    # -- hand-off session: MCP server, tool log, findings --------------------

    def _current_mcp_session(self):
        """The live MCP session: the running agent's, else the panel's."""
        for holder in (self._live_agent,
                       getattr(self._chat_worker, "_agent", None)):
            live = getattr(holder, "mcp_session", None)
            if live is not None:
                return live
        return self._mcp_session

    def _poll_tool_log(self) -> None:
        """Append any new MCP tool calls to the trace pane.

        The Copilot CLI's own tool loop is opaque to this process; the MCP
        server writes one line per call into the session directory, and this
        is the only place the user can see which evidence the agent actually
        looked at.
        """
        sess = self._current_mcp_session()
        path = getattr(sess, "tool_log_path", None) if sess else None
        if not path or not os.path.isfile(path):
            return
        if path != getattr(self, "_tool_log_path", None):
            self._tool_log_path = path
            self._tool_log_offset = 0
        try:
            with open(path, "r", encoding="utf-8") as fh:
                fh.seek(self._tool_log_offset)
                chunk = fh.read()
                self._tool_log_offset = fh.tell()
        except OSError:
            return
        for line in chunk.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            self._mark_activity()
            self._tool_log_calls += 1
            self._ctx_add(int(row.get("chars") or 0)
                          + len(json.dumps(row.get("args") or {})))
            args = ", ".join(f"{k}={v}" for k, v in (row.get("args") or {}).items())
            flags = "" if row.get("ok", True) else " ⚠ error"
            if row.get("truncated"):
                flags += " (truncated, spilled)"
            self._append_trace(
                f"→ [{row.get('ts', '')}] MCP tool call #{self._tool_log_calls}: "
                f"{row.get('tool')}({args}) — {row.get('chars', 0)} chars, "
                f"{row.get('ms', 0)} ms{flags}")

    # -- Tessent bridge: agent scripts, approved by the user -----------------

    def _build_tessent_box(self) -> QWidget:
        box = QGroupBox("The agent wants to run this in Tessent")
        box.setStyleSheet("QGroupBox { color: #8e44ad; font-weight: bold; }")
        lay = QVBoxLayout(box)
        self.tessent_reason_label = QLabel("")
        self.tessent_reason_label.setWordWrap(True)
        self.tessent_reason_label.setStyleSheet("color: #333; font-weight: normal;")
        lay.addWidget(self.tessent_reason_label)
        self.tessent_script_edit = QPlainTextEdit()
        self.tessent_script_edit.setStyleSheet(
            "font-family: monospace; font-weight: normal;")
        self.tessent_script_edit.setMaximumHeight(140)
        self.tessent_script_edit.setToolTip(
            "You may edit the script before running it. The agent is told "
            "exactly what ran.")
        lay.addWidget(self.tessent_script_edit)
        row = QHBoxLayout()
        self.tessent_queue_label = QLabel("")
        self.tessent_queue_label.setStyleSheet("color: #555; font-weight: normal;")
        self.tessent_approve_btn = QPushButton("Approve && Run")
        self.tessent_approve_btn.setToolTip(
            "Send the script above to the running Tessent session and return "
            "its result and transcript to the agent.")
        self.tessent_approve_btn.clicked.connect(lambda: self.approve_tessent())
        self.tessent_reject_btn = QPushButton("Reject")
        self.tessent_reject_btn.setToolTip(
            "Do not run it. The agent is told you rejected it.")
        self.tessent_reject_btn.clicked.connect(self.reject_tessent)
        row.addWidget(self.tessent_queue_label, 1)
        row.addWidget(self.tessent_approve_btn)
        row.addWidget(self.tessent_reject_btn)
        lay.addLayout(row)
        box.setVisible(False)
        self.tessent_box = box
        return box

    def set_tessent_provider(self, provider) -> None:
        """*provider()* returns the Visualizer tab's agent target, or None."""
        self._tessent_provider = provider

    def set_tessent_targets_provider(self, provider) -> None:
        """*provider()* returns ``{"targets": {key: target}, "active": key,
        "aliases": {"a": key, "b": key}}`` for every open session."""
        self._tessent_targets_provider = provider

    def _tessent_sessions(self) -> dict:
        provider = getattr(self, "_tessent_targets_provider", None)
        if provider is None:
            return {}
        try:
            return provider() or {}
        except Exception:  # noqa: BLE001 - a broken provider means "no session"
            logger.exception("Tessent targets provider failed")
            return {}

    def resolve_tessent_run(self, run: str = ""
                            ) -> Tuple[List[dict], Optional[str]]:
        """The session(s) *run* names, or ``([], why not)``."""
        run = (run or "").strip()
        sessions = self._tessent_sessions()
        targets = sessions.get("targets") or {}
        if not targets:
            if run.lower() == agent_bridge.RUN_BOTH:
                return [], ("tessent_run_both needs a live session for each "
                            "compared run; none is open.")
            target = self._tessent_target()
            return ([target] if target else []), None
        key = run.lower()
        if key == agent_bridge.RUN_BOTH:
            if len(targets) < 2:
                return [], ("tessent_run_both needs a session for each "
                            "compared run, but only one is open. The user "
                            "can open the other from the Compare Runs tab.")
            return list(targets.values()), None
        active = sessions.get("active") or next(iter(targets))
        aliases = {k.lower(): v for k, v in
                   (sessions.get("aliases") or {}).items() if v}
        if key in ("", "current"):
            slot = active
        elif key in aliases:
            slot = aliases[key]
        elif key == "other":
            slot = next((k for k in targets if k != active), "")
        else:
            slot = next((k for k, t in targets.items()
                         if str(t.get("label", "")).lower() == key
                         or k.lower() == key), "")
        if slot in targets:
            return [targets[slot]], None
        names = ", ".join(str(t.get("label") or k) for k, t in targets.items())
        return [], (f"No Tessent session is open for run '{run}'. Open "
                    f"sessions: {names or 'none'}.")

    def _run_refusal(self, run: str) -> Tuple[List[dict], Optional[Tuple[str, str]]]:
        targets, why = self.resolve_tessent_run(run)
        if why:
            return [], ("no_session", why)
        if not targets:
            return [], self._tessent_refusal(None)
        for target in targets:
            refusal = self._tessent_refusal(target)
            if refusal is not None:
                label = target.get("label")
                if label and len(self._tessent_sessions().get("targets")
                                 or {}) > 1:
                    refusal = (refusal[0], f"[{label}] {refusal[1]}")
                return [], refusal
        return targets, None

    def _tessent_target(self) -> Optional[dict]:
        if self._tessent_provider is None:
            return None
        try:
            return self._tessent_provider()
        except Exception:  # noqa: BLE001 - a broken provider means "no session"
            logger.exception("Tessent provider failed")
            return None

    def _tessent_refusal(self, target: Optional[dict]) -> Optional[Tuple[str, str]]:
        """Why a script cannot run right now, or None when it can."""
        if target is None:
            return ("no_session",
                    "No Tessent Visualizer session is open in the GUI. The "
                    "user must launch one from the Tessent Visualizer tab.")
        if not target.get("live"):
            return ("no_session",
                    "The Tessent session is still starting (its control "
                    "channel is not up yet). Try again once the design has "
                    "loaded.")
        if not target.get("agent_eval"):
            return ("disabled",
                    "The Tessent session is live, but it was launched without "
                    "agent commands enabled (profile "
                    f"'{target.get('profile', '')}', control.allow_agent_eval). "
                    "The user must relaunch it to let the agent run scripts.")
        return None

    def _bridge_path(self) -> str:
        sess = self._current_mcp_session()
        work = getattr(sess, "work_dir", "") if sess is not None else ""
        if not work or not os.path.isdir(work):
            return ""
        return agent_bridge.bridge_dir(work)

    def _poll_bridge(self) -> None:
        """Answer status requests and queue script requests for approval."""
        bridge = self._bridge_path()
        if not bridge:
            return
        self._collect_tool_evidence()
        cur = self._bridge_current
        if (cur is not None and self._bridge_running is None
                and agent_bridge.is_withdrawn(bridge, cur.id)):
            self._append_chat(
                "Tessent", "The agent stopped waiting for this request; it "
                "did not run:\n" + cur.script)
            self._bridge_current = None
        self._bridge_queue = [r for r in self._bridge_queue
                              if not agent_bridge.is_withdrawn(bridge, r.id)]
        for req in agent_bridge.pending(bridge):
            if req.id in self._bridge_seen:
                continue
            self._bridge_seen.add(req.id)
            self._mark_activity()
            if req.kind == agent_bridge.KIND_STATUS:
                target = self._tessent_target()
                self._answer_status(bridge, req, target,
                                    self._tessent_refusal(target))
                continue
            _targets, refusal = self._run_refusal(req.run)
            if refusal is not None:
                agent_bridge.respond(bridge, req.id, {
                    "status": refusal[0], "message": refusal[1],
                    "script_ran": ""})
                self._append_chat(
                    "Tessent", f"The agent asked to run a script, but "
                    f"{refusal[1]}\n{req.script}")
                continue
            self._bridge_queue.append(req)
        self._show_next_tessent(bridge)

    def _answer_status(self, bridge: str, req, target, refusal) -> None:
        data = {
            "status": "ok",
            "live": bool(target and target.get("live")),
            "accepts_agent_commands": refusal is None,
            "profile": (target or {}).get("profile", ""),
            "design_inputs": (target or {}).get("design_inputs", {}),
            "message": (refusal[1] if refusal else
                        "Ready. Every tessent_run script is shown to the user "
                        "for approval before it runs."),
        }
        sessions = self._tessent_sessions()
        targets = sessions.get("targets") or {}
        if targets:
            names = {v: k.upper() for k, v in
                     (sessions.get("aliases") or {}).items() if v}
            data["sessions"] = [
                {"run": names.get(key, key), "label": t.get("label", key),
                 "live": bool(t.get("live")),
                 "accepts_agent_commands": self._tessent_refusal(t) is None,
                 "open_in_main_tabs": key == sessions.get("active"),
                 "design_inputs": t.get("design_inputs", {})}
                for key, t in targets.items()]
            if len(targets) > 1:
                data["message"] += (" Two runs have sessions: pass run='A' "
                                    "or run='B' to tessent_run, or use "
                                    "tessent_run_both.")
        agent_bridge.respond(bridge, req.id, data)

    def _show_next_tessent(self, bridge: str = "") -> None:
        if self._bridge_current is None and self._bridge_queue:
            req = self._bridge_queue.pop(0)
            self._bridge_current = req
            self._bridge_current_dir = bridge or self._bridge_path()
            where = ""
            if len(self._tessent_sessions().get("targets") or {}) > 1:
                if req.run.lower() == agent_bridge.RUN_BOTH:
                    where = "  —  Runs in: BOTH sessions"
                else:
                    found, _why = self.resolve_tessent_run(req.run)
                    if found:
                        where = "  —  Runs in: " + str(
                            found[0].get("label") or req.run)
            self.tessent_reason_label.setText(
                "Reason: " + (req.reason or "(the agent gave no reason)")
                + where)
            self.tessent_script_edit.setPlainText(req.script)
            self.tessent_approve_btn.setEnabled(True)
            self.tessent_reject_btn.setEnabled(True)
            self.status_label.setText(
                "The agent wants to run a command in Tessent — approve or "
                "reject it under the chat.")
        waiting = len(self._bridge_queue)
        self.tessent_queue_label.setText(
            f"{waiting} more request(s) waiting" if waiting else "")
        self.tessent_box.setVisible(self._bridge_current is not None)
        if (self._bridge_current is not None and self._bridge_running is None
                and self.tessent_allow_all_check.isChecked()):
            self.approve_tessent(auto=True)

    def _on_allow_all_toggled(self, checked: bool) -> None:
        theme.set_css(self.tessent_allow_all_check,
                      "color: #c0392b; font-weight: bold;" if checked else "")
        self.status_label.setText(
            "Tessent commands from the agent now run WITHOUT approval."
            if checked else "Tessent commands from the agent need approval again.")
        if checked:
            self._show_next_tessent()

    def pending_tessent_request(self):
        """The request on screen, or None."""
        return self._bridge_current

    def approve_tessent(self, auto: bool = False) -> None:
        req = self._bridge_current
        if req is None or self._bridge_running is not None:
            return
        script = self.tessent_script_edit.toPlainText().strip()
        if not script:
            self.status_label.setText("The script is empty — edit it or reject.")
            return
        bridge = getattr(self, "_bridge_current_dir", "") or self._bridge_path()
        targets, refusal = self._run_refusal(req.run)
        if refusal is not None:
            agent_bridge.respond(bridge, req.id, {
                "status": refusal[0], "message": refusal[1], "script_ran": ""})
            self._append_chat("Tessent", "Could not run: " + refusal[1])
            self._bridge_current = None
            self._show_next_tessent(bridge)
            return
        both = req.run.lower() == agent_bridge.RUN_BOTH
        edited = script != req.script.strip()
        self._bridge_running = req.id
        self.tessent_approve_btn.setEnabled(False)
        self.tessent_reject_btn.setEnabled(False)
        self.tessent_queue_label.setText("Running in Tessent…")
        where = (" in " + " and ".join(str(t.get("label") or "?")
                                       for t in targets)
                 if len(self._tessent_sessions().get("targets") or {}) > 1
                 else "")
        self._append_chat(
            "Tessent", (f"Auto-approved (Allow all) — running{where}:\n" if auto
                        else f"Approved (edited by you) — running{where}:\n"
                        if edited else f"Approved — running{where}:\n")
            + script)

        def _one(target: dict, tag: str) -> dict:
            out: dict = {}
            try:
                res = target["session"].run_script(
                    script, req.id, target.get("log_path", ""))
                out.update(status="completed", ok=res.ok, result=res.result,
                           transcript_complete=res.transcript_complete)
                out.update(agent_bridge.cap_transcript(
                    res.transcript,
                    os.path.join(bridge, f"transcript_{req.id}{tag}.txt")))
            except LiveSessionError as exc:
                out.update(status="error", message=str(exc))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Tessent script failed")
                out.update(status="error", message=f"unexpected: {exc}")
            return out

        def _work() -> None:
            payload = {"script_ran": script, "edited": edited,
                       "original_script": req.script, "auto_approved": auto}
            if agent_bridge.is_withdrawn(bridge, req.id):
                payload.update(status="timeout",
                               message="The agent stopped waiting before the "
                                       "approval; nothing ran.")
            elif both:
                runs = {}
                for n, target in enumerate(targets):
                    label = str(target.get("label") or f"run {n + 1}")
                    runs[label] = _one(target, f"_{n}")
                done = all(r.get("status") == "completed"
                           for r in runs.values())
                payload.update(status="completed" if done else "error",
                               runs=runs,
                               ok=done and all(r.get("ok")
                                               for r in runs.values()))
                if not done:
                    payload["message"] = "; ".join(
                        f"{k}: {r.get('message')}" for k, r in runs.items()
                        if r.get("status") != "completed")
            else:
                payload.update(_one(targets[0], ""))
                if len(self._tessent_sessions().get("targets") or {}) > 1:
                    payload["run"] = targets[0].get("label", "")
            try:
                agent_bridge.respond(bridge, req.id, payload)
            except Exception:  # noqa: BLE001
                logger.exception("Could not answer the Tessent request")
            self._tessent_done.emit(payload)

        self._start_tessent_worker(_work)

    @staticmethod
    def _start_tessent_worker(fn) -> None:
        threading.Thread(target=fn, daemon=True).start()

    @staticmethod
    def _tessent_output_text(payload: dict) -> str:
        parts = [("Tessent returned OK." if payload.get("ok")
                  else "Tessent reported an error.")]
        result = (payload.get("result") or "").strip()
        if result:
            parts.append("Result:\n" + result[:_CHAT_OUTPUT_CHARS])
        transcript = (payload.get("transcript") or "").strip()
        if transcript:
            parts.append("Transcript:\n" + transcript[:_CHAT_OUTPUT_CHARS])
        if (len(result) > _CHAT_OUTPUT_CHARS
                or len(transcript) > _CHAT_OUTPUT_CHARS):
            parts.append("(shortened here; the agent received the full text)")
        if not result and not transcript:
            parts.append("(no output)")
        return "\n".join(parts)

    def _on_tessent_done(self, payload: dict) -> None:
        self._bridge_running = None
        status = payload.get("status")
        if payload.get("runs"):
            for label, run in payload["runs"].items():
                text = (self._tessent_output_text(run)
                        if run.get("status") == "completed"
                        else "Did not run: " + str(run.get("message")))
                self._append_chat("Tessent", f"[{label}] {text}")
        elif status == "completed":
            self._append_chat("Tessent", self._tessent_output_text(payload))
        else:
            self._append_chat("Tessent", "Did not run: "
                              + str(payload.get("message", status)))
        self._bridge_current = None
        self._show_next_tessent()

    def reject_tessent(self) -> None:
        req = self._bridge_current
        if req is None or self._bridge_running is not None:
            return
        bridge = getattr(self, "_bridge_current_dir", "") or self._bridge_path()
        try:
            agent_bridge.respond(bridge, req.id, {
                "status": "rejected", "script_ran": "",
                "message": "The user rejected this script; it did not run. "
                           "Do not resubmit it unchanged."})
        except Exception:  # noqa: BLE001
            logger.exception("Could not answer the Tessent request")
        self._append_chat("Tessent", "Rejected by you:\n" + req.script)
        self._bridge_current = None
        self._show_next_tessent(bridge)

    def _reject_all_tessent(self, message: str, status: str) -> None:
        bridge = getattr(self, "_bridge_current_dir", "") or self._bridge_path()
        reqs = list(self._bridge_queue)
        if self._bridge_current is not None and self._bridge_running is None:
            reqs.insert(0, self._bridge_current)
            self._bridge_current = None
        self._bridge_queue = []
        for req in reqs:
            try:
                agent_bridge.respond(bridge, req.id, {
                    "status": status, "message": message, "script_ran": ""})
            except Exception:  # noqa: BLE001
                pass
        if hasattr(self, "tessent_box"):
            self._show_next_tessent(bridge)

    def _reset_tessent_bridge(self) -> None:
        self._bridge_seen = set()
        self._bridge_queue = []
        self._bridge_current = None
        self._bridge_running = None
        self.tessent_box.setVisible(False)

    def _collect_findings(self) -> None:
        """Pull the structured findings recorded so far into the panel."""
        items: list = []
        sess = self._current_mcp_session()
        if sess is not None:
            try:
                items.extend(f.as_dict() for f in sess.findings())
            except Exception:  # noqa: BLE001 - never break the run on this
                pass
        sink = self._findings_sink
        if sink is not None:
            items.extend(sink.as_dicts())
        # Dedupe on content: the same finding can be seen via both routes.
        seen = set()
        unique = []
        for f in items:
            key = json.dumps({k: f.get(k) for k in
                              ("kind", "subject", "field", "agent_value")},
                             sort_keys=True, default=str)
            if key in seen:
                continue
            seen.add(key)
            unique.append(f)
        new = unique[len(self._findings):]
        self._findings = unique
        if new:
            self._append_trace(
                f"✓ {len(new)} structured finding(s) recorded by the agent "
                f"({len(unique)} total) — saved with the report.")
            for f in new:
                self._append_trace(
                    f"   [{f.get('kind')}] {f.get('subject')} "
                    f"({f.get('field')}): {f.get('agent_value') or '-'} "
                    f"[{f.get('confidence')}]"
                    + ("" if f.get("subject_verified") else
                       "  ⚠ subject not found in this report"))
        self.findings_changed.emit(list(self._findings))

    def current_findings(self) -> list:
        """Structured findings the agent recorded in this conversation."""
        return list(self._findings)

    def _collect_fix_edits(self) -> None:
        """Pull the fix-plan edits recorded so far into the panel."""
        items: list = []
        sess = self._current_mcp_session()
        if sess is not None:
            try:
                items.extend(e.as_dict() for e in sess.fix_edits())
            except Exception:  # noqa: BLE001 - never break the run on this
                pass
        sink = self._fix_edits_sink
        if sink is not None:
            items.extend(sink.as_dicts())
        seen = set()
        unique = []
        for e in items:
            key = json.dumps({k: e.get(k) for k in
                              ("action", "subclass", "target_rank", "title",
                               "note", "reason")}, sort_keys=True,
                             default=str)
            if key in seen:
                continue
            seen.add(key)
            unique.append(e)
        new = unique[len(self._fix_edits):]
        self._fix_edits = unique
        if new:
            self._append_trace(
                f"✓ {len(new)} fix-plan edit(s) recorded by the agent "
                f"({len(unique)} total) — see Triage > Fix Plan.")
            for e in new:
                target = (f" #{e.get('target_rank')}" if e.get("target_rank")
                          else "")
                self._append_trace(
                    f"   [{e.get('action')}{target}] {e.get('subclass')}: "
                    f"{e.get('title') or e.get('note') or e.get('reason')}")
        self.fix_plan_changed.emit(list(self._fix_edits))

    def current_fix_edits(self) -> list:
        """Fix-plan edits the agent recorded in this conversation."""
        return list(self._fix_edits)

    def _collect_agent_output(self) -> None:
        self._collect_findings()
        self._collect_fix_edits()
        self._collect_tool_evidence()

    def _collect_tool_evidence(self) -> None:
        """Hand a newly collected live measurement to the main window."""
        sess = self._current_mcp_session()
        work = getattr(sess, "work_dir", "") if sess is not None else ""
        if not work:
            return
        baseline = self._read_new_evidence(
            os.path.join(work, agent_bridge.BASELINE_EVIDENCE_FILE),
            "_baseline_evidence_stamp")
        if baseline is not None:
            self._append_trace(
                "✓ Tessent measurement of run A (baseline) collected — kept "
                "with the comparison; run B's report is unchanged.")
            self.baseline_evidence_collected.emit(baseline)
        data = self._read_new_evidence(
            os.path.join(work, agent_bridge.LIVE_EVIDENCE_FILE),
            "_live_evidence_stamp")
        if data is None:
            return
        n = len(data.get("analyses") or [])
        self._append_trace(
            f"✓ Tessent measurement collected ({n} analyze_fault sample(s)"
            f"{', report_statistics' if data.get('statistics') else ''}) — "
            "folded into the report (Summary, Triage).")
        self.tool_evidence_collected.emit(data)

    def _read_new_evidence(self, path: str, stamp_attr: str) -> Optional[dict]:
        """The JSON at *path* if it changed since the last read, else None."""
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            return None
        if stamp == getattr(self, stamp_attr, None):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        setattr(self, stamp_attr, stamp)
        return data if isinstance(data, dict) else None

    # -- stopping a turn -----------------------------------------------------

    def _set_stop_enabled(self, enabled: bool) -> None:
        self.stop_btn.setEnabled(enabled)
        self.chat_stop_btn.setEnabled(enabled)

    def on_stop(self) -> None:
        """Stop the turn in progress; the conversation is kept."""
        worker = self._worker or self._chat_worker
        if worker is None:
            self.status_label.setText("Nothing is running.")
            return
        self._set_stop_enabled(False)
        self._busy_message = "Stopping"
        self._reject_all_tessent("The user stopped the turn.", "cancelled")
        try:
            worker.cancel()
        except Exception:  # noqa: BLE001 - a stop must never raise into Qt
            logger.exception("Cancel failed")

    def _on_cancelled(self, partial: str) -> None:
        """The first-answer turn was stopped by the user."""
        elapsed = self._stop_busy()
        agent = self._live_agent
        # A stopped first run still keeps its hand-off session when the
        # server config was written: follow-ups can use the tools even though
        # the answer is partial.
        if agent is not None and getattr(agent, "mcp_session", None) is not None:
            self._mcp_session = agent.mcp_session
        self._live_agent = None
        self._collect_agent_output()
        text = (partial or getattr(self, "_stream_buf", "") or "").strip()
        marker = ("\n\n---\n**Stopped by user** — the answer above is "
                  "PARTIAL and was not checked or corrected."
                  if text else "*(Stopped by user before any output.)*")
        self._set_response((text + marker) if text else marker)
        self.status_label.setText(
            f"Stopped by user after {self._format_elapsed(elapsed)} — "
            "partial answer kept; the conversation is still open.")
        self.run_btn.setEnabled(True)
        self._set_stop_enabled(False)
        self._chat_view_reset()
        if text:
            self._append_chat("Agent", text + "\n\n(stopped by user)")
            if self._chat_backend != "cli":
                self._chat_messages.append({"role": "assistant",
                                            "content": text})
        self._set_chat_enabled(True)

    def _on_chat_cancelled(self, partial: str) -> None:
        """A follow-up reply was stopped by the user."""
        elapsed = self._stop_busy()
        self._adopt_chat_mcp_session()
        self._pending_session = None
        self._compacting = False
        self._collect_agent_output()
        text = (partial or getattr(self, "_chat_stream_buf", "") or "").strip()
        self._chat_turns.append(
            ("Agent", (text + "\n\n(stopped by user)") if text
             else "(stopped by user before any reply)"))
        if self._chat_backend != "cli" and text:
            self._chat_messages.append({"role": "assistant", "content": text})
        self._rebuild_chat_view()
        self._set_chat_enabled(True)
        self._set_stop_enabled(False)
        self.status_label.setText(
            f"Reply stopped after {self._format_elapsed(elapsed)} — "
            "the conversation is still open.")
        self.chat_input.setFocus()

    def _close_mcp_session(self) -> None:
        sess = self._mcp_session
        self._mcp_session = None
        if sess is not None:
            try:
                sess.close()
            except Exception:  # noqa: BLE001 - cleanup is best-effort
                pass

    def _append_trace(self, line: str) -> None:
        self.trace_view.appendPlainText(line)

    def _audit_answer(self, text: str) -> str:
        """Return *text* with a guardrail notice appended when it earns one.

        The model is the component most likely to shorten a hierarchy path or
        predict a coverage number, and both read as authoritative. Flagging
        them next to the answer keeps the reader from acting on either.
        """
        if not text or self._report is None:
            return text
        try:
            from ..analysis.guardrails import (
                PathRegistry,
                check_text,
                issues_as_warnings,
            )
            registry = PathRegistry.from_report(self._report)
            issues = check_text(text, registry, "agent answer")
        except Exception:  # noqa: BLE001 - auditing must never break the run
            return text
        if not issues:
            return text

        notice = ["", "---", "**Guardrail check on the answer above:**", ""]
        notice.extend(f"- {line}" for line in issues_as_warnings(issues))
        return text + "\n" + "\n".join(notice)

    def _on_finished(self, text: str) -> None:
        elapsed = self._stop_busy()
        # Keep the hand-off session the run created so follow-ups can use it.
        agent = self._live_agent
        if agent is not None and getattr(agent, "mcp_session", None) is not None:
            self._mcp_session = agent.mcp_session
        self._live_agent = None
        self._collect_agent_output()
        final = text or getattr(self, "_stream_buf", "")
        self._ctx_add(len(final))
        final = self._audit_answer(final)
        self._set_response(final)
        self._record_run(final, elapsed)
        tools_note = ""
        if self._chat_backend == "cli" and self._chat_agentic:
            tools_note = (" Follow-ups keep the investigation tools."
                          if self._mcp_session is not None and
                          self._mcp_session.alive else
                          " Follow-ups have NO tools (no MCP session).")
        self.status_label.setText(
            f"Agent response received in {self._format_elapsed(elapsed)} — "
            "click a fault to focus it, or Verify." + tools_note)
        self.run_btn.setEnabled(True)
        self._set_stop_enabled(False)
        if self._chat_backend == "cli" and self.selected_free_model() is None:
            self._auth_state = "ok"
            self.refresh_readiness()
        # The backend works now; give its settings' space to the answer.
        if not self._connection_collapsed:
            self.set_connection_collapsed(True)
        self.run_completed.emit()
        # Seed the follow-up conversation with this diagnosis.
        self._chat_view_reset()
        self._chat_stub = True
        self._rebuild_chat_view()
        if self._chat_backend != "cli":
            # HTTP backend: keep a running messages list for follow-ups.
            self._chat_messages.append({"role": "assistant", "content": text})
        self._set_chat_enabled(True)
        self.chat_input.setFocus()

    def _on_failed(self, message: str) -> None:
        elapsed = self._stop_busy()
        self._live_agent = None
        self._set_response(f"[ERROR] {message}")
        self.run_btn.setEnabled(True)
        self._set_stop_enabled(False)
        if self._note_cthai_failure(message):
            pass
        elif is_cli_auth_error(message):
            self._auth_state = "fail"
            self.refresh_readiness()
            self.status_label.setText(
                "Copilot CLI is not authenticated — opening the Authentication "
                "tab so you can sign in.")
            self.auth_status_label.setText(
                "The last run failed because the Copilot CLI is not "
                "authenticated. Paste a GitHub token (Option A) or use device "
                "sign-in (Option B), then re-run.")
            self.auth_log.appendPlainText("[auth needed] " + message.strip())
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
        else:
            self.status_label.setText(
                f"Agent call failed after {self._format_elapsed(elapsed)} — "
                "see response panel.")

    def _cleanup(self) -> None:
        self._thread = None
        self._worker = None

    def is_busy(self) -> bool:
        """True while an agent run or a chat turn is in flight."""
        for thread in (self._thread, self._chat_thread):
            try:
                if thread is not None and thread.isRunning():
                    return True
            except RuntimeError:
                pass
        return False

    def shutdown(self, timeout_ms: int = 5000) -> None:
        """Stop background workers and wait for them. Safe to call repeatedly.

        The panel starts a Copilot CLI model-list fetch as soon as it is
        constructed, and a run or a chat turn each start a worker thread. A
        QThread still running when its wrapper is destroyed is fatal to Qt --
        it aborts the process -- so they are drained explicitly rather than
        left to interpreter shutdown.
        """
        self._busy_timer.stop()
        self._reject_all_tessent("The GUI is closing.", "cancelled")
        # A token pasted without Enter/focus change was never committed.
        try:
            self._persist_token(announce=False)
        except Exception:  # noqa: BLE001 - closing must never fail
            logger.exception("Could not save the GitHub token on close")
        # Stop a turn in flight first, so the wait below is short.
        for worker in (self._worker, self._chat_worker):
            if worker is not None:
                try:
                    worker.cancel()
                except Exception:  # noqa: BLE001
                    pass
        for attr in ("_model_thread", "_thread", "_chat_thread"):
            thread = getattr(self, attr, None)
            if thread is None:
                continue
            try:
                if thread.isRunning():
                    thread.quit()
                    thread.wait(timeout_ms)
            except RuntimeError:  # already destroyed by Qt
                pass
        self._close_mcp_session()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self.shutdown()
        super().closeEvent(event)

    # -- follow-up chat ------------------------------------------------------

    def _begin_session(self, config: AgentConfig, agentic: bool) -> None:
        """Start a fresh conversation context for a new agent run."""
        from ..analysis.findings import FindingsSink
        from ..analysis.fix_plan_edits import FixEditsSink

        self._close_mcp_session()
        self._findings_sink = FindingsSink()
        self._fix_edits_sink = FixEditsSink()
        self._reset_tessent_bridge()
        self._findings = []
        self._fix_edits = []
        self._tool_log_offset = 0
        self._tool_log_calls = 0
        self._chat_agentic = agentic
        self._chat_ctx = None
        self._session_id = str(uuid.uuid4())
        self._chat_seed = None
        self._pending_session = None
        self._compacting = False
        self._chat_backend = config.backend
        self.chat_view.clear()
        self._chat_turns = []
        self._chat_stub = False
        self._set_chat_enabled(False)
        system = AGENTIC_SYSTEM_PROMPT if agentic else SYSTEM_PROMPT
        payload = build_user_payload(self._report, config.max_faults,
                                     agentic=agentic)
        self._ctx_reset(len(system) + len(payload))
        if config.backend == "cli":
            self._chat_messages = []
        else:
            self._chat_messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": payload},
            ]

    def _set_chat_enabled(self, enabled: bool) -> None:
        self.chat_input.setEnabled(enabled)
        self.chat_send_btn.setEnabled(enabled)
        self.chat_input.setPlaceholderText(
            "Ask a follow-up question…  (/compact shrinks the conversation)"
            if enabled
            else "Run the agent first, then ask a follow-up question…")
        if hasattr(self, "compact_btn"):
            self.compact_btn.setEnabled(enabled and self._has_conversation())

    def _chat_view_reset(self) -> None:
        self.chat_view.clear()

    def _render_turn(self, role: str, text: str) -> None:
        """Render one chat turn into the view (no bookkeeping)."""
        colour = {"You": "#0a7", "Agent": "#036", "Error": "#c0392b",
                  "Tessent": "#8e44ad", "Summary": "#555"}.get(role, "#555")
        label = f'<b style="color:{colour};">{html.escape(role)}:</b>'
        if (role in ("Agent", "Summary")
                and not answer_format.is_single_paragraph(text)):
            # A structured reply (lists, tables, evidence) keeps its layout.
            self._append_html(self.chat_view,
                              f'<p dir="ltr" style="{_LTR_STYLE}">{label}</p>')
            self._append_html(
                self.chat_view,
                f'<div dir="ltr" style="{_LTR_STYLE}">'
                f'{answer_format.markdown_to_html(text, self._linkify)}</div>')
            return
        if role in ("Agent", "Summary"):
            body = answer_format.inline_lines(text, self._linkify)
        elif role == "Tessent":
            body = ('<span style="font-family:monospace;">'
                    + html.escape((text or "").strip()).replace("\n", "<br>")
                    + "</span>")
        else:
            body = html.escape((text or "").strip()).replace("\n", "<br>")
        block = (f'<p dir="ltr" style="{_LTR_STYLE}">{label} {body}</p>')
        self._append_html(self.chat_view, block)

    def _append_chat(self, role: str, text: str) -> None:
        self._chat_turns.append((role, (text or "").strip()))
        self._render_turn(role, text)

    def _rebuild_chat_view(self) -> None:
        self.chat_view.clear()
        if self._chat_stub:
            self._append_html(
                self.chat_view,
                f'<p dir="ltr" style="{_LTR_STYLE}color:#777;"><i>The '
                "diagnosis is in the Agent Response pane above. Ask a "
                "follow-up question below.</i></p>")
        for role, text in self._chat_turns:
            self._render_turn(role, text)

    # -- grounded evidence (clickable faults) --------------------------------

    def _known_fault_objects(self) -> list:
        r = self._report
        if r is None:
            return []
        out = []
        for fr in getattr(r, "fault_results", []) or []:
            fo = getattr(getattr(fr, "fault", None), "fault_object", "")
            if fo:
                out.append(fo)
        return out

    def _to_html(self, text: str) -> str:
        """HTML-escape *text* and turn known fault ids into clickable links."""
        return self._linkify(html.escape(text or "")).replace("\n", "<br>")

    def _linkify(self, esc: str) -> str:
        """Add fault links to already HTML-escaped text."""
        faults = self._known_fault_objects()
        if faults:
            esc_map = {html.escape(fo): fo for fo in faults}
            keys = sorted(esc_map, key=len, reverse=True)
            pattern = re.compile("|".join(re.escape(k) for k in keys))

            def _repl(m: "re.Match") -> str:
                e = m.group(0)
                fo = esc_map.get(e, e)
                href = "fault:" + quote(fo, safe="")
                return (f'<a href="{href}" style="color:#0055aa;">{e}</a>')

            esc = pattern.sub(_repl, esc)
        return esc

    def _append_html(self, browser: QTextBrowser, html_str: str) -> None:
        # append() starts a new paragraph; insertHtml would merge the fragment
        # into the block that is already at the cursor, running consecutive
        # turns together on one line.
        theme.apply_document_css(browser)
        browser.append(theme.adapt(html_str))
        browser.moveCursor(QTextCursor.End)

    def _set_response(self, text: str) -> None:
        self._last_response = text
        self._answer = answer_format.parse_answer(text)
        self._answer_expanded = answer_format.default_expanded(self._answer)
        self._answer_raw = False
        if self._viewing_run and self._runs:
            self._viewing_run = 0
            self.runs_combo.blockSignals(True)
            self.runs_combo.setCurrentIndex(0)
            self.runs_combo.blockSignals(False)
        self._render_response()

    def _render_response(self, keep_scroll: bool = False) -> None:
        text = self._last_response
        answer = self._answer
        structured = answer is not None and answer.structured
        link = 'style="text-decoration:none;color:#036;"'
        if self._answer_raw:
            tools = f'<a href="view:formatted" {link}>Show formatted view</a>'
            body = (f'<div style="font-family:monospace;white-space:pre-wrap;">'
                    f'{self._to_html(text)}</div>')
        elif structured:
            tools = (f'<a href="toggle:__all__" {link}>Expand all</a> &middot; '
                     f'<a href="toggle:__none__" {link}>Collapse all</a> '
                     f'&middot; <a href="view:raw" {link}>Show plain text</a>')
            body = answer_format.render_answer_html(
                answer, self._answer_expanded, self._linkify)
        else:
            tools = f'<a href="view:raw" {link}>Show plain text</a>'
            body = answer_format.markdown_to_html(text, self._linkify)
        toolbar = (f'<p align="right" style="font-size:small;">{tools}</p>'
                   if (text or "").strip() else "")
        bar = self.response_view.verticalScrollBar()
        pos = bar.value()
        theme.set_html(
            self.response_view,
            f'<div dir="ltr" style="text-align:left;direction:ltr;">'
            f'{toolbar}{body}</div>')
        if keep_scroll:
            bar.setValue(pos)

    def _on_anchor_clicked(self, url) -> None:
        s = url.toString()
        if s.startswith("fault:"):
            self.fault_referenced.emit(unquote(s[len("fault:"):]))
        elif s.startswith("toggle:") and self._answer is not None:
            key = s[len("toggle:"):]
            if key == "__all__":
                self._answer_expanded = answer_format.all_keys(self._answer)
            elif key == "__none__":
                self._answer_expanded = {"notes"}
            else:
                self._answer_expanded ^= {key}
            self._render_response(keep_scroll=True)
        elif s.startswith("goto:") and self._answer is not None:
            key = s[len("goto:"):]
            self._answer_expanded.add(key)
            self._render_response(keep_scroll=True)
            self.response_view.scrollToAnchor(f"sec-{key}")
        elif s.startswith("view:"):
            self._answer_raw = s == "view:raw"
            self._render_response()

    # -- right-click a path in the agent's text -> Tessent Visualizer --------

    #: Menu rows offered when the cursor is on prose rather than on a path.
    MAX_MENU_PATHS = 8

    _UNKNOWN_PATH_TIP = (
        "Not found in the analysed design (netlist, fault list, constraints), "
        "so the tool could not resolve it. 'Copy path' is still available.")

    def _known_paths(self):
        """The registry of paths the analysed design can vouch for (cached)."""
        if self._path_registry is None and self._report is not None:
            try:
                from ..analysis.guardrails import PathRegistry
                self._path_registry = PathRegistry.from_report(self._report)
            except Exception:  # noqa: BLE001 - a menu must never break the run
                logger.debug("path registry unavailable", exc_info=True)
        return self._path_registry

    def _is_known_path(self, obj: str) -> bool:
        registry = self._known_paths()
        return bool(registry is not None and registry.is_known(obj))

    def _text_menu_model(self, block_text: str, pos_in_block: int,
                         anchor_href: str = "") -> Tuple[str, List[Tuple[str, bool, str]]]:
        """Decide what a right-click on the agent's text offers.

        Returns ``(primary, rows)`` where *primary* is the object under the
        cursor ("" when the cursor is on prose) and each row is
        ``(label, enabled, action_id)`` with action ids ``show:<obj>`` and
        ``copy:<obj>``.  An object the analysed design does not contain keeps
        its row but disabled -- the same honesty rule the triage tree applies
        to derived prefixes.
        """
        from ..analysis.guardrails import find_paths

        objects: List[str] = []
        primary = ""
        if anchor_href.startswith("fault:"):
            primary = unquote(anchor_href[len("fault:"):])
        else:
            for token, start, end in find_paths(block_text or ""):
                if start <= pos_in_block <= end:
                    primary = token
                    break
        if primary:
            objects = [primary]
        else:
            objects = [t for t, _s, _e in find_paths(block_text or "")]
            objects = objects[: self.MAX_MENU_PATHS]

        rows: List[Tuple[str, bool, str]] = []
        for obj in objects:
            rows.append((f"Open {obj} in Tessent Visualizer",
                         self._is_known_path(obj), f"show:{obj}"))
        for obj in objects:
            rows.append((f"Copy path {obj}" if len(objects) > 1 else "Copy path",
                         True, f"copy:{obj}"))
        return primary, rows

    def _run_text_menu_action(self, action_id: str) -> None:
        if action_id.startswith("show:"):
            self.signal_inspect_requested.emit(action_id[len("show:"):])
        elif action_id.startswith("copy:"):
            QApplication.clipboard().setText(action_id[len("copy:"):])
            self.status_label.setText("Path copied to clipboard.")

    def _on_text_context_menu(self, view: QTextBrowser, pos) -> None:
        cursor = view.cursorForPosition(pos)
        block_text = cursor.block().text()
        _primary, rows = self._text_menu_model(
            block_text, cursor.positionInBlock(), view.anchorAt(pos))
        # Parent to the view so the menu follows it into a popped-out window.
        menu = view.createStandardContextMenu(pos)
        mapping = {}
        if rows:
            menu.setToolTipsVisible(True)
            existing = menu.actions()
            anchor = menu.insertSeparator(existing[0]) if existing else None
            for label, enabled, action_id in rows:
                act = QAction(label, menu)
                act.setEnabled(enabled)
                if not enabled:
                    act.setToolTip(self._UNKNOWN_PATH_TIP)
                if anchor is not None:
                    menu.insertAction(anchor, act)
                else:
                    menu.addAction(act)
                mapping[act] = action_id
        chosen = menu.exec(view.viewport().mapToGlobal(pos))
        if chosen in mapping:
            self._run_text_menu_action(mapping[chosen])

    # -- saving the conversation --------------------------------------------

    def _design_label(self) -> str:
        r = self._report
        if r is None:
            return ""
        sources = getattr(r, "sources", None) or {}
        design = sources.get("design") or ""
        netlist = sources.get("netlist") or ""
        if not design and netlist:
            design = os.path.basename(netlist)
        return str(design or netlist or "")

    def chat_transcript(self) -> str:
        """The whole conversation as Markdown; "" when there is nothing yet."""
        diagnosis = (self._last_response or "").strip()
        turns = [(r, t) for r, t in self._chat_turns if (t or "").strip()]
        if not diagnosis and not turns:
            return ""
        backend = self._chat_backend or self._current_backend()
        if backend == "cli":
            model = self._model_display()
        else:
            model = self.model_edit.text().strip() or "(unset)"
        lines = [
            "# Agent Smith — conversation",
            "",
            f"- Saved: {datetime.now().isoformat(timespec='seconds')}",
        ]
        design = self._design_label()
        if design:
            lines.append(f"- Design: {design}")
        lines.append(f"- Backend: {backend}, model: {model}, "
                     f"agentic tools: {'yes' if self._chat_agentic else 'no'}")
        lines += ["", "## Initial diagnosis", "",
                  diagnosis or "(the agent has not been run yet)", ""]
        lines += ["## Follow-up conversation", ""]
        if not turns:
            lines += ["(no follow-up questions were asked)", ""]
        for role, text in turns:
            lines += [f"### {role}", "", text.strip(), ""]
        return "\n".join(lines)

    def on_save_chat(self) -> None:
        self._save(self.chat_transcript(), "atpg_agent_chat.md")

    def ask_about_fault(self, fault_object: str) -> None:
        """Pre-fill a follow-up question about *fault_object* (from the table)."""
        self.tabs.setCurrentIndex(0)
        if self._chat_agentic:
            question = (f"Explain why coverage is lost for fault "
                        f"'{fault_object}'. Use why_blocked and "
                        "get_fault_detail and cite the structural evidence.")
        else:
            question = (f"Explain why coverage is lost for fault "
                        f"'{fault_object}', citing only the structural "
                        "evidence already in the analysis.")
        self.chat_input.setText(question)
        if self.chat_input.isEnabled():
            self.chat_input.setFocus()
            self.status_label.setText(
                "Question ready — press Enter/Send to ask about this fault.")
        else:
            self.status_label.setText(
                "Run the agent once to start a chat; this question is ready to "
                "send afterwards.")

    def on_suggest_fixes(self) -> None:
        """Run the deterministic test-point suggester and show ranked fixes."""
        if self._report is None:
            self.status_label.setText("Run or load an analysis first.")
            return
        ctx = self._build_context()
        if ctx is None:
            self.status_label.setText("No analysis context available.")
            return
        data = investigate.run_tool(
            "suggest_test_points", {},
            fault_results=ctx.fault_results, constraints=ctx.constraints,
            netlist=ctx.netlist, adjacency=getattr(ctx, "adjacency", None))
        suggestions = data.get("suggestions", [])
        lines = [f"# Suggested Test Points / DFT Fixes "
                 f"({data.get('total', 0)} total, showing {len(suggestions)})",
                 ""]
        for i, s in enumerate(suggestions, 1):
            lines.append(
                f"{i}. [{s['kind']}] {s['fault_object']} "
                f"(score {s['score']}, fan_in={s['fan_in']}, "
                f"fan_out={s['fan_out']})")
            lines.append(f"   Action: {s['suggested_action']}")
            lines.append(f"   Why:    {s['rationale']}")
            lines.append("")
        if not suggestions:
            lines.append("No coverage-loss faults to suggest fixes for.")
        self._set_response("\n".join(lines))
        self.status_label.setText(
            f"{data.get('total', 0)} deterministic test-point suggestion(s) — "
            "no LLM used. Fault ids are clickable.")

    def on_verify(self) -> None:
        """Cross-check the agent answer against the deterministic report."""
        text = getattr(self, "_last_response", "") or ""
        if not text.strip():
            self.status_label.setText("Nothing to verify — run the agent first.")
            return
        lookup = {}
        for fr in (getattr(self._report, "fault_results", []) or []):
            lookup[fr.fault.fault_object] = fr

        # Tokens that look like hierarchical fault paths (contain a '/').
        tokens = set(re.findall(r"[A-Za-z_][\w.$:\[\]-]*(?:/[\w.$:\[\]-]+)+",
                                text))
        grounded = sorted(t for t in tokens if t in lookup)
        ungrounded = sorted(t for t in tokens if t not in lookup)
        self._set_details_visible(True)

        lines = ["=== VERIFICATION (deterministic ground-truth) ===",
                 f"Fault-path references in answer: {len(tokens)}",
                 f"  ✓ exact matches in report: {len(grounded)}",
                 f"  ⚠ NOT in report (possible hallucination): "
                 f"{len(ungrounded)}", ""]
        for t in grounded:
            fr = lookup[t]
            lines.append(
                f"  ✓ {t}: class={fr.fault.fault_class.value} "
                f"root_cause={fr.root_cause.value} "
                f"ctrl={'Y' if fr.controllability_issue else 'N'} "
                f"obsv={'Y' if fr.observability_issue else 'N'}")
        for t in ungrounded:
            lines.append(f"  ⚠ {t}: not found in the report's faults")
        self.trace_view.appendPlainText("\n".join(lines))
        if ungrounded:
            self.status_label.setText(
                f"Verify: {len(grounded)} grounded, {len(ungrounded)} NOT in "
                "report — review flagged references in the trace pane.")
        else:
            self.status_label.setText(
                f"Verify: all {len(grounded)} referenced fault(s) exist in the "
                "report.")

    def on_clear_chat(self) -> None:
        self.chat_view.clear()
        self.status_label.setText("Chat transcript cleared (session kept).")

    def on_send_chat(self) -> None:
        msg = self.chat_input.text().strip()
        if not msg:
            return
        if msg.lower() == "/compact":
            self.chat_input.clear()
            self.compact_chat()
            return
        if self._chat_thread is not None:
            self.status_label.setText("Agent is still replying — please wait.")
            return
        if (self._chat_backend == "cli" and not self._session_id
                and not self._chat_seed):
            self.status_label.setText(
                "Run the agent first to start a conversation.")
            return

        config = self.current_config()
        if not config.configured:
            self.status_label.setText(
                "Backend is not configured — cannot chat.")
            return

        self.chat_input.clear()
        self._append_chat("You", msg)
        self._start_chat_turn(config, msg)

    def _start_chat_turn(self, config: AgentConfig, msg: str,
                         compact: bool = False) -> None:
        # A follow-up turn re-attaches the same tools the first answer had:
        # the on-disk MCP session (CLI) or the in-process tool loop (HTTP).
        tools_ctx = self._chat_ctx if self._chat_agentic else None
        tools_mgr = (self._skill_manager
                     if (self._chat_agentic and self._chat_backend != "cli"
                         and tools_ctx is not None and not compact)
                     else None)

        history = None
        if self._chat_backend != "cli":
            self._chat_messages.append({"role": "user", "content": msg})
            # The tool loop extends the history in place with the evidence
            # it gathered, so hand it the real list rather than a copy.
            history = (self._chat_messages if tools_mgr is not None
                       else list(self._chat_messages))

        seed = None
        session_id = self._session_id
        if self._chat_backend == "cli" and self._chat_seed:
            seed = self._chat_seed
            session_id = self._pending_session = str(uuid.uuid4())
        self._ctx_add(len(msg) if compact else len(follow_up_message(msg)))

        self._set_chat_enabled(False)
        self._start_busy("Compacting the conversation" if compact
                         else "Agent is replying", chat=True)
        self._chat_stream_buf = ""
        # Live streaming cue appended below the You turn; replaced on finish.
        self._append_html(
            self.chat_view,
            f'<p dir="ltr" style="{_LTR_STYLE}">'
            '<b style="color:#036;">Agent:</b> </p>')

        agent = DebugAgent(config, mcp_session=self._mcp_session)
        self._chat_thread = QThread()
        self._chat_worker = _ChatWorker(
            agent, msg, session_id, history,
            report=self._report, skill_manager=tools_mgr,
            ctx=tools_ctx if (tools_mgr is not None or seed) else None,
            seed=seed, wrap=not compact, check=not compact)
        self._chat_worker.moveToThread(self._chat_thread)
        self._chat_thread.started.connect(self._chat_worker.run)
        self._chat_worker.token.connect(self._on_chat_token)
        self._chat_worker.trace.connect(self._append_trace)
        self._chat_worker.finished.connect(self._on_chat_finished)
        self._chat_worker.failed.connect(self._on_chat_failed)
        self._chat_worker.cancelled.connect(self._on_chat_cancelled)
        self._chat_worker.finished.connect(self._chat_thread.quit)
        self._chat_worker.failed.connect(self._chat_thread.quit)
        self._chat_worker.cancelled.connect(self._chat_thread.quit)
        self._chat_thread.finished.connect(self._chat_cleanup)
        self._set_stop_enabled(True)
        self._chat_thread.start()

    def _on_chat_token(self, chunk: str) -> None:
        self._mark_activity()
        self._chat_stream_buf += chunk
        self.chat_view.moveCursor(QTextCursor.End)
        self.chat_view.insertPlainText(chunk)
        self.chat_view.moveCursor(QTextCursor.End)

    def _on_chat_finished(self, text: str) -> None:
        elapsed = self._stop_busy()
        self._collect_agent_output()
        final = text or getattr(self, "_chat_stream_buf", "")
        self._adopt_chat_mcp_session()
        if self._pending_session:
            self._session_id = self._pending_session
            self._pending_session = None
            self._chat_seed = None
        self._ctx_add(len(final))
        if self._compacting:
            self._finish_compact(final, elapsed)
            return
        # Follow-up answers get the same guardrail check as the first one.
        # They are in fact the likelier place for an unmeasured claim, since
        # "so how much would that recover?" is a natural follow-up question.
        final = self._audit_answer(final)
        self._chat_turns.append(("Agent", (final or "").strip()))
        if self._chat_backend != "cli":
            self._chat_messages.append({"role": "assistant", "content": final})
        # Rebuild so the streamed plain text becomes linkified transcript.
        self._rebuild_chat_view()
        self._set_chat_enabled(True)
        self._set_stop_enabled(False)
        self.status_label.setText(
            f"Reply received in {self._format_elapsed(elapsed)} — continue the "
            "conversation or re-run.")
        self.chat_input.setFocus()

    def _on_chat_failed(self, message: str) -> None:
        self._stop_busy()
        self._adopt_chat_mcp_session()
        self._pending_session = None
        self._compacting = False
        self._chat_turns.append(("Error", (message or "").strip()))
        self._rebuild_chat_view()
        self._set_chat_enabled(True)
        self._set_stop_enabled(False)
        if self._note_cthai_failure(message):
            pass
        elif is_cli_auth_error(message):
            self.status_label.setText(
                "Copilot CLI is not authenticated — see the Authentication tab.")
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
        else:
            self.status_label.setText("Chat failed — see the chat log.")

    def _chat_cleanup(self) -> None:
        self._chat_thread = None
        self._chat_worker = None

    # -- carrying a conversation into a new session; context meter -----------

    def _chat_tools_live(self) -> bool:
        if not self._chat_agentic:
            return False
        if self._current_backend() == "cli":
            sess = self._mcp_session
            return sess is not None and sess.alive
        return self._chat_ctx is not None

    def _adopt_chat_mcp_session(self) -> None:
        """Keep the tool server a seeded follow-up opened for later turns."""
        worker = self._chat_worker
        sess = getattr(getattr(worker, "_agent", None), "mcp_session", None)
        if sess is not None and sess is not self._mcp_session:
            self._close_mcp_session()
            self._mcp_session = sess

    def _want_chat_tools(self) -> bool:
        """Tools for a carried-over conversation follow the agent mode."""
        if self.mode_combo.currentData() != "agentic":
            return False
        if self._current_backend() == "cli":
            return self.cli_mcp_check.isChecked()
        return self._skill_manager is not None

    def _seed_from_transcript(self, diagnosis: str, turns: list) -> None:
        """Let the next message continue *turns* in a fresh agent session."""
        summary = ""
        for i in range(len(turns) - 1, -1, -1):
            if turns[i][0] == "Summary":
                summary, turns = turns[i][1], turns[i + 1:]
                break
        self._seed_conversation(diagnosis, turns, summary)

    def _seed_conversation(self, diagnosis: str = "", turns=(),
                           summary: str = "") -> None:
        config = self.current_config()
        self._chat_agentic = self._chat_tools_live() or self._want_chat_tools()
        if self._chat_agentic and self._chat_ctx is None:
            self._chat_ctx = self._build_context()
        tools = self._chat_agentic and self._chat_ctx is not None
        system = AGENTIC_SYSTEM_PROMPT if tools else SYSTEM_PROMPT
        self._chat_backend = config.backend
        self._pending_session = None
        if config.backend == "cli":
            self._chat_seed = conversation_seed(
                self._report, config.max_faults, diagnosis, turns, summary,
                agentic=tools)
            self._session_id = None
            self._ctx_reset(len(system) + len(self._chat_seed))
            return
        self._chat_seed = None
        payload = build_user_payload(self._report, config.max_faults,
                                     agentic=tools)
        msgs = [{"role": "system", "content": system},
                {"role": "user", "content": payload}]
        if summary:
            msgs.append({"role": "assistant", "content":
                         "Summary of our conversation so far:\n\n" + summary})
        elif diagnosis:
            msgs.append({"role": "assistant", "content": diagnosis})
        for role, text in turns:
            if role == "You":
                msgs.append({"role": "user", "content": text})
            elif role == "Agent":
                msgs.append({"role": "assistant", "content": text})
            elif role == "Tessent":
                msgs.append({"role": "user", "content":
                             "Result from the live Tessent session:\n" + text})
        self._chat_messages = msgs
        self._ctx_reset(sum(len(m["content"]) for m in msgs))

    def _has_conversation(self) -> bool:
        if self._chat_backend == "cli":
            return bool(self._session_id or self._chat_seed)
        return len(self._chat_messages) > 2

    def compact_chat(self) -> None:
        """Summarise the conversation and continue from the summary."""
        if self._chat_thread is not None or self._thread is not None:
            self.status_label.setText(
                "Wait for the agent to finish before compacting.")
            return
        if self._report is None or not self._has_conversation():
            self.status_label.setText(
                "Nothing to compact yet \u2014 run the agent first.")
            return
        config = self.current_config()
        if not config.configured:
            self.status_label.setText(
                "Backend is not configured \u2014 cannot compact.")
            return
        self._compacting = True
        self._append_chat("You", "/compact")
        self._start_chat_turn(config, COMPACT_INSTRUCTION, compact=True)

    def _finish_compact(self, summary: str, elapsed: float) -> None:
        self._compacting = False
        before = self._ctx_chars // _CHARS_PER_TOKEN
        summary = (summary or "").strip()
        if not summary:
            self._chat_turns.append(
                ("Error", "Compacting returned no summary; the conversation "
                          "was left as it was."))
        else:
            self._chat_turns.append(("Summary", summary))
            self._seed_conversation(summary=summary)
        self._rebuild_chat_view()
        self._set_chat_enabled(True)
        self._set_stop_enabled(False)
        after = self._ctx_chars // _CHARS_PER_TOKEN
        self.status_label.setText(
            f"Conversation compacted in {self._format_elapsed(elapsed)}: "
            f"\u2248{_tokens_k(before)} \u2192 \u2248{_tokens_k(after)} tokens. "
            "The next question starts a fresh session from the summary."
            if summary else "Compacting failed \u2014 see the chat.")
        self.chat_input.setFocus()

    def _context_window(self) -> Tuple[int, bool]:
        free = self.selected_free_model()
        if free is not None and free.context_length:
            return free.context_length, True
        return _DEFAULT_CONTEXT_TOKENS, False

    def _ctx_reset(self, chars: int) -> None:
        self._ctx_chars = max(0, int(chars))
        self._update_context_meter()

    def _ctx_add(self, chars: int) -> None:
        self._ctx_chars += max(0, int(chars))
        self._update_context_meter()

    def _update_context_meter(self) -> None:
        bar = getattr(self, "context_bar", None)
        if bar is None:
            return
        self.context_row_widget.setVisible(self._ctx_chars > 0)
        used = self._ctx_chars // _CHARS_PER_TOKEN
        window, known = self._context_window()
        share = used / window if window else 0.0
        bar.setValue(min(100, int(round(share * 100))))
        bar.setFormat(f"\u2248 {_tokens_k(used)} of {_tokens_k(window)} tokens "
                      f"({share:.0%})" + ("" if known else " \u2014 window assumed"))
        colour = ("#2e7d32" if share < _CONTEXT_WARN else
                  "#ef6c00" if share < _CONTEXT_FULL else "#c62828")
        bar.setStyleSheet(
            f"QProgressBar::chunk {{ background-color: {colour}; }}")
        tip = ("Estimated size of the conversation the agent holds: the "
               "report evidence, every question and answer, and the tool "
               f"results it read (about {_CHARS_PER_TOKEN} characters per "
               "token). The CLI's own built-in instructions are not counted.\n")
        tip += (f"Context window of this model: {window:,} tokens."
                if known else
                f"This model does not advertise its window; "
                f"{window:,} tokens is assumed.")
        if share >= _CONTEXT_WARN:
            tip += ("\nThe conversation is getting large: answers may slow "
                    "down or lose early details. Click Compact or type "
                    "/compact.")
        bar.setToolTip(tip)
        self.compact_btn.setEnabled(self._has_conversation())

    # -- authentication (Copilot CLI) ----------------------------------------

    def _cli_exe_or_warn(self) -> Optional[str]:
        """Return a valid Copilot CLI path, or warn on the auth tab and return None."""
        exe = self.cli_path_edit.text().strip()
        if not exe or not os.path.isfile(exe):
            self.auth_status_label.setText(
                "Set a valid Copilot CLI path on the Agent Smith tab first.")
            return None
        return exe

    def on_check_auth(self) -> None:
        exe = self._cli_exe_or_warn()
        if exe is None:
            return
        self._start_auth_proc(
            [exe, "-p", "ping", "-s", "--no-color", "--allow-all-tools",
             "--log-level", "error"],
            action="check")

    #: Seconds before an automatic start-up check is given up.
    AUTO_AUTH_TIMEOUT_S = 90

    def has_github_token(self) -> bool:
        """A token is saved, pasted, or set in the environment."""
        if self.auth_token_edit.text().strip():
            return True
        return any(os.environ.get(name, "").strip() for name in
                   ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"))

    def auto_check_auth(self) -> bool:
        """Check sign-in in the background when a token is already there.

        Returns True when a check was started. Nothing happens for the HTTP
        backend, without a token, or without a usable CLI.
        """
        if (self._current_backend() != "cli" or self._auth_proc is not None
                or not self.has_github_token()):
            return False
        exe = self.cli_path_edit.text().strip()
        if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
            self.auto_auth_finished.emit(
                False, "A GitHub token is saved, but the Copilot CLI was not "
                       "found — set its path on the Agent Smith tab.")
            return False
        self._auth_auto = True
        self.on_check_auth()
        if self._auth_proc is None:
            self._auth_auto = False
            return False
        proc = self._auth_proc
        QTimer.singleShot(self.AUTO_AUTH_TIMEOUT_S * 1000,
                          lambda: self._auto_auth_timeout(proc))
        self.refresh_readiness()
        return True

    def _auto_auth_timeout(self, proc) -> None:
        if self._auth_proc is proc and self._auth_auto:
            self.auth_log.appendPlainText(
                f"[timeout] no answer after {self.AUTO_AUTH_TIMEOUT_S}s")
            proc.kill()

    def on_device_login(self) -> None:
        exe = self._cli_exe_or_warn()
        if exe is None:
            return
        self._start_auth_proc([exe, "login"], action="login")

    def on_cancel_login(self) -> None:
        if self._auth_proc is not None:
            self.auth_log.appendPlainText("[cancelled by user]")
            self._auth_proc.kill()

    def _start_auth_proc(self, args: list, action: str) -> None:
        if self._auth_proc is not None:
            self.auth_status_label.setText(
                "An authentication process is already running.")
            return
        cfg = self.current_config()
        env = QProcessEnvironment.systemEnvironment()
        if cfg.cli_home.strip():
            env.insert("COPILOT_HOME", cfg.cli_home.strip())
        # For the token check, validate the pasted token; never inject it into
        # the interactive device-login flow.
        if action != "login" and cfg.cli_token.strip():
            env.insert("COPILOT_GITHUB_TOKEN", cfg.cli_token.strip())

        self._auth_buf = []
        proc = QProcess(self)
        proc.setProcessEnvironment(env)
        proc.setProgram(args[0])
        proc.setArguments(args[1:])
        proc.readyReadStandardOutput.connect(self._on_auth_stdout)
        proc.readyReadStandardError.connect(self._on_auth_stderr)
        proc.errorOccurred.connect(
            lambda err: self.auth_log.appendPlainText(f"[process error] {err}"))
        proc.finished.connect(
            lambda code, status: self._on_auth_finished(code, action))
        self._auth_proc = proc

        self.auth_log.appendPlainText(
            "$ copilot " + " ".join(args[1:]))
        self.auth_status_label.setText(
            "Signing in — follow the one-time code and URL shown below."
            if action == "login" else "Checking authentication…")
        self.auth_login_btn.setEnabled(False)
        self.auth_check_btn.setEnabled(False)
        self.auth_cancel_btn.setEnabled(True)
        proc.start()

    def _on_auth_stdout(self) -> None:
        if self._auth_proc is None:
            return
        data = bytes(self._auth_proc.readAllStandardOutput()).decode(
            "utf-8", "replace").rstrip()
        if data:
            self._auth_buf.append(data)
            self.auth_log.appendPlainText(data)

    def _on_auth_stderr(self) -> None:
        if self._auth_proc is None:
            return
        data = bytes(self._auth_proc.readAllStandardError()).decode(
            "utf-8", "replace").rstrip()
        if data:
            self._auth_buf.append(data)
            self.auth_log.appendPlainText(data)

    def _on_auth_finished(self, code: int, action: str) -> None:
        ok = code == 0
        log_text = "\n".join(getattr(self, "_auth_buf", [])).lower()
        not_saved = ("not saved" in log_text or "keychain" in log_text
                     or "plaintext storage" in log_text)
        if action == "login" and not_saved:
            # Browser auth worked but the token could not be persisted because
            # this host has no system keychain and the GUI login is not a TTY,
            # so the plaintext-storage prompt could not be answered.
            msg = ("Login succeeded but the token could NOT be saved (no system "
                   "keychain on this host, and GUI login can't answer the "
                   "plaintext prompt). Fix: use Option A — paste a fine-grained "
                   "PAT above (no keychain needed). See the log for details.")
            self.auth_status_label.setText(msg)
            self.auth_log.appendPlainText(
                "[hint] Recommended: create a fine-grained GitHub PAT with the "
                "'Copilot Requests' permission and paste it into Option A. "
                "Alternatively run 'copilot login' in a real terminal and "
                "accept plaintext storage when prompted.")
        elif action == "login":
            msg = ("Signed in successfully — CLI runs should now work. "
                   "Go back to the Agent Smith tab and re-run."
                   if ok else
                   f"Sign-in failed (exit {code}). See the log above.")
            self.auth_status_label.setText(msg)
        else:
            msg = ("Authentication OK — the Copilot CLI is ready to use."
                   if ok else
                   f"Not authenticated (exit {code}). Paste a token (Option A) "
                   "or use device sign-in (Option B).")
            self.auth_status_label.setText(msg)
            if ok:
                # The token just proved it works: remember it so the next
                # launch starts authenticated.
                self._persist_token(announce=False)
        self.auth_log.appendPlainText(f"[done] exit={code}")
        if action == "login":
            self._auth_state = "ok" if ok and not not_saved else "fail"
        else:
            self._auth_state = "ok" if ok else "fail"
        self.refresh_readiness()
        self._auth_proc = None
        self.auth_login_btn.setEnabled(True)
        self.auth_check_btn.setEnabled(True)
        self.auth_cancel_btn.setEnabled(False)
        if self._auth_auto and action == "check":
            self._auth_auto = False
            self.refresh_readiness()
            self.auto_auth_finished.emit(
                ok, "Copilot sign-in confirmed — Agent Smith is ready to run."
                if ok else
                "Copilot sign-in failed with the saved GitHub token "
                f"(exit {code}). Open the Authentication tab to fix it.")

    def on_copy_prompt(self) -> None:
        QApplication.clipboard().setText(self.prompt_view.toPlainText())
        self.status_label.setText("Prompt copied to clipboard.")

    def on_copy_response(self) -> None:
        QApplication.clipboard().setText(self.response_view.toPlainText())
        self.status_label.setText("Response copied to clipboard.")

    def on_save_prompt(self) -> None:
        self._save(self.prompt_view.toPlainText(), "atpg_agent_prompt.txt")

    def on_save_response(self) -> None:
        self._save(self.response_view.toPlainText(), "atpg_agent_response.md")

    def _save(self, content: str, default_name: str) -> None:
        if not content.strip():
            self.status_label.setText("Nothing to save.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save", default_name)
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
        except OSError as exc:
            self.status_label.setText(f"Save failed: {exc}")
            return
        self.status_label.setText(f"Saved: {path}")
