"""Fault-model detection: stuck-at stays the default, at-speed is recognised."""

from __future__ import annotations

import gzip
import os

import pytest

from atpg_coverage_debug_agent.analysis import fault_model as fm
from atpg_coverage_debug_agent.parser.fault_parser import (
    parse_fault_list_file_ex)

_TRANSITION_MTFI = """FaultInformation {
  version : 1;
  FaultType (Transition) {
    FaultList {
      FaultCollapsing : FALSE;
      Format : Identifier, Class, Location;
      Instance ("") {
        0, DS, "/top/u1/A";
        1, AU.PC, "/top/u1/B";
        0, AU, "/top/u2/Y";
      }
    }
  }
}
"""

_MIXED_MTFI = """FaultInformation {
  version : 1;
  FaultType (Stuck) {
    FaultList {
      Format : Identifier, Class, Location;
      Instance ("") {
        0, DS, "/top/u1/A";
        1, AU.TC, "/top/u1/B";
      }
    }
  }
  FaultType (Transition) {
    FaultList {
      Format : Identifier, Class, Location;
      Instance ("") {
        0, AU, "/top/u1/A";
        1, AU, "/top/u1/B";
        0, UO.AAB, "/top/u2/Y";
      }
    }
  }
}
"""


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def test_names_and_labels():
    assert fm.normalize_model("Transition") == fm.TRANSITION
    assert fm.normalize_model("Stuck") == fm.STUCK
    assert fm.normalize_model("atspeed") == fm.TRANSITION
    assert fm.value_label("stuck", "0") == "sa0"
    assert fm.value_label("transition", "0") == "str"
    assert fm.value_label("transition", "1", long=True) == "slow-to-fall"
    assert fm.model_title("transition") == "Transition (at-speed)"
    assert fm.model_title("") == "Stuck-at"


def test_nothing_known_means_the_default(tmp_path):
    path = _write(tmp_path / "x.faults", "0 DS /top/a\n")
    info = fm.detect_fault_model(None, path)
    assert info.model == fm.STUCK and info.source == "assumed"
    assert not info.warnings and not info.settings


def test_the_header_decides(tmp_path):
    path = _write(tmp_path / "blk.faults.mtfi", _TRANSITION_MTFI)
    parsed = parse_fault_list_file_ex(path)
    info = fm.detect_fault_model(parsed.header, path)
    assert info.model == fm.TRANSITION and info.source == "header"
    assert parsed.header.model_starts == [(0, "Transition")]
    assert [r.fault_type for r in parsed.records] == ["0", "1", "0"]


def test_the_header_beats_a_misleading_path(tmp_path):
    path = _write(tmp_path / "stuckat_edt" / "faultlist" / "b.mtfi",
                  _TRANSITION_MTFI)
    info = fm.detect_fault_model(parse_fault_list_file_ex(path).header, path)
    assert info.model == fm.TRANSITION
    assert any("file names" in w for w in info.warnings)


def _run(tmp_path, mode="atspeed_edt", fault_type="transition"):
    mode_dir = tmp_path / "WORK" / mode
    _write(mode_dir / "do" / "sage_partition.do",
           "# comment\n"
           f"set fault type {fault_type}\n"
           "set transition holdpi on\n"
           "set clock restriction domain_clock -any_interaction\n"
           "set_fault_sampling 100\n")
    _write(mode_dir / "do" / "load_flat_model.do", "set fault type stuck\n")
    return _write(mode_dir / "faultlist" / "blk.dispo_faults_orig",
                  "0 UU /top/a\n1 AU /top/b\n")


def test_a_flat_list_takes_the_model_from_the_run(tmp_path):
    path = _run(tmp_path)
    info = fm.detect_fault_model(None, path)
    assert info.model == fm.TRANSITION and info.source == "run"
    assert "sage_partition.do:2" in info.evidence
    assert "set transition holdpi on" in info.settings
    assert "set_fault_sampling 100" in info.settings


def test_secret_files_are_never_opened(tmp_path, monkeypatch):
    path = _run(tmp_path, fault_type="stuck")
    opened = []
    real_open = open

    def spy(file, *a, **k):
        opened.append(os.path.basename(str(file)))
        return real_open(file, *a, **k)

    monkeypatch.setattr("builtins.open", spy)
    fm.detect_fault_model(None, path)
    assert "sage_partition.do" in opened
    assert not set(opened) & fm.SECRET_FILES


def test_a_stuck_at_run_stays_stuck_at(tmp_path):
    path = _run(tmp_path, mode="stuckat_edt", fault_type="stuck")
    info = fm.detect_fault_model(None, path)
    assert info.model == fm.STUCK and info.source == "run"
    assert info.settings == []


def test_path_words_are_the_last_resort(tmp_path):
    path = _write(tmp_path / "blk.edt.atspeed.faults", "0 DS /a\n")
    assert fm.detect_fault_model(None, path).model == fm.TRANSITION
    path = _write(tmp_path / "blk.edt.sa.a0.faults", "0 DS /a\n")
    assert fm.detect_fault_model(None, path).model == fm.STUCK


def test_the_user_override_wins(tmp_path):
    path = _write(tmp_path / "blk.mtfi", _TRANSITION_MTFI)
    header = parse_fault_list_file_ex(path).header
    info = fm.detect_fault_model(header, path, override="stuck")
    assert info.model == fm.STUCK and info.source == "user"


def test_a_mixed_list_analyses_the_model_with_most_loss(tmp_path):
    path = _write(tmp_path / "mixed.mtfi", _MIXED_MTFI)
    parsed = parse_fault_list_file_ex(path)
    info = fm.detect_fault_model(parsed.header, path)
    assert info.analysed_name == "Transition" and info.model == fm.TRANSITION
    kept = fm.filter_to_model(parsed.records, info, parsed.header)
    assert [r.fault_class.value for r in kept] == ["AU", "AU", "UO"]
    assert "only the Transition faults" in info.warnings[0]
    info = fm.detect_fault_model(parsed.header, path, override="stuck")
    kept = fm.filter_to_model(parsed.records, info, parsed.header)
    assert [r.fault_class.value for r in kept] == ["DS", "AU"]


def test_a_single_model_list_is_never_filtered(tmp_path):
    path = _write(tmp_path / "t.mtfi", _TRANSITION_MTFI)
    parsed = parse_fault_list_file_ex(path)
    info = fm.detect_fault_model(parsed.header, path)
    assert fm.filter_to_model(parsed.records, info,
                              parsed.header) == parsed.records


def test_round_trip():
    info = fm.FaultModelInfo(model=fm.TRANSITION, source="run",
                             settings=["set_fault_sampling 100"])
    again = fm.FaultModelInfo.from_dict(info.as_dict())
    assert again == info
    assert fm.FaultModelInfo.from_dict(None).model == fm.STUCK


def test_gzipped_run_lists_are_detected(tmp_path):
    mode = tmp_path / "WORK" / "atspeed_edt"
    _write(mode / "do" / "x.do", "set_fault_type transition\n")
    target = mode / "faultlist" / "b.faults.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(target, "wt") as fh:
        fh.write("0 DS /a\n")
    assert fm.detect_fault_model(None, str(target)).model == fm.TRANSITION


@pytest.mark.parametrize("name", ["Path_delay", "IDDQ"])
def test_other_models_keep_their_name(name):
    assert fm.normalize_model(name) == name.lower()


def _launch_profile():
    from atpg_coverage_debug_agent.launcher.profiles import ToolProfile
    return ToolProfile.from_dict({"name": "p", "commands": {
        "context": "set_context patterns -scan",
        "load": [{"key": "model", "command": "read_flat_model"},
                 {"key": "faults", "command": "read_faults",
                  "switches": ["-retain"]}],
        "open": "open_visualizer",
        "fault_type": {"transition": ["set_fault_type transition"]}}})


def test_an_at_speed_launch_selects_the_fault_type(tmp_path):
    from atpg_coverage_debug_agent.launcher.visualizer import (
        VisualizerInputs, build_commands)
    model = _write(tmp_path / "m.flat", "x")
    faults = _write(tmp_path / "f.mtfi", "x")
    paths = {"model": model, "faults": faults}
    stuck = build_commands(_launch_profile(), VisualizerInputs(paths=paths))
    assert not any("set_fault_type" in c for c in stuck)
    at_speed = build_commands(_launch_profile(), VisualizerInputs(
        paths=paths, fault_model="transition"))
    idx = at_speed.index("set_fault_type transition")
    assert at_speed[idx + 1].startswith("read_faults")
    assert [c for c in at_speed if c != "set_fault_type transition"] == stuck


def test_launch_inputs_round_trip_the_model():
    from atpg_coverage_debug_agent.launcher.visualizer import VisualizerInputs
    inputs = VisualizerInputs(fault_model="transition")
    assert VisualizerInputs.from_dict(inputs.as_dict()).fault_model == \
        "transition"
    assert VisualizerInputs.from_dict({}).fault_model == ""


def test_peek_header_reads_only_the_top(tmp_path):
    path = _write(tmp_path / "t.mtfi", _TRANSITION_MTFI)
    assert fm.peek_header(path).fault_models == ["Transition"]
    gz = tmp_path / "t.mtfi.gz"
    with gzip.open(gz, "wt") as fh:
        fh.write(_MIXED_MTFI)
    assert fm.peek_header(str(gz)).fault_models == ["Stuck", "Transition"]
