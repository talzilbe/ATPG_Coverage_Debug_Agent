"""Constraints read from the reports the ATPG tool wrote about its own run.

A constraint dofile is a program the tool evaluates once per ATPG phase. The
reports below mimic what the tool writes afterwards: the constrained primary
inputs with their type, and the ATPG constraints with the gate pin each sits
on. Every name is synthetic.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from atpg_coverage_debug_agent.analysis.applied_constraints import (
    FLOW_ORIGIN, UNKNOWN_ORIGIN, read_applied_constraints,
)
from atpg_coverage_debug_agent.analysis.connectivity import ConnectivityModel
from atpg_coverage_debug_agent.analysis.input_discovery import (
    ConstraintReport, discover_run, find_constraint_reports,
)
from atpg_coverage_debug_agent.analysis.investigate import (
    list_constraints, serialize_constraint,
)
from atpg_coverage_debug_agent.analysis.mapper import FaultMapper
from atpg_coverage_debug_agent.analysis.root_cause import RootCauseEngine
from atpg_coverage_debug_agent.app import run_analysis
from atpg_coverage_debug_agent.config.analysis_config import AnalysisConfig
from atpg_coverage_debug_agent.parser.constraint_parser import (
    parse_constraints_ex,
)
from atpg_coverage_debug_agent.parser.fault_parser import parse_fault_list
from atpg_coverage_debug_agent.parser.verilog_parser import parse_verilog
from atpg_coverage_debug_agent.reporting.session_report import (
    _constraint_to_dict, _dict_to_constraint,
)

ID = "blkcorea_edt_scan_xxxx_42"

NETLIST = """
module buf_wrap (i, o);
  input i; output o;
  BUF lib_buf ( .A(i), .Y(o) );
endmodule

module buf_shared (i, o);
  input i; output o;
  BUF shared_buf ( .A(i), .Y(o) );
endmodule

module ctl (clk, d, en_out);
  input clk, d; output en_out;
  wire q;
  DFF en_reg ( .D(d), .CK(clk), .Q(q) );
  buf_wrap i_en_buf ( .i(q), .o(en_out) );
endmodule

module top (clk, a, b, hold, pwr_ok, y, z, w);
  input clk, a, b, hold, pwr_ok;
  output y, z, w;
  wire mode_en, n1, n2, s1, s2;
  ctl u_ctl ( .clk(clk), .d(a), .en_out(mode_en) );
  AND2 u_gate ( .A(mode_en), .B(b), .Y(n1) );
  AND2 u_hold ( .A(n1), .B(hold), .Y(y) );
  AND2 u_pwr ( .A(pwr_ok), .B(b), .Y(n2) );
  buf_shared i_s1 ( .i(n2), .o(s1) );
  buf_shared i_s2 ( .i(s1), .o(s2) );
  BUF u_z ( .A(s2), .Y(z) );
  BUF u_w ( .A(a), .Y(w) );
endmodule
"""

PIN_HEADER = (
    "//  Primary Input                 C-Type  Hold  No-Z  Slow-Pad\n"
    "//  ----------------------------  ------  ----  ----  --------\n")


def _pin_report(rows):
    return PIN_HEADER + "".join(
        f"//  {name:<28}  {code:<6}  No    No      N/A  \n" for name, code in rows)


def _atpg_report(rows):
    return "".join(f"{value}  dynamic  '{obj}' ({n})  \n"
                   for n, (value, obj) in enumerate(rows, start=100))


def _write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


PINS = [("hold", "CX"), ("pwr_ok", "CT1"), ("\\bus_in[3]", "C0"),
        ("u_ctl/d_pport", "C1")]
EN_PIN = "/u_ctl/i_en_buf/lib_buf/Y"


@pytest.fixture()
def run(tmp_path):
    """One ATPG mode folder with a fault list and per-phase reports."""
    mode = tmp_path / "run" / "sage" / "WORK" / "scan_edt"
    faults = _write(mode / "faultlist" / f"{ID}.faults",
                    "AU.PC 1 top/u_gate/A\nAU.PC 0 top/u_pwr/A\n"
                    "AU.PC 1 top/u_hold/B\nUC 1 top/u_w/A\n")
    reports = mode / "reports"
    for phase in ("ph1", "ph2", "dbg"):
        _write(reports / f"{ID}.{phase}.pin_constraints_report.txt",
               _pin_report(PINS))
        _write(reports / f"{ID}.{phase}.cell_constraints_report.txt",
               "//  Warning: No constrained cells have been identified.\n")
    _write(reports / f"{ID}.ph1.atpg_constraints_report.txt",
           _atpg_report([("0", EN_PIN), ("1", "/i_s1/shared_buf/Y"),
                         ("1", "/u_hold/Y")]))
    _write(reports / f"{ID}.ph2.atpg_constraints_report.txt",
           _atpg_report([("0", EN_PIN), ("0", "/u_hold/Y"),
                         ("1", "keep_reset_off")]))
    _write(reports / f"{ID}.dbg.atpg_constraints_report.txt",
           _atpg_report([("1", EN_PIN)]))
    netlist = _write(mode / "netlist" / "top.v", NETLIST)
    return {"mode": str(mode), "faults": faults, "netlist": netlist,
            "reports": str(reports)}


def _applied(run):
    return read_applied_constraints(find_constraint_reports(run["faults"]))


def _by_object(applied):
    return {record.targets[0]: record for record in applied.records}


# ---------------------------------------------------------------------------
# Finding the reports
# ---------------------------------------------------------------------------
def test_the_reports_of_each_phase_are_found_from_the_fault_list(run):
    found = find_constraint_reports(run["faults"])
    assert [(r.kind, r.phase) for r in found] == [
        ("atpg", "ph1"), ("atpg", "ph2"), ("pin", "ph1"), ("pin", "ph2")]
    assert all(".dbg." not in r.path and "cell_" not in r.path for r in found)
    assert discover_run(run["mode"]).constraint_reports == found


def test_a_single_report_for_the_whole_run_has_no_phase(tmp_path):
    faults = _write(tmp_path / "m" / "faultlist" / "unit9.faults.fd", "x")
    report = _write(tmp_path / "m" / "reports" / "unit9.input_constraints.rpt",
                    _pin_report(PINS))
    _write(tmp_path / "m" / "reports" / "other.input_constraints.rpt", "")
    assert find_constraint_reports(faults) == [
        ConstraintReport(report, "pin", "")]


def test_a_run_without_reports_gives_none(tmp_path):
    faults = _write(tmp_path / "m" / "faultlist" / "unit9.faults", "x")
    assert find_constraint_reports(faults) == []
    assert find_constraint_reports("") == []


# ---------------------------------------------------------------------------
# Reading them
# ---------------------------------------------------------------------------
def test_each_constrained_input_becomes_one_constraint(run):
    applied = _applied(run)
    assert not applied.warnings
    records = _by_object(applied)
    hold = records["hold"]
    assert (hold.kind, hold.directive) == ("constrain", "add_input_constraints")
    assert (hold.signal, hold.value, hold.options) == ("hold", "X", {"-cx": ""})
    assert hold.phases == ["ph1", "ph2"] and hold.all_phases
    assert hold.source_file.endswith(".ph1.pin_constraints_report.txt")
    assert hold.line_number == 3, "the report line, after the two header lines"
    assert records["pwr_ok"].value == "1"
    assert records["pwr_ok"].options == {"-ct1": ""}
    assert records["bus_in[3]"].signal == "bus_in[3]", "the escape is dropped"
    summary = applied.summary()
    assert (summary["pin"], summary["atpg"]) == (4, 4)
    assert summary["phases"] == ["ph1", "ph2"]
    assert summary["kinds"] == ["pin", "ATPG"]
    assert summary["directory"] == run["reports"]


def test_a_line_that_is_not_a_row_is_reported_not_dropped(tmp_path):
    faults = _write(tmp_path / "m" / "faultlist" / "unit9.faults", "x")
    _write(tmp_path / "m" / "reports" / "unit9.input_constraints.rpt",
           _pin_report([("a", "C1")]) + "//  No more inputs are constrained.\n")
    applied = read_applied_constraints(find_constraint_reports(faults))
    assert [r.signal for r in applied.records] == ["a"]
    assert len(applied.warnings) == 1
    assert "1 line(s)" in applied.warnings[0]
    assert "No more inputs are constrained" in applied.warnings[0]


def test_an_unreadable_report_is_skipped_with_a_warning(tmp_path):
    missing = ConstraintReport(str(tmp_path / "gone.rpt"), "pin", "")
    applied = read_applied_constraints([missing])
    assert applied.records == [] and applied.files == []
    assert "could not be read" in applied.warnings[0]


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------
def test_only_a_constraint_that_held_in_every_phase_counts(run):
    records = _by_object(_applied(run))
    assert records[EN_PIN].all_phases and records[EN_PIN].value == "0"
    changed = records["/u_hold/Y"]
    assert not changed.all_phases and changed.value is None
    assert "ph1=1, ph2=0" in changed.notes
    once = records["/i_s1/shared_buf/Y"]
    assert not once.all_phases and once.phases == ["ph1"]
    assert "held in ph1 only, of 2 phases" in once.notes
    assert "not counted as a blocker" in once.notes
    assert _applied(run).summary()["phase_specific"] == 3


# ---------------------------------------------------------------------------
# Placing internal pins in the netlist
# ---------------------------------------------------------------------------
def _located(run):
    applied = _applied(run)
    conn = ConnectivityModel(parse_verilog(NETLIST))
    applied.locate(conn, FaultMapper(conn))
    return applied, conn


def test_a_gate_pin_is_named_after_the_widest_net_it_drives(run):
    applied, _ = _located(run)
    record = _by_object(applied)[EN_PIN]
    assert record.signal == "mode_en", "two wrapper ports up from the buffer"
    assert "net 'mode_en' of module 'top'" in record.notes


def test_an_input_the_tool_added_on_a_block_pin_names_the_port_inside(run):
    applied, _ = _located(run)
    record = _by_object(applied)["u_ctl/d"]
    assert record.directive == "add_input_constraints"
    # Not net "a" outside: its other loads are not held.
    assert record.signal == "u_ctl/d"
    assert "net 'd' of module 'ctl'" in record.notes


def test_an_input_pin_of_a_cell_is_listed_only(tmp_path):
    faults = _write(tmp_path / "m" / "faultlist" / "unit9.faults", "x")
    _write(tmp_path / "m" / "reports" / "unit9.input_constraints.rpt",
           _pin_report([("u_gate/B_pport", "C1")]))
    applied = read_applied_constraints(find_constraint_reports(faults))
    conn = ConnectivityModel(parse_verilog(NETLIST))
    applied.locate(conn, FaultMapper(conn))
    record = applied.records[0]
    assert record.targets == ["u_gate/B"] and record.signal is None
    assert "input pin of a cell" in record.notes


def test_a_pin_that_cannot_be_followed_or_is_no_pin_is_listed_only(run):
    applied, _ = _located(run)
    records = _by_object(applied)
    shared = records["/i_s1/shared_buf/Y"]
    assert shared.signal is None and shared.normalized_signal is None
    assert "could not be followed further" in shared.notes
    function = records["keep_reset_off"]
    assert function.signal is None
    assert "names an ATPG function" in function.notes
    assert applied.summary()["unlocated"] == 2


def test_a_name_most_modules_share_is_not_matched_by_name(run, monkeypatch):
    from atpg_coverage_debug_agent.analysis import applied_constraints as ac
    monkeypatch.setattr(ac, "MAX_NAME_SPREAD", 0)
    applied, _ = _located(run)
    record = _by_object(applied)[EN_PIN]
    assert record.signal is None
    assert "has a name 1 modules use" in record.notes


# ---------------------------------------------------------------------------
# Which of them the constraint file set
# ---------------------------------------------------------------------------
DOFILE = """
add_input_constraints pwr_ok -ct1
add_primary_inputs u_ctl/d
add_input_constraints u_ctl/d -c1
foreach p [get_name_list [get_ports {*old *us_in*} -filter "direction == input" -silent]] {
    add_input_constraints $p -c0
}
foreach glob {ho* nothing*} {
    if {[sizeof_collection [get_ports $glob -direction input -silent]] > 0} {
        add_input_constraints -C1 [get_ports -direction input $glob]
    }
}
add_clocks 0 clk
"""


def test_the_constraint_file_is_credited_for_what_it_set(run):
    applied = _applied(run)
    dofile = parse_constraints_ex(DOFILE, source_file="/x/blk.user.do")
    kept = applied.label_origins(dofile.records)
    records = _by_object(applied)
    assert records["pwr_ok"].origin == "blk.user.do:2"
    assert records["u_ctl/d"].origin == "blk.user.do:4"
    assert records["bus_in[3]"].origin == "blk.user.do:5, pattern *us_in*"
    # "ho*" names it, but that loop sets C1 and the tool applied CX.
    assert records["hold"].origin == FLOW_ORIGIN
    assert records[EN_PIN].origin == FLOW_ORIGIN
    assert applied.summary()["from_constraint_file"] == 3
    kept_text = [r.raw_text for r in kept]
    assert "add_input_constraints pwr_ok -ct1" not in kept_text
    assert "add_input_constraints u_ctl/d -c1" not in kept_text
    assert "add_primary_inputs u_ctl/d" in kept_text
    assert "add_clocks 0 clk" in kept_text


def test_without_a_constraint_file_the_origin_is_unknown(run):
    applied = _applied(run)
    assert applied.label_origins([]) == []
    assert {r.origin for r in applied.records} == {UNKNOWN_ORIGIN}


# ---------------------------------------------------------------------------
# Matching faults
# ---------------------------------------------------------------------------
def _engine(run, dofile_text=""):
    applied = _applied(run)
    dofile = parse_constraints_ex(dofile_text, source_file="/x/blk.user.do")
    constraints = applied.records + applied.label_origins(dofile.records)
    conn = ConnectivityModel(parse_verilog(NETLIST))
    mapper = FaultMapper(conn)
    applied.locate(conn, mapper)
    return RootCauseEngine(conn, mapper, constraints)


def _fault(engine, text):
    faults, _ = parse_fault_list(text)
    return engine.analyze_fault(faults[0])


def test_a_fault_behind_an_every_phase_constraint_names_it(run):
    engine = _engine(run, "add_input_constraints pwr_ok -ct1\n")
    gate = _fault(engine, "AU.PC 1 top/u_gate/A\n")
    assert gate.constraint_related
    fact = next(f for f in gate.observed_facts if f.startswith("Constraint ("))
    assert "signal 'mode_en'" in fact
    assert f"Applied value 0; set by {FLOW_ORIGIN}." in fact
    pwr = _fault(engine, "AU.PC 0 top/u_pwr/A\n")
    fact = next(f for f in pwr.observed_facts if f.startswith("Constraint ("))
    assert "set by blk.user.do:1." in fact


def test_a_constraint_of_some_phases_blocks_no_fault(run):
    engine = _engine(run)
    assert engine.constraints[2].targets == ["/u_hold/Y"]
    assert engine.constraints[2].signal == "y"
    hold = _fault(engine, "AU.PC 1 top/u_hold/B\n")
    facts = [f for f in hold.observed_facts if f.startswith("Constraint (")]
    assert len(facts) == 1 and "signal 'hold'" in facts[0], \
        "the CX input, not the output constraint that changed between phases"


def test_two_reports_can_share_a_line_number(run):
    # "hold" is on line 3 of the pin report and u_hold's output on line 3 of
    # the ATPG report; one must not hide the other.
    applied = _applied(run)
    records = _by_object(applied)
    records["/u_hold/Y"].all_phases = True
    conn = ConnectivityModel(parse_verilog(NETLIST))
    mapper = FaultMapper(conn)
    applied.locate(conn, mapper)
    assert records["/u_hold/Y"].line_number == records["hold"].line_number
    engine = RootCauseEngine(conn, mapper, applied.records)
    result = _fault(engine, "AU.PC 1 top/u_hold/B\n")
    facts = [f for f in result.observed_facts if f.startswith("Constraint (")]
    assert len(facts) == 2


# ---------------------------------------------------------------------------
# The whole analysis
# ---------------------------------------------------------------------------
def test_an_analysis_reads_the_reports_next_to_its_fault_list(run, tmp_path):
    dofile = _write(tmp_path / "blk.user.do",
                    "add_input_constraints pwr_ok -ct1\n"
                    "if {$x} { add_input_constraints hold -cx }\n")
    report = run_analysis(run["netlist"], run["faults"], dofile)
    applied = report.constraint_diagnostics["applied"]
    assert (applied["pin"], applied["atpg"]) == (4, 4)
    assert applied["from_constraint_file"] == 2
    assert applied["unlocated"] == 2
    assert report.constraint_diagnostics["directives"] == 3
    assert report.sources["constraint_reports"] == run["reports"]
    signals = {c.signal for c in report.constraints if c.origin}
    assert {"mode_en", "pwr_ok", "hold", "u_ctl/d"} <= signals
    assert any("hide none of that kind" in w for w in report.warnings)
    related = {r.fault.fault_object for r in report.fault_results
               if r.constraint_related}
    assert related == {"top/u_gate/A", "top/u_pwr/A", "top/u_hold/B"}


def test_the_reports_stand_in_for_a_missing_constraint_file(run):
    report = run_analysis(run["netlist"], run["faults"])
    assert report.constraint_diagnostics["directives"] == 0
    assert report.constraint_diagnostics["applied"]["pin"] == 4
    assert not any("No constraints provided" in w for w in report.warnings)


def test_reading_the_reports_can_be_switched_off(run):
    config = AnalysisConfig.from_dict({"use_constraint_reports": False})
    report = run_analysis(run["netlist"], run["faults"], config=config)
    assert report.constraint_diagnostics is None
    assert report.constraints == []
    assert discover_run(run["mode"], config=config).constraint_reports == []


# ---------------------------------------------------------------------------
# What the tools and a saved session carry
# ---------------------------------------------------------------------------
def test_origin_and_phases_survive_a_saved_session_and_reach_the_tools(run):
    applied, _ = _located(run)
    applied.label_origins([])
    records = _by_object(applied)
    restored = _dict_to_constraint(_constraint_to_dict(records["/u_hold/Y"]))
    assert restored == records["/u_hold/Y"]
    assert restored.all_phases is False and restored.phases == ["ph1", "ph2"]
    old = _dict_to_constraint({"raw_text": "x", "kind": "constrain"})
    assert old.all_phases and old.origin == "" and old.phases == []

    shown = serialize_constraint(records["keep_reset_off"])
    assert shown["object"] == "keep_reset_off" and shown["all_phases"] is False
    assert "origin" not in serialize_constraint(
        parse_constraints_ex("add_input_constraints a C1\n").records[0])
    listed = list_constraints(applied.records, name="keep_reset")
    assert [c["object"] for c in listed["constraints"]] == ["keep_reset_off"]


# ---------------------------------------------------------------------------
# Tool settings in the dofile
# ---------------------------------------------------------------------------
def test_a_tool_setting_is_neither_unknown_nor_a_signal():
    parse = parse_constraints_ex(
        "set_output_masks off\n"
        "set_timing_exceptions_handling -X_Statistics on -LIne_no on\n"
        "set_dofile_Abort off\n")
    assert [r.kind for r in parse.records] == ["setting"] * 3
    assert all(r.signal is None and r.resolved for r in parse.records)
    assert not parse.unrecognised.tokens
