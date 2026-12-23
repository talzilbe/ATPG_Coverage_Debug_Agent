"""Update check and self-update: release file, git states, GUI wiring."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time

import pytest

from atpg_coverage_debug_agent import RELEASE_FILE, __version__, updater

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
       "-c", "init.defaultBranch=main", "-c", "advice.detachedHead=false"]


def g(repo, *args) -> str:
    return subprocess.run([*GIT, "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _release_text(version: str) -> str:
    majors = [f"1.{i}" for i in range(int(version.split(".")[1]) + 1)]
    return json.dumps({"version": version, "releases": [
        {"version": v, "date": "2026-11-01", "notes": [f"notes for {v}"]}
        for v in reversed(majors)]})


class Repos:
    def __init__(self, root):
        self.root = root
        self.origin = root / "origin.git"
        subprocess.run([*GIT, "init", "--bare", "-q", str(self.origin)],
                       check=True)
        g(self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
        self.pub = root / "pub"
        subprocess.run([*GIT, "clone", "-q", str(self.origin), str(self.pub)],
                       check=True, capture_output=True)
        g(self.pub, "checkout", "-q", "-B", "main")
        (self.pub / "demo_pkg").mkdir()
        (self.pub / "demo_pkg" / "__init__.py").write_text("OK = 1\n")
        (self.pub / "requirements.txt").write_text("pytest\n")
        self.publish("1.0")
        self.user = root / "user"
        subprocess.run([*GIT, "clone", "-q", str(self.origin), str(self.user)],
                       check=True, capture_output=True)

    def publish(self, version: str, files=None) -> None:
        (self.pub / "release.json").write_text(_release_text(version))
        for name, text in (files or {}).items():
            (self.pub / name).write_text(text)
        g(self.pub, "add", "-A")
        g(self.pub, "commit", "-q", "-m", f"release {version}")
        g(self.pub, "push", "-q", "origin", "main")


@pytest.fixture
def repos(tmp_path):
    return Repos(tmp_path)


# -- versions and the shipped release file --------------------------------------

def test_version_order():
    p = updater.parse_version
    assert p("0.10.0") > p("0.9.1")
    assert p("1.0") == p("1.0.0") == p("v1.0")
    assert p("") == (0,)


def test_shipped_release_file_is_consistent():
    rel = updater.read_release(RELEASE_FILE)
    assert rel and rel["version"] == __version__
    versions = [updater.parse_version(r["version"]) for r in rel["releases"]]
    assert versions == sorted(versions, reverse=True)
    assert len(set(versions)) == len(versions)
    assert versions[0] == updater.parse_version(rel["version"])
    assert all(r.get("notes") for r in rel["releases"])


def test_notes_between_is_newest_first_and_bounded():
    rel = json.loads(_release_text("1.3"))
    got = [r["version"] for r in updater.notes_between(rel, "1.0", "1.2")]
    assert got == ["1.2", "1.1"]


def test_git_never_prompts():
    env = updater.git_env()
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]


# -- what the check decides ----------------------------------------------------

def test_up_to_date(repos):
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.UP_TO_DATE and not c.actionable


def test_published_version_is_offered_with_its_notes(repos):
    repos.publish("1.1")
    repos.publish("1.2")
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.UPDATE and c.target == "1.2"
    assert [r["version"] for r in c.notes] == ["1.2", "1.1"]
    assert "git pull --ff-only origin main" in c.command


def test_newer_files_on_disk_only_need_a_restart(repos):
    repos.publish("1.1")
    g(repos.user, "pull", "-q", "--ff-only")
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.RESTART and c.target == "1.1"
    assert c.notes[0]["notes"] == ["notes for 1.1"]


def test_local_edits_block_the_update(repos):
    repos.publish("1.1")
    (repos.user / "requirements.txt").write_text("changed\n")
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.BLOCKED and "requirements.txt" in c.reason


def test_untracked_files_do_not_block(repos):
    repos.publish("1.1")
    (repos.user / "scratch.log").write_text("x")
    assert updater.check(str(repos.user), running="1.0").kind == updater.UPDATE


def test_local_commits_block_the_update(repos):
    repos.publish("1.1")
    (repos.user / "mine.txt").write_text("x")
    g(repos.user, "add", "mine.txt")
    g(repos.user, "commit", "-q", "-m", "mine")
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.BLOCKED and "1 local commit" in c.reason


def test_another_branch_blocks_the_update(repos):
    repos.publish("1.1")
    g(repos.user, "checkout", "-q", "-b", "work")
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.BLOCKED and "'work'" in c.reason


def test_a_copy_the_user_cannot_write_names_its_owner(repos, monkeypatch):
    repos.publish("1.1")
    monkeypatch.setattr(updater.os, "access", lambda *a, **k: False)
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.ASK and c.owner
    assert c.owner in c.reason and not c.can_restart


def test_not_a_git_checkout(tmp_path):
    (tmp_path / "release.json").write_text(_release_text("1.0"))
    assert updater.check(str(tmp_path), running="1.0").kind == updater.UNKNOWN
    (tmp_path / "release.json").write_text(_release_text("1.1"))
    assert updater.check(str(tmp_path), running="1.0").kind == updater.RESTART


def test_unreachable_github_says_why(repos):
    g(repos.user, "remote", "set-url", "origin", str(repos.root / "gone.git"))
    g(repos.user, "update-ref", "-d", "refs/remotes/origin/main")
    c = updater.check(str(repos.user), running="1.0")
    assert c.kind == updater.UNKNOWN and "git fetch failed" in c.reason


# -- applying it ---------------------------------------------------------------

def _fake_python(tmp_path, log):
    path = tmp_path / "fakepy"
    path.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        "if sys.argv[1:3] == ['-m', 'pip']:\n"
        f"    open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]))\n"
        "    sys.exit(0)\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}] + sys.argv[1:])\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_update_fast_forwards_and_checks_the_new_code(repos, tmp_path):
    repos.publish("1.1")
    log = tmp_path / "pip.log"
    res = updater.apply_update(str(repos.user), _fake_python(tmp_path, log),
                               smoke_module="demo_pkg")
    assert res.ok, res.details
    assert g(repos.user, "rev-parse", "HEAD") == g(repos.pub, "rev-parse", "HEAD")
    assert not log.exists(), "pip only runs when requirements change"


def test_changed_requirements_are_installed(repos, tmp_path):
    repos.publish("1.1", {"requirements.txt": "pytest\nrich\n"})
    log = tmp_path / "pip.log"
    res = updater.apply_update(str(repos.user), _fake_python(tmp_path, log),
                               smoke_module="demo_pkg")
    assert res.ok
    assert log.read_text() == "-m pip install -r requirements.txt"


def test_a_version_that_does_not_import_is_rolled_back(repos, tmp_path):
    old = g(repos.user, "rev-parse", "HEAD")
    repos.publish("1.1", {"demo_pkg/__init__.py": "raise SystemExit(7)\n"})
    res = updater.apply_update(str(repos.user), sys.executable,
                               smoke_module="demo_pkg")
    assert not res.ok and "put back" in res.message
    assert g(repos.user, "rev-parse", "HEAD") == old


def test_a_pull_that_cannot_fast_forward_changes_nothing(repos):
    repos.publish("1.1")
    (repos.user / "mine.txt").write_text("x")
    g(repos.user, "add", "mine.txt")
    g(repos.user, "commit", "-q", "-m", "mine")
    head = g(repos.user, "rev-parse", "HEAD")
    res = updater.apply_update(str(repos.user), sys.executable,
                               smoke_module="demo_pkg")
    assert not res.ok and "git pull failed" in res.message
    assert g(repos.user, "rev-parse", "HEAD") == head


def test_restart_command_runs_this_checkout(monkeypatch):
    monkeypatch.setenv("PYTHONHOME", "/x")
    monkeypatch.setenv("PYTHONPATH", "/old")
    argv, env = updater.restart_command("/s/manifest.json", "/py", "/repo")
    assert argv == ["/py", "-m", "atpg_coverage_debug_agent", "--restore",
                    "/s/manifest.json"]
    assert env["PYTHONPATH"] == f"/repo{os.pathsep}/old"
    assert "PYTHONHOME" not in env


# -- the window ----------------------------------------------------------------

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    from atpg_coverage_debug_agent.config import settings as settings_mod
    from atpg_coverage_debug_agent.gui import main_window as mw
    from atpg_coverage_debug_agent.gui.agent_panel import AgentPanel
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    monkeypatch.setattr(settings_mod, "_DEFAULT_CONFIG_FILE",
                        tmp_path / "settings.json")
    monkeypatch.setattr(AgentPanel, "refresh_models", lambda self: None)
    win = mw.MainWindow()
    win._update_sync = True
    win.errors = []
    monkeypatch.setattr(win, "_error", win.errors.append)
    win.closed = []
    monkeypatch.setattr(win, "close", lambda: win.closed.append(True))
    yield win
    win.agent_panel.shutdown()


def _offer(kind=updater.UPDATE, target="9.0", **kw):
    return updater.UpdateCheck(kind, __version__, kw.pop("disk", __version__),
                               target, target, [{"version": target,
                                                 "notes": ["Shiny"]}],
                               command="cd /r && git pull --ff-only origin main",
                               **kw)


def test_no_check_runs_when_switched_off(window):
    assert not window._update_timer.isActive()
    assert window.update_chip.isHidden()
    assert __version__ in window.windowTitle()


def test_a_new_version_shows_the_chip_and_one_notice(window, monkeypatch):
    monkeypatch.setattr(updater, "check", lambda: _offer())
    window.check_for_updates()
    assert not window.update_chip.isHidden()
    assert "9.0" in window.update_chip.text()
    assert "9.0 is available" in window.toast.label.text()
    assert window._settings.update_notified_version == "9.0"
    window.toast.hide()
    window.check_for_updates()
    assert window.toast.isHidden(), "the notice is shown once per version"
    assert not window.update_chip.isHidden()


def test_skip_hides_the_version_until_the_next_one(window, monkeypatch):
    monkeypatch.setattr(updater, "check", lambda: _offer())
    window.check_for_updates()
    window.run_update_action("skip")
    assert window.update_chip.isHidden()
    assert window._settings.update_skipped_version == "9.0"
    monkeypatch.setattr(updater, "check", lambda: _offer(target="9.1"))
    window.check_for_updates()
    assert not window.update_chip.isHidden()


def test_nothing_to_do_shows_nothing(window, monkeypatch):
    monkeypatch.setattr(updater, "check", lambda: updater.UpdateCheck(
        updater.UP_TO_DATE, __version__, __version__, __version__))
    window.check_for_updates()
    assert window.update_chip.isHidden() and window.toast.isHidden()
    assert window.update_bar.isHidden()


def test_banner_stays_until_the_user_acts(window, monkeypatch):
    """The corner notice fades; the banner keeps saying the window is old."""
    monkeypatch.setattr(updater, "check", lambda: _offer())
    window.check_for_updates()
    bar = window.update_bar
    assert bar.isVisibleTo(window)
    assert "9.0 is available" in bar.label.text()
    assert bar.action == "update" and "Update and restart" in bar.primary_btn.text()
    # A second check (the 30-minute timer) does not re-toast but keeps the bar.
    window.toast.hide()
    window.check_for_updates()
    assert bar.isVisibleTo(window)
    # One click on the banner's button starts the update.
    started = []
    monkeypatch.setattr(window, "_start_update", lambda: started.append(1))
    bar.primary_btn.click()
    assert started == [1]


def test_banner_later_hides_it_for_this_version_only(window, monkeypatch):
    monkeypatch.setattr(updater, "check", lambda: _offer())
    window.check_for_updates()
    bar = window.update_bar
    bar.later_btn.click()
    assert bar.isHidden() and not window.update_chip.isHidden()
    window.check_for_updates()
    assert bar.isHidden(), "Later lasts for the session"
    monkeypatch.setattr(updater, "check", lambda: _offer(target="9.1"))
    window.check_for_updates()
    assert bar.isVisibleTo(window) and "9.1" in bar.label.text()


def test_banner_skip_hides_chip_and_banner(window, monkeypatch):
    monkeypatch.setattr(updater, "check", lambda: _offer())
    window.check_for_updates()
    window.update_bar.skip_btn.click()
    assert window.update_bar.isHidden() and window.update_chip.isHidden()
    assert window._settings.update_skipped_version == "9.0"


def test_banner_model_per_result():
    from atpg_coverage_debug_agent.gui import main_window as mw
    assert mw.update_bar_model(None) is None
    assert mw.update_bar_model(updater.UpdateCheck(
        updater.UP_TO_DATE, __version__)) is None
    assert mw.update_bar_model(_offer())["primary"][0] == "update"
    restart = mw.update_bar_model(_offer(updater.RESTART))
    assert restart["primary"] == ("restart", "Restart now")
    assert "Restart to use it" in restart["text"]
    shared = mw.update_bar_model(_offer(updater.ASK, disk="8.5",
                                        reason="belongs to alice"))
    assert shared["primary"][0] == "restart" and "alice" in shared["text"]
    blocked = mw.update_bar_model(_offer(updater.BLOCKED,
                                         reason="local changes"))
    assert blocked["primary"][0] == "copy" and "local changes" in blocked["text"]


def test_an_old_window_is_told_to_restart_when_disk_is_newer(repos, window,
                                                             monkeypatch):
    """A newer release.json beside the running code: banner + chip say so."""
    repos.publish("1.1")
    g(repos.user, "pull", "-q", "--ff-only")
    real_check = updater.check
    monkeypatch.setattr(updater, "check",
                        lambda: real_check(str(repos.user), running="1.0"))
    window.check_for_updates()
    assert window.update_bar.action == "restart"
    assert window.update_bar.isVisibleTo(window)
    assert "Restart for v1.1" in window.update_chip.text()
    assert "1.1 is installed" in window.toast.label.text()


def test_dialog_model_per_result():
    from atpg_coverage_debug_agent.gui import main_window as mw
    ids = lambda m: [a for a, _ in m["buttons"]]  # noqa: E731
    m = mw.update_dialog_model(_offer())
    assert ids(m)[0] == "update" and "Shiny" in m["info"]
    assert "Visualizer" in m["info"]
    assert ids(mw.update_dialog_model(_offer(updater.RESTART)))[0] == "restart"
    ask = mw.update_dialog_model(_offer(updater.ASK, owner="alice",
                                        reason="belongs to alice"))
    assert "restart" not in ids(ask) and "alice" in dict(ask["buttons"])["copy"]
    shared = mw.update_dialog_model(_offer(updater.ASK, disk="8.5"))
    assert ids(shared)[0] == "restart"
    blocked = mw.update_dialog_model(_offer(updater.BLOCKED,
                                            reason="local changes"))
    assert "git pull --ff-only" in blocked["info"]
    unknown = mw.update_dialog_model(updater.UpdateCheck(
        updater.UNKNOWN, __version__, reason="no network"))
    assert "no network" in unknown["info"] and ids(unknown) == ["close"]
    assert __version__ in mw.update_dialog_model(None)["text"]


def test_update_is_refused_while_work_runs(window, monkeypatch):
    from atpg_coverage_debug_agent.gui import main_window as mw
    shown, started = [], []
    monkeypatch.setattr(window.agent_panel, "is_busy", lambda: True)
    monkeypatch.setattr(mw.QMessageBox, "information",
                        lambda *a: shown.append(a[2]))
    monkeypatch.setattr(window, "_start_update", lambda: started.append(1))
    window._update_check = _offer()
    window.run_update_action("update")
    assert "still going" in shown[0] and not started


def test_successful_update_restarts_on_the_new_version(window, monkeypatch):
    order, launched = [], []
    prepare = window._prepare_handoff
    monkeypatch.setattr(window, "_prepare_handoff",
                        lambda reason: order.append("save") or prepare(reason))
    monkeypatch.setattr(updater, "apply_update", lambda: order.append("pull")
                        or updater.UpdateResult(True, "Updated."))
    monkeypatch.setattr(window, "_launch_handoff",
                        lambda p: launched.append(p["reason"]))
    window._update_check = _offer()
    window.run_update_action("update")
    assert order == ["save", "pull"], "the work is saved before the download"
    assert launched == ["update"] and not window.errors


def test_failed_update_keeps_this_window(window, monkeypatch):
    launched = []
    monkeypatch.setattr(updater, "apply_update", lambda: updater.UpdateResult(
        False, "git pull failed.", details="not possible to fast-forward"))
    monkeypatch.setattr(updater, "check", lambda: _offer())
    monkeypatch.setattr(window, "_launch_handoff", launched.append)
    window._update_check = _offer()
    window.run_update_action("update")
    assert not launched
    assert "fast-forward" in window.errors[0]
    assert "keeps running" in window.errors[0]
    assert not list(updater.handoff_dir().glob("reopen_*")), \
        "the work saved for a failed update is removed"


def test_work_that_cannot_be_saved_never_starts_the_download(window,
                                                             monkeypatch):
    from atpg_coverage_debug_agent.gui import reopen
    pulled = []

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")     # not an OSError on purpose
    monkeypatch.setattr(reopen, "write_snapshot", boom)
    monkeypatch.setattr(updater, "apply_update", lambda: pulled.append(1))
    window._update_check = _offer()
    window.run_update_action("update")
    assert not pulled, "the files on disk stay the running version"
    assert "disk full" in window.errors[0]
    assert "Nothing was lost" in window.errors[0]
    assert getattr(window, "_reopen_state", None) is None


def test_restart_hands_the_work_to_the_new_version(window, tmp_path,
                                                   monkeypatch):
    from PySide6.QtWidgets import QApplication
    seen = tmp_path / "seen.txt"
    fake = tmp_path / "py"
    fake.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        "m = sys.argv[sys.argv.index('--restore') + 1]\n"
        f"open({str(seen)!r}, 'w').write(json.dumps([json.load(open(m))"
        "['reason'], os.getcwd(), os.environ['PYTHONPATH']]))\n"
        "open(os.path.join(os.path.dirname(m), 'ready'), 'w').close()\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(sys, "executable", str(fake))
    window._start_handoff("update")
    assert window._reopen_state["dialog"].windowTitle() == \
        "Restart with the new version"
    end = time.monotonic() + 20
    while window._reopen_state is not None:
        assert time.monotonic() < end
        QApplication.processEvents()
        window._poll_reopen()
        time.sleep(0.05)
    assert window.closed == [True] and not window.errors
    reason, cwd, path = json.loads(seen.read_text())
    assert reason == "update"
    assert cwd == updater.REPO_ROOT and path.startswith(updater.REPO_ROOT)


def test_restart_carries_the_github_token_in_memory_only(window, tmp_path,
                                                          monkeypatch):
    from PySide6.QtWidgets import QApplication
    from atpg_coverage_debug_agent.config import credentials
    seen = tmp_path / "seen.txt"
    fake = tmp_path / "py"
    fake.write_text(
        f"#!{sys.executable}\nimport glob, json, os, sys\n"
        "m = sys.argv[sys.argv.index('--restore') + 1]\n"
        "files = ''.join(open(f).read() for f in "
        "glob.glob(os.path.join(os.path.dirname(m), '*.json')))\n"
        f"open({str(seen)!r}, 'w').write(json.dumps([os.environ.get("
        f"{credentials.HANDOFF_ENV!r}), 'gho_live' in files]))\n"
        "open(os.path.join(os.path.dirname(m), 'ready'), 'w').close()\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(sys, "executable", str(fake))
    # Pasted, never committed, and the user chose not to remember it.
    window.agent_panel.auth_remember_check.setChecked(False)
    window.agent_panel.auth_token_edit.setText("gho_live")
    window._start_handoff("update")
    end = time.monotonic() + 20
    while window._reopen_state is not None:
        assert time.monotonic() < end
        QApplication.processEvents()
        window._poll_reopen()
        time.sleep(0.05)
    assert window.closed == [True] and not window.errors
    handed, on_disk = json.loads(seen.read_text())
    assert handed == "gho_live" and on_disk is False
    assert credentials.load_github_token() == ""


def test_new_window_says_it_was_updated(window, tmp_path):
    from atpg_coverage_debug_agent.gui import reopen
    manifest = reopen.write_snapshot(tmp_path, [], -1, None, None, "",
                                     reason="update")
    assert window.restore_snapshot(str(manifest))
    assert f"Updated to version {__version__}" in window.toast.label.text()


def test_help_explains_updates():
    from atpg_coverage_debug_agent.gui import help_text
    assert "Check for Updates" in help_text._EVERYDAY_HELP
    assert "ATPG_UPDATE_CHECK=0" in help_text._EVERYDAY_HELP
