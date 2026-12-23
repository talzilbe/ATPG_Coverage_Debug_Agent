"""Shared pytest fixtures and path helpers for the test suite."""

from __future__ import annotations

import os
import sys

import pytest

# Ensure the package on x:\ root is importable when tests run from anywhere.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

SAMPLE_DIR = os.path.join(_ROOT, "sample_data")


@pytest.fixture(autouse=True)
def _isolated_user_profile_dir(tmp_path, monkeypatch):
    """Keep a developer's imported launch profiles out of every test."""
    monkeypatch.setenv("ATPG_USER_PROFILE_DIR", str(tmp_path / "user_profiles"))
    # A developer's real fix ledger would re-rank every plan under test.
    monkeypatch.setenv("ATPG_FIX_HISTORY", str(tmp_path / "fix_history.json"))
    # Running pytest inside a project setup must not change launch scripts.
    for name in ("CTH_SESSION_ID", "CTH_ENV_INDICATOR", "CTH_SETUP_CMD", "WORKAREA"):
        monkeypatch.delenv(name, raising=False)
    # Setting a netlist would otherwise search real disks around it.
    monkeypatch.setenv("ATPG_INPUT_DISCOVERY", "0")
    # The shared Cth.ai catalogue would add the free models to every panel.
    monkeypatch.setenv("ATPG_CTHAI_CATALOG", str(tmp_path / "no_cthai.json"))
    # The site's installed Cth.ai command would send test prompts to a model.
    monkeypatch.setenv("ATPG_CTHAI_WRAPPER", "0")
    monkeypatch.delenv("CTH_AI_HOME", raising=False)
    from atpg_coverage_debug_agent.agent import cth_models
    cth_models.reset_broken()
    # Every MainWindow would otherwise ask GitHub for a newer version.
    monkeypatch.setenv("ATPG_UPDATE_CHECK", "0")
    # The test host's memory must not pop warnings in GUI tests.
    monkeypatch.setenv("ATPG_MACHINE_CHECK", "0")
    # Panels must neither read the developer's real GitHub token nor write
    # a test token into their store (shutdown() saves the field).
    from atpg_coverage_debug_agent.config import credentials
    monkeypatch.setattr(credentials, "_DEFAULT_CREDENTIALS_FILE",
                        tmp_path / "creds" / "credentials.json")
    monkeypatch.setattr(credentials, "_keyring", lambda: None)
    for name in (credentials.HANDOFF_ENV, credentials.HANDOFF_FILE_ENV,
                 credentials.HANDOFF_API_KEY_ENV,
                 credentials.HANDOFF_API_KEY_FILE_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _instant_visualizer_ping(monkeypatch):
    """Fake control channels never answer a ping; treat them as at the prompt."""
    from atpg_coverage_debug_agent.gui import visualizer_panel
    from atpg_coverage_debug_agent.launcher.live_session import PING_READY
    monkeypatch.setattr(visualizer_panel.VisualizerPanel, "_start_ping",
                        staticmethod(lambda _s: {"done": True,
                                                 "result": PING_READY}))


@pytest.fixture
def sample_netlist_path() -> str:
    return os.path.join(SAMPLE_DIR, "sample_netlist.v")


@pytest.fixture
def sample_faults_path() -> str:
    return os.path.join(SAMPLE_DIR, "sample_faults.txt")


@pytest.fixture
def sample_constraints_path() -> str:
    return os.path.join(SAMPLE_DIR, "sample_constraints.txt")
