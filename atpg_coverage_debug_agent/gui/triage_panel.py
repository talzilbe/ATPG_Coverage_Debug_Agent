"""Triage and fix-plan panel.

Presents the coverage-loss triage the way an engineer works through it:
*which* categories are losing coverage, *where* in the hierarchy they
concentrate, *what* is blocking them, and *what to do next*.

The three views are deliberately separate. Hierarchy clustering says where to
look and is never a root cause; the blocking-source attribution and structural
profile are estimates from the netlist; only the fix plan makes a
recommendation. Collapsing them into one list would blur exactly the
distinctions that keep the output trustworthy.
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .theme import qcolor as QColor

logger = logging.getLogger(__name__)

_CATEGORY_HEADERS = ["Category", "What it means", "Faults", "% of all",
                     "sa0", "sa1", "Imbalance", "Worth acting on",
                     "Confidence", "Evidence basis"]

_CATEGORY_HEADER_TIPS = [
    "The ATPG tool's fault class, with its subclass when the fault list "
    "gives one (e.g. AU.TC = ATPG untestable, tied constant).",
    "The category in plain words. Hover for the full explanation.",
    "How many faults are in this category.",
    "This category's share of every fault in the list.",
    "Faults that are stuck-at-0.",
    "Faults that are stuck-at-1.",
    "How lopsided the stuck-at-0 / stuck-at-1 split is (0 = even, 1 = all "
    "one value). A strong imbalance usually points at one constant or "
    "constraint.",
    "Whether fixing this category looks practical: true / partial / false. "
    "Select the row for the reasoning.",
    "How much weight the verdict carries (high / medium / reduced / "
    "insufficient).",
    "Where the findings for this category come from, strongest first: "
    "measured (Tessent's own reports), fault list, structural estimate "
    "(netlist tracing), naming hint (recognised by a name only), past "
    "re-runs (recorded fix outcomes). Confirm estimates in Tessent before "
    "expensive work.",
]

#: Evidence tier -> (colour, label, tooltip).
EVIDENCE_TIERS = {
    "measured": ("#1a7f37", "measured",
                 "Measured by Tessent (report_statistics / analyze_fault)."),
    "fault_list": ("#0b5394", "fault list",
                   "Read directly from the fault list the tool wrote."),
    "structural": ("#a05000", "structural estimate",
                   "Inferred by tracing the netlist; confirm in Tessent."),
    "naming": ("#8e24aa", "naming hint",
               "Recognised from a cell or instance name only."),
    "history": ("#00838f", "past re-runs",
                "Measured outcome of this fix in earlier re-runs."),
}

#: Evidence-line source tag -> tier.
_SOURCE_TIER = {
    "tool_report": "measured", "fault_list": "fault_list",
    "constraint_file": "fault_list", "netlist": "structural",
    "structural_inference": "structural", "clustering_hint": "structural",
    "fix_history": "history",
}


def badge(tier: str) -> str:
    """A small coloured label for an evidence tier."""
    colour, label, tip = EVIDENCE_TIERS.get(tier, ("#777", tier, ""))
    return (f"<span title='{tip}' style='color:white; background:{colour};"
            f" border-radius:3px; padding:0 4px; font-size:11px;'>"
            f"&nbsp;{label}&nbsp;</span>")


def evidence_tiers(category: Any, report: Any) -> List[str]:
    """Which evidence tiers back a category's findings, strongest first."""
    tiers = []
    subclass = getattr(category, "subclass_id", "")
    evidence = getattr(report, "tool_evidence", None)
    reach = getattr(category, "reachability", None)
    if evidence is not None and (
            subclass in (evidence.measured_categories or {})
            or any(subclass in s.subclasses for s in evidence.statistics)):
        tiers.append("measured")
    tiers.append("fault_list")
    attribution = getattr(category, "attribution", None)
    if attribution is not None or (reach is not None and not reach.measured):
        tiers.append("structural")
    sources = list(getattr(attribution, "tie_sources", None) or [])
    if any("naming" in s.kind or s.kind == "test_data_register"
           or s.tie_value for s in sources):
        tiers.append("naming")
    if any(getattr(r, "history", None) and r.subclass_id == subclass
           for r in getattr(report, "recommendations", None) or []):
        tiers.append("history")
    return tiers


def _evidence_line_html(line: str) -> str:
    import re
    match = re.match(r"^\[(\w+)\]\s*(.*)$", line or "", re.S)
    if not match:
        return _esc(line)
    tier = _SOURCE_TIER.get(match.group(1))
    return (badge(tier) + " " if tier else "") + _esc(match.group(2))

_EMPTY_HTML = (
    "<body style='font-family: Segoe UI, sans-serif; padding: 30px; "
    "color: #6c757d;'><p>Run an analysis to see the coverage triage.</p>"
    "</body>")

#: Colours for the actionability verdict, kept subtle enough to read as a hint
#: rather than a judgement.
_ACTIONABLE_COLOURS = {
    "true": "#1b7f3b",
    "partial": "#8a6d00",
    "false": "#6c757d",
}


#: Column of the actionability verdict, coloured by :data:`_ACTIONABLE_COLOURS`.
_VERDICT_COL = _CATEGORY_HEADERS.index("Worth acting on")


def plain_meaning(subclass_id: str, fault_model: str = "") -> tuple:
    """(short title, longer meaning) for a fault category, or ('', '')."""
    from ..knowledge.subclasses import describe_subclass
    info = describe_subclass(subclass_id or "", fault_model or None)
    if info is None:
        return "", ""
    return info.title, info.meaning


def _esc(text: Any) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _html_page(body: str) -> str:
    return (
        "<body style=\"font-family: Segoe UI, sans-serif; font-size: 13px; "
        "color: #212529;\">" + body + "</body>")


class TriagePanel(QWidget):
    """Coverage triage, hierarchy hotspots and the ranked fix plan.

    Signals:
        fault_referenced: Emitted with a fault object path when the user
            activates a sample, so the main window can focus that fault in the
            coverage-loss table.
        export_categories_requested: Emitted when the user asks to write one
            file per category. The panel does no file IO itself; the main
            window owns the dialog and the writing.
    """

    fault_referenced = Signal(str)
    export_categories_requested = Signal()
    #: A design object the user asked to see in the vendor viewer.
    signal_inspect_requested = Signal(str)
    #: An action from the empty state (demo / load / inputs).
    empty_action_requested = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._report: Any = None
        self._model = "stuck"
        self._categories: List[Any] = []
        self._recommendations: List[Any] = []
        self._build_ui()

    # -- construction -----------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        from .empty_state import EmptyState
        self.empty_state = EmptyState(
            "No triage yet",
            "The triage groups the coverage loss into categories, shows where "
            "in the hierarchy it sits and proposes ranked fixes. It appears "
            "here after an analysis.")
        self.empty_state.action_requested.connect(
            self.empty_action_requested.emit)
        layout.addWidget(self.empty_state, 1)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_categories_tab(), "Categories")
        self.tabs.addTab(self._build_clusters_tab(), "Where the loss is")
        self.tabs.addTab(self._build_fixes_tab(), "Fix Plan")
        layout.addWidget(self.tabs, 1)
        self._set_empty(True)

    def _set_empty(self, empty: bool) -> None:
        self.empty_state.setVisible(empty)
        self.tabs.setVisible(not empty)

    def _build_categories_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        self.totals_label = QLabel(
            "Run an analysis to see the coverage breakdown.")
        self.totals_label.setWordWrap(True)
        layout.addWidget(self.totals_label)

        splitter = QSplitter(Qt.Horizontal)
        self.category_table = QTableWidget(0, len(_CATEGORY_HEADERS))
        self.category_table.setHorizontalHeaderLabels(_CATEGORY_HEADERS)
        for col, tip in enumerate(_CATEGORY_HEADER_TIPS):
            self.category_table.horizontalHeaderItem(col).setToolTip(tip)
        self.category_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.category_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.category_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.category_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents)
        self.category_table.itemSelectionChanged.connect(
            self._on_category_selected)
        self.category_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.category_table.customContextMenuRequested.connect(
            self._on_category_menu)
        splitter.addWidget(self.category_table)

        self.category_detail = QTextBrowser()
        self.category_detail.setOpenExternalLinks(False)
        theme.set_html(self.category_detail, _EMPTY_HTML)
        splitter.addWidget(self.category_detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)
        layout.addWidget(splitter, 1)

        row = QHBoxLayout()
        self.export_categories_btn = QPushButton("Export category faults…")
        self.export_categories_btn.setToolTip(
            "Write one CSV and one JSON per category listed above, each "
            "holding every fault in that category, into a folder you choose.")
        self.export_categories_btn.setEnabled(False)
        self.export_categories_btn.clicked.connect(
            self.export_categories_requested.emit)
        row.addWidget(self.export_categories_btn)
        row.addStretch(1)
        layout.addLayout(row)
        return widget

    def _build_clusters_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        note = QLabel(
            "A dominant prefix shows <b>where</b> the faults are — it is not a "
            "root cause. Double-click a sample to focus it in the coverage-loss "
            "table; sample paths are verbatim and safe to paste into a tool.")
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        layout.addWidget(note)

        self.cluster_tree = QTreeWidget()
        self.cluster_tree.setHeaderLabels(
            ["Hierarchy prefix", "Faults", "%", "sa0", "sa1"])
        self.cluster_tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.cluster_tree.itemDoubleClicked.connect(self._on_cluster_activated)
        self.cluster_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.cluster_tree.customContextMenuRequested.connect(
            self._on_cluster_menu)
        self.cluster_tree.header().setSectionResizeMode(
            0, QHeaderView.ResizeToContents)
        layout.addWidget(self.cluster_tree, 1)

        row = QHBoxLayout()
        row.addStretch(1)
        self.copy_prefix_btn = QPushButton("Copy selected path")
        self.copy_prefix_btn.setToolTip(
            "Copy the selected prefix or sample path to the clipboard, "
            "verbatim")
        self.copy_prefix_btn.clicked.connect(self._copy_selected_prefix)
        row.addWidget(self.copy_prefix_btn)
        layout.addLayout(row)
        return widget

    def _build_fixes_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        note = QLabel(
            "Commands are for you to run in your own ATPG session — this tool "
            "never executes them. Where an action needs measurement, no "
            "coverage gain is predicted: the re-run is what establishes it.")
        note.setWordWrap(True)
        layout.addWidget(note)

        splitter = QSplitter(Qt.Horizontal)
        self.fix_list = QListWidget()
        self.fix_list.currentRowChanged.connect(self._on_fix_selected)
        self.fix_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.fix_list.customContextMenuRequested.connect(self._on_fix_menu)
        splitter.addWidget(self.fix_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.fix_detail = QTextBrowser()
        theme.set_html(self.fix_detail, _EMPTY_HTML)
        right_layout.addWidget(self.fix_detail, 1)

        row = QHBoxLayout()
        row.addStretch(1)
        self.copy_commands_btn = QPushButton("Copy commands")
        self.copy_commands_btn.setToolTip(
            "Copy this fix's commands to the clipboard")
        self.copy_commands_btn.clicked.connect(self._copy_commands)
        self.copy_commands_btn.setEnabled(False)
        row.addWidget(self.copy_commands_btn)
        right_layout.addLayout(row)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 5)
        layout.addWidget(splitter, 1)
        return widget

    # -- population -------------------------------------------------------
    def set_report(self, report: Any) -> None:
        """Populate every view from *report*, or clear when it has no triage."""
        from ..analysis.fix_plan_edits import effective_plan

        self._report = report
        from ..analysis.fault_model import model_of
        self._apply_value_labels(model_of(report))
        self._categories = list(getattr(report, "selected_categories", None)
                                or [])
        # The plan shown is the offline plan with the agent's edits overlaid.
        self._recommendations = list(effective_plan(report))
        self._populate_totals(report)
        self._populate_categories()
        self._populate_clusters()
        self._populate_fixes()
        self.export_categories_btn.setEnabled(bool(self._categories))
        self._set_empty(False)

    def _apply_value_labels(self, model: str) -> None:
        """Name the 0/1 columns sa0/sa1 or str/stf after the fault model."""
        from ..analysis.fault_model import value_label
        self._model = model
        for value, cat_col, tree_col in (("0", 4, 3), ("1", 5, 4)):
            label = value_label(model, value)
            item = self.category_table.horizontalHeaderItem(cat_col)
            item.setText(label)
            item.setToolTip(f"Faults that are "
                            f"{value_label(model, value, long=True)}.")
            self.cluster_tree.headerItem().setText(tree_col, label)

    def refresh_fix_plan(self) -> None:
        """Re-read the fix plan (after the agent recorded an edit)."""
        if self._report is None:
            return
        from ..analysis.fix_plan_edits import effective_plan

        current = self.fix_list.currentRow()
        self._recommendations = list(effective_plan(self._report))
        self._populate_fixes()
        if 0 <= current < self.fix_list.count():
            self.fix_list.setCurrentRow(current)

    def clear(self) -> None:
        """Reset every view to its empty state."""
        self._report = None
        self._apply_value_labels("stuck")
        self._categories = []
        self._recommendations = []
        self.totals_label.setText(
            "Run an analysis to see the coverage breakdown.")
        self.category_table.setRowCount(0)
        theme.set_html(self.category_detail, _EMPTY_HTML)
        self.cluster_tree.clear()
        self.fix_list.clear()
        theme.set_html(self.fix_detail, _EMPTY_HTML)
        self.copy_commands_btn.setEnabled(False)
        self.export_categories_btn.setEnabled(False)
        self._set_empty(True)

    def _populate_totals(self, report: Any) -> None:
        stats = getattr(report, "statistics", None)
        if stats is None:
            self.totals_label.setText("This report has no coverage triage.")
            return
        self.totals_label.setText(
            f"Detected {stats.detected_count} ({stats.detected_pct:.2f}%) · "
            f"coverage loss {stats.loss_count} ({stats.loss_pct:.2f}%) of "
            f"{stats.total_faults} fault(s). These are fault-list totals, not "
            f"the tool's test-coverage figure.")

    def _populate_categories(self) -> None:
        stats = getattr(self._report, "statistics", None)
        rows = list(stats.loss_stats) if stats is not None else []
        by_id = {c.subclass_id: c for c in self._categories}

        self.category_table.setRowCount(len(rows))
        for row, stat in enumerate(rows):
            category = by_id.get(stat.subclass_id)
            verdict = getattr(category, "verdict", None)
            title, meaning = plain_meaning(stat.subclass_id, self._model)
            values = [
                stat.subclass_id,
                title or "—",
                str(stat.count),
                f"{stat.pct:.2f}%",
                str(stat.sa0),
                str(stat.sa1),
                f"{stat.sa_asymmetry:.2f}",
                getattr(verdict, "actionable", "—"),
                getattr(getattr(verdict, "confidence", None), "value", "—"),
                (" · ".join(EVIDENCE_TIERS[t][1] for t in evidence_tiers(
                    category, self._report)) if category is not None
                 else "fault list"),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == _VERDICT_COL and verdict is not None:
                    colour = _ACTIONABLE_COLOURS.get(verdict.actionable)
                    if colour:
                        item.setForeground(QColor(colour))
                if col in (0, 1) and meaning:
                    item.setToolTip(f"{stat.subclass_id} — {title}\n\n{meaning}")
                item.setData(Qt.UserRole, stat.subclass_id)
                self.category_table.setItem(row, col, item)

        if rows:
            self.category_table.selectRow(0)
        else:
            theme.set_html(self.category_detail, _html_page(
                "<p>No coverage-loss categories were found.</p>"))

    def _selected_category_id(self) -> Optional[str]:
        items = self.category_table.selectedItems()
        if not items:
            return None
        return items[0].data(Qt.UserRole)

    def _category_by_id(self, subclass_id: Optional[str]) -> Optional[Any]:
        for category in self._categories:
            if category.subclass_id == subclass_id:
                return category
        return None

    def _on_category_selected(self) -> None:
        subclass_id = self._selected_category_id()
        theme.set_html(self.category_detail,
                       _html_page(self._category_html(subclass_id)))

    def _category_html(self, subclass_id: Optional[str]) -> str:
        stats = getattr(self._report, "statistics", None)
        stat = stats.get(subclass_id) if stats is not None else None
        if stat is None:
            return "<p>Select a category to see the evidence behind it.</p>"

        parts = [f"<h3>{_esc(stat.subclass_id)} {badge('fault_list')}</h3>"]
        info = stat.info
        if info is not None:
            parts.append(f"<p><b>{_esc(info.title)}</b> — "
                         f"{_esc(info.meaning)}</p>")
            if info.primary_causes:
                parts.append("<p><b>Usual causes</b></p><ul>")
                parts.extend(f"<li>{_esc(c)}</li>"
                             for c in info.primary_causes)
                parts.append("</ul>")
            if info.caveat:
                parts.append(f"<p><b>Caveat:</b> {_esc(info.caveat)}</p>")

        category = self._category_by_id(subclass_id)
        if category is None:
            parts.append("<p><i>This category was not selected for "
                         "investigation, so no deeper evidence was "
                         "gathered.</i></p>")
            return "".join(parts)

        verdict = getattr(category, "verdict", None)
        parts.append("<p><b>Evidence basis:</b> " + " ".join(
            badge(t) for t in evidence_tiers(category, self._report)) + "</p>")
        parts.append(self._measured_html(subclass_id))
        if verdict is not None:
            parts.append(
                f"<h4>Scored verdict {badge('structural')}</h4><p>Worth "
                f"acting on: "
                f"<b>{_esc(verdict.actionable)}</b> "
                f"({_esc(verdict.confidence.value)} confidence)<br>"
                f"{_esc(verdict.reason)}</p>")
            if verdict.patterns:
                parts.append(f"<p><b>Pattern:</b> "
                             f"{_esc(', '.join(verdict.patterns))}</p>")

        attribution = getattr(category, "attribution", None)
        if attribution is not None and attribution.note:
            naming = any("naming" in s.kind or s.kind == "test_data_register"
                         for s in attribution.tie_sources)
            parts.append(f"<h4>What is blocking them {badge('structural')}"
                         + (f" {badge('naming')}" if naming else "")
                         + f"</h4><p>{_esc(attribution.note)}</p>")
            if attribution.tie_sources:
                parts.append("<ul>")
                for src in attribution.tie_sources[:5]:
                    value = (f", tied {src.tie_value}" if src.tie_value else "")
                    parts.append(
                        f"<li><code>{_esc(src.driver)}</code> "
                        f"[{_esc(src.cell_type)}{_esc(value)}] — "
                        f"{src.count} fault(s), {_esc(src.kind)}</li>")
                parts.append("</ul>")
            if attribution.constraint_sources:
                parts.append("<ul>")
                for src in attribution.constraint_sources[:5]:
                    parts.append(
                        f"<li><code>{_esc(src.signal)}</code> = "
                        f"{_esc(src.value or '?')} — {src.count} fault(s)</li>")
                parts.append("</ul>")

        reachability = getattr(category, "reachability", None)
        if reachability is not None and reachability.note:
            tier = "measured" if reachability.measured else "structural"
            parts.append(f"<h4>Why they were hard to test {badge(tier)}</h4>"
                         f"<p>{_esc(reachability.note)}</p>")

        return "".join(parts)

    def _measured_html(self, subclass_id: str) -> str:
        """The tool's own numbers for this category, beside ours."""
        evidence = getattr(self._report, "tool_evidence", None)
        if evidence is None:
            return ""
        rows = [r for r in evidence.class_check
                if r["class"].upper() == (subclass_id or "").upper()]
        sites = [r for r in evidence.site_check
                 if r["subclass"] == subclass_id]
        if not rows and not sites:
            return ""
        out = [f"<h4>Measured by Tessent {badge('measured')}</h4><ul>"]
        for r in rows:
            mark = "✓" if r["agree"] else ("✗" if r["agree"] is False else "?")
            out.append(f"<li>{mark} report_statistics: {r['measured']:,} "
                       f"faults; this analysis counted "
                       f"{r['computed'] if r['computed'] is not None else 'n/a'}"
                       f"</li>")
        if sites:
            agree = sum(1 for s in sites if s["agree"])
            judged = sum(1 for s in sites if s["agree"] is not None)
            out.append(f"<li>analyze_fault: {len(sites)} sample(s); the "
                       f"structural verdict matches {agree} of {judged} "
                       f"judged.</li>")
        out.append("</ul>")
        return "".join(out)

    def _populate_clusters(self) -> None:
        self.cluster_tree.clear()
        for category in self._categories:
            clusters = getattr(category, "clusters", None)
            if clusters is None or not clusters.clusters:
                continue
            root = QTreeWidgetItem([
                f"{category.subclass_id} ({clusters.depth_note})",
                str(clusters.total_faults), "", "", "",
            ])
            self.cluster_tree.addTopLevelItem(root)
            for cluster in clusters.clusters[:20]:
                node = QTreeWidgetItem([
                    cluster.prefix,
                    str(cluster.count),
                    f"{cluster.pct:.1f}%",
                    str(cluster.sa0),
                    str(cluster.sa1),
                ])
                node.setData(0, Qt.UserRole, cluster.prefix)
                root.addChild(node)
                for sample in cluster.samples:
                    leaf = QTreeWidgetItem([sample, "", "", "", ""])
                    leaf.setData(0, Qt.UserRole, sample)
                    # Marks the row as a real fault, so activating it can
                    # focus that fault rather than a derived prefix.
                    leaf.setData(1, Qt.UserRole, "fault")
                    node.addChild(leaf)
            root.setExpanded(True)

    def _on_cluster_activated(self, item: QTreeWidgetItem, _column: int) -> None:
        if item.data(1, Qt.UserRole) != "fault":
            return
        path = item.data(0, Qt.UserRole)
        if path:
            self.fault_referenced.emit(str(path))

    def _cluster_menu_model(self, item: QTreeWidgetItem):
        """(path, rows) for the cluster-tree menu; a row is (label, on, id).

        A cluster prefix is a string the triage computed, not an object in the
        design, so the viewer entry is present but disabled on those rows --
        sending one to the tool would simply not resolve.
        """
        is_fault = item.data(1, Qt.UserRole) == "fault"
        path = str(item.data(0, Qt.UserRole) or item.text(0))
        rows = [("Open signal in Tessent Visualizer", is_fault, "show")]
        if is_fault:
            rows.append(("Focus in the coverage-loss table", True, "focus"))
        rows.append(("Copy path", True, "copy"))
        return path, rows

    def _run_menu_action(self, action_id: str, path: str) -> None:
        if action_id.startswith("show:"):
            self.signal_inspect_requested.emit(action_id[len("show:"):])
        elif action_id == "show":
            self.signal_inspect_requested.emit(path)
        elif action_id == "focus":
            self.fault_referenced.emit(path)
        elif action_id == "copy":
            QApplication.clipboard().setText(path)

    def _exec_menu(self, widget, pos, rows, path) -> None:
        menu = QMenu(self)
        mapping = {}
        for label, enabled, action_id in rows:
            act = menu.addAction(label)
            act.setEnabled(enabled)
            if not enabled:
                act.setToolTip(
                    "Only a real object can be opened; this row is a value "
                    "the triage derived.")
            mapping[act] = action_id
        chosen = menu.exec(widget.viewport().mapToGlobal(pos))
        if chosen in mapping:
            self._run_menu_action(mapping[chosen], path)

    def _on_cluster_menu(self, pos) -> None:
        item = self.cluster_tree.itemAt(pos)
        if item is None:
            return
        path, rows = self._cluster_menu_model(item)
        self._exec_menu(self.cluster_tree, pos, rows, path)

    def _blocking_signals(self, category) -> List[str]:
        """Named tie drivers and constrained signals for one category."""
        found: List[str] = []
        attribution = getattr(category, "attribution", None)
        if attribution is None:
            return found
        for src in getattr(attribution, "tie_sources", None) or []:
            if src.driver:
                found.append(str(src.driver))
        for src in getattr(attribution, "constraint_sources", None) or []:
            if src.signal:
                found.append(str(src.signal))
        seen = set()
        unique = []
        for name in found:
            if name not in seen:
                seen.add(name)
                unique.append(name)
        return unique

    def _category_menu_model(self, category):
        """(path, rows) for the category menu: its named blocking signals."""
        signals = self._blocking_signals(category)
        if not signals:
            return "", [("No blocking signal was identified", False, "none")]
        return "", [(f"Open {name} in Tessent Visualizer", True, f"show:{name}")
                    for name in signals[:10]]

    def _on_category_menu(self, pos) -> None:
        item = self.category_table.itemAt(pos)
        if item is None:
            return
        id_item = self.category_table.item(item.row(), 0)
        category = self._category_by_id(
            id_item.data(Qt.UserRole) if id_item is not None else None)
        if category is None:
            return
        _path, rows = self._category_menu_model(category)
        self._exec_menu(self.category_table, pos, rows, "")

    def _fix_menu_model(self, row: int):
        """(hotspot, rows) for the fix-plan menu."""
        if row < 0 or row >= len(self._recommendations):
            return "", []
        hotspot = str(getattr(self._recommendations[row], "hotspot", "") or "")
        if not hotspot:
            return "", [("This proposal names no hotspot path", False, "none")]
        return hotspot, [
            (f"Open {hotspot} in Tessent Visualizer", True, "show"),
            ("Copy path", True, "copy"),
        ]

    def _on_fix_menu(self, pos) -> None:
        item = self.fix_list.itemAt(pos)
        if item is None:
            return
        hotspot, rows = self._fix_menu_model(self.fix_list.row(item))
        if not rows:
            return
        self._exec_menu(self.fix_list, pos, rows, hotspot)

    def _copy_selected_prefix(self) -> None:
        item = self.cluster_tree.currentItem()
        if item is None:
            return
        path = item.data(0, Qt.UserRole) or item.text(0)
        QApplication.clipboard().setText(str(path))

    def _populate_fixes(self) -> None:
        self.fix_list.clear()
        for rec in self._recommendations:
            label = f"{rec.rank}. [{rec.subclass_id}] {rec.title}"
            tip = (f"{rec.fault_count} fault(s) · "
                   f"{rec.confidence.value} confidence")
            if rec.superseded:
                label = f"{rec.rank}. [superseded] [{rec.subclass_id}] {rec.title}"
                tip += (f" · superseded by agent proposal "
                        f"#{rec.superseded_by}; kept for reference")
            elif rec.origin == "agent":
                tip += " · proposed by Agent Smith; verify before acting"
            elif rec.agent_notes:
                label = f"{rec.rank}. [amended] [{rec.subclass_id}] {rec.title}"
                tip += f" · {len(rec.agent_notes)} agent note(s)"
            entry = QListWidgetItem(label)
            entry.setToolTip(tip)
            if rec.superseded:
                entry.setForeground(QColor("#888"))
            elif rec.origin == "agent":
                entry.setForeground(QColor("#0a4d8c"))
            elif rec.agent_notes:
                entry.setForeground(QColor("#5a3d8c"))
            self.fix_list.addItem(entry)
        if self._recommendations:
            self.fix_list.setCurrentRow(0)
        else:
            theme.set_html(self.fix_detail, _html_page(
                "<p>No fix proposals — there is no coverage loss to act on.</p>"))
            self.copy_commands_btn.setEnabled(False)

    def _current_recommendation(self) -> Optional[Any]:
        row = self.fix_list.currentRow()
        if 0 <= row < len(self._recommendations):
            return self._recommendations[row]
        return None

    def _on_fix_selected(self, _row: int) -> None:
        rec = self._current_recommendation()
        if rec is None:
            theme.set_html(self.fix_detail, _EMPTY_HTML)
            self.copy_commands_btn.setEnabled(False)
            return
        self.copy_commands_btn.setEnabled(bool(rec.fix.commands))
        theme.set_html(self.fix_detail, _html_page(self._fix_html(rec)))

    def _fix_html(self, rec: Any) -> str:
        parts = [f"<h3>{_esc(rec.title)}</h3>"]
        if rec.superseded:
            parts.append(
                "<p style='color:#a00;'><b>Superseded.</b> Agent Smith "
                f"proposed a different fix (entry #{rec.superseded_by}) for "
                "this category. This offline entry is kept for reference; "
                "the reasoning below is unchanged.</p>")
        elif rec.origin == "agent":
            parts.append(
                "<p style='color:#0a4d8c;'><b>Proposed by Agent Smith</b> "
                "during its review"
                + (f", replacing offline entry #{rec.supersedes}"
                   if rec.supersedes else "")
                + ". The offline plan is unchanged; verify before acting."
                + (f"<br><b>Why it replaces the offline entry:</b> "
                   f"{_esc(rec.edit_reason)}" if rec.edit_reason else "")
                + "</p>")
        parts.append(
            f"<p><b>Category:</b> {_esc(rec.subclass_id)} "
            f"({rec.fault_count} faults, {rec.pct:.2f}%)<br>"
            f"<b>Worth acting on:</b> {_esc(rec.actionable)} · "
            f"<b>confidence:</b> {_esc(rec.confidence.value)}<br>"
            f"<b>Effort / risk:</b> {_esc(rec.fix.effort)} / "
            f"{_esc(rec.fix.risk)}</p>")
        if rec.hotspot:
            parts.append(f"<p><b>Concentrated under:</b> "
                         f"<code>{_esc(rec.hotspot)}</code></p>")
        parts.append(f"<p><b>Why:</b> {_esc(rec.fix.rationale)}</p>")
        if rec.agent_notes:
            parts.append(
                "<div style='background:#f3eefc; border-left:3px solid "
                "#5a3d8c; padding:6px 10px; margin:6px 0;'>"
                "<p><b>Agent's practical note(s)</b></p><ul>"
                + "".join(f"<li>{_esc(n)}</li>" for n in rec.agent_notes)
                + "</ul></div>")

        if rec.fix.preconditions:
            parts.append("<p><b>Confirm first</b></p><ul>")
            parts.extend(f"<li>{_esc(p)}</li>" for p in rec.fix.preconditions)
            parts.append("</ul>")
        if rec.evidence:
            parts.append("<p><b>Evidence</b></p><ul>")
            parts.extend(f"<li>{_evidence_line_html(e)}</li>"
                         for e in rec.evidence)
            parts.append("</ul>")
        if rec.fix.expected_effect:
            parts.append(f"<p><b>Expected outcome:</b> "
                         f"{_esc(rec.fix.expected_effect)}</p>")
        if rec.caveats:
            parts.append("<p><b>Caveats</b></p><ul>")
            parts.extend(f"<li>{_esc(c)}</li>" for c in rec.caveats)
            parts.append("</ul>")
        if rec.fix.commands:
            body = "\n".join(rec.fix.commands)
            parts.append(
                "<p><b>Commands</b> (run these yourself)</p>"
                "<pre style='background:#f5f5f5; padding:8px; "
                "border:1px solid #ddd;'>" + _esc(body) + "</pre>")
        return "".join(parts)

    def _copy_commands(self) -> None:
        rec = self._current_recommendation()
        if rec is None or not rec.fix.commands:
            return
        QApplication.clipboard().setText("\n".join(rec.fix.commands))
