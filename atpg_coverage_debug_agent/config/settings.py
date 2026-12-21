"""Application settings — JSON-backed persistent configuration.

Settings are stored in ``~/.atpg_debug_agent/settings.json`` and loaded
automatically when an :class:`AppSettings` instance is created.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG_DIR = Path.home() / ".atpg_debug_agent"
_DEFAULT_CONFIG_FILE = _DEFAULT_CONFIG_DIR / "settings.json"


@dataclass
class AppSettings:
    """All persisted application settings in one container.

    Attributes:
        last_netlist:       Last used netlist path.
        last_faults:        Last used fault-list path.
        last_constraints:   Last used constraint file path.
        last_output_dir:    Last used output directory.
        skills:             Per-skill configuration (enabled + params).
        window_geometry:    Saved window geometry bytes (base64 string).
        window_state:       Saved window state bytes (base64 string).
        filter_text:        Last filter text in the table view.
        class_filter:       Last class filter selection.
        conf_filter:        Last confidence filter selection.
    """

    last_netlist: str = ""
    last_faults: str = ""
    last_constraints: str = ""
    last_output_dir: str = ""
    #: Last used Tessent report file/folder (report_statistics, analyze_fault).
    last_tool_reports: str = ""
    skills: Dict[str, Any] = field(default_factory=dict)
    window_geometry: str = ""
    window_state: str = ""
    filter_text: str = ""
    class_filter: str = "all"
    conf_filter: str = "all"
    #: AI Debug Agent LLM connection settings (API key intentionally excluded).
    agent: Dict[str, Any] = field(default_factory=dict)
    #: Last used custom-skills directory.
    custom_skills_dir: str = ""
    #: Auto-save the JSON report to the output dir after Analyze.
    auto_save_report: bool = True
    #: The on-by-default auto-save was applied once to an older settings file.
    auto_save_default_applied: bool = True
    #: Tessent Visualizer launch form (profile, project, design paths).
    visualizer: Dict[str, Any] = field(default_factory=dict)
    #: Compare Runs tab: the A and B inputs and the rename option.
    compare_runs: Dict[str, Any] = field(default_factory=dict)
    #: Show the Logs / Skills / Custom Skills tabs (hidden for new users).
    show_advanced_tabs: bool = False
    #: Most recent Analyze input sets, newest first.
    recent_inputs: List[Dict[str, str]] = field(default_factory=list)
    #: QSplitter.saveState() per splitter key, base64.
    splitter_states: Dict[str, str] = field(default_factory=dict)
    #: The guided first-run tour has been shown (or skipped).
    tour_done: bool = False
    #: "light" or "dark".
    theme: str = "light"
    #: Points added to the application font size (View -> Zoom).
    font_delta: int = 0
    #: The Getting Started checklist was dismissed.
    getting_started_hidden: bool = False
    #: Getting Started steps ever completed (ids).
    getting_started_done: List[str] = field(default_factory=list)
    #: A new netlist refills the fault list and constraints from its run folder.
    auto_fill_inputs: bool = True
    #: The user chose "Skip this version" for this published version.
    update_skipped_version: str = ""
    #: The newest version the update notice was already shown for.
    update_notified_version: str = ""
    #: Hosts the user asked not to be warned about (low memory).
    machine_warning_skipped_hosts: List[str] = field(default_factory=list)
    #: Last "Reopen on a heavier machine" choices (method, class, host, ...).
    reopen_target: Dict[str, Any] = field(default_factory=dict)

    def remember_inputs(self, entry: Dict[str, str], limit: int = 8) -> None:
        """Put *entry* at the front of :attr:`recent_inputs`, without duplicates."""
        key = (entry.get("netlist", ""), entry.get("faults", ""),
               entry.get("constraints", ""))
        rest = [e for e in self.recent_inputs
                if (e.get("netlist", ""), e.get("faults", ""),
                    e.get("constraints", "")) != key]
        self.recent_inputs = [dict(entry)] + rest[: limit - 1]

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "AppSettings":
        """Load settings from *path* (default: ``~/.atpg_debug_agent/settings.json``).

        Returns default settings if the file does not exist or is corrupt.
        """
        config_path = path or _DEFAULT_CONFIG_FILE
        if not config_path.is_file():
            logger.debug("No settings file at %s — using defaults", config_path)
            return cls()
        try:
            with open(config_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            inst = cls()
            for key, val in data.items():
                if hasattr(inst, key):
                    setattr(inst, key, val)
            if not data.get("auto_save_default_applied"):
                inst.auto_save_report = True
                inst.auto_save_default_applied = True
            logger.debug("Settings loaded from %s", config_path)
            return inst
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not load settings from %s: %s — using defaults",
                           config_path, exc)
            return cls()

    def save(self, path: Optional[Path] = None) -> None:
        """Persist settings to *path* (default: ``~/.atpg_debug_agent/settings.json``)."""
        config_path = path or _DEFAULT_CONFIG_FILE
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with open(config_path, "w", encoding="utf-8") as fh:
                json.dump(asdict(self), fh, indent=2)
            logger.debug("Settings saved to %s", config_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not save settings to %s: %s", config_path, exc)

    def update_skills(self, skill_cfg: Dict[str, Any]) -> None:
        """Replace the skills sub-config with *skill_cfg*."""
        self.skills = dict(skill_cfg)
