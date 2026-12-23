"""Carry the open work over when the GUI reopens itself (inside Cth.ai, or
after an update)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable, List, Optional

from ..models import AnalysisReport
from ..reporting.session_report import load_report, save_report

MANIFEST = "manifest.json"
STARTED = "started"
READY = "ready"
FAILED = "failed"
#: The handed-over GitHub token (0600; deleted once read).
TOKEN_FILE = "token"
#: The handed-over HTTP API key (0600; deleted once read).
API_KEY_FILE = "api_key"
FOLDER_PREFIX = "reopen_"

#: How long the old window waits for the Cth.ai setup to open the new one.
TIMEOUT_S = 180
#: Snapshot folders older than this are left-overs of a crashed hand-off.
STALE_AFTER_S = 7 * 24 * 3600

logger = logging.getLogger(__name__)


def _write_secret(path: Path, text: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def write_snapshot(parent: Path, partitions: List[dict], active_idx: int,
                   report: Optional[AnalysisReport],
                   base_report: Optional[AnalysisReport],
                   tab: str, visualizer: Optional[dict] = None,
                   reason: str = "cthai", compare: Optional[dict] = None,
                   vis_forms: Optional[dict] = None,
                   token: str = "", queue: Optional[List[dict]] = None,
                   chat_draft: str = "", api_key: str = "") -> Path:
    """Save the open reports into a new private directory; return the manifest.

    *partitions* holds ``{"name", "report", "base_report"}`` dicts (a
    multi-partition run); otherwise the single *report* is saved.
    *visualizer* says where the running Tessent session can be reached.
    *compare* is ``{"settings", "reports": {"a", "b"}}`` from the Compare
    tab; a report that is the open one is stored as a reference to it.
    *queue* is the partitions waiting to be analysed (paths only) and
    *chat_draft* the question typed but not sent.
    *token* and *api_key* go into 0600 files, never into the manifest.
    A snapshot that cannot be written completely leaves nothing behind.
    """
    Path(parent).mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=FOLDER_PREFIX, dir=str(parent)))
    try:
        return _fill_snapshot(folder, partitions, active_idx, report,
                              base_report, tab, visualizer, reason, compare,
                              vis_forms, token, queue, chat_draft, api_key)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _fill_snapshot(folder: Path, partitions, active_idx, report, base_report,
                   tab, visualizer, reason, compare, vis_forms, token, queue,
                   chat_draft, api_key) -> Path:
    def save(rep: AnalysisReport, name: str) -> str:
        # The category files can be written again from the report itself.
        save_report(rep, str(folder / name), dump_categories=False)
        return name

    entries = []
    items = partitions or ([{"name": "", "report": report,
                             "base_report": base_report}] if report else [])
    for i, part in enumerate(items):
        entry = {"name": part.get("name", ""),
                 "report": save(part["report"], f"report_{i}.json")}
        base = part.get("base_report")
        if base is not None and base is not part["report"]:
            entry["base_report"] = save(base, f"base_{i}.json")
        entries.append(entry)
    compare_entry = None
    if compare:
        compare_entry = {"settings": compare.get("settings") or {},
                         "reports": {}}
        for tag, rep in (compare.get("reports") or {}).items():
            if rep is None:
                continue
            if rep is report:
                compare_entry["reports"][tag] = "@current"
                continue
            compare_entry["reports"][tag] = save(rep, f"compare_{tag}.json")
    token_file = api_key_file = ""
    if token and token.strip():
        token_file = TOKEN_FILE
        _write_secret(folder / TOKEN_FILE, token.strip())
    if api_key and api_key.strip():
        api_key_file = API_KEY_FILE
        _write_secret(folder / API_KEY_FILE, api_key.strip())
    manifest = {"version": 1, "created": time.time(),
                "multi": bool(partitions), "active": max(active_idx, 0),
                "tab": tab, "reports": entries, "visualizer": visualizer,
                "reason": reason, "compare": compare_entry,
                "vis_forms": vis_forms or None, "token_file": token_file,
                "api_key_file": api_key_file,
                "queue": [dict(q) for q in (queue or [])],
                "chat_draft": str(chat_draft or "")}
    path = folder / MANIFEST
    path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return path


def read_snapshot(manifest: str) -> dict:
    """Load a snapshot: ``{"multi", "active", "tab", "partitions",
    "visualizer"}``.

    Each partition is ``{"name", "report", "base_report"}``.
    """
    folder = Path(manifest).parent
    data = json.loads(Path(manifest).read_text(encoding="utf-8"))
    parts = []
    for entry in data.get("reports") or []:
        rep = load_report(str(folder / entry["report"]))
        base = (load_report(str(folder / entry["base_report"]))
                if entry.get("base_report") else rep)
        parts.append({"name": entry.get("name", ""), "report": rep,
                      "base_report": base})
    compare = None
    entry = data.get("compare")
    if isinstance(entry, dict):
        reports = {}
        for tag, name in (entry.get("reports") or {}).items():
            if name == "@current":
                active = min(int(data.get("active") or 0), len(parts) - 1)
                reports[tag] = parts[active]["report"] if parts else None
            elif name:
                reports[tag] = load_report(str(folder / name))
        compare = {"settings": entry.get("settings") or {},
                   "reports": reports}
    return {"multi": bool(data.get("multi")),
            "active": int(data.get("active") or 0),
            "tab": str(data.get("tab") or ""), "partitions": parts,
            "visualizer": data.get("visualizer") or None,
            "reason": str(data.get("reason") or "cthai"),
            "compare": compare,
            "vis_forms": data.get("vis_forms") or None,
            "queue": [q for q in (data.get("queue") or [])
                      if isinstance(q, dict)],
            "chat_draft": str(data.get("chat_draft") or "")}


def note(message: str) -> None:
    """A progress line for the hand-off log (the new window's stderr)."""
    print(f"[reopen {time.strftime('%H:%M:%S')}] {message}", file=sys.stderr,
          flush=True)


def _mark(manifest: str, name: str, text: str) -> bool:
    """Leave a marker for the old window; False when it stopped waiting
    (it removes the folder on cancel, timeout and failure)."""
    folder = Path(manifest).parent
    try:
        if not Path(manifest).is_file():
            return False
        (folder / name).write_text(text, encoding="utf-8")
    except OSError:
        return False
    return True


def mark_started(manifest: str) -> bool:
    return _mark(manifest, STARTED, str(os.getpid()))


def is_started(manifest: Path) -> bool:
    return (manifest.parent / STARTED).is_file()


def mark_ready(manifest: str) -> bool:
    return _mark(manifest, READY, str(os.getpid()))


def is_ready(manifest: Path) -> bool:
    return (manifest.parent / READY).is_file()


def mark_failed(manifest: str, message: str) -> bool:
    return _mark(manifest, FAILED, message)


def failure(manifest: Path) -> Optional[str]:
    """The new window's error message, if it could not load the snapshot."""
    try:
        return (manifest.parent / FAILED).read_text(encoding="utf-8")
    except OSError:
        return None


def log_tail(path: Path, lines: int = 15) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.strip().splitlines()[-lines:])


def discard(manifest: Path) -> None:
    shutil.rmtree(Path(manifest).parent, ignore_errors=True)


def sweep(parents: Iterable, keep: Optional[str] = None,
          max_age_s: float = STALE_AFTER_S) -> List[str]:
    """Remove this user's snapshot folders left by a hand-off that crashed.

    Only real directories named ``reopen_*`` that this user owns and that
    are older than *max_age_s* go; *keep* (a manifest in use) stays.
    """
    removed = []
    kept = os.path.realpath(os.path.dirname(keep)) if keep else ""
    now = time.time()
    for parent in parents:
        try:
            names = os.listdir(str(parent))
        except OSError:
            continue
        for name in names:
            path = os.path.join(str(parent), name)
            if not name.startswith(FOLDER_PREFIX):
                continue
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if (not os.path.isdir(path) or os.path.islink(path)
                    or st.st_uid != os.getuid()
                    or now - st.st_mtime < max_age_s
                    or os.path.realpath(path) == kept):
                continue
            shutil.rmtree(path, ignore_errors=True)
            if not os.path.exists(path):
                removed.append(path)
    if removed:
        logger.info("Removed %d old hand-off folder(s)", len(removed))
    return removed
