"""Free Cth.ai models (Gemini and open-source) for the Copilot CLI backend.

Cth.ai 2026.09+ ships a ``copilot`` wrapper whose ``--cth.model <id>`` routes
the GitHub Copilot CLI to Intel-hosted models that are not counted toward the
Copilot premium-request budget. The wrapper is run directly wherever it can
be found (a Cth.ai shell, a terminal of a Cth.ai VS Code window, or the
site's installed copy); only when none works does a call enter the Cth setup.
Every model authenticates with a cached Autobots token, which needs a one-time
``autobots login``.

Selected models are stored as ``cth.ai:<id>`` so the route is explicit. The
site's setup command, catalogue, tool versions and variable names are data,
read from ``profiles/cthai/free_models.json`` (or ``$ATPG_CTHAI_CONFIG``).
"""

from __future__ import annotations

import getpass
import json
import logging
import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

from .. import session

logger = logging.getLogger(__name__)

#: Prefix of a free-model selection in ``AgentConfig.cli_model``.
PREFIX = "cth.ai:"

#: Selection that always means the newest free Gemini in the catalogue.
NEWEST_GEMINI = PREFIX + "@newest-gemini"

_GEMINI_VERSION = re.compile(r"gemini-(\d+(?:\.\d+)*)", re.IGNORECASE)

SITE_CONFIG = (Path(__file__).resolve().parents[2] / "profiles" / "cthai"
               / "free_models.json")
SITE_CONFIG_ENV = "ATPG_CTHAI_CONFIG"
CATALOG_ENV = "ATPG_CTHAI_CATALOG"
#: Overrides the site's setup command when set (tests use it).
SETUP_COMMAND: Optional[str] = None
#: A user's own ``-cfg_ov`` file, for when the pinned versions go stale.
CFG_OV_ENV = "ATPG_CTHAI_CFG_OV"
#: A wrapper to run directly, or "0" to never use the site's installed copy.
WRAPPER_ENV = "ATPG_CTHAI_WRAPPER"
_OFF = ("0", "off", "no", "none", "false")

TOKEN_DIR = Path.home() / ".autobots_tokens"
DEFAULT_SCOPE = "llm_access"

#: Seconds added to the call timeout when the Cth setup has to be entered.
PSETUP_OVERHEAD_S = 90
#: The setup must have started the model call by then, or it is stopped.
SETUP_START_TIMEOUT_S = 300

BEGIN_MARKER = "@@ATPG_CTHAI_BEGIN@@"
END_MARKER = "@@ATPG_CTHAI_END rc="

SLOW_NOTE = (
    "Slower here: the Cth.ai 'copilot' command cannot be run directly from "
    "this window, so every request first enters the Cth.ai setup in the "
    "background, adding roughly 5-15 seconds per answer. Opening the app "
    "from a Cth.ai shell removes the delay.")

LIMITS_NOTE = "Rate limits: 50 calls per minute and 2000 per day."

LOGIN_NEEDED = (
    "Free Cth.ai models need a one-time login. Click 'Log in…' on the "
    "readiness line (or see Help > Agent Smith > Free Cth.ai models), or "
    "in a Cth.ai shell run:  autobots login --device-code")

NO_FREE_GEMINI = (
    "The free Cth.ai model list could not be read just now, so the newest "
    "free Gemini could not be chosen. Nothing was sent, and no GitHub "
    "Copilot model was used in its place. Try again, or pick another model.")

#: Variables the Copilot CLI reads a GitHub token from.
GITHUB_TOKEN_ENV = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")

#: Lines the wrapper prints about itself when run outside a Cth shell.
_WRAPPER_NOISE = ("Outside CTH environment",)

#: Hints from the Cth.ai wiki, shown in the model tooltip.
_HINTS = {
    "google/gemini-3.8-flash": "Preferred for general-purpose and agentic use.",
    "qwen3.8-27b-bf16": "Preferred for long-running, high-token tasks "
                        "(hosted inside Intel).",
}


class CthLoginRequired(RuntimeError):
    """The Autobots token for a free model is missing or no longer valid."""


class FreeRouteError(RuntimeError):
    """One way of reaching the free models failed; another may still work."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason or failure_reason(message)


def failure_reason(detail: str) -> str:
    """One line saying why a route failed: its ``Error:`` line, else the last."""
    lines = [ln.strip() for ln in (detail or "").splitlines() if ln.strip()]
    pick = next((ln for ln in lines if ln.startswith("Error:")),
                lines[-1] if lines else "it failed")
    return pick[:240]


class CthUnavailable(RuntimeError):
    """This host has no way to reach the free Cth.ai models."""


@dataclass(frozen=True)
class FreeModel:
    """One free Cth.ai model, as advertised by the shared catalogue."""

    model_id: str
    name: str
    scope_group: str = DEFAULT_SCOPE
    context_length: int = 0
    family: str = ""

    @property
    def selection(self) -> str:
        return PREFIX + self.model_id

    @property
    def is_gemini(self) -> bool:
        return (self.family.lower() == "gemini"
                or "gemini" in self.model_id.lower())

    @property
    def gemini_version(self) -> Tuple[int, ...]:
        m = _GEMINI_VERSION.search(self.model_id)
        return tuple(int(p) for p in m.group(1).split(".")) if m else ()

    def tooltip(self) -> str:
        lines = [f"{self.name}  ({self.model_id})",
                 "Free: not counted toward your Copilot premium budget."]
        if self.context_length:
            lines.append(f"Context window: {self.context_length:,} tokens.")
        hint = _HINTS.get(self.model_id)
        if hint:
            lines.append(hint)
        lines.append(LIMITS_NOTE)
        return "\n".join(lines)


def newest_gemini(models: Optional[List[FreeModel]] = None
                  ) -> Optional[FreeModel]:
    """The Gemini with the highest version; the first listed wins a tie."""
    if models is None:
        models = load_free_models()
    best = None
    for m in models:
        if m.is_gemini and (best is None
                            or m.gemini_version > best.gemini_version):
            best = m
    return best


def is_newest_gemini(selection: str) -> bool:
    return (selection or "").strip() == NEWEST_GEMINI


def free_model_id(selection: str,
                  models: Optional[List[FreeModel]] = None) -> Optional[str]:
    """The Cth.ai model id of *selection*, or None for a Copilot model
    (and for :data:`NEWEST_GEMINI` when the catalogue has no Gemini)."""
    text = (selection or "").strip()
    if text == NEWEST_GEMINI:
        best = newest_gemini(models)
        return best.model_id if best else None
    if text.startswith(PREFIX) and len(text) > len(PREFIX):
        return text[len(PREFIX):]
    return None


def site_config() -> dict:
    path = os.environ.get(SITE_CONFIG_ENV, "").strip() or str(SITE_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        logger.debug("No Cth.ai site settings at %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def setup_command() -> str:
    return SETUP_COMMAND or str(site_config().get("setup_command") or "")


def load_free_models(path: Optional[str] = None) -> List[FreeModel]:
    """Read model ids and names from the catalogue; never its provider keys."""
    cat = (path or os.environ.get(CATALOG_ENV, "").strip()
           or str(site_config().get("catalog") or ""))
    if not cat:
        return []
    try:
        with open(cat, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        logger.debug("No Cth.ai model catalogue at %s: %s", cat, exc)
        return []
    out = []
    for entry in data.get("models") or []:
        mid = str(entry.get("id") or "").strip()
        if not mid:
            continue
        name = str(entry.get("displayName") or mid).strip()
        if name.lower().startswith("cth.ai "):
            name = name[len("cth.ai "):]
        auth = entry.get("auth") or {}
        try:
            ctx = int(entry.get("context_length") or 0)
        except (TypeError, ValueError):
            ctx = 0
        out.append(FreeModel(model_id=mid, name=name,
                             scope_group=str(auth.get("scope_group")
                                             or DEFAULT_SCOPE),
                             context_length=ctx,
                             family=str(entry.get("family") or "")))
    return out


def scope_for(model_id: str, models: Optional[List[FreeModel]] = None) -> str:
    for m in models if models is not None else load_free_models():
        if m.model_id == model_id:
            return m.scope_group
    return DEFAULT_SCOPE


def token_path(scope_group: str = DEFAULT_SCOPE) -> Path:
    return TOKEN_DIR / f"{scope_group}.json"


def login_done(scope_group: str = DEFAULT_SCOPE) -> bool:
    """True once ``autobots login`` has cached a token for *scope_group*."""
    return token_path(scope_group).is_file()


# -- routes: how a call reaches the wrapper --------------------------------------

SHELL, HOME, SITE, SETUP = "shell", "home", "site", "setup"


@dataclass(frozen=True)
class Route:
    """One way to run ``copilot --cth.model``: a wrapper found on PATH
    (``shell``), under the Cth.ai home variable (``home``), the site's
    installed copy (``site``), or through the Cth setup (``setup``)."""

    kind: str
    wrapper: str = ""

    @property
    def direct(self) -> bool:
        return self.kind != SETUP


#: Wrappers (real paths) that failed in this process while another route
#: answered, with the reason.
_BROKEN: Dict[str, str] = {}
_WRAPPER_CACHE: Dict[Tuple[str, int, int], bool] = {}


def mark_broken(wrapper: str, reason: str) -> None:
    _BROKEN[os.path.realpath(wrapper)] = (reason or "it failed").strip()


def broken_reason() -> str:
    """Why a wrapper found here is not used, or ""."""
    return next(iter(_BROKEN.values()), "")


def reset_broken() -> None:
    _BROKEN.clear()


def _is_wrapper(path: str) -> bool:
    """True for an executable ``copilot`` that understands ``--cth.model``."""
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
        if not os.path.isfile(real) or not os.access(path, os.X_OK):
            return False
        key = (real, st.st_mtime_ns, st.st_size)
        if key not in _WRAPPER_CACHE:
            with open(real, "r", encoding="utf-8", errors="replace") as fh:
                _WRAPPER_CACHE[key] = "--cth.model" in fh.read(200_000)
        return _WRAPPER_CACHE[key]
    except OSError:
        return False


def _names(key: str) -> List[str]:
    value = site_config().get(key) or []
    if isinstance(value, str):
        value = [value]
    return [str(v) for v in value if v]


def resolved_versions() -> Tuple[Dict[str, str], List[str]]:
    """The tool versions to ask the setup for, and what had to change.

    A pinned version the site has removed is replaced by the first
    fallback that is installed, so the free models keep working until the
    app's own pin is updated.
    """
    cfg = site_config()
    versions = {str(t): str(v) for t, v in
                (cfg.get("tool_versions") or {}).items()}
    roots = cfg.get("tool_roots") or {}
    notes = []
    for tool, version in list(versions.items()):
        root = str(roots.get(tool) or "")
        if not root or not os.path.isdir(root) \
                or os.path.exists(os.path.join(root, version)):
            continue
        other = next((v for v in _names("fallback_versions")
                      if os.path.exists(os.path.join(root, v))), "")
        if other:
            versions[tool] = other
            notes.append(f"{tool} {version} is no longer installed on this "
                         f"site; using '{other}' instead.")
        else:
            notes.append(f"{tool} {version} is no longer installed on this "
                         "site.")
    return versions, notes


def version_problem() -> str:
    """What the user should know when a pinned tool version is gone, or ""."""
    if os.environ.get(CFG_OV_ENV, "").strip():
        return ""
    notes = resolved_versions()[1]
    if not notes:
        return ""
    return (" ".join(notes) + " Update the app; until then you can point "
            f"${CFG_OV_ENV} at a file with a [toolversion] section that "
            "names current versions.")


def site_wrapper(environ: Optional[Mapping[str, str]] = None
                 ) -> Optional[str]:
    """The site's installed wrapper, usable from any shell, or None."""
    env = os.environ if environ is None else environ
    own = str(env.get(WRAPPER_ENV, os.environ.get(WRAPPER_ENV, ""))).strip()
    if own.lower() in _OFF:
        return None
    if own:
        return own if _is_wrapper(own) else None
    cfg = site_config()
    tool = str(cfg.get("wrapper_tool") or "")
    root = str((cfg.get("tool_roots") or {}).get(tool) or "")
    rel = str(cfg.get("wrapper_path") or "")
    version = resolved_versions()[0].get(tool, "")
    if not (root and rel and version):
        return None
    cand = os.path.join(root, version, rel)
    return cand if _is_wrapper(cand) else None


def routes(environ: Optional[dict] = None) -> List[Route]:
    """Every way to reach the free models from here, fastest first."""
    env = os.environ if environ is None else environ
    out: List[Route] = []
    seen = set()

    def add(kind: str, path: Optional[str]) -> None:
        if not path or not _is_wrapper(path):
            return
        real = os.path.realpath(path)
        if real in seen or real in _BROKEN:
            return
        seen.add(real)
        out.append(Route(kind, path))

    for folder in str(env.get("PATH", "")).split(os.pathsep):
        if folder:
            add(SHELL, os.path.join(folder, "copilot"))
    for name in _names("home_env"):
        if env.get(name):
            add(HOME, os.path.join(str(env[name]), "bin", "copilot"))
    add(SITE, site_wrapper(env))
    if setup_command():
        out.append(Route(SETUP))
    return out


def find_wrapper(environ: Optional[dict] = None) -> Optional[str]:
    """The Cth.ai ``copilot`` wrapper that can be run directly, or None."""
    first = next(iter(routes(environ)), None)
    return first.wrapper if first is not None and first.direct else None


def ward_dir() -> Path:
    """Private Cth work area used when the app has to enter the setup itself."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = str(os.getuid())
    return session.private_dir(
        Path(tempfile.gettempdir()) / f"atpg_cthai_{user}")


def cfg_ov_file(ward: Path) -> str:
    own = os.environ.get(CFG_OV_ENV, "").strip()
    if own:
        return own
    cfg = ward / "cth-cfg.txt"
    versions = resolved_versions()[0]
    body = "[toolversion]\n" + "".join(
        f"{tool} = {ver}\n" for tool, ver in versions.items())
    if not cfg.is_file() or cfg.read_text(encoding="utf-8") != body:
        cfg.write_text(body, encoding="utf-8")
    return str(cfg)


def headless_env(env: dict) -> dict:
    """*env* without a display: the Cth setup shows a CTH.ai splash screen
    (and can open VS Code) whenever it finds one, and a model call needs none."""
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(name, None)
    return env


def route_env(env: dict, route: Route) -> dict:
    """Adjust *env* (a copy for one call) to *route*.

    A directly run wrapper keeps its sessions in the app's private work
    area, as the setup route does, so a conversation can continue on
    another route and nothing is written into the user's home or project.
    The setup refuses to start inside another setup, so its markers go.
    """
    if route.direct:
        ward = str(ward_dir())
        for name in _names("workarea_env"):
            env[name] = ward
    else:
        for name in _names("session_env"):
            env.pop(name, None)
    return env


def psetup_argv(script: str, ward: Optional[Path] = None) -> List[str]:
    """Run *script* inside a Cth.ai setup in the app's private work area."""
    ward = ward or ward_dir()
    # "-x" keeps a Cth.ai shell open afterwards, and that shell opens VS Code.
    flag = str(site_config().get("command_flag") or "-cmd")
    return [setup_command(), "-cfg_ov", cfg_ov_file(ward), "-ward", str(ward),
            flag, script]


def build_command(model_id: str, args: List[str], scratch: str,
                  environ: Optional[dict] = None,
                  stdin_path: Optional[str] = None,
                  route: Optional[Route] = None) -> Tuple[List[str], bool]:
    """argv that runs ``copilot --cth.model <model_id> <args>``.

    Returns ``(argv, via_psetup)``. *route* defaults to the fastest one
    (see :func:`routes`). A wrapper is run directly. Otherwise a script in
    *scratch* runs it through the Cth setup
    between two marker lines, because the setup prints its own banner and
    does not pass the inner exit status on; that script feeds *stdin_path*
    (the prompt, when it is too long for the command line) to the CLI.
    """
    if route is None:
        route = next(iter(routes(environ)), None)
    if route is None:
        raise CthUnavailable(
            "The free Cth.ai models cannot be reached from this host: no "
            "Cth.ai 'copilot' command was found and no Cth setup command is "
            "configured. Pick a GitHub Copilot model instead.")
    if route.direct:
        return [route.wrapper, "--cth.model", model_id] + list(args), False
    if not os.path.isfile(setup_command()):
        raise CthUnavailable(
            f"The Cth setup command ({setup_command()}) does not exist on "
            "this host, so the free Cth.ai models cannot be reached from "
            "here. Pick a GitHub Copilot model instead.")
    inner = " ".join(shlex.quote(a) for a in
                     ["copilot", "--cth.model", model_id] + list(args))
    source = shlex.quote(stdin_path) if stdin_path else "/dev/null"
    script = os.path.join(scratch, "cthai_run.sh")
    with open(script, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n"
                 f"echo '{BEGIN_MARKER}'\n"
                 f"{inner} < {source}\n"
                 "rc=$?\n"
                 f"echo \"{END_MARKER}$rc@@\"\n"
                 "exit $rc\n")
    os.chmod(script, 0o700)
    return psetup_argv(script), True


def login_script(ward: Optional[Path] = None) -> str:
    """A script that logs in, then waits so the user can read the result."""
    ward = ward or ward_dir()
    script = ward / "cthai_login.sh"
    script.write_text(
        "#!/bin/sh\n"
        "echo 'One-time login for the free Cth.ai models.'\n"
        "echo 'Open the link below in a browser, enter the code, and sign in"
        " with your Intel account.'\n"
        "echo\n"
        "autobots login --device-code\n"
        "echo\n"
        "printf 'Done. Press Enter to close this window. '\n"
        "read _\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return str(script)


def login_argv() -> List[str]:
    """argv that opens the one-time login inside a Cth.ai setup."""
    # The setup refuses to start inside another one (a project shell).
    clear = [part for name in _names("session_env") for part in ("-u", name)]
    return (["env"] + clear if clear else []) + psetup_argv(login_script())


def login_command_text() -> str:
    """The same login as a command the user can paste into any terminal."""
    return " ".join(shlex.quote(a) for a in login_argv())


def reopen_argv(restore: str, python: str, repo: str,
                copilot_home: str = "", ward: Optional[Path] = None
                ) -> List[str]:
    """argv that starts this GUI inside a Cth.ai setup and restores *restore*.

    The display is kept (the GUI needs it), so the CTH.ai splash shows once.
    """
    ward = ward or ward_dir()
    lines = ["#!/bin/sh",
             f"cd {shlex.quote(repo)} || exit 1",
             "unset PYTHONHOME",
             f"PYTHONPATH={shlex.quote(repo)}${{PYTHONPATH:+:$PYTHONPATH}}",
             "export PYTHONPATH"]
    if copilot_home:
        lines += [f"COPILOT_HOME={shlex.quote(copilot_home)}",
                  "export COPILOT_HOME"]
    lines.append("exec " + " ".join(shlex.quote(a) for a in [
        python, "-m", "atpg_coverage_debug_agent", "--restore", restore]))
    script = ward / "cthai_reopen.sh"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return psetup_argv(str(script), ward)


def explain_error(text: str) -> Optional[str]:
    """A plain-language explanation of a known free-model failure."""
    low = (text or "").lower()
    if ("autobots login" in low or "no cached token" in low
            or "could not obtain a valid token" in low):
        return LOGIN_NEEDED
    if "403" in low:
        return ("The Cth.ai model service refused the request (HTTP 403). "
                "This is usually a no_proxy setting: remove no_proxy/NO_PROXY "
                "from ~/.cshrc, ~/.cshrc.$USER and ~/.aliases, or make sure "
                "it includes .intel.com, .openai.azure.com, .azure-api.net, "
                ".services.ai.azure.com and .p.googleapis.com.")
    if "429" in low or "rate limit" in low or "too many requests" in low:
        return "The free Cth.ai models are busy for you right now. " + LIMITS_NOTE
    if "not found in llm.json" in low:
        return ("This Cth.ai model is no longer offered. Pick another model "
                "from the Free group.")
    return None


class OutputFilter:
    """Strip the Cth.ai banners from a streamed CLI answer.

    Through the Cth setup everything before :data:`BEGIN_MARKER` is setup
    output (kept as :attr:`preamble` for error messages) and the
    :data:`END_MARKER` line carries the real exit status; anything after it
    is dropped. The wrapper's own
    ``Model : cth.ai:<id>`` line and the blank after it are dropped too.

    With *hold_errors* an output that opens with the wrapper's ``Error:``
    is kept back (:attr:`held`) until :meth:`release`, so a failed attempt
    that is retried another way never shows up in the streamed answer.
    """

    def __init__(self, wait_for_marker: bool,
                 hold_errors: bool = False) -> None:
        self._started = not wait_for_marker
        self._buf = ""
        self._skip_blank = False
        self._hold: Optional[bool] = None if hold_errors else False
        self._held: List[str] = []
        self._noise = tuple(_names("wrapper_noise")) or _WRAPPER_NOISE
        self.preamble = ""
        self.rc: Optional[int] = None

    @property
    def started(self) -> bool:
        return self._started

    @property
    def held(self) -> str:
        return "".join(self._held)

    def release(self) -> str:
        """The text kept back, once the call is known to have succeeded."""
        text, self._held, self._hold = "".join(self._held), [], False
        return text

    def _emit(self, text: str) -> str:
        if self._hold is None:
            if not text.strip():
                self._held.append(text)
                return ""
            self._hold = text.lstrip().startswith("Error:")
            if not self._hold:
                text, self._held = "".join(self._held) + text, []
        if self._hold:
            self._held.append(text)
            return ""
        return text

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        out = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            kept = self._line(line)
            if kept is not None:
                out.append(self._emit(kept + "\n"))
        return "".join(out)

    def finish(self) -> str:
        rest, self._buf = self._buf, ""
        if not rest:
            return ""
        kept = self._line(rest)
        return self._emit(kept) if kept else ""

    def _line(self, line: str) -> Optional[str]:
        bare = line.rstrip("\r")
        if not self._started:
            if bare.strip() == BEGIN_MARKER:
                self._started = True
            else:
                self.preamble += line + "\n"
            return None
        if self.rc is not None:
            return None  # the Cth setup's own output after the call
        if bare.startswith(END_MARKER):
            try:
                self.rc = int(bare[len(END_MARKER):].rstrip("@"))
            except ValueError:
                self.rc = 1
            return None
        if bare.startswith("Model") and ": cth.ai:" in bare:
            self._skip_blank = True
            return None
        if bare.startswith(self._noise):
            return None
        if self._skip_blank:
            self._skip_blank = False
            if not bare.strip():
                return None
        return line
