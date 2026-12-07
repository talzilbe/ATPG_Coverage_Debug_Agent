"""Opening an ATPG run folder: finding its inputs and reloading it in the viewer.

The tree below mimics a flow that keeps the design netlist outside the mode
folder, spells file names with the design name's underscores removed, and
writes the complete fault list after disposition as ``*.disposition.flist``.
Every name is synthetic.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

from atpg_coverage_debug_agent.analysis.input_discovery import (
    discover_run, find_fault_list, find_netlist, find_run_modes,
)
from atpg_coverage_debug_agent.launcher import visualizer as vis
from atpg_coverage_debug_agent.launcher.profiles import (
    ProfileError, ToolProfile, read_profile_file,
)
from atpg_coverage_debug_agent.launcher.terminals import TerminalSpec
from atpg_coverage_debug_agent.launcher.visualizer import (
    LaunchInputError, VisualizerInputs, build_commands, build_dofile,
    build_psetup_script, derive_paths_from_run_dir, guess_run_dir,
    match_profile, missing_inputs, phases_in_run, read_ward_setup,
    write_launch_bundle,
)

REPO = Path(__file__).resolve().parent.parent

DESIGN = "blk_core_a"
ID = "blkcorea_edt_scan_xxxx_42"
SECRET = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA=="
TERMINAL = TerminalSpec("xterm", exec_flag="-e", title_flag="-title",
                        executable="/usr/bin/xterm")

FAULT_FILES = [
    f"{ID}.AU.DISPOSITION.gz",
    f"{ID}.AU.DISPOSITION.mtfi.gz",
    f"{ID}.dispo_faults.gz",
    f"{ID}.dispo_faults.mtfi.gz",
    f"{ID}.dispo_faults_orig",
    f"{ID}.disposition.flist.gz",
    f"{ID}.disposition.flist.mtfi.gz",
    f"{ID}.faults.gz",
    f"{ID}.faults.mtfi.gz",
    f"{ID}_ph1.faults.gz",
    f"{ID}_ph1.faults.mtfi.gz",
    f"{ID}_ph2.faults.gz",
    f"{ID}_ph2.faults.mtfi.gz",
]


def _touch(path, text="x"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _mode(run, mode="scan_edt", faults=FAULT_FILES):
    """One ATPG mode folder under ``<run>/sage/WORK``."""
    root = Path(run) / "sage" / "WORK" / mode
    for name in faults:
        _touch(root / "faultlist" / name)
    _touch(root / "netlist" / "README")
    _touch(root / "netlist" / "combined_netlist.v", "`include \"x\"\n")
    _touch(root / "netlist" / f"{DESIGN}.vg_ijtag_graybox")
    _touch(root / "do" / "load_flat_model.do",
           f"set_access_code -code {SECRET} \nset_context patterns -scan\n")
    _touch(root / "debug" / "run_vars.tcl")
    dft = root / "tsdb_outdir" / "dft_inserted_designs" / f"{DESIGN}_gen.dft_inserted_design"
    _touch(dft / "blkcorea.icl")
    _touch(dft / "blkcorea.pdl")
    os.symlink("blkcorea.icl", dft / f"{DESIGN}.icl")
    os.symlink("blkcorea.pdl", dft / f"{DESIGN}.pdl")
    for phase in ("ph1", "ph2", "dbg"):
        core = (root / "tsdb_outdir" / "logic_test_cores"
                / f"{DESIGN}_x_{phase}.logic_test_core" / "m")
        _touch(core / "blkcorea_42.flat.zst")
        os.symlink("blkcorea_42.flat.zst", core / f"{DESIGN}_x.flat.zst")
        _touch(core / f"blkcorea_42_{phase}_stuck.patdb")
    _touch(root / "model" / "blkcorea_postDRC.flat.gz")
    return str(root)


@pytest.fixture()
def ward(tmp_path):
    """A workarea with one run: ``<ward>/runs/<design>/9.9/sage_atpg``."""
    root = tmp_path / "ward_a"
    run = root / "runs" / DESIGN / "9.9" / "sage_atpg"
    _touch(run / f"{DESIGN}.v", f"module {DESIGN}(a); input a; endmodule\n")
    _touch(run / "sage" / "netlist" / f"{DESIGN}.v", "module x(); endmodule\n")
    _touch(run / "collateral" / "netlist" / f"{DESIGN}.pt_nonpg.v", "module x(); endmodule\n")
    _touch(run / "collateral" / "dofiles" / f"{DESIGN}.user_constraints.do")
    _touch(run / "collateral" / "dofiles" / f"{DESIGN}.input_variables.do")
    _touch(run / "sage" / "WORK" / "proj_common" / "atpg_files" / f"{DESIGN}.nofaults.do")
    _touch(root / "sd.reopen",
           "/bin/echo -proj demoproj/REL9 -cfg other.cth -ward . -x '$SETUP -w $x'\n")
    mode = _mode(run)
    return {"root": str(root), "run": str(run), "mode": mode,
            "work": os.path.dirname(mode)}


# ---------------------------------------------------------------------------
# Finding the run and its inputs
# ---------------------------------------------------------------------------
def test_the_mode_folder_is_found_from_any_level_of_the_run(ward):
    for folder in (ward["root"], os.path.join(ward["root"], "runs"), ward["run"],
                   ward["work"], ward["mode"],
                   os.path.join(ward["mode"], "faultlist"),
                   os.path.join(ward["mode"], "tsdb_outdir", "logic_test_cores")):
        assert find_run_modes(folder) == [ward["mode"]], folder


def test_a_folder_that_is_not_a_run_gives_nothing(tmp_path, ward):
    plain = tmp_path / "reports"
    plain.mkdir()
    assert find_run_modes(str(plain)) == []
    assert find_run_modes(str(tmp_path / "missing")) == []
    assert find_run_modes("") == []
    assert discover_run(str(plain)).mode == ""
    # A drop must not turn a folder inside a run into "the run".
    assert find_run_modes(os.path.join(ward["mode"], "faultlist"), climb=False) == []


def test_the_run_names_its_netlist_fault_list_and_constraints(ward):
    run = discover_run(ward["root"])
    assert run.mode == ward["mode"] and run.modes == [ward["mode"]]
    assert run.netlist.path == os.path.join(ward["run"], f"{DESIGN}.v")
    assert os.path.basename(run.faults.path) == f"{ID}.disposition.flist.mtfi.gz"
    assert "written after fault disposition" in run.faults.reason
    assert run.faults.note.startswith("Filled from the run folder")
    assert run.constraints.path.endswith(f"{DESIGN}.user_constraints.do")


def test_wrappers_and_abstracts_are_not_the_netlist(ward):
    assert find_netlist(ward["mode"]).path == os.path.join(ward["run"], f"{DESIGN}.v")
    _touch(os.path.join(ward["mode"], "netlist", f"{DESIGN}.v.gz"))
    assert find_netlist(ward["mode"]).path.endswith(
        os.path.join("netlist", f"{DESIGN}.v.gz")), "the mode's own netlist wins"


def test_waiver_blocks_are_never_offered_as_the_fault_list(ward):
    run = discover_run(ward["mode"])
    names = {os.path.basename(p) for p in [run.faults.path, *run.faults.alternatives]}
    assert not any("dispo_faults" in n or "AU.DISPOSITION" in n for n in names)
    assert f"{ID}.faults.mtfi.gz" in names and f"{ID}_ph2.faults.gz" in names


def test_of_two_formats_of_one_list_the_mtfi_one_is_chosen(tmp_path):
    run = tmp_path / "r"
    mode = _mode(run, faults=[f"{ID}_ph3.faults.mtfi.gz", f"{ID}_ph3.faults.gz"])
    newer = os.path.join(mode, "faultlist", f"{ID}_ph3.faults.gz")
    later = time.time() + 50
    os.utime(newer, (later, later))
    assert discover_run(mode).faults.path.endswith("_ph3.faults.mtfi.gz")


def test_a_squashed_design_name_is_recognised_from_the_netlist(ward):
    netlist = os.path.join(ward["run"], "sage", "netlist", f"{DESIGN}.v")
    choice = find_fault_list(netlist)
    assert choice is not None, "lists above the netlist must match by name"
    assert os.path.basename(choice.path) == f"{ID}.disposition.flist.mtfi.gz"
    assert "none there is named after" not in choice.reason


def test_a_run_that_keeps_its_netlist_in_the_mode_folder_is_read_too(tmp_path):
    """The other layout: netlist under the mode, ``.fd`` list, one shared dofile."""
    work = tmp_path / "wa" / "runs" / "blk" / "9.9" / "sage_atpg" / "sage" / "WORK"
    mode = work / "scan_min"
    netlist = _touch(mode / "netlist" / "blk.v.gz")
    _touch(mode / "netlist" / "README")
    for name in ("blk.edt.sa.a0.atpg.faults.fd.gz", "blk.edt.sa.a0.atpg.ph2.faults.gz",
                 "blk.edt.sa.a0.atpg.faults.fd.del.gz", "blk.detected.faults.gz",
                 ".blk.au.disposition.faults.gz", "blk.faults.gz"):
        _touch(mode / "faultlist" / name)
    (mode / "tsdb_outdir").mkdir()
    dofile = _touch(work / "proj_common" / "atpg_files" / "blk.do")
    _touch(tmp_path / "wa" / "runs" / "blk" / "9.9" / "sage_atpg" / "blk.v")
    run = discover_run(str(tmp_path / "wa"))
    assert run.mode == str(mode)
    assert run.netlist.path == netlist
    assert os.path.basename(run.faults.path) == "blk.edt.sa.a0.atpg.faults.fd.gz"
    assert {os.path.basename(p) for p in run.faults.alternatives} == {
        "blk.edt.sa.a0.atpg.ph2.faults.gz", "blk.faults.gz"}
    assert run.constraints.path == dofile


def test_the_newest_mode_is_opened_and_another_can_be_asked_for(ward):
    older = time.time() - 500
    os.utime(ward["mode"], (older, older))
    second = _mode(ward["run"], mode="delay_edt",
                   faults=[f"{ID}.disposition.flist.mtfi.gz"])
    run = discover_run(ward["root"])
    assert run.modes == [second, ward["mode"]]
    assert run.mode == second
    assert discover_run(ward["root"], mode="scan_edt").mode == ward["mode"]
    assert discover_run(ward["root"], mode=ward["mode"]).mode == ward["mode"]


# ---------------------------------------------------------------------------
# The profile vocabulary that reloads such a run
# ---------------------------------------------------------------------------
PROFILE = {
    "name": "demo",
    "display_name": "Demo Project",
    "psetup": {"executable": "/bin/echo", "proj": "demoproj/REL1",
               "cfg": "demo.cth", "reopen_file": "sd.reopen",
               "proj_match": ["demoproj/*"]},
    "environment": {"DEMO_LICENSE_SERVER": "1717@licsrv.example.com"},
    "tool": {"executable": "/bin/echo"},
    "heavy_enabled": False,
    "phases": {"default": "ph1",
               "glob": "tsdb_outdir/logic_test_cores/*.logic_test_core",
               "regex": "_(ph[0-9]+|dbg)\\.logic_test_core$"},
    "options": [{"key": "patterns", "label": "Load the patterns"},
                {"key": "procs", "label": "Load the procedures"}],
    "commands": {
        "context": "set_context patterns -scan",
        "load": [
            {"key": "tsdb", "kind": "dir", "command": "open_tsdb",
             "label": "Tool database", "run_dir_glob": "tsdb_outdir"},
            {"key": "access", "kind": "replay", "command": "set_access_code -code",
             "label": "Reload dofile", "required": False,
             "pattern": "^\\s*set_access_code\\s+-code\\s+(\\S+)\\s*$",
             "run_dir_glob": "do/load_flat_model.do"},
            {"key": "drc", "kind": "static",
             "command": "set_drc_handling ICL134 warning"},
            {"key": "icl", "command": "read_icl", "label": "ICL file",
             "run_dir_glob": "tsdb_outdir/dft_inserted_designs/*/*.icl"},
            {"key": "flat_model", "command": "read_flat_model",
             "label": "Flat model",
             "run_dir_glob": ["tsdb_outdir/logic_test_cores/*_{phase}.logic_test_core/*/*.flat.*",
                              "model/*_postDRC.flat.*"]},
            {"key": "faults", "command": "read_faults", "label": "Fault list",
             "switches": ["-retain"],
             "exclude": ["*dispo_faults*", "*_ph[0-9].faults*"],
             "run_dir_glob": ["faultlist/*.disposition.flist.mtfi.gz",
                              "faultlist/*.faults.mtfi.gz"]},
            {"key": "patterns", "command": "read_patterns", "label": "Patterns",
             "option": "patterns",
             "run_dir_glob": "tsdb_outdir/logic_test_cores/*_{phase}.logic_test_core/*/*.patdb"},
            {"key": "cache", "kind": "static", "option": "procs",
             "label": "Procedure cache",
             "command": "set ::env(CACHE_DIR) {run_dir}/debug/cache"},
            {"key": "procs", "command": "source", "label": "Procedures",
             "option": "procs", "default": "PROCS_FILE"},
        ],
        "open": "open_visualizer",
    },
    "control": {"enabled": False},
    "terminal_preference": ["xterm"],
}


def _profile(tmp_path, **changes):
    data = json.loads(json.dumps(PROFILE))
    procs = _touch(tmp_path / "team" / "procs.tcl")
    data["commands"]["load"][-1]["default"] = procs
    data.update(changes)
    return ToolProfile.from_dict(data)


@pytest.fixture()
def profile(tmp_path):
    return _profile(tmp_path)


def test_an_unknown_kind_and_a_replay_without_pattern_are_refused():
    load = [{"key": "a", "command": "x", "kind": "weird"}]
    with pytest.raises(ProfileError, match="unknown kind"):
        ToolProfile.from_dict({"name": "p", "commands": {"load": load}})
    load = [{"key": "a", "command": "x", "kind": "replay"}]
    with pytest.raises(ProfileError, match="needs a pattern"):
        ToolProfile.from_dict({"name": "p", "commands": {"load": load}})


def test_a_plain_load_command_round_trips_unchanged():
    data = {"key": "icl", "command": "read_icl", "label": "ICL file",
            "switches": [], "required": True, "run_dir_glob": "icl/*.icl"}
    profile = ToolProfile.from_dict({"name": "p", "commands": {"load": [data]}})
    assert profile.commands.load[0].as_dict() == data


def test_the_run_directory_fills_every_path_of_the_default_phase(profile, ward):
    found, warnings = derive_paths_from_run_dir(profile, ward["mode"])
    assert warnings == []
    assert sorted(found) == ["access", "faults", "flat_model", "icl", "tsdb"]
    assert found["tsdb"] == os.path.join(ward["mode"], "tsdb_outdir")
    # Two names of one file are one match, and the real file is the one kept.
    assert os.path.basename(found["icl"]) == "blkcorea.icl"
    assert "_ph1.logic_test_core" in found["flat_model"]
    assert found["flat_model"].endswith("blkcorea_42.flat.zst")
    assert found["faults"].endswith(".disposition.flist.mtfi.gz")
    assert guess_run_dir(profile, found["faults"]) == ward["mode"]


def test_the_phase_and_the_options_choose_what_is_filled(profile, ward):
    assert phases_in_run(profile, ward["mode"]) == ["dbg", "ph1", "ph2"]
    found, warnings = derive_paths_from_run_dir(
        profile, ward["mode"], "ph2", {"patterns": True, "procs": True})
    assert warnings == []
    assert "_ph2.logic_test_core" in found["flat_model"]
    assert found["patterns"].endswith("_ph2_stuck.patdb")
    assert found["procs"] == profile.load_command("procs").default


def test_a_later_pattern_is_used_when_the_first_matches_nothing(profile, ward):
    shutil.rmtree(os.path.join(ward["mode"], "tsdb_outdir", "logic_test_cores"))
    os.remove(os.path.join(ward["mode"], "faultlist", f"{ID}.disposition.flist.mtfi.gz"))
    found, warnings = derive_paths_from_run_dir(profile, ward["mode"])
    assert found["flat_model"].endswith("blkcorea_postDRC.flat.gz")
    # The per-phase lists are excluded, so the final one is the only match.
    assert os.path.basename(found["faults"]) == f"{ID}.faults.mtfi.gz"
    assert warnings == []


def test_an_ambiguous_match_is_still_reported(profile, ward):
    dft = os.path.join(ward["mode"], "tsdb_outdir", "dft_inserted_designs",
                       f"{DESIGN}_gen.dft_inserted_design")
    _touch(os.path.join(dft, "another.icl"))
    _found, warnings = derive_paths_from_run_dir(profile, ward["mode"])
    assert any("ICL file: 2 files matched" in w for w in warnings)


def _inputs(profile, ward, **options):
    found, _ = derive_paths_from_run_dir(profile, ward["mode"], "", options)
    return VisualizerInputs(paths=found, run_dir=ward["mode"], options=options)


def test_the_commands_follow_the_profile_order_and_kinds(profile, ward):
    commands = build_commands(profile, _inputs(profile, ward))
    heads = [c.split()[0] for c in commands]
    assert heads == ["set_context", "open_tsdb", "apply", "set_drc_handling",
                     "read_icl", "read_flat_model", "read_faults",
                     "open_visualizer"]
    assert commands[1] == "open_tsdb {" + os.path.join(ward["mode"], "tsdb_outdir") + "}"
    assert commands[3] == "set_drc_handling ICL134 warning"
    assert commands[6].endswith("} -retain")


def test_an_option_switches_its_commands_on(profile, ward):
    off = build_commands(profile, _inputs(profile, ward))
    assert not any(c.startswith(("read_patterns", "source", "set ::env")) for c in off)
    on = build_commands(profile, _inputs(profile, ward, patterns=True, procs=True))
    assert any(c.startswith("read_patterns {") for c in on)
    assert f"set ::env(CACHE_DIR) {ward['mode']}/debug/cache" in on
    assert on.index(next(c for c in on if c.startswith("source {"))) \
        < on.index("open_visualizer")
    inputs = _inputs(profile, ward, patterns=True)
    del inputs.paths["patterns"]
    assert "Patterns" in missing_inputs(profile, inputs, environ={})
    with pytest.raises(LaunchInputError, match="Patterns is required"):
        build_commands(profile, inputs)


def test_a_static_command_needs_a_run_directory_it_can_name_bare(profile, ward, tmp_path):
    inputs = _inputs(profile, ward, procs=True)
    inputs.run_dir = ""
    with pytest.raises(LaunchInputError, match="needs the ATPG run directory"):
        build_commands(profile, inputs)
    odd = tmp_path / "odd [dir]"
    odd.mkdir()
    inputs.run_dir = str(odd)
    with pytest.raises(LaunchInputError, match="cannot be quoted safely"):
        build_commands(profile, inputs)


def test_a_folder_is_required_where_the_command_takes_one(profile, ward):
    inputs = _inputs(profile, ward)
    inputs.paths["tsdb"] = inputs.paths["icl"]
    with pytest.raises(LaunchInputError, match="not a directory"):
        build_commands(profile, inputs)
    checks = {c.label: c for c in vis.launch_health(profile, inputs, environ={})}
    assert not checks["Tool database"].ok


def test_the_replayed_value_never_reaches_the_generated_text(profile, ward, tmp_path):
    inputs = _inputs(profile, ward)
    assert SECRET not in build_dofile(profile, inputs)
    assert SECRET not in "\n".join(vis.describe_chain(profile, inputs, environ={}))
    bundle = write_launch_bundle(profile, inputs, dest_dir=str(tmp_path / "b"),
                                 terminal=TERMINAL, environ={})
    for path in (bundle.dofile_path, bundle.tessent_script_path,
                 bundle.psetup_script_path):
        assert SECRET not in Path(path).read_text(encoding="utf-8")
    assert SECRET not in json.dumps(bundle.as_dict())


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="needs tclsh")
@pytest.mark.parametrize("value", [SECRET, "[pwd]", "$env(HOME)", "a;b"])
def test_the_replay_passes_the_value_as_data(profile, ward, tmp_path, value):
    """Run the generated Tcl: the command gets the value, unevaluated."""
    dofile = os.path.join(ward["mode"], "do", "load_flat_model.do")
    _touch(dofile, f"# header\n   set_access_code -code {value} \nother\n")
    replay = next(c for c in build_commands(profile, _inputs(profile, ward))
                  if c.startswith("apply"))
    out = tmp_path / "got.txt"
    script = tmp_path / "run.tcl"
    script.write_text(
        "proc set_access_code {args} {\n"
        f"    set fh [open {{{out}}} w]\n"
        "    puts -nonewline $fh \"[llength $args]|[lindex $args 0]|[lindex $args 1]\"\n"
        "    close $fh\n"
        "}\n" + replay + "\n", encoding="utf-8")
    done = subprocess.run(["tclsh", str(script)], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    assert out.read_text(encoding="utf-8") == f"2|-code|{value}"


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="needs tclsh")
def test_a_dofile_without_the_command_runs_nothing(profile, ward, tmp_path):
    dofile = os.path.join(ward["mode"], "do", "load_flat_model.do")
    _touch(dofile, "set_access_code -code two words\nset_context x\n")
    replay = next(c for c in build_commands(profile, _inputs(profile, ward))
                  if c.startswith("apply"))
    script = tmp_path / "run.tcl"
    script.write_text("proc set_access_code {args} { error called }\n"
                      + replay + "\n", encoding="utf-8")
    done = subprocess.run(["tclsh", str(script)], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    assert "no set_access_code line found" in done.stdout


def test_the_netbatch_launch_is_refused_where_the_profile_disables_it(
        profile, ward, tmp_path):
    inputs = _inputs(profile, ward)
    inputs.heavy = True
    with pytest.raises(LaunchInputError, match="does not offer the Netbatch"):
        write_launch_bundle(profile, inputs, dest_dir=str(tmp_path / "b"),
                            environ={})


# ---------------------------------------------------------------------------
# The setup a workarea recorded for itself
# ---------------------------------------------------------------------------
def _tool(root, version):
    path = Path(root) / "tools" / version / "bin" / "setup"
    _touch(path, "#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_the_workarea_record_gives_project_config_and_wrapper(profile, ward):
    setup = read_ward_setup(profile, ward["mode"])
    assert setup.path == os.path.join(ward["root"], "sd.reopen")
    assert (setup.proj, setup.cfg) == ("demoproj/REL9", "other.cth")
    assert setup.executable == "/bin/echo" and setup.note == ""
    assert read_ward_setup(profile, os.path.dirname(ward["root"])) is None


def test_only_another_version_of_the_profiles_wrapper_is_taken(tmp_path, ward):
    own = _tool(tmp_path, "1.0")
    newer = _tool(tmp_path, "2.0")
    profile = _profile(tmp_path, psetup=dict(PROFILE["psetup"], executable=own))
    record = Path(ward["root"]) / "sd.reopen"

    record.write_text(f"{newer} -proj demoproj/REL9 -cfg c.cth\n", encoding="utf-8")
    assert read_ward_setup(profile, ward["mode"]).executable == newer

    record.write_text(f"{os.path.dirname(newer)}/gone -proj demoproj/REL9\n",
                      encoding="utf-8")
    setup = read_ward_setup(profile, ward["mode"])
    assert setup.executable == "" and "not a version" in setup.note

    missing = newer.replace("2.0", "3.0")
    record.write_text(f"{missing} -proj demoproj/REL9\n", encoding="utf-8")
    setup = read_ward_setup(profile, ward["mode"])
    assert setup.executable == "" and "not available" in setup.note
    assert setup.proj == "demoproj/REL9", "the project is still taken"

    record.write_text("/bin/sh -proj demoproj/REL9\n", encoding="utf-8")
    assert read_ward_setup(profile, ward["mode"]).executable == ""

    record.write_text(f"{newer} -proj 'bad proj;rm'\n", encoding="utf-8")
    assert read_ward_setup(profile, ward["mode"]) is None


def test_the_launch_enters_the_workareas_wrapper_but_no_foreign_one(tmp_path, ward):
    own = _tool(tmp_path, "1.0")
    newer = _tool(tmp_path, "2.0")
    profile = _profile(tmp_path, psetup=dict(PROFILE["psetup"], executable=own))
    inputs = VisualizerInputs(proj="demoproj/REL9", setup_executable=newer)
    script = build_psetup_script(profile, inputs, "/tmp/inner.csh")
    assert f"'{newer}' -proj 'demoproj/REL9'" in script
    assert f"'{own}'" in build_psetup_script(
        profile, VisualizerInputs(proj="demoproj/REL9"), "/tmp/inner.csh")
    inputs.setup_executable = "/bin/sh"
    with pytest.raises(LaunchInputError, match="not a version"):
        build_psetup_script(profile, inputs, "/tmp/inner.csh")
    checks = vis.launch_health(profile, inputs, environ={})
    assert any(c.label == "Project setup wrapper" and not c.ok for c in checks)


def test_the_profile_is_picked_from_the_project_the_workarea_names(tmp_path, ward):
    demo = _profile(tmp_path)
    other = _profile(tmp_path, name="other", psetup=dict(
        PROFILE["psetup"], proj="otherproj/R1", proj_match=["otherproj/*"]))
    plain = _profile(tmp_path, name="plain", psetup={"executable": "/bin/echo"})
    assert match_profile([plain, other, demo], ward["mode"]) is demo
    assert match_profile([plain, other], ward["mode"]) is None
    assert match_profile([demo], str(tmp_path)) is None


# ---------------------------------------------------------------------------
# The shipped profiles
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["ttlc", "hml"])
def test_a_shipped_profile_reads_the_workarea_record(name):
    profile = read_profile_file(str(REPO / "profiles" / f"{name}.json"))
    assert profile.name == name and not profile.is_template
    assert profile.psetup.reopen_file and profile.psetup.proj_match
    assert profile.psetup.executable and profile.psetup.proj and profile.psetup.cfg
    assert profile.tool.executable.endswith("/bin/tessent")
    assert {"icl", "flat_model", "faults"} <= set(profile.load_keys)
    assert all(profile.load_command(k).run_dir_globs
               for k in ("icl", "flat_model", "faults"))


def test_the_shipped_profiles_serve_different_projects():
    profiles = [read_profile_file(str(p))
                for p in sorted((REPO / "profiles").glob("*.json"))]
    for profile in profiles:
        own = profile.psetup.proj
        claimed = [p.name for p in profiles
                   if any(fnmatch.fnmatchcase(own, g)
                          for g in p.psetup.proj_match)]
        assert claimed == [profile.name], (profile.name, claimed)


def test_no_shipped_profile_carries_an_access_code():
    for path in (REPO / "profiles").glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"-code\s+[A-Za-z0-9+/=]{16,}", text), path.name
        profile = read_profile_file(str(path))
        for entry in profile.commands.load:
            if "access_code" in entry.command:
                assert entry.kind == "replay", path.name


# ---------------------------------------------------------------------------
# The Visualizer tab
# ---------------------------------------------------------------------------
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

OTHER = {
    "name": "other",
    "display_name": "Other Project",
    "psetup": {"executable": "/bin/echo", "proj": "otherproj/R1",
               "cfg": "o.cth", "proj_match": ["otherproj/*"]},
    "environment": {"OTHER_LICENSE_SERVER": "1717@other.example.com"},
    "tool": {"executable": "/bin/echo"},
    "commands": {
        "context": "set_context pattern -scan",
        "load": [
            {"key": "icl", "command": "read_icl", "label": "ICL file",
             "run_dir_glob": "tsdb_outdir/dft_inserted_designs/*/*.icl"},
            {"key": "faults", "command": "read_faults", "label": "Fault list",
             "run_dir_glob": "faultlist/*.disposition.flist.mtfi.gz"},
        ],
        "open": "open_visualizer",
    },
}


@pytest.fixture()
def profile_dir(tmp_path, monkeypatch):
    directory = tmp_path / "profiles"
    directory.mkdir()
    demo = json.loads(json.dumps(PROFILE))
    demo["commands"]["load"][-1]["default"] = _touch(tmp_path / "team" / "procs.tcl")
    (directory / "demo.json").write_text(json.dumps(demo), encoding="utf-8")
    (directory / "other.json").write_text(json.dumps(OTHER), encoding="utf-8")
    monkeypatch.setenv("ATPG_TOOL_PROFILES", str(directory))
    return directory


@pytest.fixture()
def panel(profile_dir):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from atpg_coverage_debug_agent.gui.visualizer_panel import VisualizerPanel

    QApplication.instance() or QApplication([])
    widget = VisualizerPanel()
    widget.select_profile("other")
    yield widget
    widget.stop_log_tail()


def test_a_workarea_fills_the_whole_launch_form(panel, ward):
    assert panel.proj_edit.text() == "otherproj/R1"
    assert not panel.heavy_check.isHidden()
    panel.run_dir_row.set_path(ward["root"])
    assert panel.on_fill_from_run_dir() is True
    assert panel.current_profile_name() == "demo"
    assert "Profile set to Demo Project" in panel.status_label.text()
    assert panel.run_dir_row.path() == ward["mode"]
    assert panel.proj_edit.text() == "demoproj/REL9"
    assert panel.cfg_edit.text() == "other.cth"
    assert panel.licence_edit.text() == "1717@licsrv.example.com"
    assert not panel.setup_note.isHidden()
    assert os.path.join(ward["root"], "sd.reopen") in panel.setup_note.text()
    assert panel.heavy_check.isHidden(), "this profile offers no Netbatch launch"
    inputs = panel.current_inputs()
    assert inputs.setup_executable == "/bin/echo" and inputs.heavy is False
    assert inputs.run_dir == ward["mode"] and inputs.phase == "ph1"
    assert set(inputs.paths) == {"tsdb", "access", "icl", "flat_model", "faults"}
    assert "drc" not in panel._path_rows, "a static command has no path box"
    assert SECRET not in panel.commands_view.toPlainText()


def test_a_project_the_user_typed_is_kept_and_flagged(panel, ward):
    panel.proj_edit.setText("mine/X")
    panel.set_run_folder(ward["run"])
    assert panel.proj_edit.text() == "mine/X"
    assert "is not the workarea's (demoproj/REL9)" in panel.setup_note.text()


def test_the_phase_and_the_options_drive_the_paths(panel, ward):
    panel.set_run_folder(ward["mode"])
    assert not panel.phase_combo.isHidden()
    assert [panel.phase_combo.itemText(i)
            for i in range(panel.phase_combo.count())] == ["dbg", "ph1", "ph2"]
    assert panel.current_phase() == "ph1"
    patterns = panel._path_rows["patterns"]
    assert patterns.isHidden() and not patterns.path()
    assert "read_patterns" not in panel.commands_view.toPlainText()

    panel._option_checks["patterns"].setChecked(True)
    assert not patterns.isHidden()
    assert patterns.path().endswith("_ph1_stuck.patdb")
    assert "read_patterns {" in panel.commands_view.toPlainText()

    panel.phase_combo.setCurrentIndex(panel.phase_combo.findText("ph2"))
    assert patterns.path().endswith("_ph2_stuck.patdb")
    assert "_ph2.logic_test_core" in panel._path_rows["flat_model"].path()

    panel._option_checks["procs"].setChecked(True)
    text = panel.commands_view.toPlainText()
    assert f"set ::env(CACHE_DIR) {ward['mode']}/debug/cache" in text
    assert not [c for c in panel.refresh_health() if not c.ok and c.blocking
                and c.label not in ("Terminal emulator", "X display")]


def test_the_run_choices_survive_a_restart(panel, ward):
    panel.set_run_folder(ward["root"])
    panel._option_checks["patterns"].setChecked(True)
    panel.phase_combo.setCurrentIndex(panel.phase_combo.findText("ph2"))
    saved = json.loads(json.dumps(panel.export_settings()))
    assert saved["setup_executable"] == "/bin/echo"
    assert saved["options"] == {"patterns": True, "procs": False}
    panel._option_checks["patterns"].setChecked(False)
    panel.phase_combo.setCurrentIndex(panel.phase_combo.findText("ph1"))
    panel._setup_executable = ""
    panel.import_settings(saved)
    assert panel.current_options() == {"patterns": True, "procs": False}
    assert panel.current_phase() == "ph2"
    assert panel.current_inputs().setup_executable == "/bin/echo"
    assert panel._path_rows["patterns"].path().endswith("_ph2_stuck.patdb")


def test_choosing_another_profile_drops_the_first_ones_setup(panel, ward):
    panel.set_run_folder(ward["root"])
    assert panel.current_profile_name() == "demo"
    panel.select_profile("other")
    assert panel.current_profile_name() == "other", "the user's choice stands"
    assert panel.current_inputs().setup_executable == ""
    assert panel.proj_edit.text() == "otherproj/R1"
    assert panel.licence_edit.text() == "1717@other.example.com"
    assert panel.setup_note.isHidden() and panel.phase_combo.isHidden()
    assert panel.current_options() == {} and not panel.heavy_check.isHidden()
    assert sorted(panel._path_rows) == ["faults", "icl"]
    assert panel._path_rows["icl"].path().endswith("blkcorea.icl")


def test_several_modes_are_offered_and_switching_refills(panel, ward):
    older = time.time() - 500
    os.utime(ward["mode"], (older, older))
    second = _mode(ward["run"], mode="delay_edt",
                   faults=[f"{ID}.disposition.flist.mtfi.gz"])
    panel.set_run_folder(ward["root"])
    assert panel.run_dir_row.path() == second
    assert not panel.atpg_mode_combo.isHidden()
    assert panel.atpg_mode_combo.count() == 2
    panel.atpg_mode_combo.setCurrentIndex(panel.atpg_mode_combo.findData(ward["mode"]))
    assert panel.run_dir_row.path() == ward["mode"]
    assert panel._path_rows["faults"].path().startswith(ward["mode"])
    assert panel.atpg_mode_combo.count() == 2, "the sibling stays on offer"


# ---------------------------------------------------------------------------
# The main window
# ---------------------------------------------------------------------------
@pytest.fixture()
def window(tmp_path, monkeypatch, profile_dir):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from atpg_coverage_debug_agent.config import settings as settings_mod
    from atpg_coverage_debug_agent.gui import main_window as mw
    from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    win = mw.MainWindow()
    win._discovery_sync = True
    yield win
    win.agent_panel.shutdown()
    win.close()


def test_opening_a_run_fills_the_inputs_and_the_visualizer(window, ward):
    window.open_run_folder(ward["root"])
    assert window.netlist_picker.path() == os.path.join(ward["run"], f"{DESIGN}.v")
    assert window.netlist_picker.is_auto
    faults = window.faults_picker
    assert faults.path().endswith(f"{ID}.disposition.flist.mtfi.gz")
    assert faults.is_auto and not faults.alt_btn.isHidden()
    assert "Filled from the run folder" in faults.note.text()
    assert window.constraints_picker.path().endswith(
        f"{DESIGN}.user_constraints.do")
    vis_panel = window.visualizer_panel
    assert vis_panel.run_dir_row.path() == ward["mode"]
    assert vis_panel.current_profile_name() == "demo"
    assert vis_panel._path_rows["faults"].path() == faults.path()
    assert window.run_mode_btn.isHidden()
    assert window.run_mode_menu_model() == [("scan_edt   (open)", ward["mode"])]


def test_a_dropped_run_folder_is_opened_not_written_to(window, ward, tmp_path):
    result = window.handle_dropped_paths([ward["run"]])
    assert result == {"run": ward["run"]}
    assert window.outdir_picker.path() != ward["run"]
    assert window.faults_picker.path().endswith(".disposition.flist.mtfi.gz")
    plain = tmp_path / "reports"
    plain.mkdir()
    assert window.handle_dropped_paths([str(plain)]) == {"outdir": str(plain)}
    assert window.faults_picker.path().endswith(".disposition.flist.mtfi.gz")


def test_a_folder_without_a_run_leaves_the_inputs_alone(window, ward, tmp_path):
    mine = _touch(tmp_path / "mine.faults")
    window.faults_picker.set_path(mine)
    plain = tmp_path / "reports"
    plain.mkdir()
    window.open_run_folder(str(plain))
    assert window.faults_picker.path() == mine
    assert window.visualizer_panel.run_dir_row.path() != str(plain)


def test_a_run_replaces_inputs_it_does_not_have(window, ward, tmp_path):
    window.constraints_picker.set_path(_touch(tmp_path / "old_design.do"))
    os.remove(os.path.join(ward["run"], "collateral", "dofiles",
                           f"{DESIGN}.user_constraints.do"))
    window.open_run_folder(ward["mode"])
    assert window.constraints_picker.path() == "", "it belonged to another run"
    assert window.faults_picker.path().endswith(".disposition.flist.mtfi.gz")


def test_the_reports_of_what_the_tool_applied_are_announced(window, ward):
    for phase in ("ph1", "ph2"):
        _touch(os.path.join(ward["mode"], "reports",
                            f"{ID}.{phase}.pin_constraints_report.txt"))
    window.open_run_folder(ward["root"])
    note = window.constraints_picker.note.text()
    assert "2 report(s)" in note and "(2 ATPG phases)" in note
    assert "which of them it set" in note
    os.remove(os.path.join(ward["run"], "collateral", "dofiles",
                           f"{DESIGN}.user_constraints.do"))
    window.open_run_folder(ward["mode"])
    picker = window.constraints_picker
    assert picker.path() == "" and not picker.note.isHidden()
    assert "2 report(s)" in picker.note.text()
    assert "which of them it set" not in picker.note.text()


def test_another_mode_of_the_run_can_be_opened(window, ward):
    older = time.time() - 500
    os.utime(ward["mode"], (older, older))
    second = _mode(ward["run"], mode="delay_edt",
                   faults=[f"{ID}.disposition.flist.mtfi.gz"])
    window.open_run_folder(ward["root"])
    assert not window.run_mode_btn.isHidden()
    assert window.run_mode_menu_model() == [
        ("delay_edt   (open)", second), ("scan_edt", ward["mode"])]
    assert window.faults_picker.path().startswith(second)
    window.open_run_folder(ward["root"], ward["mode"])
    assert window.faults_picker.path().startswith(ward["mode"])
    assert window.visualizer_panel.run_dir_row.path() == ward["mode"]
    assert window.run_mode_menu_model()[1] == ("scan_edt   (open)", ward["mode"])


def test_the_run_folder_command_is_in_the_menu_and_the_shortcut_table(window):
    from atpg_coverage_debug_agent.gui import shortcuts
    assert shortcuts.keys("open_run") == "Ctrl+Shift+O"
    labels = [e.label for e in window.palette_entries("run folder")]
    assert any("Open Run Folder" in label for label in labels)
