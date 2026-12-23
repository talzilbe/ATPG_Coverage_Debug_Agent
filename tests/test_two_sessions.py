"""Two Tessent sessions when comparing runs, and reopening on another machine.

Covers the Visualizer session slots, the agent's run targeting
(tessent_run run=, tessent_run_both, collect evidence on run A), the Compare
tab's per-run Tessent buttons, the machine check in the main window and the
"Reopen on a heavier machine" hand-off.  Dialogs are never driven: the
decision methods they feed are monkeypatched.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from atpg_coverage_debug_agent import machine, mcp_server  # noqa: E402
from atpg_coverage_debug_agent.app import run_analysis  # noqa: E402
from atpg_coverage_debug_agent.analysis import investigate  # noqa: E402
from atpg_coverage_debug_agent.config import credentials  # noqa: E402
from atpg_coverage_debug_agent.config import settings as settings_mod  # noqa: E402
from atpg_coverage_debug_agent.gui import main_window as mw  # noqa: E402
from atpg_coverage_debug_agent.gui import reopen  # noqa: E402
from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel  # noqa: E402
from atpg_coverage_debug_agent.gui.compare_panel import ComparePanel  # noqa: E402
from atpg_coverage_debug_agent.gui.visualizer_panel import (  # noqa: E402
    MAIN_SLOT, OTHER_SLOT, VisualizerPanel, run_keys)
from atpg_coverage_debug_agent.launcher import agent_bridge as ab  # noqa: E402
from atpg_coverage_debug_agent.launcher import relocate  # noqa: E402
from atpg_coverage_debug_agent.launcher.live_session import ScriptResult  # noqa: E402
from atpg_coverage_debug_agent.launcher.visualizer import LaunchInputError  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "partitions" / "synth_a"
GB = machine.GB


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FakeSession:
    def __init__(self, reply="R"):
        self.reply = reply
        self.calls = []
        self.port = 4242

    def run_script(self, script, request_id, log_path=""):
        self.calls.append((script, request_id, log_path))
        return ScriptResult(ok=True, result=self.reply, transcript="T",
                            transcript_complete=True)

    def is_listening(self):
        return True


def _live(panel, key, label, keys=()):
    """Make slot *key* hold a live fake session."""
    slot = panel.ensure_slot(key, label)
    slot.run_keys = set(keys)
    session = FakeSession(reply=label)
    slot.state["_session"] = session
    slot.state["_session_ready"] = True
    slot.state["_bundle"] = type("B", (), {
        "agent_eval": True, "log_path": f"/tmp/{key}.log", "port_file": "",
        "directory": "", "heavy": False})()
    slot.state["_launch_form"] = {"profile": "p", "paths": {"faults": key}}
    return session


@pytest.fixture()
def vis(qapp):
    panel = VisualizerPanel()
    yield panel
    panel.stop_log_tail()
    panel._job_timer.stop()


# ---------------------------------------------------------------------------
# Visualizer session slots
# ---------------------------------------------------------------------------
def test_one_slot_until_a_second_run_asks(vis):
    assert vis.slot_keys() == [MAIN_SLOT]
    assert vis.slot_row.isHidden()
    vis.ensure_slot(OTHER_SLOT, "Run A — base")
    assert vis.slot_keys() == [MAIN_SLOT, OTHER_SLOT]
    assert not vis.slot_row.isHidden()


def test_each_slot_keeps_its_own_session_and_form(vis):
    vis.proj_edit.setText("main_proj")
    vis.ensure_slot(OTHER_SLOT, "Run A")
    vis.select_slot(OTHER_SLOT)
    # A new slot starts from the main project setup.
    assert vis.proj_edit.text() == "main_proj"
    vis.proj_edit.setText("other_proj")
    vis._session = "other-session"
    vis.select_slot(MAIN_SLOT)
    assert vis.proj_edit.text() == "main_proj"
    assert vis._session is None
    vis.select_slot(OTHER_SLOT)
    assert vis.proj_edit.text() == "other_proj"
    assert vis._session == "other-session"
    vis._session = None


def test_settings_persist_the_main_form_only(vis):
    vis.proj_edit.setText("main_proj")
    vis.ensure_slot(OTHER_SLOT, "Run A")
    vis.select_slot(OTHER_SLOT)
    vis.proj_edit.setText("other_proj")
    assert vis.export_settings()["proj"] == "main_proj"


def test_sessions_are_found_by_run(vis, tmp_path):
    _live(vis, MAIN_SLOT, "Run B", {"/runs/b"})
    _live(vis, OTHER_SLOT, "Run A", {"/runs/a"})
    assert vis.slot_for_run({"/runs/a"}) == OTHER_SLOT
    assert vis.slot_for_run({"/runs/b", "/x"}) == MAIN_SLOT
    assert vis.slot_for_run({"/runs/c"}) is None
    assert vis.live_count() == 2
    assert vis.slot_state(OTHER_SLOT) == "live"
    targets = vis.agent_targets()
    assert set(targets) == {MAIN_SLOT, OTHER_SLOT}
    assert targets[OTHER_SLOT]["label"] == "Run A"


def test_run_keys_identify_a_run_by_folder_or_fault_list(tmp_path):
    mode = tmp_path / "WORK" / "stuckat_edt"
    (mode / "do").mkdir(parents=True)
    (mode / "faultlist").mkdir()
    faults = mode / "faultlist" / "f.mtfi.gz"
    faults.write_text("x")
    from_faults = run_keys("", str(faults))
    assert os.path.realpath(str(mode)) in from_faults
    assert run_keys(str(mode)) & from_faults


def test_a_signal_goes_to_the_session_it_names(vis):
    sent = []

    class Show(FakeSession):
        def send(self, action, obj):
            sent.append((self.reply, obj))
            return ""

    for key, label in ((MAIN_SLOT, "B"), (OTHER_SLOT, "A")):
        slot = vis.ensure_slot(key, label)
        slot.state["_session"] = Show(reply=label)
    vis.signal_actions = lambda: [type("A", (), {
        "label": "show", "rendered": lambda self, o: o})()]
    assert vis.show_signal("/top/x", key=OTHER_SLOT)
    assert sent == [("A", "/top/x")]


def test_export_and_attach_carry_every_session(vis, tmp_path, qapp):
    for key in (MAIN_SLOT, OTHER_SLOT):
        folder = tmp_path / key
        folder.mkdir()
        (folder / "control.token").write_text("tok")
        slot = vis.ensure_slot(key, f"Run {key}")
        slot.run_keys = {f"/runs/{key}"}
        slot.state["_session"] = FakeSession()
        slot.state["_bundle"] = type("B", (), {
            "directory": str(folder), "port_file": str(folder / "control.port"),
            "log_path": "", "heavy": False, "agent_eval": True,
            "job_file": ""})()
    data = vis.export_live_session()
    assert data["slot"] == MAIN_SLOT and data["slots"][0]["slot"] == OTHER_SLOT
    other = VisualizerPanel()
    try:
        assert other.attach_live_session(json.loads(json.dumps(data)))
        assert other.slot_keys() == [MAIN_SLOT, OTHER_SLOT]
        assert other.slot_run_keys(OTHER_SLOT) == {f"/runs/{OTHER_SLOT}"}
        assert other.slot_state(OTHER_SLOT) == "starting"
    finally:
        other.stop_log_tail()


def test_old_single_session_exports_still_attach(vis, tmp_path):
    (tmp_path / "control.token").write_text("tok")
    data = {"directory": str(tmp_path),
            "port_file": str(tmp_path / "control.port"),
            "log_path": "", "heavy": False, "agent_eval": False}
    assert vis.attach_live_session(data)
    assert vis.slot_keys() == [MAIN_SLOT]
    assert vis.slot_state(MAIN_SLOT) == "starting"


def test_launch_forms_round_trip(vis):
    vis.proj_edit.setText("p1")
    vis.ensure_slot(OTHER_SLOT, "Run A").run_keys = {"/runs/a"}
    forms = vis.export_launch_forms()
    other = VisualizerPanel()
    try:
        other.restore_launch_forms(forms)
        assert other.slot_label(OTHER_SLOT) == "Run A"
        assert other.slot_run_keys(OTHER_SLOT) == {"/runs/a"}
    finally:
        other.stop_log_tail()


def test_low_memory_before_a_local_launch_can_switch_to_heavy(vis,
                                                              monkeypatch):
    monkeypatch.setenv(machine.CHECK_ENV, "1")
    monkeypatch.setattr(machine, "probe", lambda *a, **k: machine.MachineInfo(
        host="small", total=16 * GB, available=4 * GB))
    asked = []
    monkeypatch.setattr(vis, "_ask_memory_launch",
                        lambda msg, heavy_ok: asked.append(msg) or "cancel")
    monkeypatch.setattr(vis, "current_profile", lambda: type("P", (), {
        "is_template": False, "terminal_preference": [], "heavy_enabled":
        True, "name": "p"})())
    monkeypatch.setattr("atpg_coverage_debug_agent.gui.visualizer_panel."
                        "missing_inputs", lambda p, i: [])
    monkeypatch.setattr("atpg_coverage_debug_agent.gui.visualizer_panel."
                        "find_terminal", lambda pref: object())
    monkeypatch.setattr(vis, "refresh_health", lambda: [])
    monkeypatch.setattr(vis, "current_inputs", lambda: type("I", (), {
        "heavy": False, "run_dir": "", "paths": {}})())
    assert vis.on_launch() is False
    assert asked and "4.0 GB" in asked[0]


def _pending(panel, tmp_path, monkeypatch, results):
    """A session whose listener is up; pings answer from *results*."""
    port_file = tmp_path / "control.port"
    port_file.write_text("5555", encoding="utf-8")
    pings = iter(results)
    monkeypatch.setattr(VisualizerPanel, "_start_ping", staticmethod(
        lambda _s: next(pings)))
    panel._begin_session(type("B", (), {
        "token": "tok", "port_file": str(port_file), "heavy": False,
        "job_file": ""})())


def test_live_only_once_tessent_answers_at_its_prompt(vis, tmp_path,
                                                      monkeypatch):
    loading = {"done": False, "result": "down"}
    _pending(vis, tmp_path, monkeypatch,
             [loading, {"done": True, "result": "busy"},
              {"done": True, "result": "ready"}])
    vis._poll_session()
    assert vis.slot_state(MAIN_SLOT) == "starting"
    assert "loading the design" in vis.session_label.text()
    vis._poll_session()
    assert not vis.has_live_session() and vis.starting_count() == 1
    loading["done"], loading["result"] = True, "busy"
    vis._poll_session()
    assert not vis.has_live_session()
    vis._poll_session()
    vis._poll_session()
    assert vis.has_live_session() and vis.live_count() == 1
    assert vis.starting_count() == 0
    vis._alive_timer.stop()


def test_a_listener_that_never_accepts_is_dropped(vis, tmp_path, monkeypatch):
    down = {"done": True, "result": "down"}
    _pending(vis, tmp_path, monkeypatch, [down, dict(down), dict(down)])
    vis._poll_session()
    assert vis.slot_state(MAIN_SLOT) == "starting"
    vis._poll_session()
    assert vis.slot_state(MAIN_SLOT) == ""
    assert "not running" in vis.session_label.text()


def test_ping_answers_only_from_the_prompt(tmp_path):
    import socket
    import threading
    from atpg_coverage_debug_agent.launcher import live_session as ls
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port_file = tmp_path / "control.port"
    port_file.write_text(str(server.getsockname()[1]), encoding="utf-8")
    session = ls.LiveSession(str(port_file), "tok")
    try:
        # Accepted by the kernel, never served: the tool is still loading.
        assert session.ping(timeout=0.3) == ls.PING_BUSY

        def serve():
            # The ping that timed out is still queued; the tool serves it too.
            for _ in range(2):
                conn, _ = server.accept()
                with conn:
                    conn.recv(4096)
                    try:
                        conn.sendall(b"OK ready\n")
                    except OSError:
                        pass
        worker = threading.Thread(target=serve)
        worker.start()
        assert session.ping(timeout=5) == ls.PING_READY
        worker.join()
    finally:
        server.close()
    assert session.ping(timeout=0.3) == ls.PING_DOWN


def test_the_listener_answers_a_ping_before_anything_else():
    from atpg_coverage_debug_agent.launcher import live_session as ls
    tcl = ls.build_listener_tcl("/tmp/p", "tok", ["add_schematic_objects"],
                                [], allow_eval=False)
    assert ls.PING_VERB in tcl
    assert tcl.index(ls.PING_VERB) < tcl.index("command not permitted")


# ---------------------------------------------------------------------------
# The agent: run targeting
# ---------------------------------------------------------------------------
@pytest.fixture()
def agent(qapp, tmp_path, monkeypatch):
    from atpg_coverage_debug_agent.agent.debug_agent import McpSession
    monkeypatch.setattr(AgentPanel, "_start_tessent_worker",
                        staticmethod(lambda fn: fn()))
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    panel = AgentPanel()
    panel._mcp_session = McpSession(work_dir=str(tmp_path), config_path="",
                                    evidence_path="")
    sessions = {"A": FakeSession("from A"), "B": FakeSession("from B")}

    def target(key, label):
        return {"session": sessions[key], "live": True, "agent_eval": True,
                "log_path": f"/tmp/{key}", "profile": "p", "label": label,
                "design_inputs": {}}

    state = {"targets": {MAIN_SLOT: target("B", "Run B — new"),
                         OTHER_SLOT: target("A", "Run A — base")},
             "active": MAIN_SLOT, "aliases": {"a": OTHER_SLOT, "b": MAIN_SLOT}}
    panel.set_tessent_targets_provider(lambda: state)
    panel.set_tessent_provider(lambda: state["targets"].get(MAIN_SLOT))
    yield panel, sessions, state, ab.bridge_dir(str(tmp_path))
    panel._mcp_session = None
    panel.shutdown()


def test_run_names_pick_the_session(agent):
    panel, _s, _state, _b = agent
    for run, label in (("", "Run B — new"), ("current", "Run B — new"),
                       ("A", "Run A — base"), ("b", "Run B — new"),
                       ("other", "Run A — base"),
                       ("run a — base", "Run A — base")):
        found, why = panel.resolve_tessent_run(run)
        assert why is None and found[0]["label"] == label, run
    found, why = panel.resolve_tessent_run("C")
    assert not found and "Run A — base" in why
    both, why = panel.resolve_tessent_run(ab.RUN_BOTH)
    assert why is None and len(both) == 2


def test_a_script_for_run_a_runs_only_there(agent):
    panel, sessions, _state, bridge = agent
    req = ab.submit(bridge, ab.KIND_RUN, "report_statistics", "why", run="A")
    panel._poll_bridge()
    assert "Runs in: Run A — base" in panel.tessent_reason_label.text()
    panel.approve_tessent()
    assert len(sessions["A"].calls) == 1 and not sessions["B"].calls
    resp = ab.response(bridge, req.id)
    assert resp["result"] == "from A" and resp["run"] == "Run A — base"


def test_run_both_runs_once_per_session_with_one_approval(agent):
    panel, sessions, _state, bridge = agent
    req = ab.submit(bridge, ab.KIND_RUN, "report_statistics", "diff",
                    run=ab.RUN_BOTH)
    panel._poll_bridge()
    assert "BOTH" in panel.tessent_reason_label.text()
    panel.approve_tessent()
    assert len(sessions["A"].calls) == 1 and len(sessions["B"].calls) == 1
    resp = ab.response(bridge, req.id)
    assert resp["status"] == "completed"
    assert resp["runs"]["Run A — base"]["result"] == "from A"
    assert resp["runs"]["Run B — new"]["result"] == "from B"


def test_run_both_with_one_session_is_refused(agent):
    panel, sessions, state, bridge = agent
    del state["targets"][OTHER_SLOT]
    req = ab.submit(bridge, ab.KIND_RUN, "x", "", run=ab.RUN_BOTH)
    panel._poll_bridge()
    resp = ab.response(bridge, req.id)
    assert resp["status"] == "no_session" and "only one" in resp["message"]
    assert not sessions["B"].calls


def test_status_lists_both_sessions(agent):
    panel, _s, _state, bridge = agent
    req = ab.submit(bridge, ab.KIND_STATUS)
    panel._poll_bridge()
    resp = ab.response(bridge, req.id)
    runs = {s["run"]: s for s in resp["sessions"]}
    assert set(runs) == {"A", "B"}
    assert runs["B"]["open_in_main_tabs"] and not runs["A"]["open_in_main_tabs"]
    assert "tessent_run_both" in resp["message"]


def test_baseline_evidence_never_reaches_the_report_signal(agent, tmp_path):
    panel, _s, _state, _bridge = agent
    got = {"live": [], "base": []}
    panel.tool_evidence_collected.connect(got["live"].append)
    panel.baseline_evidence_collected.connect(got["base"].append)
    (tmp_path / ab.BASELINE_EVIDENCE_FILE).write_text(
        json.dumps({"analyses": [], "statistics": []}))
    panel._collect_tool_evidence()
    assert len(got["base"]) == 1 and not got["live"]


def test_tool_server_offers_run_both_and_the_run_argument():
    tools = {t["name"]: t for t in mcp_server.build_tools_list()}
    assert "tessent_run_both" in tools
    props = tools["tessent_run"]["inputSchema"]["properties"]
    assert "run" in props


def test_collecting_on_run_a_samples_a_and_keeps_it_apart(tmp_path):
    report = run_analysis(str(FIXTURE / "netlist.v"),
                          str(FIXTURE / "faults.mtfi"),
                          str(FIXTURE / "constraints.do"))
    compare = investigate.serialize_report_for_compare(
        report.fault_results, report.summary, None, label="base")
    compare["comparison"] = {"a_label": "base", "b_label": "new"}
    subclass = next(fr.fault.dotted_class for fr in report.fault_results
                    if fr.fault.is_coverage_loss)
    bridge = ab.bridge_dir(str(tmp_path))
    seen = {}

    def fake_call(name, arguments, work_dir, on_tick=None):
        seen.update(arguments)
        return {"status": "completed", "transcript": "", "ok": True}

    original = ab.call_tool
    ab.call_tool = fake_call
    try:
        data = mcp_server.collect_live_evidence(
            {"run": "base", "subclasses": [subclass], "samples": 2},
            {"work_dir": str(tmp_path), "faults": [], "compare": compare,
             "triage": None})
    finally:
        ab.call_tool = original
    assert seen["run"] == "A"
    assert "analyze_fault" in seen["script"]
    assert data["run"] == "A"
    assert (tmp_path / ab.BASELINE_EVIDENCE_FILE).exists()
    assert not (tmp_path / ab.LIVE_EVIDENCE_FILE).exists()
    assert bridge


# ---------------------------------------------------------------------------
# The Compare tab's Tessent buttons
# ---------------------------------------------------------------------------
@pytest.fixture()
def compare(qapp):
    panel = ComparePanel()
    for side, tag in ((panel.side_a, "A"), (panel.side_b, "B")):
        side.set_spec({"source": "files", "label": tag,
                       "netlist": str(FIXTURE / "netlist.v"),
                       "faults": f"/runs/{tag}/WORK/m/faultlist/f.gz",
                       "constraints": ""})
    yield panel
    panel.shutdown()


def test_both_runs_can_be_opened_when_none_is_open(compare):
    compare.refresh_tessent()
    assert compare.tessent_btns["a"].isEnabled()
    assert compare.tessent_btns["b"].isEnabled()
    assert compare.tessent_both_btn.isEnabled()


def test_only_the_run_without_a_session_is_offered(compare):
    a_keys = compare.run_keys("a")
    compare.set_tessent_status_provider(
        lambda keys: "live" if keys & a_keys else "")
    assert not compare.tessent_btns["a"].isEnabled()
    assert compare.tessent_btns["b"].isEnabled()
    assert not compare.tessent_both_btn.isEnabled()
    assert "open" in compare.tessent_labels["a"].text()


def test_the_buttons_ask_the_main_window(compare):
    asked = []
    compare.open_tessent_requested.connect(asked.append)
    compare.tessent_btns["b"].click()
    compare.tessent_both_btn.click()
    assert asked == [["b"], ["a", "b"]]


def test_analysing_files_checks_memory_first(compare):
    for side in (compare.side_a, compare.side_b):
        side.set_spec({"source": "files", "label": "x",
                       "netlist": str(FIXTURE / "netlist.v"),
                       "faults": str(FIXTURE / "faults.mtfi"),
                       "constraints": ""})
    calls = []
    compare.set_memory_check(lambda paths: calls.append(paths) or False)
    assert compare.on_compare() is False
    assert len(calls) == 1 and len(calls[0]) == 2
    assert not compare.is_busy()


# ---------------------------------------------------------------------------
# Main window: opening sessions, machine check, reopen elsewhere
# ---------------------------------------------------------------------------
@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    win = mw.MainWindow()
    yield win
    win._staged_timer.stop()
    win.agent_panel.shutdown()
    win.compare_panel.shutdown()
    win.close()


def _set_sides(win):
    for side, tag in ((win.compare_panel.side_a, "A"),
                      (win.compare_panel.side_b, "B")):
        side.set_spec({"source": "files", "label": tag,
                       "netlist": "/n.v",
                       "faults": f"/runs/{tag}/f.gz", "constraints": ""})


def test_open_both_one_after_another(window, monkeypatch):
    _set_sides(window)
    launched = []
    monkeypatch.setattr(window, "_ask_launch_both", lambda: "stagger")
    monkeypatch.setattr(window, "_launch_side",
                        lambda tag, slot: launched.append((tag, slot)) or True)
    window.open_compare_sessions(["b", "a"])
    # A (loaded first) takes the main session; B waits for it.
    assert launched == [("a", MAIN_SLOT)]
    assert window._staged_launch == {"tag": "b", "slot": OTHER_SLOT,
                                     "after": MAIN_SLOT}
    window._poll_staged_launch()
    assert launched == [("a", MAIN_SLOT), ("b", OTHER_SLOT)]


def test_open_both_at_once_or_cancel(window, monkeypatch):
    _set_sides(window)
    launched = []
    monkeypatch.setattr(window, "_launch_side",
                        lambda tag, slot: launched.append((tag, slot)) or True)
    monkeypatch.setattr(window, "_ask_launch_both", lambda: "cancel")
    window.open_compare_sessions(["a", "b"])
    assert launched == []
    monkeypatch.setattr(window, "_ask_launch_both", lambda: "together")
    window.open_compare_sessions(["a", "b"])
    assert launched == [("a", MAIN_SLOT), ("b", OTHER_SLOT)]


def test_the_chip_is_green_only_for_open_sessions_and_counts_them(window):
    vis = window.visualizer_panel
    window._update_status_chips()
    assert "not open" in window.vis_chip.text()
    slot = vis.ensure_slot(MAIN_SLOT)
    slot.state["_session"] = FakeSession()
    window._update_status_chips()
    assert "opening" in window.vis_chip.text()
    assert "\u25cf" not in window.vis_chip.text()
    _live(vis, MAIN_SLOT, "Run B")
    _live(vis, OTHER_SLOT, "Run A")
    window._update_status_chips()
    assert window.vis_chip.text() == "\u25cf Visualizers: 2 live"
    for key in (MAIN_SLOT, OTHER_SLOT):
        vis.ensure_slot(key).state.update(_session=None, _session_ready=False)


def test_with_the_main_session_busy_the_other_run_gets_its_own(window):
    _set_sides(window)
    slot = window.visualizer_panel.ensure_slot(MAIN_SLOT)
    slot.state["_session"] = FakeSession()
    assert window._slot_for_side("b") == OTHER_SLOT
    assert window._slot_for_side("a") == OTHER_SLOT
    slot.state["_session"] = None


def test_memory_check_asks_only_when_it_will_not_fit(window, monkeypatch):
    monkeypatch.setenv(machine.CHECK_ENV, "1")
    asked = []
    monkeypatch.setattr(window, "_ask_memory",
                        lambda msg: asked.append(msg) or "cancel")
    roomy = machine.MachineInfo(host="big", total=512 * GB,
                                available=400 * GB)
    small = machine.MachineInfo(host="small", total=16 * GB,
                                available=6 * GB)
    est = machine.Estimate(20 * GB, "x")
    assert window.confirm_memory([est], info=roomy) is True
    assert window.confirm_memory([est], info=small) is False
    assert asked and "small" in asked[0]
    monkeypatch.setattr(window, "_ask_memory", lambda msg: "continue")
    assert window.confirm_memory([est], info=small) is True


def test_startup_warning_respects_skipped_hosts(window, monkeypatch):
    monkeypatch.setenv(machine.CHECK_ENV, "1")
    small = machine.MachineInfo(host="tiny", total=8 * GB, available=4 * GB)
    assert window.check_machine_at_startup(small)
    window._set_host_skipped("tiny", True)
    assert window.check_machine_at_startup(small) is None
    big = machine.MachineInfo(host="big", total=512 * GB, available=400 * GB)
    assert window.check_machine_at_startup(big) is None


def test_the_watchdog_warns_once_per_shortage(window, monkeypatch):
    notes = []
    monkeypatch.setattr(window, "notify", lambda *a, **k: notes.append(a[0]))
    low = machine.MachineInfo(host="h", total=100 * GB, available=2 * GB)
    ok = machine.MachineInfo(host="h", total=100 * GB, available=60 * GB)
    window._poll_machine(low)
    window._poll_machine(low)
    assert len(notes) == 1 and "almost exhausted" in notes[0]
    window._poll_machine(ok)
    window._poll_machine(low)
    assert len(notes) == 2
    assert "GB free" in window.machine_chip.text()


def test_out_of_memory_offers_a_heavier_machine(window, monkeypatch):
    notes = []
    monkeypatch.setattr(window, "notify",
                        lambda text, kind="info", **k: notes.append(k))
    monkeypatch.setattr(window, "_error", lambda msg: None)
    window._on_failed(mw.OUT_OF_MEMORY)
    assert notes and notes[0]["callback"] == window.open_reopen_dialog


# ---------------------------------------------------------------------------
# Reopen on a heavier machine
# ---------------------------------------------------------------------------
def test_the_snapshot_carries_the_comparison_and_the_token(tmp_path):
    report = run_analysis(str(FIXTURE / "netlist.v"),
                          str(FIXTURE / "faults.mtfi"), None)
    other = run_analysis(str(FIXTURE / "netlist.v"),
                         str(FIXTURE / "faults.mtfi"), None)
    manifest = reopen.write_snapshot(
        tmp_path / "parent", [], 0, report, report, "Compare Runs",
        reason="heavy",
        compare={"settings": {"a": {"label": "A"}},
                 "reports": {"a": other, "b": report}},
        vis_forms={MAIN_SLOT: {"label": "x", "form": {}, "run_keys": []}},
        token="ghp_secret")
    token = manifest.parent / reopen.TOKEN_FILE
    assert token.read_text() == "ghp_secret"
    assert oct(token.stat().st_mode & 0o777) == "0o600"
    assert "ghp_secret" not in manifest.read_text()
    snap = reopen.read_snapshot(str(manifest))
    assert snap["compare"]["reports"]["b"] is snap["partitions"][0]["report"]
    assert snap["compare"]["reports"]["a"].summary.total_faults == \
        other.summary.total_faults
    assert snap["vis_forms"][MAIN_SLOT]["label"] == "x"


def test_the_token_file_is_read_once_and_deleted(tmp_path, monkeypatch):
    path = tmp_path / "token"
    path.write_text("tok123\n")
    monkeypatch.setenv(credentials.HANDOFF_FILE_ENV, str(path))
    assert credentials.take_handoff_token() == "tok123"
    assert not path.exists()
    assert credentials.HANDOFF_FILE_ENV not in os.environ


def test_the_api_key_reaches_another_machine_in_its_own_private_file(
        tmp_path, monkeypatch):
    manifest = reopen.write_snapshot(tmp_path / "parent", [], 0, None, None,
                                     "", reason="heavy", api_key="sk-live")
    key = manifest.parent / reopen.API_KEY_FILE
    assert key.read_text() == "sk-live"
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert "sk-live" not in manifest.read_text()
    monkeypatch.setenv(credentials.HANDOFF_API_KEY_FILE_ENV, str(key))
    assert credentials.take_handoff_api_key() == "sk-live"
    assert not key.exists()
    assert credentials.HANDOFF_API_KEY_FILE_ENV not in os.environ


def test_netbatch_and_ssh_commands(tmp_path):
    argv = relocate.netbatch_argv("/x/reopen_remote.csh", 128, 4)
    assert argv[:2] == ["nbjob", "run"]
    assert argv[argv.index("--class") + 1] == "SLES15SP4&&4C&&128G"
    assert argv[-3:] == ["/bin/csh", "-f", "/x/reopen_remote.csh"]
    ssh = relocate.ssh_argv("bighost01", "/x/s.csh")
    assert ssh[:3] == ["ssh", "-o", "BatchMode=yes"] and "bighost01" in ssh
    for bad in ("", "a b", "-oProxyCommand=x", "h;rm"):
        with pytest.raises(LaunchInputError):
            relocate.ssh_argv(bad, "/x")


def test_the_reopen_script_is_valid_csh(tmp_path):
    path = relocate.write_reopen_script(
        str(tmp_path), str(tmp_path / "manifest.json"), "/venv/bin/python",
        "/repo", display="myhost:3",
        environ={"COPILOT_HOME": "/c home", "ATPG_HANDOFF_TOKEN_FILE": "/t"})
    text = Path(path).read_text()
    assert "setenv DISPLAY 'myhost:3'" in text
    assert "--restore" in text and "'/c home'" in text
    assert oct(os.stat(path).st_mode & 0o777) == "0o700"
    if os.path.exists("/bin/tcsh"):
        assert subprocess.run(["/bin/tcsh", "-n", path]).returncode == 0


def test_a_forwarded_display_cannot_be_reopened_elsewhere(tmp_path):
    with pytest.raises(LaunchInputError):
        relocate.write_reopen_script(str(tmp_path), "/m.json", "/py", "/repo",
                                     display="localhost:10.0")


def test_snapshot_goes_to_the_ward_or_the_clone_never_home(tmp_path):
    ward = tmp_path / "ward"
    run = ward / "runs" / "par" / "x" / "f.gz"
    run.parent.mkdir(parents=True)
    assert relocate.ward_of(str(run)) == str(ward)
    parents = relocate.snapshot_parents([str(run)], str(tmp_path / "repo"))
    assert parents[0] == str(ward / relocate.WARD_HANDOFF_DIR)
    (tmp_path / "repo").mkdir()
    parents = relocate.snapshot_parents([str(run)], str(tmp_path / "repo"))
    assert parents[-1] == str(tmp_path / "repo" / relocate.CLONE_HANDOFF_DIR)
    assert not any(p.startswith(os.path.expanduser("~") + os.sep + ".")
                   for p in parents)
    assert relocate.free_bytes(str(tmp_path / "nope" / "deeper"))


def test_a_queued_netbatch_job_keeps_the_old_window_waiting(window,
                                                            monkeypatch,
                                                            tmp_path):
    job_file = tmp_path / "nbjob.out"
    job_file.write_text("Your job has been queued (JobID 4242, Class x)")
    st = {"job": {"file": str(job_file), "id": "", "seen": False,
                  "status": None, "last": 1e18, "busy": False}}
    assert window._poll_reopen_job(st, 0) is None
    assert st["job"]["id"] == "4242"
    st["job"]["status"] = ("Wait", "no free machine")
    assert window._poll_reopen_job(st, 0) is None
    st["job"]["status"] = None
    assert "ended" in window._poll_reopen_job(st, 0)
    empty = tmp_path / "none.out"
    empty.write_text("error: bad class")
    st = {"job": {"file": str(empty), "id": "", "seen": False,
                  "status": None, "last": 0.0, "busy": False}}
    assert "did not accept" in window._poll_reopen_job(st, 1)
