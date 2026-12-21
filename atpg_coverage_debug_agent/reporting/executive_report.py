"""Executive (manager-level) HTML view of an :class:`ExecutiveSummary`.

One screen, plain words, no evidence tables: the headline numbers, what is
losing coverage and what it means, where it sits in the hierarchy, the first
actions to take, and what the agent will look into. The full technical report
(:mod:`.html_report`) stays the record of evidence; this page points at it.

Rendering choices are driven by the Qt rich-text engine, which displays the
page inside the GUI: bars are nested tables with a coloured cell rather than
CSS widths, and every colour is also inline so dark-mode adaptation and the
browser both see the same thing. Data cells carry HTML attributes rather
than ``style=``: Qt drops the stylesheet's cell border from any ``<td>`` that
has an inline style, which makes such cells look like they fell out of the
table.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from ..analysis.executive import ExecutiveSummary
from .html_report import _STYLE, _badge, _callout, _esc

#: Bar colour for the loss-by-category visual.
_BAR = "#0b5394"
_BAR_TRACK = "#e3ebf3"

_ACTIONABLE_BADGE = {
    "true": ("Worth acting on", "badge-ok"),
    "partial": ("Partly actionable", "badge-warn"),
    "false": ("Not actionable here", "badge-gray"),
}

_EFFORT_BADGE = {"low": "badge-ok", "medium": "badge-warn", "high": "badge-red"}


def _pct_text(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.2f}%"


def _card(value: str, label: str) -> str:
    return ("<td style='padding:6px 26px 6px 0; vertical-align:top;'>"
            f"<span style='font-size:20pt; font-weight:bold; color:{_BAR};'>"
            f"{value}</span><br><span style='color:#555; font-size:9.5pt;'>"
            f"{label}</span></td>")


def _bar(fill_pct: float) -> str:
    """A horizontal bar filled to *fill_pct* of its full width."""
    share = min(100, max(0, int(round(fill_pct))))
    rest = 100 - share
    cells = ""
    if share > 0:
        cells += (f"<td width='{share}%' bgcolor='{_BAR}' "
                  f"style='background:{_BAR}; padding:0; height:12px;'></td>")
    if rest > 0:
        cells += (f"<td width='{rest}%' bgcolor='{_BAR_TRACK}' "
                  f"style='background:{_BAR_TRACK}; padding:0; height:12px;'>"
                  "</td>")
    return ("<table width='100%' cellspacing='0' cellpadding='0' "
            f"style='margin:0; border:none;'><tr>{cells}</tr></table>")


def _share_of_loss(count: int, loss_count: int) -> float:
    """*count* as a percentage of the coverage-loss population."""
    if loss_count <= 0:
        return 0.0
    return min(100.0, 100.0 * count / loss_count)


def _share_text(pct: float, count: int) -> str:
    if count > 0 and pct < 1:
        return "&lt;1%"
    return f"{pct:.0f}%"


def _share_cell(count: int, loss_count: int) -> str:
    """Percentage text beside a bar whose full width is the whole loss."""
    pct = _share_of_loss(count, loss_count)
    fill = max(2.0, pct) if count > 0 else 0.0
    return ("<table width='100%' cellspacing='0' cellpadding='0' "
            "style='margin:0; border:none;'><tr>"
            "<td width='44' align='right' style='padding:0 8px 0 0; "
            "font-family:monospace; font-weight:bold;'>"
            f"{_share_text(pct, count)}</td>"
            f"<td style='padding:0;'>{_bar(fill)}</td></tr></table>")


def _status(summary: ExecutiveSummary, links: bool) -> str:
    if summary.preliminary:
        body = ("<b>Preliminary &mdash; full analysis still running.</b> "
                + _esc(summary.stage_note))
        return _callout("warn", body)
    body = "<b>Final &mdash; full analysis ready.</b> " + _esc(summary.stage_note)
    if links:
        body += (" <a href='mode:full'>Open the full technical report</a> "
                 "&nbsp;&middot;&nbsp; <a href='tab:agent'>Ask Agent Smith</a>")
    return _callout("ok", body)


def _headline(summary: ExecutiveSummary) -> str:
    cards: List[str] = []
    if summary.measured_test_coverage is not None:
        cards.append(_card(_pct_text(summary.measured_test_coverage),
                           "Test coverage <b>(measured by Tessent)</b>"))
        cards.append(_card(_pct_text(summary.test_coverage),
                           "Test coverage computed from the fault list"))
    else:
        cards.append(_card(_pct_text(summary.test_coverage), "Test coverage"))
        cards.append(_card(_pct_text(summary.fault_coverage), "Fault coverage"))
    cards.append(_card(
        f"{summary.loss_count:,}",
        f"Coverage-loss faults ({summary.loss_pct:.1f}% of "
        f"{summary.total_faults:,})"))
    if summary.actionable_loss_count is None:
        cards.append(_card("&hellip;", "Actionable loss (needs the netlist)"))
    else:
        cards.append(_card(f"{summary.actionable_loss_count:,}",
                           "Actionable loss (mapped, not tied off)"))
    html = ["<table cellspacing='0' style='margin:6px 0 4px; border:none;'>"
            "<tr>" + "".join(cards) + "</tr></table>"]
    if summary.population_note:
        html.append(f"<p style='color:#555; font-size:9.5pt;'>"
                    f"{_esc(summary.population_note)}</p>")
    return "".join(html)


def _categories(summary: ExecutiveSummary, links: bool) -> str:
    if not summary.categories:
        return _callout("ok", "<b>No coverage-loss categories</b> to act on in "
                              "this fault list.")
    rows = []
    for cat in summary.categories:
        label, css = _ACTIONABLE_BADGE.get(cat.actionable.lower(),
                                            _ACTIONABLE_BADGE["partial"])
        name = _esc(cat.subclass)
        if links:
            name = f"<a href='cat:{_esc(cat.subclass)}'><b>{name}</b></a>"
        else:
            name = f"<b>{name}</b>"
        where = ""
        if cat.top_block:
            where = (f"<br><span style='color:#555; font-size:9pt;'>"
                     f"mostly under <code>{_esc(cat.top_block)}</code>"
                     f" ({cat.top_block_share * 100:.0f}%)</span>")
        rows.append(
            "<tr>"
            f"<td valign='top'>{name}</td>"
            f"<td valign='top'>{_esc(cat.meaning)}{where}</td>"
            f"<td class='num' align='right' valign='top'>{cat.count:,}</td>"
            f"<td valign='top'>{_share_cell(cat.count, summary.loss_count)}"
            "</td>"
            f"<td valign='top'>{_badge(label, css)}</td>"
            "</tr>")
    return (
        "<h2>What is losing coverage</h2>"
        "<p>The largest coverage-loss categories, what each one means, and "
        "whether this analysis found something a DFT engineer can change. "
        f"<i>Share of the loss</i> is each category's part of the "
        f"{summary.loss_count:,} coverage-loss faults.</p>"
        "<table width='100%'><tr>"
        "<th width='11%'>Category</th>"
        "<th width='41%'>What it means</th>"
        "<th width='8%' align='right'>Faults</th>"
        "<th width='24%'>Share of the loss</th>"
        "<th width='16%'>Verdict</th></tr>" + "".join(rows) + "</table>")


def _hotspots(summary: ExecutiveSummary) -> str:
    if not summary.hotspots:
        return ""
    rows = "".join(
        f"<tr><td><code>{_esc(h.prefix)}</code></td>"
        f"<td>{_esc(h.subclass)}</td>"
        f"<td class='num' align='right'>{h.count:,}</td>"
        f"<td class='num' align='right'>"
        f"{_share_text(_share_of_loss(h.count, summary.loss_count), h.count)}"
        "</td></tr>"
        for h in summary.hotspots)
    return ("<h2>Where the loss concentrates</h2>"
            "<p>Hierarchy blocks holding the most coverage-loss faults. A few "
            "blocks owning most of the loss is good news: the fix is local.</p>"
            "<table width='100%'><tr>"
            "<th width='44%'>Block</th>"
            "<th width='20%'>Category</th>"
            "<th width='16%' align='right'>Faults</th>"
            "<th width='20%' align='right'>Share of the loss</th></tr>"
            + rows + "</table>")


def _actions(summary: ExecutiveSummary, links: bool) -> str:
    if not summary.actions:
        return ""
    items = []
    for a in summary.actions:
        badges = ""
        if a.effort:
            badges += " " + _badge(f"effort {a.effort}",
                                   _EFFORT_BADGE.get(a.effort, "badge-gray"))
        if a.risk:
            badges += " " + _badge(f"risk {a.risk}",
                                   _EFFORT_BADGE.get(a.risk, "badge-gray"))
        if a.origin == "agent":
            badges += " " + _badge("proposed by Agent Smith", "badge-ok")
        items.append(
            f"<li style='margin-bottom:8px;'><b>{_esc(a.title)}</b> "
            f"<span style='color:#555;'>({_esc(a.subclass)})</span>{badges}"
            f"<br>{_esc(a.sentence)}</li>")
    note = ("The exact tool commands and preconditions are in the Fix Plan"
            + (" (<a href='tab:triage'>Triage &amp; Fix Plan</a>)" if links
               else " of the full report") + ".")
    return ("<h2>Recommended first actions</h2>"
            f"<ol>{''.join(items)}</ol><p style='color:#555;'>{note}</p>")


def _agent_focus(summary: ExecutiveSummary, links: bool) -> str:
    if not summary.agent_focus:
        return ""
    items = "".join(f"<li>{_esc(f)}</li>" for f in summary.agent_focus)
    intro = ("Agent Smith receives the complete analysis &mdash; every fault, "
             "its netlist neighbourhood, constraints and the evidence behind "
             "each verdict &mdash; and will dig into:")
    tail = ("<p><a href='tab:agent'>Open Agent Smith</a> to start the "
            "investigation.</p>" if links else "")
    return (f"<h2>What Agent Smith will dig into</h2><p>{intro}</p>"
            f"<ul>{items}</ul>{tail}")


def build_executive_html(summary: ExecutiveSummary,
                         design_name: Optional[str] = None,
                         links: bool = True) -> str:
    """Return the executive page as a complete HTML document.

    Args:
        summary: The digest to render (preliminary or final).
        design_name: Overrides ``summary.design`` on the title.
        links: Emit GUI-internal anchors (``mode:full``, ``tab:*``,
            ``cat:*``). Pass ``False`` when writing a file for the browser.
    """
    design = design_name or summary.design or "design"
    stamp = datetime.now().strftime("%B %d, %Y %H:%M")
    model = getattr(summary, "fault_model", "") or ""
    model_line = ""
    if model:
        from ..analysis.fault_model import model_title
        design = f"{design} \u00b7 {model_title(model)}"
        model_line = (f"<p style='margin-top:-4px;'>{_badge('at-speed', 'badge-warn')} "
                      f"<b>Fault model:</b> "
                      f"{_esc(getattr(summary, 'fault_model_note', '') or model_title(model))}"
                      "</p>")
    body = (
        f"<h1>Coverage summary &mdash; {_esc(design)}</h1>"
        f"<p style='color:#555; font-size:9.5pt; margin-top:-6px;'>"
        f"Executive view &middot; {stamp}</p>"
        + model_line
        + _status(summary, links)
        + _headline(summary)
        + _categories(summary, links)
        + _hotspots(summary)
        + _actions(summary, links)
        + _agent_focus(summary, links)
    )
    if not links:
        body += ("<hr class='divider'/><p style='font-size:8pt; color:#888; "
                 "text-align:center;'>Executive summary generated by Agent "
                 "Smith. The full technical report holds the evidence.</p>")
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"/>'
        f"<title>Coverage summary \u2014 {_esc(design)}</title>"
        f"<style>{_STYLE}</style></head>"
        '<body><div class="page">' + body + "</div></body></html>"
    )
