"""Project launch profiles, loaded from JSON data files.

A profile describes how to reach a vendor tool for one project: the project
setup wrapper, the environment it needs, the tool binary, and the ordered
commands that load a design.  Adding a project is dropping a JSON file into the
profile directory -- no code change, and no project identifier ever enters this
package.

Search order for profiles:

1. every directory listed in ``$ATPG_TOOL_PROFILES`` (colon separated),
2. the per-user directory ``~/.atpg_debug_agent/profiles`` (where the GUI's
   "Load profile" copies a file to),
3. the repository's ``profiles/`` directory.

A profile found earlier wins, so a user directory can shadow a shipped one.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Environment variable holding extra profile directories.
PROFILE_PATH_ENV = "ATPG_TOOL_PROFILES"

#: Environment variable overriding the per-user profile directory (tests).
USER_PROFILE_DIR_ENV = "ATPG_USER_PROFILE_DIR"

#: Executable paths starting with this are the shipped template's placeholders.
TEMPLATE_PATH_PREFIX = "/path/to/"

#: Placeholder a fault-inspection command may use for the fault path.
FAULT_PLACEHOLDER = "fault"

#: Placeholder a fault-inspection command may use for the stuck-at value.
STUCK_PLACEHOLDER = "stuck"

#: Placeholder a run-directory glob may use for the ATPG phase.
PHASE_PLACEHOLDER = "{phase}"

#: Placeholder a static load command may use for the run directory.
RUN_DIR_PLACEHOLDER = "{run_dir}"

#: ``<command> {<file>} <switches>``.
KIND_FILE = "file"
#: ``<command> {<directory>} <switches>``.
KIND_DIR = "dir"
#: ``<command>`` as written; takes no path.
KIND_STATIC = "static"
#: Re-runs one command of a dofile the run left behind, so its argument is
#: read inside the tool and never passes through this application.
KIND_REPLAY = "replay"
LOAD_KINDS = (KIND_FILE, KIND_DIR, KIND_STATIC, KIND_REPLAY)


class ProfileError(Exception):
    """A profile file is missing, malformed, or names an unknown field."""


def _str_list(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value] if value else []
    return [str(v) for v in (value or []) if str(v)]


@dataclass
class LoadCommand:
    """One design-loading command, e.g. ``read_faults <path> -retain``."""

    key: str
    command: str
    label: str = ""
    switches: List[str] = field(default_factory=list)
    required: bool = True
    #: Glob, relative to an ATPG run directory, used to auto-fill this path.
    run_dir_glob: str = ""
    #: Further globs tried, in order, when ``run_dir_glob`` matches nothing.
    run_dir_fallbacks: List[str] = field(default_factory=list)
    kind: str = KIND_FILE
    #: Name fragments that pick one of several matches, most wanted first.
    prefer: List[str] = field(default_factory=list)
    #: Name globs of matches to ignore.
    exclude: List[str] = field(default_factory=list)
    #: Key of the profile option that switches this command on; "" = always.
    option: str = ""
    #: Path used when the run directory supplies none.
    default: str = ""
    #: ``replay`` only: regex with one group, matched against each line of the
    #: file; the group becomes the command's last argument.
    pattern: str = ""

    @property
    def run_dir_globs(self) -> List[str]:
        return [g for g in [self.run_dir_glob, *self.run_dir_fallbacks] if g]

    @property
    def takes_path(self) -> bool:
        return self.kind != KIND_STATIC

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LoadCommand":
        missing = [k for k in ("key", "command") if not data.get(k)]
        if missing:
            raise ProfileError(
                f"load command is missing required field(s): {', '.join(missing)}")
        kind = str(data.get("kind", KIND_FILE)) or KIND_FILE
        if kind not in LOAD_KINDS:
            raise ProfileError(
                f"load command '{data['key']}' has unknown kind '{kind}'; "
                f"expected one of {', '.join(LOAD_KINDS)}")
        pattern = str(data.get("pattern", ""))
        if kind == KIND_REPLAY and not pattern:
            raise ProfileError(
                f"load command '{data['key']}' is a replay and needs a pattern")
        globs = _str_list(data.get("run_dir_glob"))
        return cls(
            key=str(data["key"]),
            command=str(data["command"]),
            label=str(data.get("label", "")) or str(data["key"]),
            switches=[str(s) for s in data.get("switches", [])],
            required=bool(data.get("required", kind != KIND_STATIC)),
            run_dir_glob=globs[0] if globs else "",
            run_dir_fallbacks=globs[1:],
            kind=kind,
            prefer=_str_list(data.get("prefer")),
            exclude=_str_list(data.get("exclude")),
            option=str(data.get("option", "")),
            default=str(data.get("default", "")),
            pattern=pattern,
        )

    def as_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "key": self.key,
            "command": self.command,
            "label": self.label,
            "switches": list(self.switches),
            "required": self.required,
            "run_dir_glob": (self.run_dir_globs if self.run_dir_fallbacks
                             else self.run_dir_glob),
        }
        # Only what differs from a plain file command, so old profiles
        # round-trip unchanged.
        if self.kind != KIND_FILE:
            data["kind"] = self.kind
        for name in ("prefer", "exclude"):
            if getattr(self, name):
                data[name] = list(getattr(self, name))
        for name in ("option", "default", "pattern"):
            if getattr(self, name):
                data[name] = getattr(self, name)
        return data


@dataclass
class OptionSpec:
    """A yes/no choice the user makes per launch, e.g. "also load patterns"."""

    key: str
    label: str = ""
    tooltip: str = ""
    default: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OptionSpec":
        key = str(data.get("key", "")).strip()
        if not key:
            raise ProfileError("a profile option has no key")
        return cls(key=key, label=str(data.get("label", "")) or key,
                   tooltip=str(data.get("tooltip", "")),
                   default=bool(data.get("default", False)))

    def as_dict(self) -> Dict[str, Any]:
        return {"key": self.key, "label": self.label, "tooltip": self.tooltip,
                "default": self.default}


@dataclass
class PhaseSpec:
    """How the ATPG phases of a run are listed, for ``{phase}`` in a glob."""

    default: str = ""
    #: Glob, relative to the run directory, with one entry per phase.
    glob: str = ""
    #: Regex whose first group is the phase name, searched in each entry name.
    regex: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PhaseSpec":
        return cls(default=str(data.get("default", "")),
                   glob=str(data.get("glob", "")),
                   regex=str(data.get("regex", "")))

    def as_dict(self) -> Dict[str, Any]:
        return {"default": self.default, "glob": self.glob, "regex": self.regex}


@dataclass
class PsetupSpec:
    """The project-setup wrapper that establishes the tool environment."""

    executable: str = ""
    proj: str = ""
    cfg: str = ""
    proj_flag: str = "-proj"
    cfg_flag: str = "-cfg"
    ward_flag: str = "-ward"
    #: Flag that runs a command inside the setup shell.  The probed wrapper
    #: offers ``-x`` (stay in the shell afterwards) and ``-cmd`` (exit).
    command_flag: str = "-x"
    extra_args: List[str] = field(default_factory=list)
    #: Environment variables the setup exports; any one set means the launch
    #: is already inside the setup and must not enter it again.  Empty = never.
    active_env: List[str] = field(default_factory=list)
    #: Variable holding the setup command line that is in effect, parsed with
    #: the flags above to learn the active project, config and workarea.
    setup_cmd_env: str = ""
    #: Variable holding the active workarea.
    ward_env: str = ""
    #: File a workarea keeps its own setup command line in. Its project,
    #: config and wrapper version are used in place of the values above.
    reopen_file: str = ""
    #: Globs of the project names this profile serves, for picking the
    #: profile from a workarea's recorded setup.
    proj_match: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PsetupSpec":
        return cls(
            executable=str(data.get("executable", "")),
            proj=str(data.get("proj", "")),
            cfg=str(data.get("cfg", "")),
            proj_flag=str(data.get("proj_flag", "-proj")),
            cfg_flag=str(data.get("cfg_flag", "-cfg")),
            ward_flag=str(data.get("ward_flag", "-ward")),
            command_flag=str(data.get("command_flag", "-x")),
            extra_args=[str(a) for a in data.get("extra_args", [])],
            active_env=[str(a) for a in data.get("active_env", [])],
            setup_cmd_env=str(data.get("setup_cmd_env", "")),
            ward_env=str(data.get("ward_env", "")),
            reopen_file=str(data.get("reopen_file", "")),
            proj_match=_str_list(data.get("proj_match")),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "executable": self.executable,
            "proj": self.proj,
            "cfg": self.cfg,
            "proj_flag": self.proj_flag,
            "cfg_flag": self.cfg_flag,
            "ward_flag": self.ward_flag,
            "command_flag": self.command_flag,
            "extra_args": list(self.extra_args),
            "active_env": list(self.active_env),
            "setup_cmd_env": self.setup_cmd_env,
            "ward_env": self.ward_env,
            "reopen_file": self.reopen_file,
            "proj_match": list(self.proj_match),
        }


@dataclass
class ToolSpec:
    """The vendor tool binary and the flags used to drive it from a file."""

    executable: str = ""
    shell_flag: str = "-shell"
    dofile_flag: str = "-dofile"
    logfile_flag: str = "-logfile"
    replace_flag: str = "-replace"
    extra_args: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ToolSpec":
        return cls(
            executable=str(data.get("executable", "")),
            shell_flag=str(data.get("shell_flag", "-shell")),
            dofile_flag=str(data.get("dofile_flag", "-dofile")),
            logfile_flag=str(data.get("logfile_flag", "-logfile")),
            replace_flag=str(data.get("replace_flag", "-replace")),
            extra_args=[str(a) for a in data.get("extra_args", [])],
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "executable": self.executable,
            "shell_flag": self.shell_flag,
            "dofile_flag": self.dofile_flag,
            "logfile_flag": self.logfile_flag,
            "replace_flag": self.replace_flag,
            "extra_args": list(self.extra_args),
        }


@dataclass
class ControlSpec:
    """The live command channel opened inside the tool session.

    ``allowed_commands`` and ``allowed_options`` are enforced *inside* the
    tool, so widening them is a deliberate act recorded in the profile rather
    than something the application can decide at runtime.
    """

    enabled: bool = True
    allowed_commands: List[str] = field(default_factory=list)
    allowed_options: List[str] = field(default_factory=list)
    #: Lets the AI agent run free-form scripts, each one approved in the GUI.
    allow_agent_eval: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ControlSpec":
        return cls(
            enabled=bool(data.get("enabled", True)),
            allowed_commands=[str(c) for c in data.get("allowed_commands", [])],
            allowed_options=[str(o) for o in data.get("allowed_options", [])],
            allow_agent_eval=bool(data.get("allow_agent_eval", False)),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "allowed_commands": list(self.allowed_commands),
            "allowed_options": list(self.allowed_options),
            "allow_agent_eval": self.allow_agent_eval,
        }


@dataclass
class CommandSpec:
    """The tool commands: set the context, load the design, open the viewer."""

    context: str = ""
    load: List[LoadCommand] = field(default_factory=list)
    open: str = ""
    fault_inspect: List[str] = field(default_factory=list)
    #: Structured actions used by "open signal in the viewer"; each is a verb
    #: plus options, never a command string (see launcher.live_session).
    signal_inspect: List[Dict[str, Any]] = field(default_factory=list)
    #: Commands that select a fault model, run just before the fault list is
    #: read, keyed by model (``transition``); stuck-at needs none.
    fault_type: Dict[str, List[str]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CommandSpec":
        return cls(
            context=str(data.get("context", "")),
            load=[LoadCommand.from_dict(d) for d in data.get("load", [])],
            open=str(data.get("open", "")),
            fault_inspect=[str(c) for c in data.get("fault_inspect", [])],
            signal_inspect=[dict(d) for d in data.get("signal_inspect", [])],
            fault_type={str(k): [str(c) for c in v] for k, v in
                        dict(data.get("fault_type") or {}).items()},
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "context": self.context,
            "load": [c.as_dict() for c in self.load],
            "open": self.open,
            "fault_inspect": list(self.fault_inspect),
            "signal_inspect": [dict(d) for d in self.signal_inspect],
            "fault_type": {k: list(v) for k, v in self.fault_type.items()},
        }


@dataclass
class ToolProfile:
    """Everything needed to open the vendor viewer for one project."""

    name: str
    display_name: str = ""
    description: str = ""
    shell: str = "/bin/tcsh"
    psetup: PsetupSpec = field(default_factory=PsetupSpec)
    tool: ToolSpec = field(default_factory=ToolSpec)
    commands: CommandSpec = field(default_factory=CommandSpec)
    control: ControlSpec = field(default_factory=ControlSpec)
    environment: Dict[str, str] = field(default_factory=dict)
    terminal_preference: List[str] = field(default_factory=list)
    #: Per-launch yes/no choices that switch load commands on.
    options: List[OptionSpec] = field(default_factory=list)
    phases: PhaseSpec = field(default_factory=PhaseSpec)
    #: False hides the Netbatch (heavy machine) launch for this project.
    heavy_enabled: bool = True
    #: Absolute path of the file this profile was read from, for display.
    source_path: str = ""

    @property
    def title(self) -> str:
        return self.display_name or self.name

    @property
    def is_template(self) -> bool:
        """True for the sanitised template shipped with the repository.

        Its executables are ``/path/to/...`` placeholders, so it can be read
        and copied but never launched. Detected from the paths rather than
        the file name, so a copied-and-half-filled profile is caught too.
        """
        paths = [getattr(self.psetup, "executable", "") or "",
                 getattr(self.tool, "executable", "") or ""]
        return any(p.startswith(TEMPLATE_PATH_PREFIX) for p in paths)

    def load_command(self, key: str) -> Optional[LoadCommand]:
        for entry in self.commands.load:
            if entry.key == key:
                return entry
        return None

    @property
    def load_keys(self) -> List[str]:
        return [entry.key for entry in self.commands.load]

    def option_defaults(self) -> Dict[str, bool]:
        return {option.key: option.default for option in self.options}

    @classmethod
    def from_dict(cls, data: Dict[str, Any],
                  source_path: str = "") -> "ToolProfile":
        name = str(data.get("name", "")).strip()
        if not name:
            raise ProfileError(f"profile in '{source_path or '<dict>'}' has no name")
        env = {}
        for key, value in (data.get("environment") or {}).items():
            env[str(key)] = str(value)
        return cls(
            name=name,
            display_name=str(data.get("display_name", "")),
            description=str(data.get("description", "")),
            shell=str(data.get("shell", "/bin/tcsh")),
            psetup=PsetupSpec.from_dict(data.get("psetup") or {}),
            tool=ToolSpec.from_dict(data.get("tool") or {}),
            commands=CommandSpec.from_dict(data.get("commands") or {}),
            control=ControlSpec.from_dict(data.get("control") or {}),
            environment=env,
            terminal_preference=[str(t) for t in data.get("terminal_preference", [])],
            options=[OptionSpec.from_dict(d) for d in data.get("options", [])],
            phases=PhaseSpec.from_dict(data.get("phases") or {}),
            heavy_enabled=bool(data.get("heavy_enabled", True)),
            source_path=source_path or str(data.get("source_path", "")),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "shell": self.shell,
            "psetup": self.psetup.as_dict(),
            "tool": self.tool.as_dict(),
            "commands": self.commands.as_dict(),
            "control": self.control.as_dict(),
            "environment": dict(self.environment),
            "terminal_preference": list(self.terminal_preference),
            "options": [o.as_dict() for o in self.options],
            "phases": self.phases.as_dict(),
            "heavy_enabled": self.heavy_enabled,
            "source_path": self.source_path,
        }

    def copy(self) -> "ToolProfile":
        """Return an independent copy, so a caller may edit it safely."""
        return ToolProfile.from_dict(self.as_dict(), self.source_path)


def _default_profile_dir() -> Path:
    """The ``profiles/`` directory shipped beside the package."""
    return Path(__file__).resolve().parents[2] / "profiles"


def user_profile_dir() -> Path:
    """The per-user directory that imported profiles are copied into."""
    override = os.environ.get(USER_PROFILE_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".atpg_debug_agent" / "profiles"


def profile_search_path() -> List[Path]:
    """Directories searched for profile JSON files, highest priority first."""
    dirs: List[Path] = []
    raw = os.environ.get(PROFILE_PATH_ENV, "")
    for part in raw.split(os.pathsep):
        part = part.strip()
        if part:
            dirs.append(Path(part).expanduser())
    dirs.append(user_profile_dir())
    dirs.append(_default_profile_dir())
    seen: set = set()
    unique: List[Path] = []
    for path in dirs:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def load_profiles(search_path: Optional[Sequence[Path]] = None,
                  ) -> Dict[str, ToolProfile]:
    """Read every profile on the search path.

    A file that cannot be parsed is logged and skipped rather than aborting the
    whole load: one broken profile must not make the others unreachable.
    """
    dirs = list(search_path) if search_path is not None else profile_search_path()
    profiles: Dict[str, ToolProfile] = {}
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                profile = ToolProfile.from_dict(data, str(path))
            except (OSError, ValueError, ProfileError) as exc:
                logger.warning("Ignoring launch profile '%s': %s", path, exc)
                continue
            profiles.setdefault(profile.name, profile)
    return profiles


def list_profiles(search_path: Optional[Sequence[Path]] = None,
                  ) -> List[ToolProfile]:
    """Every readable profile, real ones first, then sorted by title.

    The template sorts last so it can never become the default selection
    merely by being called 'example'.
    """
    return sorted(load_profiles(search_path).values(),
                  key=lambda p: (p.is_template, p.title.lower()))


def get_profile(name: str,
                search_path: Optional[Sequence[Path]] = None) -> ToolProfile:
    """Return the profile called *name*, or raise :class:`ProfileError`."""
    profiles = load_profiles(search_path)
    if name in profiles:
        return profiles[name]
    lowered = {key.lower(): key for key in profiles}
    if name.lower() in lowered:
        return profiles[lowered[name.lower()]]
    available = ", ".join(sorted(profiles)) or "none found"
    raise ProfileError(
        f"no launch profile named '{name}'. Available: {available}. "
        f"Searched: {', '.join(str(d) for d in (search_path or profile_search_path()))}")


def with_overrides(profile: ToolProfile, **overrides: Any) -> ToolProfile:
    """Return a copy of *profile* with top-level fields replaced."""
    return replace(profile.copy(), **overrides)


def read_profile_file(path: str) -> ToolProfile:
    """Parse one profile file, raising :class:`ProfileError` on any defect."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProfileError(f"cannot read '{path}': {exc}") from exc
    except ValueError as exc:
        raise ProfileError(f"'{path}' is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProfileError(f"'{path}' does not hold a profile object")
    return ToolProfile.from_dict(data, str(path))


def import_profile_file(path: str,
                        dest_dir: Optional[Path] = None) -> Tuple[ToolProfile, Path, List[str]]:
    """Validate *path* and copy it into the per-user profile directory.

    Returns ``(profile, copied_path, warnings)``.  The copy is named after the
    profile, not the source file, so two files describing the same project
    replace rather than duplicate each other.  A warning is issued when a
    higher-priority directory already defines that name and will shadow it.
    """
    profile = read_profile_file(path)
    dest_dir = dest_dir if dest_dir is not None else user_profile_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"{profile.name}.json"
    warnings: List[str] = []
    if Path(path).resolve() != target.resolve():
        if target.exists():
            warnings.append(f"Replaced the earlier copy at {target}.")
        shutil.copyfile(path, target)
    for directory in profile_search_path():
        if directory.resolve() == dest_dir.resolve():
            break
        if directory.is_dir():
            for other in directory.glob("*.json"):
                try:
                    if read_profile_file(str(other)).name == profile.name:
                        warnings.append(
                            f"'{profile.name}' is also defined in {other}, which "
                            f"is searched first and will shadow the imported copy.")
                except ProfileError:
                    continue
    return profile, target, warnings
