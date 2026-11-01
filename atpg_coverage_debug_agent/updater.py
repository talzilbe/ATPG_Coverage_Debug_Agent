"""Find out whether a newer version of the app is published, and update to it.

Qt-free so the CLI and tests can use it. The version comes from the repo-root
``release.json``; the published one is read from ``origin/main``.
"""

from __future__ import annotations

import json
import logging
import os
import pwd
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import RELEASE_FILE, __version__

logger = logging.getLogger(__name__)

REPO_ROOT = os.path.dirname(RELEASE_FILE)
RELEASE_NAME = os.path.basename(RELEASE_FILE)
REMOTE = "origin"
BRANCH = "main"
ENV_SWITCH = "ATPG_UPDATE_CHECK"
CHECK_INTERVAL_MS = 30 * 60 * 1000
FIRST_CHECK_DELAY_MS = 5000
FETCH_TIMEOUT_S = 30
PULL_TIMEOUT_S = 120
PIP_TIMEOUT_S = 900
SMOKE_TIMEOUT_S = 180
SMOKE_MODULE = "atpg_coverage_debug_agent.gui.main_window"

UP_TO_DATE = "up_to_date"
UPDATE = "update_available"
RESTART = "restart_only"
ASK = "ask_maintainer"
BLOCKED = "blocked"
UNKNOWN = "unknown"
ACTIONABLE = (UPDATE, RESTART, ASK, BLOCKED)


def enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "1").strip() != "0"


def parse_version(text: str) -> Tuple[int, ...]:
    parts = []
    for piece in str(text or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts) or (0,)


def parse_release(text: str) -> Optional[dict]:
    """The release.json content, or None when it is not a valid release file."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("version"):
        return None
    releases = data.get("releases")
    data["releases"] = [r for r in releases if isinstance(r, dict)
                        and r.get("version")] if isinstance(releases, list) else []
    return data


def read_release(path: str) -> Optional[dict]:
    try:
        return parse_release(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return None


def notes_between(release: Optional[dict], running: str,
                  target: str) -> List[dict]:
    """Releases newer than *running* up to *target*, newest first."""
    if not release:
        return []
    low, high = parse_version(running), parse_version(target)
    out = [r for r in release["releases"]
           if low < parse_version(r["version"]) <= high]
    return sorted(out, key=lambda r: parse_version(r["version"]), reverse=True)


def git_env() -> Dict[str, str]:
    """git must fail fast instead of asking for a password or host key."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "true"
    env["SSH_ASKPASS"] = "true"
    env["LC_ALL"] = "C"
    ssh = env.get("GIT_SSH_COMMAND") or "ssh"
    env["GIT_SSH_COMMAND"] = (ssh + " -o BatchMode=yes -o ConnectTimeout=15"
                              " -o StrictHostKeyChecking=accept-new")
    return env


def _git(repo: str, *args: str, timeout: float = 30
         ) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                          text=True, env=git_env(), timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _out(proc: subprocess.CompletedProcess) -> str:
    return ((proc.stderr or "") + (proc.stdout or "")).strip()


def is_git_checkout(repo: str) -> bool:
    return os.path.exists(os.path.join(repo, ".git"))


def fetch(repo: str) -> Optional[str]:
    """Fetch origin/main; the error text on failure, else None."""
    try:
        proc = _git(repo, "fetch", "--quiet", REMOTE, BRANCH,
                    timeout=FETCH_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"git fetch failed: {exc}"
    if proc.returncode != 0:
        return "git fetch failed: " + (_out(proc) or f"exit {proc.returncode}")
    return None


def remote_release(repo: str) -> Optional[dict]:
    try:
        proc = _git(repo, "show", f"{REMOTE}/{BRANCH}:{RELEASE_NAME}")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_release(proc.stdout) if proc.returncode == 0 else None


def _owner(path: str) -> str:
    try:
        return pwd.getpwuid(os.stat(path).st_uid).pw_name
    except (OSError, KeyError):
        return ""


@dataclass
class InstallState:
    writable: bool
    branch: str
    dirty: List[str] = field(default_factory=list)
    ahead: int = 0
    owner: str = ""


def install_state(repo: str) -> InstallState:
    git_dir = os.path.join(repo, ".git")
    writable = all(os.access(p, os.W_OK) for p in (
        repo, git_dir, os.path.join(git_dir, "objects")))
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    status = _git(repo, "status", "--porcelain", "--untracked-files=no")
    dirty = [line[3:] for line in status.stdout.splitlines() if line.strip()]
    ahead_out = _git(repo, "rev-list", "--count",
                     f"{REMOTE}/{BRANCH}..HEAD").stdout.strip()
    return InstallState(writable=writable, branch=branch, dirty=dirty,
                        ahead=int(ahead_out) if ahead_out.isdigit() else 0,
                        owner=_owner(repo))


def manual_command(repo: str) -> str:
    return f"cd {shlex.quote(repo)} && git pull --ff-only {REMOTE} {BRANCH}"


@dataclass
class UpdateCheck:
    kind: str
    running: str
    disk: str = ""
    remote: str = ""
    #: The version the offered action brings.
    target: str = ""
    notes: List[dict] = field(default_factory=list)
    reason: str = ""
    owner: str = ""
    command: str = ""

    @property
    def actionable(self) -> bool:
        return self.kind in ACTIONABLE

    @property
    def can_restart(self) -> bool:
        """Newer files are already on disk, so a restart alone loads them."""
        return bool(self.disk) and (parse_version(self.disk)
                                    > parse_version(self.running))


def check(repo: str = REPO_ROOT, running: str = __version__,
          do_fetch: bool = True) -> UpdateCheck:
    """Compare the running, on-disk and published versions."""
    disk_rel = read_release(os.path.join(repo, RELEASE_NAME))
    disk = disk_rel["version"] if disk_rel else running
    newer_on_disk = parse_version(disk) > parse_version(running)

    def restart() -> UpdateCheck:
        return UpdateCheck(RESTART, running, disk, remote_v, disk,
                           notes_between(disk_rel, running, disk))

    remote_v = ""
    if not is_git_checkout(repo):
        if newer_on_disk:
            return restart()
        return UpdateCheck(UNKNOWN, running, disk,
                           reason=f"{repo} is not a git checkout, so it "
                           "cannot be compared with GitHub.")
    error = fetch(repo) if do_fetch else None
    rem_rel = remote_release(repo)
    if rem_rel is None:
        if newer_on_disk:
            return restart()
        return UpdateCheck(UNKNOWN, running, disk, reason=error or (
            f"{RELEASE_NAME} was not found on {REMOTE}/{BRANCH}."))
    remote_v = rem_rel["version"]
    if parse_version(remote_v) <= parse_version(disk):
        return restart() if newer_on_disk else UpdateCheck(
            UP_TO_DATE, running, disk, remote_v)
    result = UpdateCheck(UPDATE, running, disk, remote_v, remote_v,
                         notes_between(rem_rel, running, remote_v),
                         command=manual_command(repo))
    state = install_state(repo)
    result.owner = state.owner
    if not state.writable:
        result.kind = ASK
        result.reason = (f"This copy of the app ({repo}) belongs to "
                         f"{state.owner or 'another user'} and you cannot "
                         "write to it. Ask them to update it.")
    elif state.branch != BRANCH:
        result.kind = BLOCKED
        result.reason = (f"The checkout is on branch '{state.branch}', not "
                         f"'{BRANCH}'.")
    elif state.dirty:
        result.kind = BLOCKED
        shown = ", ".join(state.dirty[:5]) + (" …" if len(state.dirty) > 5
                                              else "")
        result.reason = ("The checkout has local changes that an update "
                         f"would conflict with: {shown}")
    elif state.ahead:
        result.kind = BLOCKED
        result.reason = (f"The checkout has {state.ahead} local commit(s) "
                         f"that are not on {REMOTE}/{BRANCH}.")
    return result


@dataclass
class UpdateResult:
    ok: bool
    message: str
    old: str = ""
    new: str = ""
    details: str = ""


def _smoke(repo: str, python: str, module: str) -> Optional[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = repo + (os.pathsep + env["PYTHONPATH"]
                                if env.get("PYTHONPATH") else "")
    env["QT_QPA_PLATFORM"] = "offscreen"
    try:
        proc = subprocess.run([python, "-c", f"import {module}"], cwd=repo,
                              env=env, capture_output=True, text=True,
                              timeout=SMOKE_TIMEOUT_S,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return None if proc.returncode == 0 else _out(proc)


def apply_update(repo: str = REPO_ROOT, python: str = sys.executable,
                 smoke_module: str = SMOKE_MODULE) -> UpdateResult:
    """Fast-forward to origin/main, install changed requirements, and check
    the new code imports. A failed import puts the old commit back."""
    try:
        old = _git(repo, "rev-parse", "HEAD").stdout.strip()
        pull = _git(repo, "pull", "--ff-only", REMOTE, BRANCH,
                    timeout=PULL_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return UpdateResult(False, f"git pull failed: {exc}")
    if pull.returncode != 0:
        return UpdateResult(False, "git pull failed.", old, details=_out(pull))
    new = _git(repo, "rev-parse", "HEAD").stdout.strip()
    notes = []
    changed = _git(repo, "diff", "--name-only", old, new, "--",
                   "requirements.txt").stdout.strip()
    if changed:
        try:
            pip = subprocess.run(
                [python, "-m", "pip", "install", "-r", "requirements.txt"],
                cwd=repo, capture_output=True, text=True,
                timeout=PIP_TIMEOUT_S, stdin=subprocess.DEVNULL)
            pip_error = None if pip.returncode == 0 else _out(pip)
        except (OSError, subprocess.TimeoutExpired) as exc:
            pip_error = str(exc)
        if pip_error:
            notes.append("Installing the new requirements failed:\n"
                         + pip_error[-2000:])
    smoke = _smoke(repo, python, smoke_module)
    if smoke is not None:
        back = _git(repo, "reset", "--keep", old)
        restored = ("The previous version was put back."
                    if back.returncode == 0 else
                    "Putting the previous version back FAILED:\n" + _out(back))
        return UpdateResult(False, "The updated app does not start, so it "
                            "was not opened. " + restored, old, new,
                            "\n\n".join(notes + [smoke[-3000:]]))
    return UpdateResult(True, "Updated.", old, new, "\n\n".join(notes))


def handoff_dir() -> Path:
    """Private folder for the work handed to the restarted window."""
    user = os.environ.get("USER") or str(os.getuid())
    path = Path(tempfile.gettempdir()) / f"atpg_update_{user}"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def restart_command(restore: str, python: str = sys.executable,
                    repo: str = REPO_ROOT) -> Tuple[List[str], Dict[str, str]]:
    """argv + env that start this GUI again and restore *restore*."""
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env["PYTHONPATH"] = repo + (os.pathsep + env["PYTHONPATH"]
                                if env.get("PYTHONPATH") else "")
    return ([python, "-m", "atpg_coverage_debug_agent", "--restore", restore],
            env)
