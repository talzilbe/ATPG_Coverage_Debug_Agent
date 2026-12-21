"""'Reopen on a heavier machine': pick Netbatch or an ssh host."""

from __future__ import annotations

import subprocess
from typing import Any, Dict, List, Optional

from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QRadioButton, QSpinBox, QVBoxLayout, QWidget)

from .. import machine
from ..launcher import relocate
from ..launcher.visualizer import LaunchInputError, heavy_display, heavy_target

METHOD_NETBATCH = "netbatch"
METHOD_SSH = "ssh"


def check_host(host: str, timeout: float = 20.0) -> str:
    """One line about *host*'s memory, or why it could not be read."""
    try:
        argv = relocate.remote_meminfo_argv(host)
    except LaunchInputError as exc:
        return str(exc)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Could not reach {host}: {exc}"
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout or "").strip().splitlines()
        return (f"Could not reach {host} without a password prompt: "
                + (why[-1] if why else f"exit status {proc.returncode}"))
    mem = machine.parse_meminfo(proc.stdout)
    return (f"{host}: {machine.gb(mem.get('MemTotal'))} total, "
            f"{machine.gb(mem.get('MemAvailable'))} available.")


class ReopenDialog(QDialog):
    """Collects where and how to reopen; :meth:`target` returns the choice."""

    def __init__(self, parent, info: machine.MachineInfo,
                 needed: Optional[machine.Estimate],
                 parents: List[str], last: Optional[Dict[str, Any]] = None):
        super().__init__(parent)
        self.setWindowTitle("Reopen on a heavier machine")
        self.resize(620, 420)
        last = dict(last or {})
        layout = QVBoxLayout(self)
        need = (f" The open work needs {needed.text()}." if needed and
                needed.bytes else "")
        intro = QLabel(
            f"This machine ({info.host}) can give the app "
            f"{machine.gb(info.limit)}, {machine.gb(info.usable)} available "
            f"now.{need} Everything open here (reports, partitions, the "
            "comparison, the agent conversation and the Tessent launch "
            "forms) is saved and reopened on the other machine; this window "
            "closes once the new one has loaded it.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.netbatch_radio = QRadioButton(
            f"Netbatch ({heavy_target()}): a machine with enough memory")
        self.ssh_radio = QRadioButton("A host I name (ssh)")
        group = QButtonGroup(self)
        group.addButton(self.netbatch_radio)
        group.addButton(self.ssh_radio)
        layout.addWidget(self.netbatch_radio)
        nb = QWidget()
        nb_form = QFormLayout(nb)
        self.memory_combo = QComboBox()
        for size in relocate.NETBATCH_MEMORY_GB:
            self.memory_combo.addItem(f"{size} GB", size)
        want = int(last.get("memory_gb") or machine.suggested_memory_gb(
            needed.bytes if needed else 0, relocate.NETBATCH_MEMORY_GB))
        index = self.memory_combo.findData(want)
        self.memory_combo.setCurrentIndex(max(0, index))
        self.cores_spin = QSpinBox()
        self.cores_spin.setRange(1, 16)
        self.cores_spin.setValue(int(last.get("cores") or 2))
        nb_form.addRow("Memory:", self.memory_combo)
        nb_form.addRow("Cores:", self.cores_spin)
        layout.addWidget(nb)
        layout.addWidget(self.ssh_radio)
        ssh = QWidget()
        ssh_row = QHBoxLayout(ssh)
        ssh_row.setContentsMargins(20, 0, 0, 0)
        self.host_edit = QLineEdit(str(last.get("host") or ""))
        self.host_edit.setPlaceholderText("host name (passwordless ssh)")
        self.check_btn = QPushButton("Check host")
        self.check_btn.clicked.connect(self._on_check)
        ssh_row.addWidget(self.host_edit, 1)
        ssh_row.addWidget(self.check_btn)
        layout.addWidget(ssh)
        self.host_note = QLabel("")
        self.host_note.setWordWrap(True)
        layout.addWidget(self.host_note)

        where = QHBoxLayout()
        where.addWidget(QLabel("Save the work in:"))
        self.folder_combo = QComboBox()
        self.folder_combo.setEditable(True)
        for folder in parents:
            self.folder_combo.addItem(folder)
        if last.get("folder") and last["folder"] not in parents:
            self.folder_combo.insertItem(0, str(last["folder"]))
            self.folder_combo.setCurrentIndex(0)
        self.folder_combo.currentTextChanged.connect(self._update_free)
        browse = QPushButton("Browse\u2026")
        browse.clicked.connect(self._browse)
        where.addWidget(self.folder_combo, 1)
        where.addWidget(browse)
        layout.addLayout(where)
        self.free_note = QLabel("")
        self.free_note.setWordWrap(True)
        layout.addWidget(self.free_note)
        self.display_note = QLabel("")
        self.display_note.setWordWrap(True)
        layout.addWidget(self.display_note)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go_btn = buttons.addButton("Reopen there",
                                        QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if last.get("method") == METHOD_SSH:
            self.ssh_radio.setChecked(True)
        else:
            self.netbatch_radio.setChecked(True)
        self._update_free()
        if not heavy_display():
            self.display_note.setText(
                "\u26a0 This display cannot be reached from another machine "
                "(an ssh-forwarded localhost display). Start the app from a "
                "VNC or desktop session to reopen it elsewhere.")
            self.go_btn.setEnabled(False)

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Folder for the saved work")
        if path:
            self.folder_combo.setEditText(path)

    def _update_free(self, *_args) -> None:
        folder = self.folder_combo.currentText().strip()
        free = relocate.free_bytes(folder) if folder else None
        self.free_note.setText(
            f"{machine.gb(free)} free there. Both machines must see this "
            "folder; your home folder is left out because its quota is too "
            "small for most reports." if folder else
            "Pick a folder both machines can see (a workarea or the agent's "
            "folder).")

    def _on_check(self) -> None:
        self.host_note.setText("Checking\u2026")
        self.host_note.repaint()
        self.host_note.setText(check_host(self.host_edit.text()))

    def target(self) -> Dict[str, Any]:
        method = METHOD_SSH if self.ssh_radio.isChecked() else METHOD_NETBATCH
        return {"method": method,
                "memory_gb": int(self.memory_combo.currentData() or 64),
                "cores": int(self.cores_spin.value()),
                "host": self.host_edit.text().strip(),
                "folder": self.folder_combo.currentText().strip()}
