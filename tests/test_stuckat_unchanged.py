"""Stuck-at output must not change while other fault models are added.

The golden file was written from the stuck-at code before at-speed support
existed. A failure here means a stuck-at result changed; regenerate the golden
file (``python -m tests.stuckat_snapshot``) only for an intended change.
"""

from __future__ import annotations

import json

import pytest

from tests.stuckat_snapshot import GOLDEN, snapshot_all


@pytest.fixture(scope="module")
def current():
    return snapshot_all()


@pytest.fixture(scope="module")
def golden():
    with open(GOLDEN, encoding="utf-8") as fh:
        return json.load(fh)


def test_golden_covers_every_case(golden):
    assert {"demo", "synth_a", "fault_inspect"} <= set(golden)


@pytest.mark.parametrize("key", ["system_prompt_sha",
                                 "agentic_system_prompt_sha",
                                 "fault_inspect"])
def test_shared_artefacts_unchanged(current, golden, key):
    assert current[key] == golden[key]


def _same(then, now, where):
    """*now* equals *then*; a dict may only gain new keys."""
    if isinstance(then, dict) and isinstance(now, dict):
        for key in then:
            assert key in now, f"{where}: '{key}' disappeared"
            _same(then[key], now[key], f"{where}.{key}")
        return
    assert now == then, f"{where} changed"


@pytest.mark.parametrize("case", ["demo", "synth_a"])
def test_stuck_at_analysis_unchanged(current, golden, case):
    _same(golden[case], current[case], case)
