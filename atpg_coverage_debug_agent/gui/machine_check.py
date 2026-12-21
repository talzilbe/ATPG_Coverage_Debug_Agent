"""Machine Check: how much memory this host gives the app, and a way out."""

from __future__ import annotations

import html
from typing import Callable, List, Optional

from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                               QPushButton, QTextBrowser, QVBoxLayout)

from .. import machine
from . import theme

_LEVEL_TEXT = {machine.LEVEL_OK: "Enough memory for typical partitions",
               machine.LEVEL_LOW: "Low memory",
               machine.LEVEL_VERY_LOW: "Very low memory"}


def chip_text(info: machine.MachineInfo) -> str:
    usable = info.usable
    return ("\u25a3 Machine: ?" if usable is None
            else f"\u25a3 Machine: {usable / machine.GB:.0f} GB free")


def chip_tip(info: machine.MachineInfo, verdict: machine.Assessment) -> str:
    lines = [f"{info.host}: {_LEVEL_TEXT[verdict.level]}.",
             f"Memory limit {machine.gb(info.limit)}, available "
             f"{machine.gb(info.usable)}."]
    lines += verdict.reasons
    lines.append("Click for the Machine Check.")
    return "\n".join(lines)


def startup_notice(info: machine.MachineInfo, verdict: machine.Assessment,
                   skipped_hosts: List[str]) -> Optional[str]:
    """The start-up warning, or None when there is nothing to say."""
    if verdict.ok or info.host in (skipped_hosts or []):
        return None
    return " ".join(verdict.reasons) or "This machine has little memory."


def max_input_bytes(info: machine.MachineInfo) -> Optional[int]:
    """Largest uncompressed fault list + netlist that fits right now."""
    usable = info.usable
    if usable is None:
        return None
    room = machine.FIT_SHARE * usable - machine.EST_BASE_BYTES
    return max(0, int(room / machine.EST_SLOPE))


def details_html(info: machine.MachineInfo,
                 verdict: machine.Assessment) -> str:
    def row(label: str, value: str) -> str:
        return (f"<tr><td><b>{html.escape(label)}</b></td>"
                f"<td>{html.escape(value)}</td></tr>")

    fits = max_input_bytes(info)
    rows = [row("Host", info.host or "unknown"),
            row("Total memory", machine.gb(info.total)),
            row("Available now", machine.gb(info.available)),
            row("Memory cap (cgroup)", machine.gb(info.cgroup_limit)
                if info.cgroup_limit else "none"),
            row("Process limit (ulimit -v)", machine.gb(info.rlimit_as)
                if info.rlimit_as else "none"),
            row("Swap", machine.gb(info.swap_total)),
            row("CPUs", str(info.cpus or "unknown"))]
    color = theme.color("ok") if verdict.ok else theme.color("warn")
    parts = [f"<h3 style='color:{color}'>{_LEVEL_TEXT[verdict.level]}</h3>",
             "<table cellspacing='4'>" + "".join(rows) + "</table>"]
    if fits is not None:
        parts.append(
            "<p>Right now this machine fits an analysis of about "
            f"<b>{machine.gb(fits)}</b> of uncompressed fault list + netlist "
            f"(peak memory is about {machine.EST_SLOPE:g}\u00d7 the input "
            "size; an estimate).</p>")
    for text in verdict.reasons + verdict.advice:
        parts.append(f"<p>{html.escape(text)}</p>")
    parts.append(
        "<p>A Tessent session on a large design can need "
        f"{machine.VISUALIZER_MIN_GB} GB or more; use <i>Heavy mode</i> in "
        "the Tessent Visualizer tab to run it on Netbatch.</p>")
    return "".join(parts)


class MachineDialog(QDialog):
    """Details, plus 'Reopen on a heavier machine' and 'Don't warn again'."""

    def __init__(self, parent, skipped: bool,
                 on_reopen: Callable[[], None],
                 probe: Callable[[], machine.MachineInfo] = machine.probe):
        super().__init__(parent)
        self.setWindowTitle("Machine Check")
        self.resize(560, 520)
        self._probe = probe
        self._on_reopen = on_reopen
        layout = QVBoxLayout(self)
        self.view = QTextBrowser()
        layout.addWidget(self.view)
        self.skip_check = QCheckBox("Don't warn me again on this host")
        self.skip_check.setChecked(skipped)
        layout.addWidget(self.skip_check)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.reopen_btn = QPushButton("Reopen on a heavier machine\u2026")
        self.refresh_btn = QPushButton("Refresh")
        buttons.addButton(self.reopen_btn, QDialogButtonBox.ActionRole)
        buttons.addButton(self.refresh_btn, QDialogButtonBox.ActionRole)
        buttons.rejected.connect(self.reject)
        self.reopen_btn.clicked.connect(self._reopen)
        self.refresh_btn.clicked.connect(self.refresh)
        layout.addWidget(buttons)
        self.refresh()

    def refresh(self) -> None:
        info = self._probe()
        self.info = info
        self.view.setHtml(details_html(info, machine.assess(info)))

    def _reopen(self) -> None:
        self.accept()
        self._on_reopen()
