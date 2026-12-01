"""The executive summary: fast, plain-words, and consistent with the report.

The digest is built twice per run — once from the fault list alone (seconds
in) and once from the finished report. These tests pin down that the two
agree on every count, that the page stays readable for a non-specialist (no
tool commands, no promised gains), and that the GUI shows it first.
"""

from __future__ import annotations

import json
import os

import pytest

from atpg_coverage_debug_agent.analysis import executive as ex
from atpg_coverage_debug_agent.analysis.guardrails import (PathRegistry,
                                                            check_text)
from atpg_coverage_debug_agent.app import AnalysisInputs, analyze_paths
from atpg_coverage_debug_agent.reporting.executive_report import \
    build_executive_html
from atpg_coverage_debug_agent.reporting.session_report import (load_report,
                                                                 save_report)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEMO = os.path.join(_ROOT, "sample_data")


@pytest.fixture(scope="module")
def demo_run():
    paths = [os.path.join(_DEMO, n) for n in
             ("demo_netlist.v", "demo_faults.mtfi", "demo_constraints.do")]
    if not all(os.path.isfile(p) for p in paths):
        pytest.skip("demo data not present")
    previews = []
    order = []
    report = analyze_paths(
        AnalysisInputs(*paths),
        progress=lambda d, t, m: order.append(m),
        preview=lambda s: (previews.append(s), order.append("<preview>")))
    return report, previews, order


# ---------------------------------------------------------------------------
# The quick look arrives early and agrees with the final digest
# ---------------------------------------------------------------------------
def test_the_preview_is_called_once_before_the_netlist_is_parsed(demo_run):
    _report, previews, order = demo_run
    assert len(previews) == 1
    assert previews[0].preliminary is True
    assert order.index("<preview>") < order.index("Parsing netlist")
    assert order.index("Parsing fault list") < order.index("<preview>")


def test_preliminary_and_final_counts_agree(demo_run):
    report, previews, _ = demo_run
    pre, fin = previews[0], report.executive
    assert fin is not None and fin.preliminary is False
    assert (pre.total_faults, pre.loss_count, pre.loss_pct) == \
        (fin.total_faults, fin.loss_count, fin.loss_pct)
    assert pre.test_coverage == fin.test_coverage
    assert [(c.subclass, c.count, c.pct) for c in pre.categories] == \
        [(c.subclass, c.count, c.pct) for c in fin.categories]
    assert [(h.prefix, h.count) for h in pre.hotspots] == \
        [(h.prefix, h.count) for h in fin.hotspots]


def test_netlist_only_fields_are_unknown_until_the_full_analysis(demo_run):
    report, previews, _ = demo_run
    pre, fin = previews[0], report.executive
    assert pre.actionable_loss_count is None
    assert pre.mapped_count is None
    assert fin.actionable_loss_count == report.summary.actionable_loss_count
    assert fin.mapped_count == report.summary.mapped_count


def test_the_digest_is_short_and_in_plain_words(demo_run):
    report, _, _ = demo_run
    fin = report.executive
    assert 1 <= len(fin.categories) <= ex.MAX_CATEGORIES
    assert len(fin.actions) <= ex.MAX_ACTIONS
    assert len(fin.hotspots) <= ex.MAX_HOTSPOTS
    for cat in fin.categories:
        assert cat.meaning and cat.meaning.endswith(".")
        assert cat.actionable in ("true", "partial", "false")
    for action in fin.actions:
        assert action.sentence.endswith(".")
        # One sentence, never a Tessent command.
        assert "set_" not in action.sentence.split()[0]
        assert "\n" not in action.sentence


def test_actions_never_promise_a_coverage_gain():
    assert ex._claim_free("This will recover 12% of the coverage.") == ""
    assert ex._claim_free("A test data register is configurable per run.") \
        == "A test data register is configurable per run."


def test_the_digest_round_trips_through_json(demo_run):
    report, _, _ = demo_run
    fin = report.executive
    again = ex.ExecutiveSummary.from_dict(json.loads(json.dumps(fin.as_dict())))
    assert again == fin


def test_the_digest_survives_save_and_load(demo_run, tmp_path):
    report, _, _ = demo_run
    path = tmp_path / "report.json"
    save_report(report, str(path), dump_categories=False)
    loaded = load_report(str(path))
    assert loaded.executive is not None
    assert loaded.executive.loss_count == report.executive.loss_count
    assert [c.subclass for c in loaded.executive.categories] == \
        [c.subclass for c in report.executive.categories]


# ---------------------------------------------------------------------------
# The HTML page
# ---------------------------------------------------------------------------
def test_the_page_has_the_sections_a_manager_needs(demo_run):
    report, previews, _ = demo_run
    html = build_executive_html(report.executive)
    for heading in ("What is losing coverage", "Where the loss concentrates",
                    "Recommended first actions", "What Agent Smith will dig into"):
        assert heading in html
    assert "Final" in html and "Preliminary" not in html
    pre_html = build_executive_html(previews[0])
    assert "Preliminary" in pre_html
    # The bars are tables with a coloured cell: that is what Qt can draw.
    assert "bgcolor=" in html


def test_the_share_column_is_a_percentage_of_the_loss(demo_run):
    """One denominator per row: the headline coverage-loss count."""
    import re
    report, _, _ = demo_run
    fin = report.executive
    html = build_executive_html(fin)
    assert "Share of the loss" in html
    assert f"{fin.loss_count:,} coverage-loss faults" in html
    for cat in fin.categories:
        expected = round(100.0 * cat.count / fin.loss_count)
        assert f"{expected}%</td>" in html
        # The old "% of all faults" figure no longer sits under the count.
        assert f"{cat.pct:.1f}%" not in html
    shares = [int(m) for m in re.findall(r">(\d+)%</td>", html)]
    assert shares and sum(shares[:len(fin.categories)]) <= 100


def test_data_cells_carry_no_inline_style(demo_run):
    """Qt drops the cell border from any <td style=...>: the value then looks
    as if it had fallen out of the table."""
    import re
    report, _, _ = demo_run
    html = build_executive_html(report.executive)
    for section in ("What is losing coverage", "Where the loss concentrates"):
        start = html.index(section)
        end = html.find("<h2>", start)
        table = html[start:end if end > 0 else None]
        # Only the nested bar tables (no class, no border) may style cells.
        outer_cells = re.findall(r"<td(?![^>]*padding:0)[^>]*>", table)
        assert outer_cells
        assert not any("style=" in c for c in outer_cells), outer_cells


def test_the_in_app_page_links_to_the_gui_and_the_export_does_not(demo_run):
    report, _, _ = demo_run
    inside = build_executive_html(report.executive, links=True)
    assert "href='mode:full'" in inside and "href='tab:agent'" in inside
    exported = build_executive_html(report.executive, links=False)
    for marker in ("mode:", "tab:", "cat:"):
        assert marker not in exported


def test_the_page_passes_the_tools_own_guardrails(demo_run):
    report, previews, _ = demo_run
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QTextBrowser
    QApplication.instance() or QApplication([])
    registry = PathRegistry.from_report(report)
    for summary in (previews[0], report.executive):
        view = QTextBrowser()
        view.setHtml(build_executive_html(summary))
        assert check_text(view.toPlainText(), registry) == []


def test_the_page_never_prints_tool_commands(demo_run):
    report, _, _ = demo_run
    html = build_executive_html(report.executive)
    for rec in report.recommendations or []:
        for command in rec.fix.commands:
            assert command not in html
