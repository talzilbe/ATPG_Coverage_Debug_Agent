"""Render a run comparison as HTML (GUI and export) and Markdown.

The GUI's Compare Runs tab shows the same fragments the exported report is
built from, so the screen and the file cannot disagree.
"""

from __future__ import annotations

import datetime
import html
from typing import Any, Iterable, List, Optional

from ..analysis.run_compare import CAUSES, Comparison

_STYLE = """
body { font-family: sans-serif; font-size: 10pt; color: #1b1b1b; }
h1 { color: #0b5394; font-size: 16pt; }
h2 { color: #0b5394; font-size: 13pt; border-bottom: 1px solid #c8d6e5; }
h3 { color: #1f4e79; font-size: 11pt; }
table { border-collapse: collapse; margin: 4px 0 10px 0; }
th, td { border: 1px solid #c8d6e5; padding: 3px 7px; text-align: left; }
th { background: #eaf1fb; }
.worse { color: #b00020; } .better { color: #1b7f3b; }
.note { color: #555555; font-style: italic; }
.warn { background: #fff4e5; border: 1px solid #f0b46c; padding: 4px 8px; }
code { background: #f3f3f3; }
"""


def _e(text: Any) -> str:
    return html.escape("" if text is None else str(text))


def _pct(v: Any) -> str:
    return "n/a" if v is None else f"{v:.2f}%"


def _delta(v: Any, unit: str = "", higher_is_better: bool = True) -> str:
    if v is None:
        return "n/a"
    if v == 0:
        return f"0{unit}"
    good = (v > 0) == higher_is_better
    cls = "better" if good else "worse"
    text = f"{v:+.2f}{unit}" if isinstance(v, float) else f"{v:+,}{unit}"
    return f'<span class="{cls}">{text}</span>'


def _table(headers: Iterable[str], rows: Iterable[Iterable[str]]) -> str:
    out = ["<table><tr>"]
    out += [f"<th>{_e(h)}</th>" for h in headers]
    out.append("</tr>")
    for row in rows:
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>")
    out.append("</table>")
    return "".join(out)


def cause_label(cause: str) -> str:
    info = CAUSES.get(cause)
    if info:
        return info["label"]
    return cause.replace("_", " ")


# ---------------------------------------------------------------------------
# HTML fragments
# ---------------------------------------------------------------------------
def overview_html(comp: Comparison) -> str:
    parts: List[str] = []
    if comp.headlines:
        parts.append("<ul>" + "".join(f"<li><b>{_e(h)}</b></li>"
                                      for h in comp.headlines) + "</ul>")
    for w in comp.warnings:
        parts.append(f'<p class="warn">&#9888; {_e(w)}</p>')
    a, b = comp.sides.get("a", {}), comp.sides.get("b", {})
    parts.append("<h3>The two runs</h3>")
    parts.append(_table(
        ["", f"A — {comp.a_label}", f"B — {comp.b_label}"],
        [[_e(name), _e(a.get(key) or "-"), _e(b.get(key) or "-")]
         for name, key in (("Design", "design"), ("Netlist", "netlist"),
                           ("Fault list", "faults"),
                           ("Constraints", "constraints"),
                           ("Saved report", "report_path"))]))
    m = comp.metrics
    rows = []
    for name, key, unit in (("Test coverage", "test_coverage", "%"),
                            ("Fault coverage", "fault_coverage", "%"),
                            ("ATPG effectiveness", "atpg_effectiveness", "%")):
        v = m.get(key) or {}
        rows.append([_e(name), _pct(v.get("a")), _pct(v.get("b")),
                     _delta(v.get("delta"), " pts")])
    for name, key, better_up in (("Total faults", "total_faults", True),
                                 ("Coverage-loss faults", "coverage_loss",
                                  False)):
        v = m.get(key) or {}
        rows.append([_e(name), _e(f"{v.get('a', 0) or 0:,}"),
                     _e(f"{v.get('b', 0) or 0:,}"),
                     _delta(v.get("delta"), "", better_up)])
    parts.append("<h3>Coverage</h3>")
    parts.append(_table(["Metric", "A", "B", "Change"], rows))
    if comp.roles:
        parts.append(_table(
            ["Coverage role", "A", "B", "Change"],
            [[_e(r), _e(f"{v['a']:,}"), _e(f"{v['b']:,}"),
              _delta(v["delta"], "", r in ("DT", "PD"))]
             for r, v in comp.roles.items()]))
    parts.append("<h3>Why it changed &mdash; the faults that moved, by "
                 "cause</h3>")
    c = comp.counts
    parts.append(f"<p>{c.get('worse', 0):,} fault(s) became coverage loss, "
                 f"{c.get('better', 0):,} stopped being loss, "
                 f"{c.get('reclassified', 0):,} changed loss category; "
                 f"{c.get('unchanged_loss', 0):,} were loss in both runs with "
                 "the same class.</p>")
    if comp.bridge:
        parts.append(_table(
            ["Cause", "Became loss", "Stopped being loss", "Net", "Meaning"],
            [[_e(r["label"]), f'<span class="worse">{r["worse"]:,}</span>',
              f'<span class="better">{r["better"]:,}</span>',
              _delta(r["net"], "", False),
              _e(CAUSES[r["cause"]]["worse"])]
             for r in comp.bridge]))
        parts.append('<p class="note">Counts of faults that already moved '
                     'between the two runs; they are not a prediction of '
                     'what a fix would recover.</p>')
    return "".join(parts)


def netlist_html(comp: Comparison) -> str:
    net = comp.netlist or {}
    if not net.get("available"):
        return f'<p class="note">{_e(net.get("reason", "Not available."))}</p>'
    if net.get("identical"):
        return "<p>The two netlists have identical structural summaries.</p>"
    parts = [_table(
        ["", "A", "B", "Change"],
        [[_e(k.replace("_", " ")), _e(f"{v['a']:,}"), _e(f"{v['b']:,}"),
          _e(f"{v['delta']:+,}")] for k, v in net["totals"].items()]
        + [[_e("modules"), _e(net["module_count"]["a"]),
            _e(net["module_count"]["b"]),
            _e(f"{net['module_count']['delta']:+,}")],
           [_e("top-level ports"), _e(net["top_ports"]["a"]),
            _e(net["top_ports"]["b"]),
            _e(f"{net['top_ports']['delta']:+,}")]])]
    if net.get("hierarchy"):
        parts.append("<h3>Hierarchy that changed</h3>")
        parts.append(_table(
            ["Instance path", "Status", "Cells A&rarr;B", "Non-scan flops",
             "Tie cells"],
            [[f"<code>{_e(r['path'])}</code>", _e(r["status"]),
              _e(f"{r['cells']['a']:,} → {r['cells']['b']:,}"),
              _e(f"{r['non_scan']['a']} → {r['non_scan']['b']}"),
              _e(f"{r['tie_cells']['a']} → {r['tie_cells']['b']}")]
             for r in net["hierarchy"][:30]]))
        if net.get("hierarchy_total", 0) > 30:
            parts.append(f'<p class="note">30 of {net["hierarchy_total"]:,} '
                         'changed instance paths shown.</p>')
    for key, title in (("modules_added", "Modules only in B"),
                       ("modules_removed", "Modules only in A")):
        names = net.get(key) or []
        if names:
            total = net.get(f"{key}_total", len(names))
            parts.append(f"<h3>{title} ({total:,})</h3><p>"
                         + ", ".join(f"<code>{_e(n)}</code>"
                                     for n in names[:40]) + "</p>")
    if net.get("cell_types"):
        parts.append("<h3>Cell types whose count changed</h3>")
        parts.append(_table(
            ["Cell type", "A", "B", "Change"],
            [[f"<code>{_e(r['name'])}</code>", _e(f"{r['a']:,}"),
              _e(f"{r['b']:,}"), _e(f"{r['delta']:+,}")]
             for r in net["cell_types"][:25]]))
    return "".join(parts)


def gap_plan_html(comp: Comparison) -> str:
    if not comp.gap_plan:
        return ("<p>No fault became coverage loss in B, so there is no gap "
                "to close.</p>")
    parts = ["<p>One entry per reason faults became coverage loss in B, "
             "largest first. The tool runs nothing and predicts no gain: "
             "make the change, re-run ATPG, and compare again.</p>"]
    for i, g in enumerate(comp.gap_plan, 1):
        count = f" &mdash; {g['faults']:,} fault(s)" if g["faults"] else ""
        parts.append(f"<h3>G{i}. {_e(g['label'])}{count}</h3>")
        parts.append(f"<p class=\"note\">{_e(g['why'])}</p>")
        if g["steps"]:
            parts.append("<ol>" + "".join(f"<li>{_e(s)}</li>"
                                          for s in g["steps"]) + "</ol>")
        if g.get("fixes"):
            parts.append("<p><b>Fixes that apply:</b> "
                         + "; ".join(_e(f) for f in g["fixes"]) + "</p>")
        if g.get("commands"):
            parts.append("<pre>" + _e("\n".join(g["commands"])) + "</pre>")
        if g.get("samples"):
            parts.append("<p><b>Examples:</b> " + ", ".join(
                f"<code>{_e(s)}</code>" for s in g["samples"]) + "</p>")
    return "".join(parts)


def _moves_table_html(comp: Comparison, limit: int = 200) -> str:
    rows = [[f"<code>{_e(m.path)}</code>", _e(m.stuck or "-"),
             _e(m.direction), _e(m.a_class or m.a_status),
             _e(m.b_class or m.b_status), _e(cause_label(m.cause)),
             _e(m.detail)] for m in comp.moves[:limit]]
    out = _table(["Fault", "Stuck", "Change", "A", "B", "Cause", "Detail"],
                 rows)
    if len(comp.moves) > limit:
        out += (f'<p class="note">{limit} of {len(comp.moves):,} moved faults '
                "shown; the Compare Runs tab lists and filters all of "
                "them.</p>")
    return out


def _categories_html(comp: Comparison) -> str:
    return _table(
        ["Category", "Role", "A", "B", "Change", "Main cause in",
         "Main cause out"],
        [[f"<code>{_e(r['subclass'])}</code>", _e(r["role"]),
          _e(f"{r['a']:,}"), _e(f"{r['b']:,}"),
          _delta(r["delta"], "", not r["loss"]),
          _e(cause_label(r["main_cause_in"]) if r["main_cause_in"] else "-"),
          _e(cause_label(r["main_cause_out"]) if r["main_cause_out"]
             else "-")]
         for r in comp.categories])


def _constraints_html(comp: Comparison) -> str:
    cons = comp.constraints or {}
    rows = cons.get("rows", [])
    head = (f"<p>{cons.get('added', 0)} added, {cons.get('removed', 0)} "
            f"removed, {cons.get('changed', 0)} changed, "
            f"{cons.get('unchanged', 0)} unchanged.</p>")
    if not rows:
        return head
    return head + _table(
        ["Status", "In A", "In B", "Moved faults (worse / better)"],
        [[_e(r["status"]), f"<code>{_e(r['a_text'] or '-')}</code>",
          f"<code>{_e(r['b_text'] or '-')}</code>",
          _e(f"{r['faults_worse']} / {r['faults_better']}")]
         for r in rows])


def _hotspots_html(comp: Comparison) -> str:
    if not comp.hotspots:
        return "<p>No hierarchy area changed its coverage loss noticeably.</p>"
    return _table(["Hierarchy", "Loss in A", "Loss in B", "Change"],
                  [[f"<code>{_e(r['path'])}</code>", _e(f"{r['a']:,}"),
                    _e(f"{r['b']:,}"), _delta(r["delta"], "", False)]
                   for r in comp.hotspots])


def _outcomes_html(comp: Comparison) -> str:
    if not comp.fix_outcomes:
        return ""
    return ("<h3>Did A's fixes work?</h3>" + _table(
        ["Category", "Fix", "Before", "After", "Left the loss", "Moved"],
        [[f"<code>{_e(o.subclass)}</code>", _e(o.title), _e(o.before),
          _e(o.after), _e(f"{o.recovered} ({o.recovered_share:.0%})"),
          _e(o.moved)] for o in comp.fix_outcomes]))


def build_compare_html(comp: Comparison, answer_md: Optional[str] = None
                       ) -> str:
    """A self-contained HTML comparison report."""
    from ..agent.answer_format import markdown_to_html

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    body = [f"<h1>Run comparison: {_e(comp.a_label)} &rarr; "
            f"{_e(comp.b_label)}</h1>",
            f'<p class="note">Generated {stamp}. A is the baseline, B the '
            "new run.</p>",
            "<h2>1. Overview</h2>", overview_html(comp)]
    if answer_md:
        body += ["<h2>2. Agent Smith explanation</h2>",
                 markdown_to_html(answer_md)]
    n = 3 if answer_md else 2
    for title, fragment in (
            ("Categories that changed", _categories_html(comp)),
            ("Gap plan &mdash; how to close the gap",
             gap_plan_html(comp) + _outcomes_html(comp)),
            ("Constraint differences", _constraints_html(comp)),
            ("Netlist differences", netlist_html(comp)),
            ("Hierarchy hotspots", _hotspots_html(comp)),
            ("Faults that moved", _moves_table_html(comp))):
        body.append(f"<h2>{n}. {title}</h2>{fragment}")
        n += 1
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            f"<title>Run comparison</title><style>{_STYLE}</style></head>"
            "<body>" + "".join(body) + "</body></html>")


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def _md_row(cells: Iterable[Any]) -> str:
    return "| " + " | ".join(str(c).replace("|", "\\|") for c in cells) + " |"


def _md_table(headers: List[str], rows: Iterable[Iterable[Any]]) -> List[str]:
    out = [_md_row(headers), _md_row(["---"] * len(headers))]
    out += [_md_row(r) for r in rows]
    return out + [""]


def render_compare_markdown(comp: Comparison,
                            answer_md: Optional[str] = None) -> str:
    lines = [f"# Run comparison: {comp.a_label} -> {comp.b_label}", "",
             "A is the baseline, B the new run.", ""]
    lines += [f"- {h}" for h in comp.headlines] + [""]
    for w in comp.warnings:
        lines.append(f"> Warning: {w}")
    lines += ["", "## Coverage", ""]
    rows = []
    for key in ("test_coverage", "fault_coverage", "atpg_effectiveness"):
        v = comp.metrics.get(key) or {}
        d = v.get("delta")
        rows.append([key, _pct(v.get("a")), _pct(v.get("b")),
                     "n/a" if d is None else f"{d:+.2f} pts"])
    for key in ("total_faults", "coverage_loss"):
        v = comp.metrics.get(key) or {}
        rows.append([key, v.get("a"), v.get("b"), f"{v.get('delta', 0):+}"])
    lines += _md_table(["Metric", "A", "B", "Change"], rows)
    if answer_md:
        lines += ["## Agent Smith explanation", "", answer_md.strip(), ""]
    lines += ["## Faults that moved, by cause", ""]
    lines += _md_table(["Cause", "Became loss", "Stopped being loss", "Net"],
                       [[r["label"], r["worse"], r["better"],
                         f"{r['net']:+}"] for r in comp.bridge])
    if comp.categories:
        lines += ["## Categories that changed", ""]
        lines += _md_table(
            ["Category", "Role", "A", "B", "Change", "Main cause in"],
            [[r["subclass"], r["role"], r["a"], r["b"], f"{r['delta']:+}",
              cause_label(r["main_cause_in"]) if r["main_cause_in"] else "-"]
             for r in comp.categories])
    lines += ["## Gap plan", ""]
    for i, g in enumerate(comp.gap_plan, 1):
        lines.append(f"### G{i}. {g['label']} ({g['faults']} faults)")
        lines.append(f"_{g['why']}_")
        lines += [f"{n}. {s}" for n, s in enumerate(g["steps"], 1)]
        if g.get("commands"):
            lines += ["```", *g["commands"], "```"]
        lines.append("")
    cons = comp.constraints or {}
    if cons.get("rows"):
        lines += ["## Constraint differences", ""]
        lines += _md_table(["Status", "In A", "In B", "Worse / better"],
                           [[r["status"], f"`{r['a_text'] or '-'}`",
                             f"`{r['b_text'] or '-'}`",
                             f"{r['faults_worse']} / {r['faults_better']}"]
                            for r in cons["rows"]])
    net = comp.netlist or {}
    lines += ["## Netlist differences", ""]
    if not net.get("available"):
        lines += [net.get("reason", "Not available."), ""]
    else:
        lines += _md_table(["", "A", "B", "Change"],
                           [[k, v["a"], v["b"], f"{v['delta']:+}"]
                            for k, v in net["totals"].items()])
        if net.get("hierarchy"):
            lines += _md_table(
                ["Instance path", "Status", "Cells A->B"],
                [[f"`{r['path']}`", r["status"],
                  f"{r['cells']['a']} -> {r['cells']['b']}"]
                 for r in net["hierarchy"][:30]])
    if comp.hotspots:
        lines += ["## Hierarchy hotspots", ""]
        lines += _md_table(["Hierarchy", "Loss A", "Loss B", "Change"],
                           [[f"`{r['path']}`", r["a"], r["b"],
                             f"{r['delta']:+}"] for r in comp.hotspots])
    if comp.moves:
        lines += ["## Faults that moved (first 200)", ""]
        lines += _md_table(
            ["Fault", "Stuck", "Change", "A", "B", "Cause"],
            [[f"`{m.path}`", m.stuck or "-", m.direction,
              m.a_class or m.a_status, m.b_class or m.b_status,
              cause_label(m.cause)] for m in comp.moves[:200]])
    return "\n".join(lines)


def write_compare_report(comp: Comparison, path: str,
                         answer_md: Optional[str] = None) -> None:
    """Write HTML when *path* ends in .htm/.html, Markdown otherwise."""
    text = (build_compare_html(comp, answer_md)
            if path.lower().endswith((".htm", ".html"))
            else render_compare_markdown(comp, answer_md))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
