"""Build the command chain that opens the vendor viewer on the analysed design.

Nothing in this module runs anything.  It produces three artefacts and an argv:

``visualizer.dofile``
    the tool commands -- context, the design-loading commands, open the viewer.
``tessent_launch.csh``
    sets the licence environment, then execs the tool with that dofile.
``psetup_launch.csh``
    enters the project setup and runs the inner script inside it, then holds the
    window open so a setup failure is readable instead of a window that blinks
    out of existence.  When the GUI already runs inside that project setup
    (the profile's ``psetup.active_env`` markers are set), the setup is not
    entered again and the inner script runs directly.

In heavy mode the project setup runs ``heavy_submit.csh`` instead, which hands
``heavy_remote.csh`` to Netbatch; that opens an xterm on the heavy machine and
runs the same ``tessent_launch.csh`` there.

Every value that reaches a generated file is validated first.  Paths are
brace-quoted for Tcl and single-quoted for the shell; the argv handed to the
terminal is a list, never a command string, so no shell parses it.
"""

from __future__ import annotations

import datetime
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import socket
import stat
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .live_session import (
    PORT_FILE, TOKEN_FILE, InspectAction, build_listener_tcl, local_addresses,
    new_token,
)
from .profiles import (
    FAULT_PLACEHOLDER, KIND_DIR, KIND_REPLAY, KIND_STATIC, PHASE_PLACEHOLDER,
    RUN_DIR_PLACEHOLDER, STUCK_PLACEHOLDER, LoadCommand, ToolProfile,
)
from .terminals import TerminalSpec, display_available, find_terminal

#: Characters that would break out of a Tcl brace-quoted word.
_TCL_BREAKERS = "{}\\"

#: Characters that would break out of a shell single-quoted word, plus the
#: control characters that have no business in a path.
_SHELL_BREAKERS = "'\"\n\r\t\0"

#: Shell metacharacters.  Quoting already neutralises these, but a real file
#: path never contains them, so refusing them keeps a typo from ever reaching a
#: shell that quotes differently than we expect.
_PATH_UNSAFE = ";|&<>$`()!*?"

#: A project or config token: conservative, and wide enough for "proj/branch".
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._/@:+-]+$")

#: ``port@host`` pairs separated by colons.
_LICENCE_RE = re.compile(
    r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+(?::[A-Za-z0-9._-]+@[A-Za-z0-9._-]+)*$")

#: A shell environment variable name.
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: A stuck-at value, as it appears in a fault list.
_STUCK_RE = re.compile(r"^[01]$")

#: One word of a tool command taken from a profile.
_COMMAND_WORD_RE = re.compile(r"^[A-Za-z0-9_:.-]+$")

#: How far above a run directory the workarea's setup record is looked for.
MAX_WARD_LEVELS = 10

DOFILE_NAME = "visualizer.dofile"
TESSENT_SCRIPT_NAME = "tessent_launch.csh"
PSETUP_SCRIPT_NAME = "psetup_launch.csh"
LOG_NAME = "tessent.log"
HEAVY_SUBMIT_SCRIPT_NAME = "heavy_submit.csh"
HEAVY_REMOTE_SCRIPT_NAME = "heavy_remote.csh"
#: Heavy mode: nbjob's own output, which carries the job id.
HEAVY_JOB_FILE = "nbjob.out"

#: The Netbatch submission used by heavy mode; the payload script is appended.
HEAVY_NBJOB_ARGV = (
    "nbjob", "run",
    "--target", "zsc28_express",
    "--qslot", "/cdg/be/ttl/compute/dfx",
    "--class", "SLES15SP4&&1C&&2047G",
)
HEAVY_SHELL = "/bin/csh"
HEAVY_XTERM = "/usr/bin/xterm"

#: ``Your job has been queued (JobID 17785443, Class ..., Queue ..., Slot ...)``
_JOB_ID_RE = re.compile(r"\bJobID\s+(\d+)")

#: An X display value: ``host:N[.S]`` or ``:N[.S]``.
_DISPLAY_RE = re.compile(r"^[A-Za-z0-9._-]*:[0-9]+(\.[0-9]+)?$")


class LaunchInputError(Exception):
    """An input cannot be placed in a generated script safely or sensibly."""


def _reject_chars(value: str, chars: str, label: str) -> None:
    bad = sorted({c for c in value if c in chars or ord(c) < 32})
    if bad:
        shown = ", ".join(repr(c) for c in bad)
        raise LaunchInputError(
            f"{label} contains character(s) that cannot be quoted safely: {shown}")


def validate_fs_path(value: str, label: str, *, require_exists: bool = True,
                     must_be_dir: bool = False) -> str:
    """Validate a filesystem path destined for a script, and return it."""
    value = (value or "").strip()
    if not value:
        raise LaunchInputError(f"{label} is required")
    _reject_chars(value, _TCL_BREAKERS + _SHELL_BREAKERS + _PATH_UNSAFE, label)
    if require_exists:
        if must_be_dir and not os.path.isdir(value):
            raise LaunchInputError(f"{label} is not a directory: {value}")
        if not must_be_dir and not os.path.isfile(value):
            raise LaunchInputError(f"{label} does not exist: {value}")
    return value


def validate_design_path(value: str, label: str) -> str:
    """Validate a hierarchical design name, e.g. a fault location.

    Bus subscripts are legitimate here, and are literal inside Tcl braces, so
    brackets are allowed where they would be rejected in a filesystem path.
    """
    value = (value or "").strip()
    if not value:
        raise LaunchInputError(f"{label} is required")
    _reject_chars(value, _TCL_BREAKERS + "\n\r\0", label)
    return value


def validate_token(value: str, label: str, *, required: bool = True) -> str:
    """Validate a project/config style token."""
    value = (value or "").strip()
    if not value:
        if required:
            raise LaunchInputError(f"{label} is required")
        return ""
    if not _TOKEN_RE.match(value):
        raise LaunchInputError(
            f"{label} may only contain letters, digits and ._/@:+- -- got: {value}")
    return value


def validate_licence(value: str, label: str = "Licence server",
                     *, required: bool = False) -> str:
    """Validate a ``port@host[:port@host...]`` licence server list."""
    value = (value or "").strip()
    if not value:
        if required:
            raise LaunchInputError(f"{label} is required")
        return ""
    if not _LICENCE_RE.match(value):
        raise LaunchInputError(
            f"{label} must be port@host, colon separated -- got: {value}")
    return value


def validate_env(env: Dict[str, str]) -> Dict[str, str]:
    """Validate environment names and values destined for ``setenv`` lines."""
    clean: Dict[str, str] = {}
    for name, value in env.items():
        name = str(name).strip()
        if not _ENV_NAME_RE.match(name):
            raise LaunchInputError(f"'{name}' is not a valid environment variable name")
        value = str(value)
        _reject_chars(value, _SHELL_BREAKERS, f"value of ${name}")
        clean[name] = value
    return clean


def quote_tcl(value: str) -> str:
    """Brace-quote *value* for Tcl, so nothing inside it is substituted."""
    _reject_chars(value, _TCL_BREAKERS, "path")
    return "{" + value + "}"


def quote_shell(value: str) -> str:
    """Single-quote *value* for the shell."""
    _reject_chars(value, _SHELL_BREAKERS, "value")
    return "'" + value + "'"


@dataclass
class VisualizerInputs:
    """The user-supplied half of a launch: what to load, and where."""

    proj: str = ""
    cfg: str = ""
    ward: str = ""
    licence_server: str = ""
    #: Design paths keyed by the profile's load-command keys.
    paths: Dict[str, str] = field(default_factory=dict)
    extra_commands: List[str] = field(default_factory=list)
    #: Run the tool on a Netbatch machine instead of this host.
    heavy: bool = False
    #: Setup wrapper recorded by the workarea; "" uses the profile's.
    setup_executable: str = ""
    #: ATPG run directory the paths came from; static commands may name it.
    run_dir: str = ""
    #: ATPG phase the phase-specific files were taken from.
    phase: str = ""
    #: The profile's per-launch options; a missing key uses its default.
    options: Dict[str, bool] = field(default_factory=dict)
    #: ``transition`` for an at-speed run; ``""`` = stuck-at.
    fault_model: str = ""

    def as_dict(self) -> Dict[str, object]:
        return {
            "proj": self.proj,
            "cfg": self.cfg,
            "ward": self.ward,
            "licence_server": self.licence_server,
            "paths": dict(self.paths),
            "extra_commands": list(self.extra_commands),
            "heavy": self.heavy,
            "setup_executable": self.setup_executable,
            "run_dir": self.run_dir,
            "phase": self.phase,
            "options": dict(self.options),
            "fault_model": self.fault_model,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VisualizerInputs":
        paths = {str(k): str(v) for k, v in dict(data.get("paths") or {}).items()}
        extra = list(data.get("extra_commands") or [])
        return cls(
            proj=str(data.get("proj", "")),
            cfg=str(data.get("cfg", "")),
            ward=str(data.get("ward", "")),
            licence_server=str(data.get("licence_server", "")),
            paths=paths,
            extra_commands=[str(c) for c in extra],
            heavy=bool(data.get("heavy", False)),
            setup_executable=str(data.get("setup_executable", "")),
            run_dir=str(data.get("run_dir", "")),
            phase=str(data.get("phase", "")),
            options={str(k): bool(v)
                     for k, v in dict(data.get("options") or {}).items()},
            fault_model=str(data.get("fault_model", "") or ""),
        )


@dataclass
class LaunchBundle:
    """The generated artefacts and the argv that runs them."""

    directory: str
    dofile_path: str
    tessent_script_path: str
    psetup_script_path: str
    log_path: str
    argv: List[str]
    terminal: str
    commands: List[str]
    warnings: List[str] = field(default_factory=list)
    #: Control-channel handles; empty when the profile disables the channel.
    port_file: str = ""
    token: str = ""
    #: True when the listener accepts approved agent scripts.
    agent_eval: bool = False
    heavy: bool = False
    #: Heavy mode only: the script project setup runs to submit the job.
    submit_script_path: str = ""
    remote_script_path: str = ""
    #: Heavy mode only: where nbjob's output (with the job id) lands.
    job_file: str = ""
    #: The launch ran inside the project setup that was already active.
    setup_reused: bool = False

    def as_dict(self) -> Dict[str, object]:
        return {
            "directory": self.directory,
            "dofile_path": self.dofile_path,
            "tessent_script_path": self.tessent_script_path,
            "psetup_script_path": self.psetup_script_path,
            "log_path": self.log_path,
            "argv": list(self.argv),
            "terminal": self.terminal,
            "commands": list(self.commands),
            "warnings": list(self.warnings),
            "port_file": self.port_file,
            "token": self.token,
            "agent_eval": self.agent_eval,
            "heavy": self.heavy,
            "submit_script_path": self.submit_script_path,
            "remote_script_path": self.remote_script_path,
            "job_file": self.job_file,
            "setup_reused": self.setup_reused,
        }


@dataclass
class ActiveSetup:
    """The project setup this process is already running inside."""

    #: The profile's marker variables that were found set.
    markers: List[str]
    proj: str = ""
    cfg: str = ""
    ward: str = ""

    def describe(self) -> str:
        parts = [f"proj {self.proj}" if self.proj else "",
                 f"cfg {self.cfg}" if self.cfg else "",
                 f"workarea {self.ward}" if self.ward else ""]
        return ", ".join(p for p in parts if p) or ", ".join(self.markers)


def _flag_value(words: Sequence[str], flag: str) -> str:
    if not flag:
        return ""
    for i, word in enumerate(words[:-1]):
        if word == flag:
            return words[i + 1]
    return ""


def detect_active_setup(profile: ToolProfile,
                        environ: Optional[Mapping[str, str]] = None,
                        ) -> Optional[ActiveSetup]:
    """The setup already in effect for this process, or None.

    Detection is profile data (``psetup.active_env``); a profile that names
    no marker variables always enters the setup.
    """
    env = os.environ if environ is None else environ
    psetup = profile.psetup
    found = [name for name in psetup.active_env if str(env.get(name, "")).strip()]
    if not found:
        return None
    active = ActiveSetup(markers=found)
    command = str(env.get(psetup.setup_cmd_env, "")) if psetup.setup_cmd_env else ""
    if command:
        try:
            words = shlex.split(command)
        except ValueError:
            words = command.split()
        active.proj = _flag_value(words, psetup.proj_flag)
        if psetup.proj_flag and not active.proj:
            # A setup without a project (e.g. Cth.ai's own) lacks the tool.
            return None
        active.cfg = _flag_value(words, psetup.cfg_flag)
        active.ward = _flag_value(words, psetup.ward_flag)
    if psetup.ward_env and str(env.get(psetup.ward_env, "")).strip():
        active.ward = str(env[psetup.ward_env]).strip()
    return active


def setup_mismatches(profile: ToolProfile, inputs: VisualizerInputs,
                     active: ActiveSetup) -> List[str]:
    """Where the active setup differs from what the form asks for."""
    wanted = [
        ("project", (inputs.proj or profile.psetup.proj).strip(), active.proj),
        ("config", (inputs.cfg or profile.psetup.cfg).strip(), active.cfg),
    ]
    differ = [f"{label} {have} (form: {want})" for label, want, have in wanted
              if want and have and want != have]
    ward = inputs.ward.strip()
    if ward and active.ward and (os.path.normpath(ward)
                                 != os.path.normpath(active.ward)):
        differ.append(f"workarea {active.ward} (form: {ward})")
    if not differ:
        return []
    return ["Already inside a project setup with " + "; ".join(differ)
            + ". It is used as is; to change it, start the GUI from the "
            "right setup or from a plain shell."]


# ---------------------------------------------------------------------------
# The setup a workarea recorded for itself
# ---------------------------------------------------------------------------
@dataclass
class WardSetup:
    """The project setup a workarea was created with, read from its record."""

    #: The record file.
    path: str
    proj: str = ""
    cfg: str = ""
    #: The recorded wrapper, or "" when it may not be used (see ``note``).
    executable: str = ""
    note: str = ""


def same_tool_family(path: str, reference: str) -> bool:
    """True when *path* is *reference* or another version of the same tool.

    The two must have the same name and depth and differ in at most one
    directory (the version), so a record cannot point the launch at an
    arbitrary program.
    """
    a = os.path.normpath(path or "").split(os.sep)
    b = os.path.normpath(reference or "").split(os.sep)
    if not path or not reference or len(a) != len(b) or a[-1] != b[-1]:
        return False
    return sum(1 for x, y in zip(a, b) if x != y) <= 1


def _setup_record(profile: ToolProfile, folder: str) -> Tuple[str, List[str]]:
    """(record file, its command line as words) at or above *folder*."""
    name = profile.psetup.reopen_file
    folder = (folder or "").strip()
    if not name or os.sep in name or not folder:
        return "", []
    current = os.path.abspath(folder)
    for _ in range(MAX_WARD_LEVELS + 1):
        candidate = os.path.join(current, name)
        if os.path.isfile(candidate):
            try:
                with open(candidate, "r", encoding="utf-8",
                          errors="replace") as handle:
                    lines = [ln.strip() for ln in handle.read(65536).splitlines()]
            except OSError:
                return "", []
            line = next((ln for ln in lines if ln and not ln.startswith("#")), "")
            try:
                words = shlex.split(line)
            except ValueError:
                words = line.split()
            return candidate, words
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return "", []


def read_ward_setup(profile: ToolProfile, folder: str) -> Optional[WardSetup]:
    """The setup recorded by the workarea *folder* belongs to, or None.

    The project and config are taken as recorded. The wrapper is taken only
    when it exists and is another version of the profile's own wrapper.
    """
    path, words = _setup_record(profile, folder)
    if not words:
        return None
    psetup = profile.psetup
    setup = WardSetup(path=path)
    for attr, flag in (("proj", psetup.proj_flag), ("cfg", psetup.cfg_flag)):
        value = _flag_value(words, flag)
        if value and _TOKEN_RE.match(value):
            setattr(setup, attr, value)
    if not setup.proj:
        return None
    recorded = words[0]
    if recorded == psetup.executable:
        setup.executable = recorded
    elif not same_tool_family(recorded, psetup.executable):
        setup.note = (f"the setup wrapper recorded there ({recorded}) is not a "
                      "version of the profile's, so the profile's is used")
    elif not (os.path.isfile(recorded) and os.access(recorded, os.X_OK)):
        setup.note = (f"the setup wrapper recorded there ({recorded}) is not "
                      "available, so the profile's is used")
    else:
        setup.executable = recorded
    return setup


def match_profile(profiles: Sequence[ToolProfile], folder: str,
                  ) -> Optional[ToolProfile]:
    """The profile whose project the workarea of *folder* was set up for."""
    for profile in profiles:
        patterns = profile.psetup.proj_match
        if not patterns or profile.is_template:
            continue
        _path, words = _setup_record(profile, folder)
        proj = _flag_value(words, profile.psetup.proj_flag) if words else ""
        if proj and any(fnmatch.fnmatchcase(proj, p) for p in patterns):
            return profile
    return None


def setup_executable(profile: ToolProfile, inputs: VisualizerInputs) -> str:
    """The setup wrapper this launch enters: the workarea's, else the profile's."""
    own = profile.psetup.executable
    recorded = (inputs.setup_executable or "").strip()
    if not recorded or recorded == own:
        if not own:
            raise LaunchInputError(
                f"profile '{profile.title}' does not name a project-setup executable")
        return own
    if not same_tool_family(recorded, own):
        raise LaunchInputError(
            f"the workarea's setup wrapper ({recorded}) is not a version of "
            f"the one profile '{profile.title}' names ({own or 'none'})")
    return recorded


def _effective_env(profile: ToolProfile, inputs: VisualizerInputs) -> Dict[str, str]:
    env = dict(profile.environment)
    licence = validate_licence(inputs.licence_server)
    if licence:
        # The profile names which variable carries the licence; if it names
        # none, fall back to the single variable it does define.
        target = next((k for k in env if "LICENSE" in k.upper() or "LICENCE" in k.upper()),
                      "")
        if target:
            env[target] = licence
    return validate_env(env)


def option_enabled(profile: ToolProfile, inputs: VisualizerInputs,
                   key: str) -> bool:
    """Whether the per-launch option *key* is on for this launch."""
    if key in inputs.options:
        return bool(inputs.options[key])
    return bool(profile.option_defaults().get(key, False))


def active_load_entries(profile: ToolProfile, inputs: VisualizerInputs,
                        ) -> List[LoadCommand]:
    """The load commands this launch runs: those not switched off by an option."""
    return [entry for entry in profile.commands.load
            if not entry.option or option_enabled(profile, inputs, entry.option)]


def _load_path(entry: LoadCommand, raw: str) -> str:
    return validate_fs_path(raw, entry.label or entry.key,
                            must_be_dir=entry.kind == KIND_DIR)


def _static_command(entry: LoadCommand, inputs: VisualizerInputs) -> str:
    text = entry.command
    if RUN_DIR_PLACEHOLDER in text:
        label = entry.label or entry.key
        run_dir = (inputs.run_dir or "").strip()
        if not run_dir:
            raise LaunchInputError(
                f"{label} needs the ATPG run directory; enter it under "
                "'Run directory'")
        run_dir = validate_fs_path(run_dir, "Run directory", must_be_dir=True)
        # The path is not brace-quoted here, so nothing Tcl reads may be in it.
        _reject_chars(run_dir, "[] \"", "Run directory")
        text = text.replace(RUN_DIR_PLACEHOLDER, run_dir)
    return " ".join([text, *entry.switches])


def _replay_command(entry: LoadCommand, path: str) -> str:
    """Tcl that re-runs one command of a dofile the run left behind.

    The file is read inside the tool: the first line matching the entry's
    pattern supplies the command's last argument, passed as one list element
    so nothing in it is evaluated. The value never reaches this application.
    """
    label = entry.label or entry.key
    words = entry.command.split()
    if not words or not all(_COMMAND_WORD_RE.match(w) for w in words):
        raise LaunchInputError(
            f"{label}: the command '{entry.command}' is not plain words")
    pattern = entry.pattern
    _reject_chars(pattern, "{}\n\r\0", f"{label} pattern")
    if not pattern or pattern.endswith("\\"):
        raise LaunchInputError(f"{label}: the pattern cannot be quoted for Tcl")
    return "\n".join([
        "apply {{path pattern words} {",
        "    set fh [open $path r]",
        "    set found 0",
        "    while {[gets $fh line] >= 0} {",
        "        if {[regexp -- $pattern $line -> value]} { set found 1; break }",
        "    }",
        "    close $fh",
        "    if {$found} {",
        "        uplevel #0 [linsert $words end $value]",
        "    } else {",
        "        puts \"// no [lindex $words 0] line found in $path\"",
        "    }",
        "}} " + quote_tcl(path) + " {" + pattern + "} {" + " ".join(words) + "}",
    ])


def build_commands(profile: ToolProfile, inputs: VisualizerInputs,
                   extra_commands: Sequence[str] = ()) -> List[str]:
    """Return the ordered tool commands for this launch."""
    commands: List[str] = []
    if profile.commands.context:
        commands.append(profile.commands.context)
    model_commands = list(profile.commands.fault_type.get(
        (inputs.fault_model or "").strip().lower(), []))
    for entry in active_load_entries(profile, inputs):
        if entry.key == "faults" and model_commands:
            commands.extend(model_commands)
            model_commands = []
        if entry.kind == KIND_STATIC:
            commands.append(_static_command(entry, inputs))
            continue
        raw = (inputs.paths.get(entry.key) or "").strip()
        if not raw:
            if entry.required:
                raise LaunchInputError(
                    f"{entry.label or entry.key} is required by profile "
                    f"'{profile.title}' (command '{entry.command}')")
            continue
        path = _load_path(entry, raw)
        if entry.kind == KIND_REPLAY:
            commands.append(_replay_command(entry, path))
            continue
        parts = [entry.command, quote_tcl(path)]
        parts.extend(entry.switches)
        commands.append(" ".join(parts))
    if profile.commands.open:
        commands.append(profile.commands.open)
    for command in list(inputs.extra_commands) + list(extra_commands):
        command = command.strip()
        if command:
            _reject_chars(command, "\n\r\0", "extra command")
            commands.append(command)
    return commands


def build_dofile(profile: ToolProfile, inputs: VisualizerInputs,
                 extra_commands: Sequence[str] = (),
                 listener_tcl: str = "") -> str:
    """Render the tool dofile.

    *listener_tcl* goes first so the control channel exists before the design
    starts loading, which can take minutes.
    """
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    lines = [
        "# Tessent dofile generated by Agent Smith.",
        f"# profile: {profile.name}",
        f"# generated: {stamp}",
        "# Every path is brace-quoted, so Tcl performs no substitution on it.",
        "",
    ]
    if listener_tcl:
        lines.append(listener_tcl)
        lines.append("")
    lines.extend(build_commands(profile, inputs, extra_commands))
    lines.append("")
    return "\n".join(lines)


def build_tessent_script(profile: ToolProfile, inputs: VisualizerInputs,
                         dofile_path: str, log_path: str) -> str:
    """Render the inner script: set the environment, then exec the tool."""
    if not profile.tool.executable:
        raise LaunchInputError(
            f"profile '{profile.title}' does not name a tool executable")
    exe = validate_fs_path(profile.tool.executable, "Tool executable")
    dofile = validate_fs_path(dofile_path, "Dofile", require_exists=False)
    log = validate_fs_path(log_path, "Log file", require_exists=False)
    env = _effective_env(profile, inputs)

    lines = [
        f"#!{profile.shell} -f",
        "# Generated by Agent Smith. Runs inside project setup.",
        "",
    ]
    for name in sorted(env):
        lines.append(f"setenv {name} {quote_shell(env[name])}")
    if env:
        lines.append("")
    argv = [quote_shell(exe), profile.tool.shell_flag]
    argv.extend(profile.tool.extra_args)
    argv.extend([profile.tool.dofile_flag, quote_shell(dofile)])
    if profile.tool.logfile_flag:
        argv.extend([profile.tool.logfile_flag, quote_shell(log)])
    if profile.tool.replace_flag:
        argv.append(profile.tool.replace_flag)
    lines.append("exec " + " ".join(argv))
    lines.append("")
    return "\n".join(lines)


def build_psetup_script(profile: ToolProfile, inputs: VisualizerInputs,
                        tessent_script_path: str,
                        active: Optional[ActiveSetup] = None) -> str:
    """Render the outer script: enter project setup, run the inner script.

    With *active*, the setup is already in effect and the inner script is run
    directly; entering it a second time would nest a fresh setup.

    The window is held open afterwards on purpose.  Without it a project-setup
    failure closes the terminal instantly and the user has nothing to read.
    """
    psetup = profile.psetup
    inner = validate_fs_path(tessent_script_path, "Inner script",
                             require_exists=False)
    if active is not None:
        header = ("# Project setup is already active (" + ", ".join(active.markers)
                  + "); it is reused, not entered again.")
        run_line = quote_shell(inner)
        failure = "The launch script exited with status $rc."
    else:
        exe = validate_fs_path(setup_executable(profile, inputs),
                               "Project setup executable")
        proj = validate_token(inputs.proj or psetup.proj, "Project (-proj)")
        cfg = validate_token(inputs.cfg or psetup.cfg, "Config (-cfg)",
                             required=False)
        ward = inputs.ward.strip()
        if ward:
            ward = validate_fs_path(ward, "Workarea (-ward)", require_exists=True,
                                    must_be_dir=True)
        parts = [quote_shell(exe), psetup.proj_flag, quote_shell(proj)]
        if cfg:
            parts.extend([psetup.cfg_flag, quote_shell(cfg)])
        if ward:
            parts.extend([psetup.ward_flag, quote_shell(ward)])
        parts.extend(psetup.extra_args)
        parts.extend([psetup.command_flag, quote_shell(inner)])
        # The setup refuses to start inside another one (e.g. Cth.ai's).
        markers = [n for n in [*psetup.active_env, psetup.setup_cmd_env,
                               psetup.ward_env]
                   if n and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", n)]
        header = ("unsetenv " + " ".join(markers)) if markers else ""
        run_line = " ".join(parts)
        failure = "Project setup exited with status $rc."

    if inputs.heavy:
        tail = [
            'echo ""',
            'echo "Job submitted to Netbatch (JobID above). It may wait in the '
            'queue before Tessent opens in its own window on the heavy machine;"',
            'echo "the Visualizer tab shows its state and can cancel it."',
            'echo ""',
            'echo "Press Enter to close this window."',
        ]
    else:
        tail = [
            'echo ""',
            'echo "Session ended. Press Enter to close this window."',
        ]
    return "\n".join([
        f"#!{profile.shell} -f",
        "# Generated by Agent Smith.",
        *([header] if header else []),
        "",
        run_line,
        "set rc = $status",
        "if ( $rc != 0 ) then",
        '    echo ""',
        f'    echo "{failure}"',
        "endif",
        *tail,
        'set reply = "$<"',
        "",
    ])


def heavy_command(payload: str = HEAVY_REMOTE_SCRIPT_NAME) -> str:
    """The Netbatch submission line, quoted as it appears in the script."""
    words = [w if re.match(r"^[A-Za-z0-9._/-]+$", w) else quote_shell(w)
             for w in HEAVY_NBJOB_ARGV]
    return " ".join(words + [HEAVY_SHELL, payload])


def heavy_display(value: Optional[str] = None) -> str:
    """$DISPLAY as a remote host must name it; ``""`` when unusable.

    A local ``:N`` display is qualified with this host's name.  An
    ssh-forwarded ``localhost:N`` cannot be reached from another machine.
    """
    value = (os.environ.get("DISPLAY", "") if value is None else value).strip()
    if not _DISPLAY_RE.match(value):
        return ""
    if value.startswith(":"):
        return socket.getfqdn() + value
    if value.split(":", 1)[0] in ("localhost", "127.0.0.1"):
        return ""
    return value


def build_heavy_submit_script(profile: ToolProfile, remote_script_path: str,
                              job_file: str = "") -> str:
    """Render the script project setup runs in heavy mode: submit the job.

    With *job_file*, nbjob's output is also kept there so the GUI can read
    the job id.
    """
    remote = validate_fs_path(remote_script_path, "Remote script",
                              require_exists=False)
    line = heavy_command(quote_shell(remote))
    if job_file:
        job_file = validate_fs_path(job_file, "Job file", require_exists=False)
        line += f" |& tee {quote_shell(job_file)}"
    return "\n".join([
        f"#!{profile.shell} -f",
        "# Generated by Agent Smith. Heavy mode: runs inside",
        "# project setup and hands the session to Netbatch.",
        "",
        line,
        "",
    ])


def heavy_target() -> str:
    """The Netbatch target the submission line names."""
    argv = list(HEAVY_NBJOB_ARGV)
    return argv[argv.index("--target") + 1]


def parse_job_id(text: str) -> str:
    """The job id from ``nbjob run`` output, or ``""``."""
    match = _JOB_ID_RE.search(text or "")
    return match.group(1) if match else ""


def read_job_id(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return parse_job_id(handle.read(8192))
    except OSError:
        return ""


def job_status_argv(job_id: str) -> List[str]:
    """``nbstatus`` for one job, as JSON."""
    if not str(job_id).isdigit():
        raise LaunchInputError(f"not a Netbatch job id: {job_id!r}")
    return ["nbstatus", "jobs", "--target", heavy_target(), f"jobid=={job_id}",
            "--fields", "jobid,status,waitreason", "--format", "json"]


def job_remove_argv(job_id: str) -> List[str]:
    if not str(job_id).isdigit():
        raise LaunchInputError(f"not a Netbatch job id: {job_id!r}")
    return ["nbjob", "remove", "--target", heavy_target(), str(job_id)]


def parse_job_status(text: str, job_id: str) -> Optional[Tuple[str, str]]:
    """``(status, wait_reason)`` from ``nbstatus --format json``; None if absent."""
    start = (text or "").find("[")
    if start < 0:
        return None
    try:
        rows = json.loads(text[start:])
    except ValueError:
        return None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("Jobid", "")) == str(job_id):
            return (str(row.get("Status", "")).strip(),
                    str(row.get("WaitReason", "")).strip())
    return None


def build_heavy_remote_script(profile: ToolProfile, tessent_script_path: str,
                              display: str) -> str:
    """Render the script Netbatch runs: a terminal for the tool's prompt."""
    inner = validate_fs_path(tessent_script_path, "Inner script",
                             require_exists=False)
    if not _DISPLAY_RE.match(display or ""):
        raise LaunchInputError(f"not a usable X display: {display!r}")
    title = f"Tessent (heavy) — {profile.title}"
    return "\n".join([
        "#!/bin/csh -f",
        "# Generated by Agent Smith. Runs on the Netbatch host.",
        "",
        f"setenv DISPLAY {quote_shell(display)}",
        f"exec {HEAVY_XTERM} -T {quote_shell(title)} -e {quote_shell(inner)}",
        "",
    ])


def heavy_bundle_dir(inputs: VisualizerInputs) -> str:
    """A launch directory the Netbatch host can see (never local /tmp)."""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    ward = inputs.ward.strip()
    base = (os.path.join(ward, ".atpg_visualizer") if ward and os.path.isdir(ward)
            else os.path.join(os.path.expanduser("~"), ".atpg_debug_agent",
                              "vis_sessions"))
    return os.path.join(base, stamp)


def build_launch_argv(profile: ToolProfile, psetup_script_path: str,
                      terminal: Optional[TerminalSpec] = None,
                      title: str = "") -> Tuple[List[str], TerminalSpec]:
    """Wrap the outer script in a terminal emulator; return (argv, terminal)."""
    term = terminal or find_terminal(profile.terminal_preference)
    if term is None:
        raise LaunchInputError(
            "no supported terminal emulator was found on this host "
            "(looked for: xterm, gnome-terminal, xfce4-terminal, konsole). "
            "Use 'Copy commands' and run the chain by hand.")
    argv = term.wrap([psetup_script_path], title or f"Tessent — {profile.title}")
    return argv, term


def _write(path: str, text: str, mode: int) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, mode)


def write_launch_bundle(profile: ToolProfile, inputs: VisualizerInputs,
                        dest_dir: Optional[str] = None,
                        terminal: Optional[TerminalSpec] = None,
                        extra_commands: Sequence[str] = (),
                        dofile_text: Optional[str] = None,
                        environ: Optional[Mapping[str, str]] = None,
                        ) -> LaunchBundle:
    """Validate the inputs, write the three artefacts, and return the bundle.

    *dofile_text* replaces the generated dofile verbatim.  It is the escape
    hatch for a user who edited the commands in the preview: their text is used
    as typed, exactly as if they had typed it at the tool's own prompt.
    """
    if profile.is_template:
        raise LaunchInputError(
            f"profile '{profile.title}' is the sanitised template shipped with "
            "the repository (its executables are /path/to/... placeholders). "
            "Select a site profile, or copy the template to <site>.json in the "
            "profiles directory and fill in the real paths.")
    if inputs.heavy and not profile.heavy_enabled:
        raise LaunchInputError(
            f"profile '{profile.title}' does not offer the Netbatch launch")
    active = detect_active_setup(profile, environ)
    if dest_dir is None:
        if inputs.heavy:
            ward_inputs = inputs
            if active is not None and active.ward and not inputs.ward.strip():
                ward_inputs = replace(inputs, ward=active.ward)
            dest_dir = heavy_bundle_dir(ward_inputs)
        else:
            from ..session import session_dir  # local import keeps this module standalone
            dest_dir = session_dir(design="visualizer")
    os.makedirs(dest_dir, mode=0o700, exist_ok=True)

    dofile_path = os.path.join(dest_dir, DOFILE_NAME)
    tessent_path = os.path.join(dest_dir, TESSENT_SCRIPT_NAME)
    psetup_path = os.path.join(dest_dir, PSETUP_SCRIPT_NAME)
    log_path = os.path.join(dest_dir, LOG_NAME)
    port_path = os.path.join(dest_dir, PORT_FILE)
    token_path = os.path.join(dest_dir, TOKEN_FILE)
    submit_path = os.path.join(dest_dir, HEAVY_SUBMIT_SCRIPT_NAME)
    remote_path = os.path.join(dest_dir, HEAVY_REMOTE_SCRIPT_NAME)
    job_path = os.path.join(dest_dir, HEAVY_JOB_FILE)

    display = ""
    if inputs.heavy:
        display = heavy_display()
        if not display:
            raise LaunchInputError(
                "heavy mode needs an X display the Netbatch host can reach; "
                f"$DISPLAY is '{os.environ.get('DISPLAY', '')}'. An "
                "ssh-forwarded localhost display cannot be reached remotely.")

    listener = ""
    token = ""
    control = profile.control
    allow_eval = control.allow_agent_eval
    if control.enabled and (control.allowed_commands or allow_eval):
        peers: List[str] = []
        if inputs.heavy:
            peers = local_addresses()
            if not peers:
                raise LaunchInputError(
                    "heavy mode could not determine this machine's network "
                    "address, so the remote session could not be told whom "
                    "to accept.")
        token = new_token()
        listener = build_listener_tcl(
            port_path, token, control.allowed_commands,
            control.allowed_options, allow_eval=allow_eval,
            allowed_peers=peers, log_file=log_path)

    warnings: List[str] = []
    if active is not None:
        warnings.extend(setup_mismatches(profile, inputs, active))
    if dofile_text is None:
        commands = build_commands(profile, inputs, extra_commands)
        dofile = build_dofile(profile, inputs, extra_commands, listener)
    else:
        dofile = dofile_text
        commands = [line.strip() for line in dofile_text.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
        warnings.append(
            "The commands were edited by hand and are used exactly as written; "
            "they were not checked against the inputs above.")

    tessent_script = build_tessent_script(profile, inputs, dofile_path, log_path)
    submit_script = remote_script = ""
    if inputs.heavy:
        submit_script = build_heavy_submit_script(profile, remote_path, job_path)
        remote_script = build_heavy_remote_script(profile, tessent_path, display)
        psetup_script = build_psetup_script(profile, inputs, submit_path, active)
    else:
        psetup_script = build_psetup_script(profile, inputs, tessent_path, active)
    argv, term = build_launch_argv(profile, psetup_path, terminal)

    # A stale port file would point the GUI at a dead or unrelated session.
    for path in (port_path, token_path, job_path):
        try:
            os.remove(path)
        except OSError:
            pass

    _write(dofile_path, dofile, stat.S_IRUSR | stat.S_IWUSR)
    _write(tessent_path, tessent_script, stat.S_IRWXU)
    _write(psetup_path, psetup_script, stat.S_IRWXU)
    if inputs.heavy:
        _write(submit_path, submit_script, stat.S_IRWXU)
        _write(remote_path, remote_script, stat.S_IRWXU)
    if token:
        _write(token_path, token + "\n", stat.S_IRUSR | stat.S_IWUSR)

    if not display_available():
        warnings.append(
            "$DISPLAY is not set. The viewer is an X client and will fail to "
            "open, most likely only after the design has finished loading.")
    return LaunchBundle(
        directory=dest_dir,
        dofile_path=dofile_path,
        tessent_script_path=tessent_path,
        psetup_script_path=psetup_path,
        log_path=log_path,
        argv=argv,
        terminal=term.name,
        commands=commands,
        warnings=warnings,
        port_file=port_path if token else "",
        token=token,
        agent_eval=bool(token) and allow_eval,
        heavy=inputs.heavy,
        submit_script_path=submit_path if inputs.heavy else "",
        remote_script_path=remote_path if inputs.heavy else "",
        job_file=job_path if inputs.heavy else "",
        setup_reused=active is not None,
    )


def signal_inspect_actions(profile: ToolProfile) -> List[InspectAction]:
    """The profile's structured 'show this object' actions."""
    return [InspectAction.from_dict(d) for d in profile.commands.signal_inspect]


def run_phase(profile: ToolProfile, phase: str = "") -> str:
    """The ATPG phase a ``{phase}`` glob is filled with."""
    return (phase or "").strip() or profile.phases.default


def phases_in_run(profile: ToolProfile, run_dir: str) -> List[str]:
    """The ATPG phases an ATPG run directory holds, by the profile's pattern."""
    spec = profile.phases
    run_dir = (run_dir or "").strip()
    if not spec.glob or not spec.regex or not os.path.isdir(run_dir):
        return []
    try:
        regex = re.compile(spec.regex)
    except re.error:
        return []
    found: List[str] = []
    for path in sorted(glob.glob(os.path.join(glob.escape(run_dir), spec.glob))):
        match = regex.search(os.path.basename(path))
        if match and match.groups() and match.group(1) not in found:
            found.append(match.group(1))
    return found


def _pick_match(entry: LoadCommand, matches: Sequence[str]) -> Tuple[str, int]:
    """(the match to use, how many distinct files were equally good)."""
    # Two names of one file are one match; the real file's name is kept.
    by_real: Dict[str, str] = {}
    for match in matches:
        real = os.path.realpath(match)
        kept = by_real.get(real)
        if kept is None or (os.path.islink(kept) and not os.path.islink(match)):
            by_real[real] = match
    unique = sorted(by_real.values())
    for fragment in entry.prefer:
        wanted = [m for m in unique if fragment in os.path.basename(m)]
        if wanted:
            return wanted[0], len(wanted)
    return unique[0], len(unique)


def derive_paths_from_run_dir(profile: ToolProfile, run_dir: str,
                              phase: str = "",
                              options: Optional[Mapping[str, bool]] = None,
                              ) -> Tuple[Dict[str, str], List[str]]:
    """Auto-fill the design paths from an ATPG run directory.

    Returns the paths that were found and a warning for every load command that
    matched nothing or matched several files.  An ambiguous match is reported
    and the first candidate offered -- never silently chosen.  Commands an
    option switches off are left alone.
    """
    warnings: List[str] = []
    found: Dict[str, str] = {}
    run_dir = (run_dir or "").strip()
    if not run_dir:
        return found, ["No run directory given."]
    if not os.path.isdir(run_dir):
        return found, [f"Run directory does not exist: {run_dir}"]

    inputs = VisualizerInputs(options=dict(options or {}))
    phase = run_phase(profile, phase)
    for entry in active_load_entries(profile, inputs):
        if not entry.takes_path:
            continue
        label = entry.label or entry.key
        exists = os.path.isdir if entry.kind == KIND_DIR else os.path.isfile
        if not entry.run_dir_globs:
            if entry.default:
                if exists(entry.default):
                    found[entry.key] = entry.default
                else:
                    warnings.append(f"{label}: {entry.default} does not exist")
            else:
                warnings.append(
                    f"{label}: this profile defines no run-directory "
                    f"pattern, so it must be set by hand.")
            continue
        pattern = ""
        matches: List[str] = []
        for candidate in entry.run_dir_globs:
            pattern = os.path.join(
                glob.escape(run_dir), candidate.replace(PHASE_PLACEHOLDER, phase))
            matches = [m for m in sorted(glob.glob(pattern)) if exists(m)
                       and not any(fnmatch.fnmatch(os.path.basename(m), x)
                                   for x in entry.exclude)]
            if matches:
                break
        if not matches:
            if entry.default and exists(entry.default):
                found[entry.key] = entry.default
                continue
            tried = os.path.join(run_dir, entry.run_dir_globs[0].replace(
                PHASE_PLACEHOLDER, phase))
            warnings.append(f"{label}: nothing matched {tried}")
            continue
        found[entry.key], count = _pick_match(entry, matches)
        if count > 1:
            warnings.append(
                f"{label}: {count} files matched "
                f"{pattern}; using the first one -- check it is the right one.")
    return found, warnings


#: How far above the fault list a run directory is looked for.
MAX_RUN_DIR_LEVELS = 6


def guess_run_dir(profile: ToolProfile, faults_path: str) -> str:
    """The ATPG run directory a fault list most likely came from.

    First the directory the profile's fault-list pattern implies (for
    ``faultlist/*.faults.gz`` that is two levels up); otherwise the nearest
    ancestor in which the other design files are found; otherwise the fault
    list's own directory. ``""`` when there is no fault list.
    """
    faults_path = os.path.abspath((faults_path or "").strip()) \
        if (faults_path or "").strip() else ""
    if not faults_path:
        return ""
    ancestors = []
    current = os.path.dirname(faults_path)
    for _ in range(MAX_RUN_DIR_LEVELS):
        ancestors.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent

    def any_phase(pattern: str) -> str:
        return pattern.replace(PHASE_PLACEHOLDER, "*")

    entry = next((e for e in profile.commands.load if e.key == "faults"), None)
    if entry is not None:
        for candidate in ancestors:
            rel = os.path.relpath(faults_path, candidate)
            if any(fnmatch.fnmatch(rel, any_phase(g))
                   for g in entry.run_dir_globs):
                return candidate
    others = [e for e in profile.commands.load
              if e.key != "faults" and e.run_dir_globs and not e.option]
    if others:
        for candidate in ancestors:
            if any(glob.glob(os.path.join(glob.escape(candidate), any_phase(g)))
                   for e in others for g in e.run_dir_globs):
                return candidate
    return ancestors[0]


def fault_inspect_commands(profile: ToolProfile, fault_path: str,
                           stuck_value: str = "") -> List[str]:
    """Render the profile's fault-inspection commands for one fault."""
    path = validate_design_path(fault_path, "Fault location")
    stuck = (stuck_value or "").strip()
    if stuck and not _STUCK_RE.match(stuck):
        raise LaunchInputError(f"Stuck-at value must be 0 or 1 -- got: {stuck}")
    rendered: List[str] = []
    for template in profile.commands.fault_inspect:
        if not stuck and "{" + STUCK_PLACEHOLDER + "}" in template:
            continue
        rendered.append(
            template.replace("{" + FAULT_PLACEHOLDER + "}", quote_tcl(path))
                    .replace("{" + STUCK_PLACEHOLDER + "}", stuck))
    return rendered


def describe_chain(profile: ToolProfile, inputs: VisualizerInputs,
                   extra_commands: Sequence[str] = (),
                   environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """A human-readable account of the whole chain, for reports and the agent.

    Used where the commands are shown rather than run, so the user can paste
    them by hand if the launch is unavailable.
    """
    psetup = profile.psetup
    proj = (inputs.proj or psetup.proj).strip()
    cfg = (inputs.cfg or psetup.cfg).strip()
    steps: List[str] = []

    active = detect_active_setup(profile, environ)
    if active is not None:
        steps.append(f"# already inside project setup ({active.describe()}); "
                     f"{os.path.basename(psetup.executable) or 'setup'} is not run again")
    else:
        try:
            wrapper = setup_executable(profile, inputs)
        except LaunchInputError:
            wrapper = psetup.executable
        setup = f"{wrapper} {psetup.proj_flag} {proj}"
        if cfg:
            setup += f" {psetup.cfg_flag} {cfg}"
        if inputs.ward.strip():
            setup += f" {psetup.ward_flag} {inputs.ward.strip()}"
        steps.append(setup)

    env = dict(profile.environment)
    licence = inputs.licence_server.strip()
    if licence:
        target = next((k for k in env if "LICENSE" in k.upper() or "LICENCE" in k.upper()),
                      "")
        if target:
            env[target] = licence
    for name in sorted(env):
        steps.append(f"setenv {name} {env[name]}")

    tool = f"{profile.tool.executable} {profile.tool.shell_flag}"
    if inputs.heavy:
        steps.append(heavy_command())
        tool = f"{HEAVY_XTERM} -e {tool}   (on the heavy machine)"
    steps.append(tool)
    steps.extend(build_commands(profile, inputs, extra_commands))
    return steps


def missing_inputs(profile: ToolProfile, inputs: VisualizerInputs,
                   environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """Labels of everything still required before a launch can be attempted."""
    missing: List[str] = []
    if (not (inputs.proj or profile.psetup.proj).strip()
            and detect_active_setup(profile, environ) is None):
        missing.append("Project (-proj)")
    for entry in active_load_entries(profile, inputs):
        if (entry.takes_path and entry.required
                and not (inputs.paths.get(entry.key) or "").strip()):
            missing.append(entry.label or entry.key)
    return missing


def _licence_env_name(env: Dict[str, str]) -> str:
    return next((k for k in env if "LICENSE" in k.upper() or "LICENCE" in k.upper()),
                "")


def profile_licence(profile: ToolProfile) -> str:
    """The licence server list the profile ships with, or ``""``."""
    env = dict(profile.environment)
    name = _licence_env_name(env)
    return str(env.get(name, "")).strip() if name else ""


@dataclass
class HealthCheck:
    """One pre-launch check: what was checked, whether it passed, and why."""

    label: str
    ok: bool
    detail: str = ""
    #: A failed blocking check disables Launch; a failed advisory one only warns.
    blocking: bool = True


def launch_health(profile: ToolProfile, inputs: VisualizerInputs,
                  environ: Optional[Mapping[str, str]] = None,
                  ) -> List[HealthCheck]:
    """Everything that can be verified before a launch, without running anything."""
    checks: List[HealthCheck] = []
    if profile.is_template:
        checks.append(HealthCheck(
            "Profile", False, "the shipped template has placeholder executables"))
    active = detect_active_setup(profile, environ)
    try:
        psetup = setup_executable(profile, inputs)
        psetup_error = ""
    except LaunchInputError as exc:
        psetup, psetup_error = "", str(exc)
    if active is not None:
        checks.append(HealthCheck(
            "Project setup", True,
            f"already active ({active.describe()}); reused, not entered again"))
        for warning in setup_mismatches(profile, inputs, active):
            checks.append(HealthCheck(
                "Project setup matches the form", False, warning, blocking=False))
    elif psetup_error and (inputs.setup_executable or "").strip():
        checks.append(HealthCheck("Project setup wrapper", False, psetup_error))
    elif psetup:
        ok = os.path.isfile(psetup) and os.access(psetup, os.X_OK)
        checks.append(HealthCheck(
            "Project setup wrapper", ok,
            psetup if ok else f"not found or not executable: {psetup}"))
    tool = profile.tool.executable
    if tool:
        ok = os.path.isfile(tool)
        # The setup wrapper may put the tool on PATH, so a miss here only warns.
        checks.append(HealthCheck(
            "Tool executable", ok,
            tool if ok else f"not visible from here: {tool}", blocking=False))
    term = find_terminal(profile.terminal_preference)
    checks.append(HealthCheck(
        "Terminal emulator", term is not None,
        term.name if term is not None else "none found; use 'Copy commands'"))
    disp = display_available()
    checks.append(HealthCheck(
        "X display", disp,
        os.environ.get("DISPLAY", "") if disp else "$DISPLAY is not set"))
    if inputs.heavy:
        nbjob = shutil.which(HEAVY_NBJOB_ARGV[0])
        # Project setup may put nbjob on PATH, so a miss here only warns.
        checks.append(HealthCheck(
            "Netbatch (nbjob)", nbjob is not None,
            nbjob or "not on PATH here; project setup must provide it",
            blocking=False))
        remote_display = heavy_display()
        checks.append(HealthCheck(
            "Display for the heavy machine", bool(remote_display),
            remote_display or "$DISPLAY is not reachable from another host "
            "(ssh-forwarded localhost display, or unset)"))
        peers = local_addresses()
        checks.append(HealthCheck(
            "Live control from the heavy machine", bool(peers),
            "accepts only this machine's addresses, with the session token"
            if peers else "this machine's address is unknown"))
    licence = (inputs.licence_server or profile_licence(profile)).strip()
    try:
        validate_licence(licence, required=bool(_licence_env_name(
            dict(profile.environment))))
        checks.append(HealthCheck(
            "Licence server", True, licence or "profile sets none"))
    except LaunchInputError as exc:
        checks.append(HealthCheck("Licence server", False, str(exc)))
    if (not (inputs.proj or profile.psetup.proj).strip()) and active is None:
        checks.append(HealthCheck("Project (-proj)", False, "required"))
    for entry in active_load_entries(profile, inputs):
        label = entry.label or entry.key
        if entry.kind == KIND_STATIC:
            if RUN_DIR_PLACEHOLDER in entry.command:
                try:
                    _static_command(entry, inputs)
                except LaunchInputError as exc:
                    checks.append(HealthCheck(label, False, str(exc)))
            continue
        raw = (inputs.paths.get(entry.key) or "").strip()
        if not raw:
            if entry.required:
                checks.append(HealthCheck(label, False, "required"))
            continue
        try:
            _load_path(entry, raw)
            checks.append(HealthCheck(label, True, raw))
        except LaunchInputError as exc:
            checks.append(HealthCheck(label, False, str(exc)))
    return checks


def iter_load_entries(profile: ToolProfile) -> Iterable[Tuple[str, str, bool]]:
    """(key, label, required) for each load command, for building a form."""
    for entry in profile.commands.load:
        if entry.takes_path:
            yield entry.key, entry.label or entry.key, entry.required


# ---------------------------------------------------------------------------
# Saved launch configurations (the GUI form, as a file the user can keep)
# ---------------------------------------------------------------------------

CONFIG_KIND = "atpg_visualizer_launch_config"
CONFIG_VERSION = 1
CONFIG_DIR_ENV = "ATPG_VIS_CONFIG_DIR"


class ConfigFileError(Exception):
    """A launch-configuration file is missing, malformed, or not ours."""


def default_config_dir() -> str:
    """Where 'Save configuration' opens by default."""
    override = os.environ.get(CONFIG_DIR_ENV, "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".atpg_debug_agent",
                        "visualizer_configs")


def config_file_stem(name: str) -> str:
    """A filesystem-safe stem for a configuration name."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip()).strip("._-")
    return stem or "launch_config"


def write_launch_config(path: str, name: str, form: Dict[str, Any]) -> None:
    """Write the form *form* under *name* to *path* as JSON."""
    payload = {
        "kind": CONFIG_KIND,
        "version": CONFIG_VERSION,
        "name": (name or "").strip(),
        "saved": datetime.datetime.now().isoformat(timespec="seconds"),
        "config": dict(form),
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")


def read_launch_config(path: str) -> Tuple[str, Dict[str, Any]]:
    """Read a configuration written by :func:`write_launch_config`.

    Returns ``(name, form)``; the name falls back to the file stem.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ConfigFileError(f"cannot read '{path}': {exc}") from exc
    except ValueError as exc:
        raise ConfigFileError(f"'{path}' is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("kind") != CONFIG_KIND:
        raise ConfigFileError(
            f"'{path}' is not a Tessent Visualizer launch configuration "
            f"(expected \"kind\": \"{CONFIG_KIND}\").")
    form = data.get("config")
    if not isinstance(form, dict):
        raise ConfigFileError(f"'{path}' holds no \"config\" object.")
    name = str(data.get("name") or "").strip()
    if not name:
        name = os.path.splitext(os.path.basename(path))[0]
    return name, form
