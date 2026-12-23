"""The in-app User Guide (Help tab / F1), as one HTML document.

Kept in its own module so the main window stays about behaviour. The text is
built once at import: section anchors are inserted and the everyday-helpers
chapter (with the live keyboard-shortcut table) is spliced in.
"""

from __future__ import annotations

from . import shortcuts

_HELP_HTML = """
<html><head><style>
  body { font-family: 'Segoe UI', sans-serif; color: #1f2933; line-height: 1.5;
         padding: 8px 18px; }
  h1 { color: #0b5394; font-size: 22px; margin: 4px 0 2px; }
  h2 { color: #0b5394; font-size: 17px; margin: 20px 0 4px;
       border-bottom: 2px solid #d0e2f2; padding-bottom: 3px; }
  h3 { color: #1a5276; font-size: 14px; margin: 14px 0 3px; }
  p, li { font-size: 13px; }
  code { background: #eef2f7; padding: 1px 5px; border-radius: 3px;
         font-family: Consolas, monospace; font-size: 12px; }
  b.k { color: #0b5394; }
  .tip { background: #e8f5e9; border-left: 4px solid #4CAF50;
         padding: 6px 12px; margin: 8px 0; }
  .warn { background: #fff8e1; border-left: 4px solid #FFC107;
          padding: 6px 12px; margin: 8px 0; }
  .step { margin: 2px 0; }
  table { border-collapse: collapse; margin: 6px 0; }
  td, th { border: 1px solid #cfd8e3; padding: 4px 9px; font-size: 12px;
           text-align: left; vertical-align: top; }
  th { background: #eef2f7; }
</style></head><body>

<h1>Agent Smith &mdash; Help</h1>
<p>This tool analyses <b>structural</b> (non-simulation) ATPG coverage loss. It
maps untestable / unobservable / uncontrollable faults onto your gate-level
netlist, root-causes them, ranks the categories worth debugging, proposes
concrete fixes with runnable commands, and lets Agent Smith (the AI agent) explain the
results. Everything below is organised in the order you would normally use
it.</p>

<div class="tip"><b>Quick start:</b> 1) pick a <b>Netlist</b> and a
<b>Fault list</b> (constraints optional) &rarr; 2) click the blue
<b>&#9654; Analyze</b> button &rarr; 3) read the box at the top of the
<b>Summary</b> tab, then work the <b>Triage &amp; Fix Plan</b> tab
&rarr; 4) drill into individual faults in the <b>Coverage Loss Table</b>
&rarr; 5) optionally run <b>Agent Smith</b> for an explanation.
First time? <b>Try the demo data</b> (Summary tab, or <b>Help</b> menu) loads
a small example design so you can explore before using your own files.</div>

<h2>Finding your way around &mdash; and getting things back</h2>
<p><b>Guided tour.</b> After your first analysis a yellow bar above the tabs
walks through Summary &rarr; Categories &rarr; Fix Plan &rarr; Coverage Loss
Table &rarr; Agent Smith (<b>Next &rsaquo;</b> / <b>&lsaquo; Back</b> /
<b>Skip tour</b>). It follows you: open any of those tabs yourself and the
bar describes that one. <b>Help &rarr; Show the Guided Tour</b> replays it. Tabs
with nothing to show yet offer <i>Try the demo data</i>, <i>Load a saved
report</i> and <i>Pick my own files</i>. The window size and every divider
position are remembered between sessions.</p>
<p>The window shows only what a first-time user needs. Nothing has been
removed: everything else is one click away, and this table says where.</p>
<table>
<tr><th>If you are looking for&hellip;</th><th>Do this</th></tr>
<tr><td>The input file rows (they fold away after Analyze)</td>
    <td>Click <b class="k">Change inputs &#9662;</b> at the right of the
    one-line design summary. <b class="k">Hide inputs &#9652;</b> folds
    them again.</td></tr>
<tr><td>The partition queue</td>
    <td>Click <b class="k">+ Analyze several partitions&hellip;</b> under the
    input rows (see section&nbsp;1).</td></tr>
<tr><td>Export Markdown / CSV</td>
    <td>The <b class="k">Export &#9662;</b> button.</td></tr>
<tr><td>Compare Report, Edit Report, Clear</td>
    <td>The <b class="k">More &#9662;</b> button.</td></tr>
<tr><td>The <b>Logs / Warnings</b>, <b>Skills</b> and <b>Custom Skills</b>
    tabs</td>
    <td><b>View &rarr; Open Logs / Warnings</b> (or Skills, Custom Skills)
    opens one; <b>View &rarr; Show Advanced Tabs</b> keeps all three on the tab
    bar (remembered next time). The warnings count on the Summary box also
    opens the Logs tab.</td></tr>
<tr><td>Jumping between the main tabs</td>
    <td><b>View &rarr; Go to Tab</b>, or <code>Ctrl+1</code> Summary,
    <code>Ctrl+2</code> Triage &amp; Fix Plan, <code>Ctrl+3</code> Coverage
    Loss Table, <code>Ctrl+4</code> Agent Smith, <code>Ctrl+5</code>
    Tessent Visualizer, <code>Ctrl+6</code> Compare Runs.</td></tr>
<tr><td>Agent Smith's connection settings (they start folded when the
    Copilot CLI is found, and fold after the first successful run)</td>
    <td><b class="k">Edit connection &#9662;</b> on the Agent Smith tab.
    <b class="k">Done &mdash; hide these settings</b> folds them again.</td></tr>
<tr><td>The <b>Assembled Prompt</b> and <b>Agent Tool Trace</b> panes</td>
    <td><b class="k">Show prompt &amp; tool trace</b> on the Agent Smith
    tab. They also open by themselves when <b>Verify</b> or <b>Build Prompt
    Only</b> writes into them.</td></tr>
<tr><td>Build Prompt Only, Copy / Save Prompt, Copy / Save Response,
    Suggest Fixes</td>
    <td>The <b class="k">&#8943; More</b> button next to <b>Verify</b>.</td></tr>
<tr><td>A panel you popped out into its own window</td>
    <td>Close that window, or click <b class="k">Dock back</b>.</td></tr>
<tr><td>The full report in a browser</td>
    <td><b class="k">Open Report in Browser</b> (Summary tab) or the link in
    the Summary box. A plain click opens the view shown in the Summary tab;
    <b>&#9662;</b> picks the <i>Full technical report</i> or the
    <i>Executive summary</i>.</td></tr>
<tr><td>This guide</td><td><b>Help &rarr; User Guide</b>, or <code>F1</code>.</td></tr>
</table>
<p>Hover any column header in the tables, or any button, for a one-line
explanation.</p>

<h2>1. Input files (top of the window)</h2>
<table>
<tr><th>Field</th><th>What to load</th></tr>
<tr><td><b class="k">Netlist (.v / .v.gz)</b></td>
    <td>Gate-level Verilog structural netlist. Used to trace fan-in/fan-out,
    map faults to instances, and find scan boundaries.</td></tr>
<tr><td><b class="k">Fault list (.mtfi / .mtfi.gz / flat)</b></td>
    <td>Tessent MTFI fault list or a flat <code>&lt;class&gt; &lt;value&gt;
    &lt;path&gt;</code> list. Dotted subtypes (e.g. <code>AU.NOFAULTS</code>,
    <code>AU.TC</code>) are preserved.</td></tr>
<tr><td><b class="k">Fault model</b> (under the fault list)</td>
    <td>Stuck-at or transition (at-speed). <b>Auto-detect</b> reads the
    fault list's <code>FaultType</code> header, then the run's own dofiles
    (<code>set_fault_type</code> / <code>ATPG_FAULT_MODE</code>), then the
    file and folder names; stuck-at when nothing says otherwise. The note
    beside it says what was detected and from where. For an at-speed run the
    reports and Agent Smith name 0/1 as slow-to-rise / slow-to-fall
    (<code>str</code>/<code>stf</code>), list the run's at-speed settings
    (holdpi, clock restriction, ...) and use the at-speed fixes. A fault list
    holding both models is analysed for one of them (the one with more loss,
    unless you pick).</td></tr>
<tr><td><b class="k">Constraints (optional .do)</b></td>
    <td>Tessent constraint / dofile commands (force, disable, clock, reset,
    tie…). Used to attribute constraint-induced coverage loss. When the run
    folder holds Tessent's own constraint reports, those say what was applied
    and this file says which of them it set (see <i>Input quality</i>).</td></tr>
<tr><td><b class="k">Output dir</b></td>
    <td>Default folder for exported Markdown / CSV / JSON reports. Remembered
    as soon as you set it; when it is empty, the folder you first save or
    export into fills it.</td></tr>
</table>
<p><b>Checked as you type.</b> A mark beside each box says what was found:
<span style="color:#1a7f37">&#10003;</span> recognised (with the format,
compression and size), <span style="color:#a05000">!</span> readable but
unexpected, <span style="color:#c62828">&#10007;</span> missing or unreadable.
Analyze refuses to start while a box is red, and says why.</p>
<p><b>Start from the run folder.</b> <b class="k">Open run folder&hellip;</b>
(under the boxes, also <b>File &rarr; Open Run Folder&hellip;</b>,
<code>Ctrl+Shift+O</code>, or drop the folder on the window) takes an ATPG run
and fills everything from it: the <b>Netlist</b>, <b>Fault list</b> and
<b>Constraints</b> boxes, and the whole <b>Tessent Visualizer</b> tab. Pick
the run's workarea, its run folder, the <code>WORK</code> area or one ATPG mode
folder (the one holding <code>faultlist</code> and <code>tsdb_outdir</code>);
any of them finds the same run. The netlist is taken from the mode's
<code>netlist</code> folder or, in flows that keep it outside, from the run
folder; the constraints from <code>proj_common/atpg_files/&lt;design&gt;.do</code>
or <code>collateral/dofiles/&lt;design&gt;.user_constraints.do</code>. When the
run holds several ATPG modes the most recently written one is opened and
<b class="k">ATPG mode &#9662;</b> appears beside the button to open another.
A box the run has no file for is emptied, so nothing from a previous design
is left behind.</p>
<p><b>Filled in from the netlist.</b> When the netlist box holds a valid
netlist, the app looks around its ATPG run folder (for example
<code>WORK/&lt;recipe&gt;/faultlist</code> and
<code>proj_common/atpg_files/&lt;design&gt;.do</code>) and fills in the
<b>Fault list</b> and <b>Constraints</b> boxes. The final fault list
(<code>.fd</code> in its name, or the <code>.disposition.flist</code> written
after fault disposition) is preferred, then the latest phase, and of two
formats of the same list the MTFI one; partial
lists such as <code>.del</code>, <code>.detected</code> and disposition slices
are never picked. A grey note under the box says why that file was chosen and
how many others are there; beside the fault list,
<b class="k">Pick another &#9662;</b> switches to one of the other fault lists
(the note then names the automatic choice, so you can go back to it).
Both boxes stay editable. With <b>Fill the fault list and constraints from a
new netlist</b> ticked (under the netlist box), entering a netlist for another
design replaces both paths; untick it and only empty boxes are filled in.
Re-entering the same netlist never replaces a path you set yourself.</p>
<p><b class="k">Recent &#9662;</b> (left of the partition toggle) and
<b>File &rarr; Recent Analyses</b> refill every box from a design you analysed
before.</p>
<p><b>Cancel</b> stops a running analysis at its next checkpoint (between
faults, or between steps) and leaves the previous results on screen. The
status bar shows elapsed time and, during the per-fault step, an estimate of
the time left.</p>
<p>Re-running on the <b>same netlist</b> (for example after editing the
constraints) reuses the fault mappings, constant drivers and site profiles of
the earlier run &mdash; none of them depend on the constraints &mdash; so the
re-run is faster. The status bar says how many mappings were reused.</p>
<p>Once a report is shown, these rows fold into one line naming the design and
the files that were analysed, so the results get the screen. Click
<b class="k">Change inputs &#9662;</b> on that line to show them again; a new
<b>Analyze</b> or <b>Load Report</b> folds them back. <b>More &#9662; &rarr;
Clear results</b> brings the full input area back too.</p>

<h3>Analyzing several partitions at once</h3>
<p>You can queue multiple partitions (each its own netlist + fault list +
optional constraints) and analyze them together. The queue is hidden until you
need it: click <b class="k">+ Analyze several partitions&hellip;</b> under the
input rows to show it (<b class="k">&minus; Hide the partition queue</b>
hides it again; a queued partition stays queued).</p>
<ul>
  <li class="step">Set the files above, click <b class="k">Add Partition</b>
      &mdash; it is queued with a name derived from the netlist. Repeat for
      each partition.</li>
  <li class="step"><b class="k">Remove</b> drops the selected queued partition;
      <b class="k">Clear Queue</b> empties the list.</li>
  <li class="step"><b>Analyze</b> then runs every queued partition (one after
      another). If the queue is empty it just analyzes the single file set
      above, exactly as before.</li>
  <li class="step">After the run, an <b class="k">Active partition</b> dropdown
      appears above the tabs. Switching it re-loads that partition's full
      report into every tab &mdash; Summary, Coverage Loss Table, Agent Smith and
      Edit Report all act on the selected partition, and each keeps its own
      edits.</li>
</ul>

<h3>Auto-saving the report</h3>
<p><b class="k">Auto-save report</b> (next to the buttons) is ticked by default,
so Analyze saves the JSON report for you. It first asks for a name, pre-filled with a
default derived from the netlist &mdash; e.g. <code>my_design.v.gz</code>
&rarr; <code>my_design_atpg_report</code> &mdash; then writes it to the
<b>Output dir</b> once the run finishes. If the Output dir is empty, Analyze
asks you to choose one first (cancelling it cancels Analyze; untick the box to
run without saving). In a multi-partition run each partition is saved under its own
derived name. The saved file is a full report you can re-open with
<b>Load Report</b>.</p>

<h2>2. Action buttons</h2>
<p>One row under the inputs. The less common actions sit behind the two
<b>&#9662;</b> drop-down buttons so the row stays short.</p>
<table>
<tr><th>Button</th><th>Use</th></tr>
<tr><td><b class="k">&#9654; Analyze</b> (blue)</td><td>Parse the inputs and
    build the report. Runs in the background; watch the progress bar and
    status bar. This is where every session starts.</td></tr>
<tr><td><b class="k">Cancel</b></td><td>Abort a running analysis.</td></tr>
<tr><td><b class="k">Add Partition / Remove / Clear Queue</b></td>
    <td>Build a queue of partitions to analyze together (see section 1).</td></tr>
<tr><td><b class="k">Export &#9662;</b> &rarr; Markdown report / CSV table</td>
    <td>Save the report as Markdown &mdash; including the coverage triage,
    hierarchy hotspots, blocking sources and the ranked fix plan &mdash; or
    the coverage-loss table as CSV. Exporting Markdown also writes a
    <code>&lt;name&gt;_categories</code> folder beside it holding every fault
    of each selected category, and links to it. The same two entries are in
    the <b>File</b> menu.</td></tr>
<tr><td><b class="k">Save Report / Load Report</b></td>
    <td>Save the full analysis (including the AI investigation) to JSON and
    reload it later &mdash; no need to re-run Analyze. The per-category fault
    files are written into a folder beside the JSON, so the saved session is
    self-contained and can be handed to someone else. A reloaded session
    remembers which files it wrote.</td></tr>
<tr><td><b class="k">More &#9662;</b> &rarr; Compare with a previous
    report</td>
    <td>Pick a previous (baseline) JSON report: the <b>Compare Runs</b> tab
    opens with it as run A and the current analysis as run B and compares
    them &mdash; see section 8.</td></tr>
<tr><td><b class="k">More &#9662;</b> &rarr; Compare two runs</td>
    <td>Open the <b>Compare Runs</b> tab to compare any two runs (files,
    saved reports or the current analysis) &mdash; see section 8.</td></tr>
<tr><td><b class="k">More &#9662;</b> &rarr; Edit report (waive faults)</td>
    <td>Waive faults and recompute coverage &mdash; see section 4.</td></tr>
<tr><td><b class="k">Auto-save report</b> (checkbox)</td>
    <td>On by default: auto-save the JSON report to the Output dir after Analyze (see
    section 1).</td></tr>
<tr><td><b class="k">More &#9662;</b> &rarr; Clear results</td><td>Reset the
    views to start fresh; the input rows are shown again.</td></tr>
</table>

<h3>Window size &mdash; the View menu</h3>
<p>The window opens maximized. If you need to change that, use <b>View</b>
rather than the title bar:</p>
<table>
<tr><th>Action</th><th>Shortcut</th></tr>
<tr><td><b class="k">Maximize</b></td><td><code>Ctrl+M</code></td></tr>
<tr><td><b class="k">Full Screen</b> (toggle)</td><td><code>F11</code></td></tr>
<tr><td><b class="k">Restore Down</b></td><td><code>Ctrl+Shift+M</code></td></tr>
</table>
<p>These drive the window through Qt directly, so they work even on remote X
sessions whose window manager ignores the title-bar maximize button. The same
<b>View</b> menu also holds <b>Go to Tab</b> (<code>Ctrl+1</code>&hellip;<code>Ctrl+6</code>)
and the advanced tabs (see <i>Finding your way around</i> above).</p>

<h2>3. Result tabs</h2>
<p>Six tabs are always shown: <b>Summary</b>, <b>Triage &amp; Fix Plan</b>,
<b>Coverage Loss Table</b>, <b>Compare Runs</b> (section 8), <b>AI Debug
Agent</b> and <b>Tessent Visualizer</b>. <b>Logs / Warnings</b>, <b>Skills</b> and <b>Custom
Skills</b> are advanced tabs, hidden until you open them from the
<b>View</b> menu.</p>
<h3>Summary</h3>
<p><b>The executive summary comes first.</b> Within seconds of pressing
<b>Analyze</b> &mdash; as soon as the fault list is read, before the netlist
is &mdash; the Summary tab shows a one-page view for a reader who wants the
picture rather than the evidence: the headline coverage numbers, the loss
categories in plain words with a verdict and their <i>share of the loss</i>
(the category's percentage of the coverage-loss faults, so the shares of
all categories add up to at most 100%), the hierarchy
blocks holding the most loss, the first actions in one sentence each (the
exact tool commands stay on the Fix Plan), and what Agent Smith will dig
into. It is marked <b>Preliminary</b> until the netlist stages finish, then
becomes <b>Final</b> and gains the mapped and actionable counts. The counts
it shows are the same counts the full report shows; only what needs the
netlist is added later. <b class="k">Export &#9662; &rarr; Executive summary
(HTML)</b> writes it as a file for sharing.</p>
<p><b>Full technical report</b> (the second button at the top of the tab)
switches to the complete document Agent Smith works from; it is rendered
the first time you ask for it. On very large fault lists the Coverage Loss
Table fills in the background and says so in the status bar, so the Summary
is never held up by it.</p>
<p>In the full view, <b>the box at the top</b> shows the test and
fault coverage, how many faults lose coverage, how many of those are
<i>actionable</i> (mapped onto the netlist and not tied off), and any
warnings (click the count to read them). Under <b>Where to start</b> it lists
the biggest coverage-loss categories with the first fix the Fix Plan proposes
for each; click a category to open it on the Triage tab. The <b>Next</b>
links jump to the Triage tab, the fault table, Agent Smith or the full
report in a browser.</p>
<p>Below the box is the full HTML report: coverage metric, fault-class /
subtype breakdown, top
root causes, module and instance hotspots, and any analyst note. Click
<b>Open Report in Browser</b> for the full-fidelity version (and a shareable
local link); its <b>&#9662;</b> opens the executive summary instead.</p>
<p>Section&nbsp;3 of that report, <b>Evidence Quality &amp; Scan Evidence</b>,
is worth reading before anything else. It splits the coverage loss into what
the analysis can and cannot stand behind:</p>
<ul>
  <li class="step"><b>Mapped</b> &mdash; the fault object was located in the
      netlist, so its fan-in, fan-out and scan status were measured.</li>
  <li class="step"><b>Not mapped</b> &mdash; the object was never located.
      Its connectivity is <i>unknown</i>, and the tables show
      <code>NULL</code> and <i>unknown</i> rather than <code>0</code> and
      <i>no</i>. Nothing may be concluded from these rows; the table beneath
      says whether the cause is a missing cell model, a repeated name, or a
      netlist covering a different block.</li>
  <li class="step"><b>Tied to a constant</b> &mdash; the site's driver was
      traced across the hierarchy to a tie cell. A stuck-at fault on a
      constant pin is undetectable by construction, so these are
      <b>expected and non-actionable</b>: waive them instead of debugging
      them. The tie cells holding the most sites are listed.</li>
  <li class="step"><b>Actionable coverage loss</b> &mdash; what is left, and
      the only number a priority ranking should be built on.</li>
</ul>
<p>The scan-status table there is read from each instantiation's pin list: a
cell counts as scan only when a dedicated scan-data input <b>and</b> a
shift-enable pin were both read. <i>unknown</i> means no instantiation was
read &mdash; it is never reported as non-scan.</p>

<h3>Triage &amp; Fix Plan</h3>
<p>The shortest route from &ldquo;there is coverage loss&rdquo; to &ldquo;here is
what to do about it&rdquo;. Three views, deliberately kept apart because they
carry different weight &mdash; see section&nbsp;5 for how each is derived.</p>
<ul>
  <li class="step"><b>Categories</b> &mdash; every coverage-loss class with its
      plain-language meaning (<i>What it means</i>; hover for the full
      explanation), fault count, share of the design, stuck-at split, and a verdict on
      whether it is <i>worth acting on</i> (<code>true</code> /
      <code>partial</code> / <code>false</code>) with a confidence level.
      The <b>Evidence basis</b> column, and the coloured badges in the detail
      pane and on every Fix Plan evidence line, say where each finding comes
      from, strongest first: <b>measured</b> (Tessent's own reports),
      <b>fault list</b>, <b>structural estimate</b> (netlist tracing &mdash;
      confirm in Tessent before expensive work), <b>naming hint</b>
      (recognised by a name only), <b>past re-runs</b> (recorded fix
      outcomes).
      Select a row to see what the subclass means, the reasoning behind the
      verdict, which structure is blocking the faults, and why they were hard
      to test. <b>Export category faults&hellip;</b> writes one CSV and one
      JSON per category into a folder you choose, each holding every fault in
      that category &mdash; the CSV for spreadsheet or pandas triage, the JSON
      for Agent Smith. The Markdown and HTML reports link to the same files,
      and the agent can read a category in-band with
      <code>list_category_faults</code> instead.</li>
  <li class="step"><b>Where the loss is</b> &mdash; hierarchy clustering. A
      dominant prefix tells you <i>where</i> to look; it is never a root
      cause. Sample paths are quoted <b>verbatim</b>, so they can be pasted
      into an ATPG tool unmodified &mdash; double-click one to focus that
      fault in the Coverage Loss Table, or use <b>Copy selected path</b>.</li>
  <li class="step"><b>Fix Plan</b> &mdash; ranked proposals, each with its
      rationale, what to confirm first, the supporting evidence, caveats, and
      a copyable command block. This tool never runs the commands, and it
      never predicts a coverage gain: where an action is marked as needing
      measurement, the re-run is what establishes the benefit.</li>
</ul>

<h3>Coverage Loss Table</h3>
<p>One row per coverage-loss fault with its class, mapped instance, mapping
confidence, fan-in/out sizes, controllability / observability / constraint /
scan-boundary flags, and the diagnosed root cause.</p>
<ul>
  <li class="step"><b>Filter</b> by substring, fault class, or mapping
      confidence; <b>Export Filtered CSV</b> saves just the visible rows.</li>
  <li class="step"><b>Click a row</b> to see full per-fault evidence in the
      Details panel on the right.</li>
  <li class="step"><b>Right-click a row</b> to <i>Ask Agent Smith about this
      fault</i>, <i>Inspect in Tessent Visualizer</i> (see
      section&nbsp;7), or <i>Exclude selected fault(s)</i> from the
      report.</li>
</ul>

<h3>Logs / Warnings</h3>
<p>Advanced tab (<b>View &rarr; Open Logs / Warnings</b>, or the warnings count
on the Summary box). Parser and skill warnings (unrecognised lines,
unresolved mappings, etc.). Check here first if a result looks
incomplete.</p>

<h3>Skills</h3>
<p>Advanced tab (<b>View &rarr; Open Skills</b>). Toggle and configure the
deterministic analysis skills (coverage hotspots,
constraint impact, fault-cone summary, scan-boundary, DFT/ATPG debug…). Each
card has an enable checkbox and tunable parameters; changes persist.</p>

<h3>Custom Skills</h3>
<p>Advanced tab (<b>View &rarr; Open Custom Skills</b>). Load your own Python
skills from a directory, or write one in the built-in
editor from the provided template, to add project-specific detectors. Loaded
custom skills appear on the Skills tab and become Agent Smith tools.</p>

<h3>Tessent Visualizer</h3>
<p>Opens the vendor viewer on this same design in one click, so a structural
conclusion can be confirmed in the tool that owns the authoritative answer.
Fully described in section&nbsp;7.</p>

<h2>4. Edit Report &mdash; waiving faults &amp; recomputing coverage</h2>
<p>Open with <b>More &#9662; &rarr; Edit report (waive faults)</b>. Excluded faults are removed from the totals so
the coverage metric rises, while the report <b>layout stays identical</b>.
Edits are reversible (they apply to a pristine base report) and are saved with
the JSON report. You can waive at four levels:</p>
<ul>
  <li class="step"><b>Whole classes</b> &mdash; all <code>AU</code> /
      <code>UO</code> / <code>UC</code> faults.</li>
  <li class="step"><b>Specific subtypes</b> &mdash; tick e.g.
      <code>AU.NOFAULTS</code> or <code>AU.TC</code> (each shown with its fault
      count).</li>
  <li class="step"><b>Individual faults by path</b> &mdash; type object paths,
      one per line.</li>
  <li class="step"><b>Table selection</b> &mdash; right-click selected rows in
      the Coverage Loss Table &rarr; <i>Exclude selected fault(s)</i>.</li>
</ul>
<p>Add an <b>analyst note</b> to record <i>why</i> the waiver is legitimate; it
appears on the report.</p>
<p>Waiving also updates the <b>Triage &amp; Fix Plan</b> tab: a category you
have written off leaves the fix plan, so the remaining proposals only cover
loss you still intend to chase.</p>

<h2>5. How the triage reaches its conclusions</h2>
<p>Everything below is derived from the same three input files &mdash; no ATPG
tool is run. Each conclusion is labelled with how it was obtained, because the
labels differ in how much they can be trusted.</p>

<h3>Fault subclasses &mdash; the strongest signal</h3>
<p>A Tessent fault list records a <i>dotted</i> class such as
<code>AU.TC</code> or <code>UO.AAB</code>. That suffix is the ATPG tool's own
root-cause label, which makes it far more reliable than anything that can be
inferred from the netlist. When the fault list carries no subtype, only the
coarse class is known and the confidence drops accordingly &mdash; you will
see this reported as <code>reduced</code>.</p>

<h3>Coverage figures</h3>
<p>Every fault class is assigned a <b>coverage role</b>, and the role &mdash;
never the class label &mdash; drives the numbers. <code>DS</code> and
<code>DI.*</code> are <code>DT</code> (detected); <code>PT</code> and
<code>PU</code> are <code>PD</code> (possibly detected);
<code>UU</code>, <code>TI</code>, <code>BL</code> and <code>RE</code> are
<code>UD</code> (undetectable, removed from the test-coverage denominator);
<code>AU.*</code> is <code>AU</code>; <code>UO.*</code> and <code>UC.*</code>
are <code>ND</code> (coverage loss).</p>
<pre>test_coverage      = (DT + posdet_credit*PD) / (FU - UD)
fault_coverage     = (DT + posdet_credit*PD) / FU
atpg_effectiveness = (DT + PU + UD + AU) / FU</pre>
<p><code>posdet_credit</code> defaults to <b>0</b>, which is what the ATPG
tool reports: a possibly-detected fault earns no test- or fault-coverage
credit. ATPG effectiveness is different &mdash; it credits <code>PU</code>
(possibly detected, untestable) and <b>not</b> <code>PT</code>, because a
posdet-untestable fault is as resolved as ATPG can make it. Both rules are
configurable (<code>posdet_credit</code> and
<code>effectiveness_posdet_families</code>) and are printed in the report
header.</p>
<p>Counts are printed next to every percentage so any figure can be
re-derived, and a metric that is undefined for this population is shown as
<code>n/a</code> rather than invented. The report also states whether the
fault list declared itself <b>collapsed</b> or <b>uncollapsed</b>, because the
two are not comparable. After parsing, the analyzer checks that
<code>DT + PD + UD + AU + ND</code> equals the number of records parsed and
aborts if it does not.</p>
<p>A class the configuration does not describe is never merged into a
catch-all. It keeps its verbatim token, is listed by name under <b>Input
Quality</b> with sample records, is excluded from every metric, and past a
configurable threshold it fails the run.</p>

<h3>Which snapshot was analysed &mdash; pre- or post-disposition</h3>
<p>A run commonly performs a <b>fault-disposition</b> step after its last ATPG
phase: it reclassifies a block of faults into a waiver subclass and excludes
that subclass from the relevant coverage column
(<code>set_relevant_coverage -exclude</code>). That is why the tool prints two
columns, <b>total</b> and <b>total relevant</b>, and the report reproduces
both.</p>
<p>The disposition does not only move the totals &mdash; it <b>rewrites the AU
subclass distribution</b>, which is exactly what the category ranking and the
fix plan are built from. So the report names the fault list it parsed and
states whether it is <b>pre-disposition</b>, <b>post-disposition</b> or
<b>undetermined</b>. The verdict comes from the file's contents (is the waiver
subclass present?) with the phase tag in the file name breaking ties; a file
name alone never decides it.</p>
<p>If you point the tool at a per-phase snapshot it says so prominently, warns
that the ranking may not reflect the final design state, and names the
post-disposition file sitting beside it. Point <b>Fault list</b> at the
<i>directory</i> instead and the best candidate is chosen for you. The triage
is built from the relevant population, so a waived block never drives the fix
plan.</p>

<h3>Input quality &mdash; what the files actually gave us</h3>
<p>The report separates <i>&ldquo;no constraint affects this fault&rdquo;</i>
from <i>&ldquo;the constraint file could not be fully parsed&rdquo;</i>. The
constraint dofile is read as Tcl commands, not as lines: continuations,
comments, <code>set</code> variables, <code>dofile</code> includes,
<code>if</code>/<code>else</code> bodies and <code>[get_pins&nbsp;-hier&nbsp;...]</code>
collections are all handled. A directive that cannot be evaluated is recorded
as <b>unresolved</b> with its source line and counted &mdash; while that count
is non-zero, a fault reported with no constraint hit is <b>not</b> proven
unconstrained.</p>
<p><b>Constraints Tessent applied.</b> A dofile is a program: its loops,
conditions and <code>get_ports</code> queries are evaluated by Tessent, once
per ATPG phase. When the fault list sits in a run folder whose
<code>reports</code> folder holds Tessent's pin-constraint and
ATPG-constraint reports (<code>*pin_constraints_report.txt</code>,
<code>*.input_constraints.rpt</code>,
<code>*atpg_constraints_report.txt</code>, one per phase where the flow writes
them so), the analysis reads the applied constraints from there &mdash; no
extra box to fill, with or without a constraint file. Each one is shown with
its value, the phases it held in and what set it: a line of your constraint
file, or the flow. A constraint that held in only some phases, or with
different values, is listed but not counted as blocking a fault, because a
fault still undetected after every phase was not blocked by it. An ATPG
constraint on a gate pin is named after the net that pin drives; one that
cannot be placed in the netlist is listed and not matched. <i>Input
quality</i> in the report gives the counts.</p>

<h3>Configuration &mdash; onboarding a new partition</h3>
<p>Nothing design-specific is written into the tool. The fault-class role map,
scan / scan-out / shift-enable / clock pin names, tie-cell and dangling-net
naming, the possibly-detected credit factor and every input-quality threshold
live in a JSON file named by the <code>ATPG_ANALYSIS_CONFIG</code> environment
variable. Values are merged into the documented defaults, so a partition only
lists what differs. The configuration actually used is recorded in the report,
which is what lets you tell <i>&ldquo;this library has no scan cells&rdquo;</i>
from <i>&ldquo;we were never told what this library calls its scan
pins&rdquo;</i>. See the README for the full key list and defaults.</p>
<p>Scan-ness, sequential-ness and tie-ness are always decided from pin lists
and resolved connectivity, never from instance or cell-type names; the
vocabularies only say what a pin is <i>called</i>. A scan/non-scan boundary is
claimed only when the neighbour is <b>sequential</b> &mdash; every
combinational cell is trivially non-scan, so counting those as boundaries
would fire on almost every fault. A scannable cell whose scan-in or scan-out
is dangling gets its own category,
<code>scan_capable_but_not_chain_connected</code>, because it needs
re-stitching rather than a wrapper.</p>

<h3>Hierarchy clustering &mdash; where, not why</h3>
<p>Faults are grouped by hierarchy prefix. The depth is chosen automatically:
the tool descends while the largest cluster still holds a meaningful share of
the faults, and stops before the grouping fragments into a long tail. A
dominant prefix is a <b>pointer</b>, not a diagnosis.</p>

<h3>Scored verdicts</h3>
<p>Four fixed measurements decide whether a category is worth acting on:</p>
<ul>
  <li class="step"><b>Concentration</b> &mdash; how much of the loss sits in
      the top few clusters. High means there is a focal point.</li>
  <li class="step"><b>Symmetry</b> &mdash; how evenly the top clusters are
      sized. Even sizing usually means a replicated structure rather than one
      broken block.</li>
  <li class="step"><b>Stuck-at asymmetry</b> &mdash; a strong skew towards
      sa0 or sa1 (slow-to-rise or slow-to-fall at speed) points at a value
      held fixed upstream.</li>
  <li class="step"><b>Depth</b> &mdash; how deep the loss had to be traced
      before it localised.</li>
</ul>
<p>Categories below a minimum size are <b>not</b> scored at all: a single
fault is trivially 100% concentrated and 100% skewed, and reading signal into
that would manufacture evidence. Such categories are tagged
<code>low_population</code>.</p>

<h3>What is blocking the faults</h3>
<p>For <code>AU.TC</code> and <code>AU.PC</code> the fan-in cone is traced to
find the structure responsible, because the answer changes what you do:</p>
<ul>
  <li class="step"><b>Test data register</b> &mdash; configurable per run, so a
      topoff with the opposite value is the cheap fix.</li>
  <li class="step"><b>Hardwired tie</b> or <b>unscanned flop</b> &mdash;
      cannot be overridden from the ATPG side; needs a design change.</li>
  <li class="step"><b>A few named pins at fixed values</b> &mdash; configured
      loss; waive it, or recover it with a topoff if the owner agrees.</li>
  <li class="step"><b>A broad or masked blocking set</b> &mdash; usually means
      the faults are covered by another partition's patterns rather than
      lost.</li>
</ul>

<h3>Why aborted faults were hard to test</h3>
<p>Aborted faults (<code>UC.AAB</code>, <code>UO.AAB</code>) were not proven
untestable &mdash; the search ran out of budget. The netlist is measured to
estimate which obstacle it hit: <b>low controllability</b>, a <b>hard
observability gap</b>, an <b>observability bottleneck</b>, <b>reconvergent
complexity</b>, or a <b>sequential depth explosion</b>. This distinction
matters: a bottleneck is often fixed by raising the abort limit, while
reconvergent complexity needs a design bypass and more abort budget is wasted
runtime.</p>
<p>A site <i>inside</i> a reconvergent cone sees only one narrow path, which
used to read as a bottleneck. The analysis now also checks the side inputs of
that path: when two or more of its gates take a side input from the same
fan-out stem that feeds the site (up to three levels above it), the site is
reported as <b>reconvergent complexity</b> instead. <code>AU.SEQ</code> sites
are profiled the same way, for their sequential depth.</p>
<p>When an <code>analyze_fault</code> log is supplied (section&nbsp;1), the
tool's own fields &mdash; activation, observation points, observe depth &mdash;
are classified with the same rules. Where a category has samples, the
<b>measured</b> verdict replaces the estimate when the fixes are chosen, and
the note says whether it confirmed or overrode it.</p>

<h3>Memories, unscanned state and black boxes</h3>
<p><code>AU.SEQ</code> faults are traced to the memories, latches and
unscanned flops around the site: next to a memory the plan starts with the
RAM DRC check (A14/A15/A16), otherwise with an observation point that cuts
the chain. <code>AU.BB</code> faults are traced to the undefined macros
around them (a leaf with many pins, or a memory/PLL/PHY-like name &mdash; the
latter is only a naming hint), ranked by fault count, before
<code>report_black_boxes</code> confirms them.</p>

<h3>Learning from re-runs</h3>
<p><b>More &#9662; &rarr; Compare with a previous report&hellip;</b> (the
<b>Compare Runs</b> tab) also
shows, for every fix the baseline proposed, how its category changed: faults
before and after, how many left the coverage loss and how many moved to
another category. Tick the fixes you actually applied and press <b>Save ticked
outcomes to fix history</b>. The history (in
<code>~/.atpg_debug_agent/fix_history.json</code>) feeds later plans: a fix
that recovered at least half its category goes first, one that repeatedly
recovered nothing goes last, and its evidence shows a <b>past re-runs</b>
line. Only measured before/after counts are stored.</p>

<h3>Honesty guardrails</h3>
<p>Two checks run over everything the tool generates, and over Agent Smith's
answers:</p>
<ul>
  <li class="step"><b>Copy-exact paths</b> &mdash; every hierarchy path must
      appear in the fault list, constraint file or netlist, or be a
      component-aligned prefix of one. Shortened paths (with
      &ldquo;&hellip;&rdquo;) and reconstructed ones are flagged, because they
      will not resolve when pasted into a tool.</li>
  <li class="step"><b>No unmeasured claims</b> &mdash; a coverage gain can only
      be established by re-running ATPG. Predicted percentages are flagged
      rather than presented as evidence.</li>
</ul>
<p>Violations appear in <b>Logs / Warnings</b>, and beneath an agent answer as
a <i>Guardrail check</i> note. When an agent answer trips either check, the
model is first asked <b>once</b> to correct it &mdash; annotating a fabricated
path still leaves the fabricated path in front of you, and you may act on it.
Anything still flagged after that correction is shown with the answer. Both the
first answer and every follow-up reply are checked.</p>

<h3>What this analysis cannot do</h3>
<p>It is a structural analyser, not a simulator. Cone tracing cannot reason
about Boolean satisfiability, multi-driver resolution or mode-dependent gating
the way ATPG does, so the blocking sources and site profiles are
<b>estimates</b>. Confirm them in a real tool session before acting on
anything expensive.</p>

<h2>6. Agent Smith &mdash; usage guide</h2>
<p>Agent Smith is the AI agent. It explains coverage loss using an
evidence-driven ATPG/DFT prompt.
It reads only the deterministic report, so it cannot invent faults. Run an
Analyze first, then open the <b>Agent Smith</b> tab.</p>

<h3>Step 1 &mdash; choose a backend (LLM Backend box)</h3>
<p>Fill this box in once. After the first successful run it folds into a
single <i>Connection: &hellip;</i> line; click <b class="k">Edit connection
&#9662;</b> to change it, or <b class="k">Done &mdash; hide these
settings</b> to fold it yourself. The choice is remembered.</p>
<ul>
  <li class="step"><b>GitHub Copilot CLI (local subprocess)</b> &mdash; the
      default. Uses the bundled <code>copilot</code> CLI; data stays in the
      CLI's authenticated channel. Set the <b>CLI model</b>
      (<code>auto</code> lets Copilot choose). The model list is <b>not</b>
      hard-coded: on every launch the GUI asks the CLI which models your
      account can use and refills the drop-down, so newly released models
      appear on their own. The last answer is cached per user, so the list is
      populated instantly at start and updated a moment later; press
      <b>Refresh</b> next to the box to re-read it on demand. Refresh also
      re-reads the site's <b>free Cth.ai</b> catalogue, so a model added
      there (a new Gemini, say) appears in the Free group without a restart;
      the status line under the buttons names what was added or withdrawn.
      The box stays
      editable, so a model id the CLI has not advertised can still be typed
      in.</li>
  <li class="step"><b>OpenAI-compatible HTTP endpoint</b> &mdash; point at an
      internal endpoint with a Base URL, Model id, and API key (kept in memory
      only, never written to disk).</li>
</ul>

<a name="signin"></a>
<h3>Step 2 &mdash; sign in to GitHub Copilot (CLI backend only)</h3>
<p>Agent Smith runs through the GitHub Copilot CLI, which works only for a
signed-in, Copilot-enabled GitHub account. You sign in <b>once</b>, on the
agent's <b>Authentication</b> sub-tab (next to the <i>Agent Smith</i> sub-tab).
There are two ways; use <b>Option A</b> unless you have a reason not to. The
free Cth.ai models and the HTTP backend do not need this step.</p>

<p><b>Option A &mdash; GitHub token (the main way).</b> Works on every host,
including remote ones with no keychain.</p>
<ol>
  <li class="step">In a browser, open
      <code>https://github.com/settings/personal-access-tokens/new</code> and
      sign in to GitHub. (By hand: your picture &rarr; <b>Settings</b> &rarr;
      <b>Developer settings</b> &rarr; <b>Personal access tokens</b> &rarr;
      <b>Fine-grained tokens</b> &rarr; <b>Generate new token</b>.)</li>
  <li class="step">Give the token a name (for example <i>Agent Smith</i>) and
      an expiration date.</li>
  <li class="step">Under <b>Permissions</b>, click <b>Add permissions</b> and
      select <b>Copilot Requests</b>. No other permission and no repository
      access is needed.</li>
  <li class="step">Click <b>Generate token</b> and copy the token. GitHub
      shows it only this once; it starts with <code>github_pat_</code>.</li>
  <li class="step">Back here, open <b>Agent Smith</b> &rarr;
      <b>Authentication</b> and paste it into <b>GitHub token</b> under
      <i>Option A</i>. Leave <b>Remember this token for my account on this
      machine</b> ticked.</li>
  <li class="step">Click <b>Check authentication</b>. After a few seconds the
      line under the buttons reads <i>Authentication OK &mdash; the Copilot
      CLI is ready to use</i>, and the readiness line on the Agent Smith
      sub-tab shows you as signed in.</li>
</ol>
<p>From then on the token is filled in and checked by itself every time the
GUI starts. It is kept in the system keyring, or in an owner-only
<code>~/.atpg_debug_agent/credentials.json</code> under <i>your</i> home
directory. The store is per user, not per working directory: several
people can run this GUI on the same host from different directories and
each sees only their own token. It is never written to
<code>settings.json</code> and never into a saved report. <b>Forget saved
token</b> deletes it. When the token expires the check fails: generate a new
one and paste it over the old one.</p>
<div class="warn">A classic token (it starts with <code>ghp_</code>) is not
accepted, and neither is a fine-grained token without the <b>Copilot
Requests</b> permission. <i>Not authenticated</i> after a check almost always
means one of these two, or an expired token.</div>

<p><b>Option B &mdash; sign in with a browser.</b> No token to create, but the
host must have a system keychain to keep the sign-in.</p>
<ol>
  <li class="step">On the <b>Authentication</b> sub-tab click
      <b>Sign in with device code&hellip;</b>.</li>
  <li class="step">A one-time code and a URL appear in the box at the bottom
      of the tab (the URL is normally
      <code>https://github.com/login/device</code>).</li>
  <li class="step">Open the URL in any browser &mdash; it does not have to be
      on this host &mdash; sign in to GitHub, type the code and approve the
      request.</li>
  <li class="step">Wait for <i>Signed in successfully</i> under the buttons,
      then click <b>Check authentication</b> to confirm.
      <b>Cancel sign-in</b> stops a sign-in you do not want to finish.</li>
</ol>
<div class="warn">On a headless host with no keychain, the browser login can
succeed but fail to <b>save</b> the token; the tab then says <i>Login
succeeded but the token could NOT be saved</i>. Use Option A there.</div>

<h3>Free Cth.ai models (Gemini and open-source) &mdash; no Copilot cost</h3>
<p>The <b>CLI model</b> list starts with a <b>Free &middot; Cth.ai</b> group:
Gemini Flash and Argon, Qwen, MiniMax, DeepSeek and Kimi. They are served by
Intel's Cth.ai service, have passed Infosec review, and are <b>not</b> counted
toward your GitHub Copilot premium budget. The list is read from the shared
Cth.ai catalogue each time the GUI starts, so new models appear on their own.
Hover over a model for its context size and what it is best at
(<i>Gemini 3.8 Flash</i> for everyday and agentic use, <i>Qwen</i> for long,
token-heavy runs). They are limited to <b>50 calls per minute and 2000 per
day</b>. Free models do <b>not</b> need the GitHub sign-in of Step&nbsp;2;
they need the one-time login below instead. Their requests go to the Cth.ai
service without your GitHub token, and when a free model cannot be reached
the request fails with a message: a GitHub Copilot model is never used in its
place. Nothing has to be installed for them; the app uses the Cth.ai
<code>copilot</code> command already installed on the site.</p>
<p><b>The default is the newest free Gemini.</b> The first entry of the Free
group, <b>Newest free Gemini &mdash; now &hellip;</b>, is selected on a new
installation (and once for settings that still had <code>auto</code>). It
always uses the Gemini with the highest version in the catalogue; among
models of the same version the first one listed wins. When a newer Gemini is
added, the agent moves to it by itself, no update needed. Pick a specific
model to stay on it.</p>
<p><b>Free models answer without delay from any window.</b> The app runs the
Cth.ai <code>copilot</code> command directly: the one of a Cth.ai shell or of
a terminal in a Cth.ai VS&nbsp;Code window, else the site's installed copy.
Only where none of them can be run does every request first
enter the Cth.ai setup in the background, which adds roughly 5&ndash;15
seconds per answer; the model list and the note under it say so, and the app
then offers once at start-up to reopen inside Cth.ai
(<b class="k">Reopen now</b>, <b class="k">Later</b> or
<b class="k">Don't ask again</b>). If the command found here fails for a
reason of its own, the request is repeated the next way by itself, that
command is not used again in this session, and the readiness line says why.
If the site has removed the Cth.ai version the app asks for, the app uses the
site's current one and the readiness line asks you to update the app.</p>
<p><b>Switch without losing your work.</b> In the slow case the note under the
model has a <b class="k">Reopen in Cth.ai (faster)&hellip;</b> button. After
you confirm, a new window opens inside the Cth.ai setup (about a minute; the
CTH.ai splash shows once) and loads everything from this one: the report and
all partitions, the partitions still queued, edits and waivers, the agent's
diagnosis, chat, trace,
findings and fix-plan edits, a question typed but not sent, the compared
runs, inputs, settings, layout, model, your sign-in and open tab.
A Tessent Visualizer session you launched stays open and the new window
re-attaches to it, so right-click &ldquo;Open signal&rdquo; and the agent's
Tessent tools keep working without relaunching it.
The old window stays open until the new one is ready, then closes; if the new
one fails to open, nothing is lost. Undo history is not carried over. The
agent continues the conversation in a new session that starts from the
report and the earlier chat, so follow-ups pick up where you left off. While an analysis, a comparison or an agent run is going the button asks you to
wait for it to finish first.</p>
<a name="cthai_login"></a>
<p><b>One-time login (once per user).</b> The free models are paid for by
Intel, so you sign in once with your Intel account:</p>
<ol>
  <li class="step">Pick any model from the Free group. If the login is still
      needed, the readiness line shows a red <b>&#10007; Cth.ai login:
      one-time login needed</b>, the note under the model says the same, and
      the readiness button becomes <b class="k">Log in&hellip;</b>.</li>
  <li class="step">Click <b class="k">Log in&hellip;</b>. A terminal window
      opens and runs <code>autobots login --device-code</code> inside the
      Cth.ai setup.</li>
  <li class="step">Open the link it shows in a browser, enter the code, and
      sign in with your Intel account. Press Enter to close the terminal.</li>
  <li class="step">The readiness line turns green (<b>&#10003; Cth.ai login:
      done</b>) by itself within a few seconds. Run the agent as usual.</li>
</ol>
<p>If no terminal can be opened, the login command is copied to the
clipboard instead; paste it into any terminal. Already in a Cth.ai shell?
Just run <code>autobots login --device-code</code> there. The token is kept in
<code>~/.autobots_tokens/</code> and renewed automatically on every call, so
you normally never log in again. If a run reports that the login expired, the
indicator turns red again &mdash; repeat the steps.</p>
<div class="warn"><b>HTTP 403</b> from a free model usually means a
<code>no_proxy</code> setting in <code>~/.cshrc</code>,
<code>~/.cshrc.$USER</code> or <code>~/.aliases</code> is missing the Cth.ai
hosts: remove it, or make sure it includes <code>.intel.com</code>,
<code>.openai.azure.com</code>, <code>.azure-api.net</code>,
<code>.services.ai.azure.com</code> and <code>.p.googleapis.com</code>. The
setup command, model catalogue and pinned Cth.ai tool versions are site data in
<code>profiles/cthai/free_models.json</code>; if the pinned versions ever stop
working, point <code>$ATPG_CTHAI_CFG_OV</code> at your own <code>-cfg_ov</code>
file.</div>
<p>The <b>readiness line</b> at the top of the agent tab shows, at a glance,
whether the CLI was found, whether you are signed in, which model is used and
whether a report is loaded. Its button jumps straight to the first thing
that is missing (<i>Find the CLI&hellip;</i>, <i>Check sign-in</i>,
<i>Sign in&hellip;</i>). It also shows whether a <b>Tessent session</b> is
open: it is optional, but with one the agent can <b>measure</b> instead of
estimate (<code>report_statistics</code> / <code>analyze_fault</code> on
sampled faults). When you press Run in Deep investigation without a live
session, the agent offers to open the <b>Tessent Visualizer</b> tab first
(tick <i>Don't ask again</i> to stop the reminder).</p>

<h3>Step 3 &mdash; pick a mode</h3>
<p>One <b class="k">Mode</b> drop-down above the Run button:</p>
<ul>
  <li class="step"><b>Quick summary</b> (formerly <i>Quick diagnosis</i>):
      one LLM call. The enabled skills run
      locally and their findings are folded into a single prompt. One answer,
      no way to fetch more evidence.</li>
  <li class="step"><b>Deep investigation</b> (formerly <i>Investigate</i>;
      recommended, the default): the model
      itself decides which
      investigative tools to call and iterates. For the CLI backend this is
      driven through a local <b>MCP</b> server, switched on automatically by
      this mode. The HTTP backend needs an endpoint that supports
      tool/function calling. The available tools are:
      <table>
      <tr><th>Tool</th><th>Answers</th></tr>
      <tr><td><code>coverage_triage</code></td><td>Which categories are losing
          coverage, and which were selected to debug.</td></tr>
      <tr><td><code>explain_subclass</code></td><td>What a class such as
          <code>AU.TC</code> means, its usual causes and its fixes. Needs no
          analysis loaded.</td></tr>
      <tr><td><code>list_clusters</code></td><td>Where in the hierarchy each
          category concentrates, with verbatim samples.</td></tr>
      <tr><td><code>list_category_faults</code></td><td>Every fault behind one
          category&rsquo;s count, by its dotted id
          (<code>AU.TC</code>, <code>UO.AAB</code>, &hellip;). Reads a whole
          triage bucket without guessing at an instance substring. Matching is
          exact, so <code>AU</code> and <code>AU.TC</code> are different
          categories; page through a large one with <code>offset</code>.
          </td></tr>
      <tr><td><code>list_blocking_sources</code></td><td>Which constant driver
          or constrained signal is blocking the faults.</td></tr>
      <tr><td><code>profile_fault_sites</code></td><td>Why aborted faults were
          structurally hard to test.</td></tr>
      <tr><td><code>recommend_fixes</code></td><td>Ranked, evidence-backed fix
          proposals with commands.</td></tr>
      <tr><td><code>diagnose_unresolved</code></td><td>Why fault objects failed
          to map onto the netlist &mdash; a missing cell model, a repeated
          name the path did not narrow down, or a netlist covering a
          different block. Unmapped faults have <i>unknown</i> connectivity,
          not zero, so nothing may be concluded from them until this is
          resolved.</td></tr>
      <tr><td><code>scan_status</code></td><td>Whether an instance is a scan
          cell, decided <i>only</i> by reading its actual netlist
          instantiation: it returns the verbatim pin list plus the scan-in,
          shift-enable and scan-out pins found. With no netlist loaded, or
          when the object does not map, it answers
          <i>&ldquo;Unresolved &mdash; scan status cannot be determined
          without netlist pin evidence.&rdquo;</i> rather than guessing.
          Fan-in/fan-out counts and the scan-boundary column never decide
          this.</td></tr>
      <tr><td><code>verify_paths</code></td><td>Whether a path is safe to quote
          before putting it in an answer.</td></tr>
      <tr><td><code>report_context</code></td><td>Called first. Returns the
          <b>complete fault census</b> &mdash; every class, grouped by
          coverage role, with the sum check already done &mdash; plus the
          state of the evidence itself: how much of the loss actually mapped
          onto the netlist (and why the rest did not), the scan-status split,
          how much sits on hard constants, the coverage metrics with their
          formulas, the repeated patterns, the parser warnings, and any
          waivers you have applied. The census is never abridged here, so
          once the agent has called it, no fault can be left unaccounted
          for.</td></tr>
      <tr><td><code>report_insufficient_evidence</code></td><td>Lets the agent
          declare that the evidence does <i>not</i> settle a question, and say
          what would. This exists so &ldquo;not determined&rdquo; is a real
          action it can take rather than something it has to argue its way
          into against the pull of sounding helpful &mdash; a confident wrong
          root cause costs far more than an honest gap. It is reserved for
          evidence that does not exist, not for evidence the agent has not
          fetched yet.</td></tr>
      <tr><td><code>report_handoff_gap</code></td><td>Lets the agent report
          that the <i>numbers it was handed contradict each other</i> &mdash;
          a class list that does not sum to its stated total, or two sections
          disagreeing. Without this channel the path of least resistance is
          to close the arithmetic privately and invent a category to hold the
          difference, which reads exactly like a real fault bucket to the
          next person. The correct action is to report the inconsistency and
          stop, and this makes that possible.</td></tr>
      <tr><td><code>visualizer_commands</code></td><td>Returns the exact
          command chain that reopens this design in Tessent Visualizer,
          optionally with the inspection commands for one fault. The agent
          quotes them; it never runs them. Available only once the
          <b class="k">Tessent Visualizer</b> tab has been filled in &mdash;
          otherwise it says so rather than inventing a project name or a
          path.</td></tr>
      <tr><td><code>tessent_session_status</code></td><td>Copilot CLI backend
          only. Tells the agent whether a live Tessent Visualizer session is
          open in this GUI, whether its profile accepts agent commands, and
          which design inputs it was launched with. Needs no approval.</td></tr>
      <tr><td><code>tessent_run</code></td><td>Copilot CLI backend only. The
          agent asks to run a Tcl script in your <i>live</i> Tessent session.
          Nothing runs until you press <b class="k">Approve &amp; Run</b> in
          the box under the chat; you may edit the script first or
          <b class="k">Reject</b> it. The agent gets the return value and the
          transcript the tool printed, and is told if you edited the
          script. Comparing two runs that each have a session, the agent names
          the run (<code>run='A'</code> or <code>'B'</code>); the approval box
          says which session the script runs in.</td></tr>
      <tr><td><code>tessent_run_both</code></td><td>Copilot CLI backend
          only. Comparing two runs that both have a live session: one script,
          <i>one</i> approval, run in both sessions; the agent gets the two
          results side by side (for example <code>report_statistics</code> in
          A and in B).</td></tr>
      <tr><td><code>tessent_collect_evidence</code></td><td>Copilot CLI
          backend only. Measures in your <i>live</i> session what the offline
          analysis only estimated: one script &mdash; shown to you for
          approval like any <code>tessent_run</code> &mdash; runs
          <code>report_statistics -detailed_analysis</code> and
          <code>analyze_fault</code> on a few spread-out faults of each
          selected category. The output is parsed and folded into the report
          exactly as if you had supplied <b>Tessent reports</b> as an input:
          the Summary shows Tessent's coverage, Triage shows <i>measured</i>
          badges, and measured verdicts replace estimates in the Fix Plan.
          So you need no report file &mdash; open the Visualizer session and
          let the agent collect it.</td></tr>
      <tr><td><code>list_open_questions</code></td><td>Where the <i>offline</i>
          analysis itself is weakest, as an ordered list of questions each
          naming the tool that would settle it: categories scored with
          reduced confidence, blockers only partly traced, structurally mixed
          categories, truncated cones, an unreconciled census, a
          pre-disposition snapshot, and every place this tool's root cause
          contradicts the ATPG tool's own subclass. The agent is told to call
          it before choosing what to investigate, so its budget goes where
          the analysis is least sure rather than where it is most sure. The
          same list appears in the reports under <b>Open Questions</b>.
          </td></tr>
      <tr><td><code>classification_crosscheck</code></td><td>Compares the ATPG
          tool's fault subclass (<code>AU.TC</code>, <code>AU.PC</code>,
          <code>UO.AAB</code>&hellip;) with the structural root cause this
          tool derived for the same fault, over every mapped fault. Each pair
          gets a verdict: <i>agree</i>, <i>disagree</i> (the two contradict
          &mdash; one is wrong or the structure is not modelled),
          <i>unconfirmed</i> (the ATPG tool names a mechanism this tool could
          not find at the site) or <i>uninformative</i>. Disagreeing and
          unconfirmed pairs come with verbatim sample faults as leads. It
          never decides which side is right.</td></tr>
      <tr><td><code>record_finding</code></td><td>Lets the agent record a
          <b>structured</b> finding &mdash; a correction, a confirmation, a
          new lead or a gap &mdash; against a fault, a category or a report
          section, with the evidence that supports it. Findings are shown in
          the trace pane, saved with the report, and listed in the exported
          reports under <b>Agent review</b>. They never overwrite an offline
          value; they sit beside it, attributed to the agent, so both are
          always visible.</td></tr>
      <tr><td><code>propose_fix</code></td><td>Lets the agent put its fix-plan
          review <b>into the Fix Plan</b> (Triage tab and report section 5)
          rather than only into prose: <i>amend</i> attaches a practical note
          to an offline entry (the offline text stays verbatim), <i>add</i>
          appends the agent's own proposal, and <i>replace</i> puts a better
          fix in an offline entry's slot &mdash; the offline entry is kept,
          demoted to the end and marked <i>superseded</i>, so the
          deterministic plan is always still readable. Proposals are held to
          the same rules as the offline catalogue: no path that is not in
          your inputs, no elided path, no predicted coverage gain, and
          evidence for anything added or replaced. Commands are text for you
          to run; the tool runs nothing.</td></tr>
      <tr><td><code>list_faults</code>, <code>get_fault_detail</code>,
          <code>why_blocked</code>, <code>list_constraints</code>,
          <code>trace_path</code>, <code>suggest_test_points</code></td>
          <td>Per-fault drill-down, constraints and structural path
          tracing. <code>list_faults</code> filters by one
          <code>issue</code> (controllability, observability, constraint or
          scan_boundary); fault rows are compact unless the agent asks for
          <code>detail=full</code>.</td></tr>
      <tr><td><code>skill_findings</code></td><td>The results of the analysis
          skills you enabled on the <b>Skills</b> tab (constraint impact,
          hotspots, cone summary, scan boundary&hellip;), which ran with the
          analysis. Each skill card on that tab says how it reaches the
          agent.</td></tr>
      <tr><td><code>read_guidance</code></td><td>Your guidance documents
          &mdash; Markdown skills on the <b>Custom Skills</b> tab and the
          dft-atpg-debug methodology &mdash; read one section at a time
          instead of pasted whole. A Markdown skill may open with a
          <code>---</code> block holding <code>name:</code> and
          <code>description:</code>; the description is shown in the Skills
          tab. Guidance tells the agent where to look; it is never treated as
          evidence.</td></tr>
      <tr><td><code>regression</code></td><td>After <b>Compare Report</b>:
          <code>mode=summary</code> for the counts, or
          <code>regressed</code> / <code>fixed</code> / <code>changed</code>
          for the faults.</td></tr>
      <tr><td><code>compare_runs</code></td><td>After <b>Ask Agent
          Smith</b> on the <b>Compare Runs</b> tab: the two-run
          comparison &mdash; coverage A/B, the faults that moved and why,
          constraint and netlist differences, hotspots and the gap plan
          (<code>view=overview | categories | moves | fault | constraints |
          netlist | hotspots | gap_plan | renames</code>).</td></tr>
      <tr><td><code>read_spill</code></td><td>When a tool answer was too
          large and got shortened, it says so and names a file holding the
          complete answer; this reads that file page by page, so the agent
          never has to conclude from a shortened list.</td></tr>
      </table>
      <p>Every list the tools return says how many items there are in total
      and, when it is one page of a longer list, how to fetch the next page
      (<code>more</code> / <code>next_offset</code>). A shortened list is
      always marked as such.</p></li>
</ul>

<h3>Step 4 &mdash; run &amp; review</h3>
<p>The row under the Mode drop-down holds <b>Run</b>, <b>Stop</b>,
<b>Verify</b>, a <b class="k">&#8943; More</b> menu and
<b class="k">Show prompt &amp; tool trace</b>. The two expert panes &mdash;
<b>Assembled Prompt</b> and <b>Agent Tool Trace</b> &mdash; are hidden at
first so the answer and the chat get the room; that button shows them, and
they open by themselves when Verify or Build Prompt Only writes into
them.</p>
<table>
<tr><th>Button</th><th>Use</th></tr>
<tr><td><b class="k">Run Agent Smith</b> / <b class="k">Run Agent Smith
    (quick)</b></td><td>Generate the A&ndash;F
    diagnosis. Output streams into the Agent Response pane and is then laid
    out for reading (see <i>Reading the answer</i> below); fault ids are
    clickable and focus the row in the table.</td></tr>
<tr><td><b class="k">Stop</b></td><td>Stop the turn in progress (a run or a
    follow-up reply). Whatever streamed so far is kept and marked
    <i>partial</i>; the conversation, its session and its tools survive, so
    you can ask a follow-up or run again. A second Stop sits in the chat row
    so it is reachable from a popped-out chat window.</td></tr>
<tr><td><b class="k">&#8943; More &rarr; Build Prompt Only</b></td><td>Preview exactly what would be
    sent to the LLM, without calling it.</td></tr>
<tr><td><b class="k">Verify</b></td><td>Cross-check the answer against the
    report &mdash; confirms every referenced fault exists and flags invented
    paths. The result appears in the Agent Tool Trace pane.</td></tr>
<tr><td><b class="k">&#8943; More &rarr; Suggest Fixes</b></td><td>Deterministically rank faults by
    impact and propose concrete DFT fixes (observation/control points,
    constraint relaxation, scan insertion). No LLM used. For fixes tied to a
    specific fault <i>category</i>, use the <b>Fix Plan</b> view on the
    Triage tab instead.</td></tr>
<tr><td><b class="k">&#8943; More</b> &rarr; Copy / Save Prompt &amp;
    Response</td><td>Export the prompt or the
    agent's answer.</td></tr>
<tr><td><b class="k">Show prompt &amp; tool trace</b></td><td>Show or hide
    the Assembled Prompt and Agent Tool Trace panes. Remembered next
    time.</td></tr>
</table>
<p>Every answer is also checked automatically against the guardrails described
in section&nbsp;5 &mdash; the first answer and every follow-up alike. If the
model shortens a hierarchy path, quotes one that is not in your inputs, or
predicts a coverage gain, it is asked once to correct the answer; anything
still unsupported afterwards appears as a <b>Guardrail check</b> note beneath
it. Treat anything listed there as unverified.</p>
<p><b>Deep investigation mode is what gives the agent its tools.</b> In <b>Quick
summary</b> the enabled skills
execute once locally, their findings are folded into a single prompt, and the
model gets one pass with no way to ask for anything further. Choose
<b>Deep investigation</b> for a real investigation loop &mdash; and for follow-up
questions that can still call tools (and, with the Copilot CLI, Tessent
commands).</p>
<p><b>What the agent will and will not say.</b> It is told that you are already
looking at the report, so it does not restate fault counts, hotspots, the
per-fault table or the fix plan &mdash; those are computed exactly and
repeating them would only add transcription risk. Its answer is confined to
what the deterministic pass cannot do: <b>A</b> a verdict on which mechanism
dominates the <i>actionable</i> loss, <b>B</b> evidence gaps not already
quantified in &sect;3, <b>C</b> corrections where its reading differs from the
computed root cause, <b>D</b> patterns that span categories, <b>E</b> detailed
narratives for the few findings that matter, and <b>F</b> a review of the fix
plan rather than a second one. A section with nothing to say is left out.</p>
<p><b>Reading the answer.</b> When the answer has finished streaming, the
Agent Response pane lays it out in layers so it can be read in a minute and
audited when needed:</p>
<ul>
  <li>a <b>summary card</b> at the top: the <b>Verdict</b> with a confidence
      badge, at most three <b>Next actions</b>, and a line counting the
      findings, corrections, evidence gaps and plan-review items &mdash; click
      a count to jump to it. Sections with nothing to report are named there
      instead of taking space. Any <b>Guardrail check</b> warning also shows
      in the card;</li>
  <li>below it, <b>one line per section</b>. Click <b>&#9656;</b> to unfold
      it, <b>&#9662;</b> to fold it again. Findings open as one headline each
      (the first is already unfolded), and every finding keeps its
      <b>Evidence</b> &mdash; the instantiation lines, corroboration steps
      and tool results it rests on &mdash; folded underneath;</li>
  <li><b class="k">Expand all</b> / <b class="k">Collapse all</b> at the top
      right, and <b class="k">Show plain text</b> to see the answer exactly
      as the model wrote it (<b class="k">Show formatted view</b> goes
      back).</li>
</ul>
<p>Folding only changes what is on screen: the model is told to keep doing
every check and to put the depth into the Evidence blocks, and Save chat,
Copy/Save Response and Verify always use the complete answer.</p>

<h3>Step 5 &mdash; follow-up chat</h3>
<p><b>Long runs and the idle notice.</b> A deep investigation, and any run on
a free Cth.ai model, can take ten minutes or more with nothing to show while
the model thinks; the status line keeps counting and the Tool Trace shows
every tool call as it happens. When nothing at all has arrived for the time
set under <b>Idle notice after</b> (default 15 minutes; 0 turns it off) a
notice appears and a line goes into the trace. It is advice only &mdash; the
run is <b>never stopped for you</b>; press <b class="k">Stop</b> yourself if
you believe it is stuck.</p>
<p><b>Earlier runs.</b> Every finished run is kept with the report (the last
ten). When there is more than one, a <b>Showing</b> box above the answer
lists them; pick one to read it again. The follow-up chat, Verify and the
saved investigation always work from the latest run.</p>
<p>After a run, use <b>Follow-up Chat</b> to ask questions about the diagnosis;
the conversation keeps the full analysis context (e.g. &ldquo;which module
contributes the most loss?&rdquo;, &ldquo;how would a control point on X
help?&rdquo;). The diagnosis itself stays in the Agent Response pane rather
than being repeated in the chat, and follow-up answers are short and direct
&mdash; the answer first, then only the evidence for it &mdash; unless you ask
for the full report. <b>Max tokens</b> and <b>Temperature</b> tune size and
determinism (temperature&nbsp;0 is most repeatable).</p>
<p><b>Keeping the conversation.</b> <b class="k">Save chat&hellip;</b> writes
the whole session as Markdown &mdash; the initial diagnosis and every
follow-up turn, including turns removed from view by <b class="k">Clear
chat</b>, which only clears the display. <b>Right-click</b> a hierarchy path
in a reply to <b class="k">Open</b> it <b class="k">in Tessent
Visualizer</b> (see section&nbsp;7) or copy it.</p>
<p><b>Context meter and /compact.</b> The bar above the chat box estimates how
much of the model's context window the conversation fills: the report
evidence, every question and answer, and the tool results the agent read
(roughly four characters per token; the CLI's own built-in instructions are
not counted). It turns orange at 60% and red at 85%. When it gets full, click
<b class="k">Compact</b> or type <code>/compact</code>: the agent summarises
the conversation (conclusions, evidence, open questions), and the next
question starts a fresh session from the report and that summary. The summary
appears in the chat as a <b>Summary</b> turn. Models that do not advertise a
window are measured against an assumed 128k tokens.</p>
<p><b>Continuing a saved conversation.</b> When a saved report is loaded (or
the app reopens itself inside Cth.ai), its chat is restored and you can keep
asking: the agent continues in a new session that starts from the report and
the earlier conversation (or its latest summary). In Deep investigation mode
that session gets the investigation tools again.</p>
<p><b>Follow-ups keep the tools.</b> After an agentic run the investigation
tools stay attached for every follow-up question: with the Copilot CLI the
local MCP server (and the parsed netlist handed to it) lives for the whole
conversation, and with the HTTP backend each follow-up runs through the same
tool loop as the first answer. The status line says whether a follow-up has
tools or can only recall the first answer. Every follow-up answer gets the
same guardrail correction as the first.</p>
<p><b>Seeing what the agent looked at.</b> In agentic CLI mode every tool call
the model makes is logged by the MCP server and appears in the <b>Agent Tool
Trace</b> pane as it happens (<i>MCP tool call #n: name(args)</i>), so you can
tell an answer grounded in fetched evidence from one recalled from the
prompt.</p>
<p><b>Popped-out chat.</b> The chat box's <b>Open in window</b> button detaches
it into its own window; the &ldquo;agent is replying&rdquo; indicator is
mirrored into that window so a slow reply is not mistaken for a hang.</p>

<h3>Fault rows in prompt</h3>
<p>This caps how many coverage-loss fault rows are written into the prompt's
per-fault table. Each row costs roughly 26&nbsp;tokens, so a large partition
cannot be sent whole &mdash; 80,000&nbsp;faults would be over 2&nbsp;million
tokens, far past any model's context window. The label next to the spinner
tells you when rows are being left out.</p>
<p>It caps the <i>table only</i>. The summary, the evidence basis and the whole
triage &mdash; categories, hotspots, blocking sources, fix plan &mdash; are
computed over <b>every</b> fault and are always sent in full, so the agent
always reasons about the complete population. In <b>Deep investigation</b> mode it can
also pull any individual fault on demand with the <code>list_faults</code> and
<code>get_fault_detail</code> tools, so the cap hides nothing from it. Raise it
when you want the model to eyeball raw rows for a pattern the clustering
missed; lower it for a small-context endpoint or to cut cost.</p>

<h3>Bigger, easier-to-read panels &mdash; pop-out windows</h3>
<p>Each of the four panels &mdash; <b>Assembled Prompt</b>, <b>Agent Tool
Trace</b>, <b>Agent Response</b> and <b>Follow-up Chat</b> &mdash; has an
<b class="k">&#10530; Open in window</b> button in its top-right corner (the
first two are visible once <b>Show prompt &amp; tool trace</b> is on). Click it
to detach that panel into a large, resizable window that is easier to read and
type in. Live streaming, clickable fault ids, and the chat input all keep
working in the pop-out. Close the window (or click <b>Dock back</b>) to return
the panel to its place.</p>
<p>A pop-out sizes like any ordinary window. Use
<b class="k">&#11036; Maximize</b> (<b>Ctrl+M</b>) to fill the screen keeping the
title bar, or <b class="k">&#9974; Full screen</b> (<b>F11</b>) to use the whole
screen without one; <b>Esc</b> leaves full screen. These buttons drive the
toolkit directly, so they work even where the window manager ignores the
title-bar buttons &mdash; the same reason the main window has a <b>View</b>
menu (see section&nbsp;2).</p>

<h3>Knowing the agent is still working</h3>
<p>A model call can run for minutes with nothing to show while it thinks, which
looks the same as a hang. The status line under the buttons animates and counts
up &mdash; for example <code>/&nbsp;&nbsp;Agent running, calling tools&hellip;
1m&nbsp;24s</code> &mdash; for as long as a run or a chat reply is in flight,
and reports the total time when the answer arrives.</p>

<div class="tip"><b>Recommended flow:</b> Analyze &rarr; read the Summary box
&rarr; work the <b>Triage &amp; Fix Plan</b> tab &rarr; run the agent in
<b>Deep investigation</b> mode
&rarr; <b>Verify</b> the answer &rarr; ask follow-ups &rarr; waive legitimate
faults via <b>More &#9662; &rarr; Edit report</b> &rarr; <b>Save Report</b>.</div>

<h2>7. Tessent Visualizer &mdash; opening the real tool</h2>
<p>Everything this application concludes is <i>structural</i>: it is read off
the netlist, the fault list and the constraint file, without simulation. The
vendor tool owns the authoritative answer. The <b class="k">Tessent
Visualizer</b> tab exists to close that gap in one click &mdash; it opens the
viewer on the <i>same</i> design, so a finding can be confirmed rather than
trusted.</p>

<h3>What it does</h3>
<p>It builds the whole chain for you: enter the project setup, set the licence
environment, start the tool shell, set the context, read the ICL, the flat
model and the fault list, and open the viewer. The chain runs in its own
terminal window and is <b>detached</b>, so the session keeps running if you
close this application &mdash; and the tool prompt stays usable after the
viewer appears, for anything you want to type yourself.</p>
<p>If you started this application from a shell that is <b>already inside the
project setup</b>, Launch notices and reuses that setup instead of entering it
a second time; <i>Ready to launch?</i> says so. When that setup's project,
config or workarea differs from the form, it is still used, with a warning.</p>

<h3>Filling it in</h3>
<table>
<tr><th>Field</th><th>Meaning</th></tr>
<tr><td><b class="k">Profile</b></td><td>The project. Profiles are JSON files
    in the <code>profiles/</code> directory, so adding a project is adding a
    file &mdash; no new version of this application. <b class="k">Load
    profile&hellip;</b> takes a profile JSON from anywhere on disk, checks it,
    copies it into <code>~/.atpg_debug_agent/profiles</code> so it is found
    again next time, and selects it. <code>$ATPG_TOOL_PROFILES</code> can also
    point at your own directory to add or override one. You rarely pick it
    yourself: when a run directory is filled in, the profile follows the
    project that run's workarea was set up for. Choosing another one
    afterwards is respected.</td></tr>
<tr><td><b class="k">Project</b>, <b class="k">Config</b></td><td>Passed to the
    setup wrapper. Taken from the run's own workarea, which records the setup
    command it was created with (<code>sd.reopen</code>), together with the
    version of the setup wrapper; a grey note under the fields names the
    record. The profile's values are used when there is no record. A value
    you typed yourself is kept, and the note says when it differs from the
    workarea's.</td></tr>
<tr><td><b class="k">Workarea</b></td><td>Optional. Leave it blank and the
    setup wrapper uses its own working directory.</td></tr>
<tr><td><b class="k">Licence server</b></td><td>Pre-filled for everyone with the
    site licence list shipped in the profile, so nobody has to know or type
    it. Change it only if told to; <b class="k">Use site default</b> puts the
    shared list back. Must be <code>port@host</code>, colon separated.</td></tr>
<tr><td><b class="k">Design inputs</b></td><td>By default the paths are
    <b>derived from an ATPG run directory</b>; switch to <b>Enter each
    path</b> to type them yourself. The run directory starts as
    the one the analysed fault list came from (for
    <code>&lt;run&gt;/faultlist/x.faults.gz</code> that is
    <code>&lt;run&gt;</code>) and the paths are filled at once &mdash; the
    profile's search patterns locate the ICL, the flat model and the fault
    list. If the ICL or flat model is not there, the status line says which is
    missing; type the run directory that holds them and press
    <b class="k">Fill paths</b>. Every derived path stays editable, and an
    ambiguous match is reported rather than chosen silently. The run
    directory may be given at any level &mdash; workarea, run folder,
    <code>WORK</code> or the ATPG mode folder; it is replaced by the mode
    folder found there. With several modes, <b class="k">ATPG mode</b> lists
    them.</td></tr>
<tr><td><b class="k">ATPG phase</b></td><td>Shown for flows that keep one
    tool database entry per ATPG phase. It chooses the phase whose flat model
    (and patterns, when loaded) is opened; the fault list is not affected.</td></tr>
<tr><td><b>Options under the paths</b></td><td>Extra things a profile can
    load, off by default: for example the pattern set of the chosen phase, or
    the team's debug procedures. Ticking one shows its path and adds its
    commands; the tooltip says what it costs.</td></tr>
<tr><td><b class="k">Use the fault list from the analysis inputs</b></td>
    <td>On by default, so the viewer loads exactly the faults this report was
    built from.</td></tr>
</table>
<p><b>Ready to launch?</b> Under the form, a checklist re-runs as you type:
setup wrapper found, tool executable visible, terminal emulator, X display,
licence format, project and every required design file.
<span style="color:#c62828">&#10007;</span> items must be fixed before
<b>Launch</b> will start; <span style="color:#a05000">!</span> items are only
warnings (the setup wrapper may still put the tool on the path). Nothing is run
by the check.</p>

<h3>Heavy mode: running on a Netbatch machine</h3>
<p>Offered only by profiles that enable it; for the others the checkbox is
not shown. Tick <b class="k">Run on: Heavy machine (Netbatch)</b> in <i>Project
setup</i> when the design is too large for this host. Everything else stays
the same &mdash; the same dofile, licence and design paths &mdash; but instead
of starting Tessent here, project setup submits it with <code>nbjob run</code>
(the exact line is shown under the checkbox). Tessent then opens in its own
xterm on the Netbatch machine once the job starts. Notes:</p>
<ul>
<li>The launch scripts are written under <code>&lt;workarea&gt;/.atpg_visualizer</code>
(or <code>~/.atpg_debug_agent/vis_sessions</code> without a workarea), because
the remote machine cannot see this host's <code>/tmp</code>.</li>
<li>Your X display must be reachable from the remote machine. An ssh-forwarded
<code>localhost:N</code> display is not, and <i>Ready to launch?</i> says so.</li>
<li>Right-click &ldquo;Open signal in Tessent Visualizer&rdquo; still works:
the remote session accepts connections only from this machine, with the
per-session token, so Agent Smith can measure there too.</li>
<li>The job can wait in the Netbatch queue for a while before Tessent opens.
While it waits, the line next to <b class="k">Launch Visualizer</b> shows the
job id and its Netbatch state (for example <i>Wait (not candidate yet)</i>),
refreshed every 30 seconds. <b class="k">Cancel Netbatch job</b> removes it
(<code>nbjob remove</code>), and launching again while a job is still pending
asks whether to cancel it first.</li>
</ul>
<h3>Saving a setup so you only type it once</h3>
<p>Every field above is remembered <b>per user</b> &mdash; the project, config,
workarea, licence server and each design path are written to
<code>~/.atpg_debug_agent/settings.json</code> as you type them, and restored
the next time the application starts. Nothing is shared between users, and the
licence server in particular never has to be retyped.</p>
<p>For designs you open regularly, use <b class="k">Saved configuration</b> at
the top of the tab. <b class="k">Save as&hellip;</b> writes the whole form
&mdash; setup, licence, workarea and every design path &mdash; to a JSON file
<b>you choose the location of</b> (it opens in
<code>~/.atpg_debug_agent/visualizer_configs</code>), and lists it under the
file's name; picking that name from the list later fills the entire form in
one step, so launching is two clicks. <b class="k">Load&hellip;</b> opens a
configuration file saved earlier &mdash; by you, or by a colleague who kept one
beside a run directory &mdash; and applies it. <b class="k">Delete</b> forgets
an entry in the list; the file on disk is left alone. The list itself survives
a restart through the per-user settings file.</p>
<p>The list opens on <i>(current form &mdash; not saved)</i>, which is the
setup you were last using. Selecting a saved configuration overwrites the form
with it, so save your current setup first if you want to keep it.</p>

<h3>Seeing what will run, before it runs</h3>
<p><b class="k">Edit Tessent commands&hellip;</b>, next to <b>Launch
Visualizer</b>, opens the dofile verbatim. Most users never need it. You can
edit it &mdash; an edited dofile is used exactly as written, and is
deliberately <i>not</i> re-checked against the fields above; the button then
reads <i>(edited)</i>. <b class="k">Undo my edits</b> rebuilds it from the
form.</p>
<p><b class="k">Copy commands</b> puts the entire chain on the clipboard so you
can run it by hand. This is the fallback whenever the launch itself is
unavailable &mdash; for instance on a host with no terminal emulator.</p>

<h3>Going straight to one fault</h3>
<p>Right-click any row in the <b>Coverage Loss Table</b> and choose
<b class="k">Inspect in Tessent Visualizer</b>. The profile's fault-inspection
commands are appended to the dofile for that fault and its stuck-at value, so
the session opens already looking at it. <b class="k">Clear added faults</b>
removes them again.</p>

<h3>Opening a signal in a session that is already running</h3>
<p>Once the viewer is up you do not have to relaunch it to look at something
else. <b>Right-click</b> a signal and choose <b class="k">Open signal in
Tessent Visualizer</b>; it appears in the running session. This works from five
places:</p>
<ul>
  <li>the <b>Triage &amp; Fix Plan</b> &rarr; <i>Where the loss is</i> tree, on
      a fault sample;</li>
  <li>the <b>Categories</b> table, which offers the tie drivers and constrained
      signals identified as blocking that category;</li>
  <li>the <b>Fix Plan</b>, on a proposal's hotspot path;</li>
  <li>the <b>Coverage Loss Table</b>, on any fault row;</li>
  <li>the <b>Agent Smith</b> tab's <b>Agent Response</b> and <b>Follow-up
      Chat</b> text, on any hierarchy path the agent mentions. A path the
      analysed design does not contain is <b>greyed out</b> (the agent may have
      shortened or invented it); <b class="k">Copy path</b> stays available.
      Right-click on prose lists every path in that paragraph.</li>
</ul>
<p>On a <i>cluster prefix</i> the entry is deliberately <b>greyed out</b>. A
prefix is a string the triage computed to show where faults concentrate &mdash;
it is not an object in the design, so the tool could not resolve it.</p>
<p>The status line beside <b class="k">Launch Visualizer</b> shows whether a
live session is available. If there is none, the action does not fail silently:
it tells you so and prints the exact command, so you can paste it yourself.
The tool's own reply is shown verbatim &mdash; for instance, asking for a
schematic before the design has been flattened reports exactly that.</p>

<h3>How the live connection works, and what it is allowed to do</h3>
<p>The generated dofile opens a small listener inside the tool session, and
this application talks to it. It is deliberately narrow:</p>
<ul>
  <li>it listens on <code>127.0.0.1</code> only, on a port the operating system
      picks, and hangs up on anything that is not a local connection;</li>
  <li>every request carries a token generated per session and kept in a
      private folder;</li>
  <li><b>no command text is ever sent.</b> The request is a verb, one object and
      option pairs, and the tool side rebuilds the command so that a bracket or
      a <code>$</code> in an object name stays data and can never become code;</li>
  <li>the verb must appear in the profile's <code>control.allowed_commands</code>
      list, which the shipped profiles limit to viewing commands. Widening it
      is an edit to the profile, not something this application can decide.</li>
</ul>
<p>A profile can set <code>control.enabled</code> to <code>false</code> to turn
the channel off entirely; the launch then works exactly as before, and the
signal action reports that the profile disables it.</p>

<h3>Letting Agent Smith run commands in the session</h3>
<p>With the Copilot CLI backend in <b class="k">Deep investigation</b> mode, the agent
can ask to run a Tcl script in the running session &mdash; to check something
the offline analysis cannot see, or because you asked it to. This needs the
profile to set <code>control.allow_agent_eval</code> to <code>true</code>
(the shipped profile does) and a session launched from this tab.</p>
<ul>
  <li>Every script appears in a purple <b>The agent wants to run this in
      Tessent</b> box under the chat, with the agent's reason. Nothing reaches
      the tool until you press <b class="k">Approve &amp; Run</b>; you can
      edit the script first, or <b class="k">Reject</b> it.</li>
  <li>The agent never holds the session token &mdash; only this GUI does &mdash;
      so it cannot bypass the approval.</li>
  <li>The result and the transcript the tool printed (cut out of the tool log
      between markers) go back to the agent and are shown in the chat.</li>
  <li><b class="k">Stop</b> rejects anything still waiting. A request nobody
      answers within 10 minutes is withdrawn and does not run.</li>
  <li><b class="k">Allow all Tessent commands</b> (in the chat row) skips the
      approval: every script the agent sends runs at once and is still logged
      in the chat. It is off at start-up; untick it to approve one by one
      again.</li>
</ul>

<h3>What it refuses to do</h3>
<ul>
  <li>Every path, project name and licence string is checked before it reaches
      a generated script. Anything that could escape its quoting is rejected
      with a message naming the offending character.</li>
  <li>The launch is refused, with the list of what is still missing, rather
      than started with a half-filled form.</li>
  <li>If <code>$DISPLAY</code> is not set you are told <i>before</i> the
      launch. The viewer is an X client, so otherwise the failure only appears
      minutes later, after the design has finished loading.</li>
</ul>

<h3>Where the evidence goes</h3>
<p>The generated scripts and the tool's log are written to a private scratch
folder; <b class="k">Open script folder</b> opens it. The <b>Tool log</b> pane
follows that log while the session runs, so a failure inside the tool is
readable here without hunting for the terminal window. If the project setup
itself fails, the terminal window stays open holding the error rather than
closing instantly.</p>
<p>Once configured, the launch details travel with the report: they are saved
in the session file, printed in the Markdown and HTML reports under
<i>Reproduce in Tessent Visualizer</i>, and offered to Agent Smith through the
<code>visualizer_commands</code> tool.</p>

<h2>8. Compare Runs &mdash; why coverage moved between two runs</h2>
<p>The <b>Compare Runs</b> tab (<code>Ctrl+6</code>) compares two ATPG runs:
<b>A</b>, the baseline, and <b>B</b>, the new run. Each can have its own
netlist, fault list and constraints. It answers <i>why did coverage drop (or
rise)?</i>, <i>what is the key difference between the two runs?</i> and
<i>what do I do to close the gap?</i></p>

<h3>How to run it</h3>
<p>Four numbered steps on the tab. You do <b>not</b> need to run Agent Smith
first. If an analysis is open, it is already filled in as run B and run A is
set to a saved report &mdash; usually you only pick A's report and click
twice.</p>
<ol>
  <li class="step"><b>1 &middot; Run A &mdash; Baseline (before)</b>: choose
      where the earlier run comes from:
      <ul>
        <li><b>Analyze files</b> &mdash; its netlist, fault list and
            (optional) constraint file. Choosing the netlist fills in the
            fault list and constraints found in the same run folder, with a
            note under each; change them if they are not that run's
            files.</li>
        <li><b>Saved report</b> &mdash; a <code>.json</code> written by
            <b>Save Report</b>. A saved report stores only its coverage-loss
            faults, so a fault it detected shows as &ldquo;not loss&rdquo;
            without a class.</li>
        <li><b>Current analysis</b> &mdash; the analysis open in the main
            window.</li>
      </ul>
      Give it a short <b>Name</b> if you like (filled in from the folder
      otherwise).</li>
  <li class="step"><b>2 &middot; Run B &mdash; New (after)</b>: the same for
      the new run. <b>&#8644;</b> swaps A and B.</li>
  <li class="step"><b>3 &middot; &#9654; Compare</b>. Runs given as files are
      analysed first (Cancel stops it); then the faults are matched and every
      difference is attributed. The Overview shows the result and a
      <b>What next?</b> list. The inputs are remembered for next time.</li>
  <li class="step"><b>4 &middot; Ask Agent Smith</b> (also in What
      next?). Run B opens in the main tabs and Agent Smith starts by
      itself, with the model and mode chosen on its tab. A yellow banner
      shows it is explaining the comparison; its answer gives the key
      differences, why coverage changed and the steps to close the gap. Ask
      follow-up questions in its chat. <b>&larr; Back to Compare Runs</b>
      returns here; <b>Stop comparing</b> makes it a normal single-run agent
      again. If the agent is not set up yet (Copilot CLI or sign-in
      missing), you are told what is missing instead. With no Tessent
      Visualizer session open you are offered to open one first, as with
      <b>Run Agent Smith</b>. Comparing a stuck-at run with an at-speed run
      is flagged as not comparable and asks before the agent starts.</li>
</ol>
<p><b>Export</b> (button, or What next?) writes the comparison as an HTML or
Markdown report, including the agent's explanation once it has run.
<b>More &#9662; &rarr; Compare with a previous report&hellip;</b> is a
shortcut: it asks for a saved report, puts it in A, puts the current analysis
in B and compares at once.</p>

<h3>How faults are matched &mdash; renamed hierarchy</h3>
<p>The same fault is recognised in both runs by its path and stuck-at value.
If B's netlist renamed or wrapped part of the hierarchy (for example
<code>top/core</code> became <code>top/core_wrap/core</code>), the same fault
has a different path and would look removed from A and new in B. The tool
detects such prefix renames and maps A's paths onto B's; a path is renamed
only when the renamed path really exists in B. When a rename is used, a
<b>Hierarchy matching</b> box appears after Compare saying which; otherwise
it stays hidden (open it from <b>What next? &rarr; Hierarchy matching
options</b>). To change them, untick
<b>Detect renamed / wrapped hierarchy automatically</b> to match exact paths only, or open
<b>Edit renames</b>: untick a rename, edit its prefixes, add your own, and
press <b>Re-compare with these renames</b> (the runs are not analysed
again).</p>

<h3>The results</h3>
<ul>
  <li><b>Overview</b> &mdash; test coverage, fault coverage and ATPG
      effectiveness for A, B and the change; the coverage roles; and the
      faults that moved, <i>by cause</i>: how many became coverage loss and
      how many stopped being loss for each reason. Warnings say when the two
      runs are not directly comparable (different fault model or collapsing,
      very different fault-list sizes, a saved-report side, waived
      faults).</li>
  <li><b>Categories</b> &mdash; each fault class / subclass with its count in
      A and B and the main cause of what moved in and out.</li>
  <li><b>Fault moves</b> &mdash; every fault whose status or class changed,
      filterable by change, cause, path or category. Right-click a row to copy
      the path or open it in the Tessent Visualizer.</li>
  <li><b>Constraints</b> &mdash; directives added, removed or changed between
      the two constraint files, and how many moved faults each reaches.</li>
  <li><b>Netlist</b> &mdash; cell, flop, scan, non-scan and tie-cell totals,
      modules added or removed, and the instance paths whose content
      changed.</li>
  <li><b>Hotspots</b> &mdash; the hierarchy areas whose coverage loss changed
      the most.</li>
  <li><b>Gap plan</b> &mdash; for each reason faults became loss in B, what to
      do, the fixes that apply with their commands, and example faults. Below
      it, <b>Did A's fixes work?</b> measures each fix A's plan proposed; tick
      the ones you applied and save them to the fix history.</li>
</ul>

<a name="compare_tessent"></a><h3>A Tessent session for each run</h3>
<p>The <b>Tessent Visualizer for each run</b> row opens the real tool on run A,
run B, or both, so you can look at both designs and Agent Smith can run the
same command in each to see where coverage was lost or gained.</p>
<ul>
  <li>With no session open, both runs are offered, and <b>Open both&hellip;</b>
      asks whether to start them <i>one after another</i> (the second starts
      once the first has loaded &mdash; recommended, it halves the peak load)
      or <i>both now</i>.</li>
  <li>The <b>main</b> session belongs to the run you analysed (or, with two
      loaded runs, run A). When it is already open, only the other run is
      offered.</li>
  <li>The <b>Tessent Visualizer</b> tab gets a <b>Session</b> selector: each
      run keeps its own form, status and log. Right-click <i>Open signal in
      Tessent Visualizer</i> goes to the session of the run in the main
      tabs.</li>
  <li>The agent sees one session per run: <code>tessent_run</code> with
      <code>run='A'</code>/<code>'B'</code>, <code>tessent_run_both</code>, and
      <code>tessent_collect_evidence</code> with <code>run='A'</code>, which
      samples A's own fault list. Run A's measurements stay with the
      comparison; they never change run B's report or fix plan.</li>
</ul>

<h3>How a moved fault gets its cause</h3>
<p>The first matching reason, in this order:</p>
<table>
<tr><th>Cause</th><th>Meaning</th></tr>
<tr><td>Fault list scope</td><td>The fault exists in only one run's fault
    list: new or removed logic, or a different fault model or
    collapsing.</td></tr>
<tr><td>Constraint change</td><td>A constraint added, removed or changed in B
    reaches the fault.</td></tr>
<tr><td>Not found in the netlist</td><td>The fault could not be mapped, so no
    structural reason can be given.</td></tr>
<tr><td>Constant driver</td><td>A tie cell or tied net drives the
    site.</td></tr>
<tr><td>Scan</td><td>A non-scan or unstitched flop next to the
    site.</td></tr>
<tr><td>ATPG effort</td><td>An aborted class (<code>.AAB</code> /
    <code>.EAB</code>); a changed abort limit is named when there is
    one.</td></tr>
<tr><td>Netlist change in the region</td><td>The netlist changed in the
    hierarchy around the fault.</td></tr>
<tr><td>No input difference found</td><td>Neither the constraints nor the
    netlist summary differ around the fault: the difference is in how ATPG was
    run. The tool says so rather than guessing.</td></tr>
</table>
<p>Like the rest of the tool, the comparison only counts faults that already
moved; it never predicts what a fix will recover &mdash; re-run ATPG and
compare again.</p>

</body></html>
"""

_EVERYDAY_HELP = """
<h2>Everyday helpers &mdash; appearance, keyboard and shortcuts</h2>
<p>Everything in this section is optional; it exists so the tool is quick to
learn the first time and quick to drive every day after that.</p>

<a name="checklist"></a><h3>Getting Started checklist</h3>
<p>Until you have done each step once, the top of the <b>Summary</b> tab shows a
five-step checklist: <i>pick the inputs &rarr; Analyze &rarr; review Triage
&amp; Fix Plan &rarr; ask Agent Smith &rarr; open the design in Tessent
Visualizer</i>. Each step ticks itself when you do it, and its button takes you
straight there. After your first analysis the steps fold to a single progress
line so the summary gets the screen; <b>Show steps</b> opens them again.
<b>Hide checklist</b> removes it; <b>Help &rarr; Getting Started
Checklist</b> brings it back. Progress is remembered between sessions.</p>

<a name="dragdrop"></a><h3>Drag and drop</h3>
<p>Drop files from a file manager anywhere on the window. Each file is
recognised by its <i>content</i>: a Verilog netlist fills <b>Netlist</b>, a
Tessent fault list fills <b>Fault list</b>, a <code>.do</code> /
<code>.tcl</code> dofile fills <b>Constraints</b>, an ATPG run folder is
opened (all three boxes and the Tessent Visualizer tab), any other folder
fills <b>Output dir</b>, and a report saved with <b>Save Report</b> is loaded
directly. A
notice in the corner says where every file went, and names any file it could
not recognise.</p>

<a name="palette"></a><h3>Command palette</h3>
<p><code>Ctrl+Shift+P</code> (or <b>Edit &rarr; Command Palette</b>) opens a
search box over every menu command, every tab and every recent analysis.
Type a few letters of what you want &mdash; <i>exp csv</i>, <i>dark</i>,
<i>triage</i> &mdash; and press <b>Enter</b>. Start with <code>@</code> to
search the fault paths of the current report instead: <i>@u_tdr</i> jumps to
that row of the Coverage Loss Table.</p>

<a name="find"></a><h3>Find</h3>
<p><code>Ctrl+F</code> does the natural thing for the tab you are on: on the
<b>Coverage Loss Table</b> it puts the cursor in the filter box; on the
<b>Summary</b>, the <b>Triage</b> Categories / Fix Plan details and the
<b>Agent Smith</b> answer it opens a find bar above the tabs (<b>Enter</b> next
match, <b>Shift+Enter</b> previous, <b>Esc</b> close).</p>

<a name="undo"></a><h3>Undo a waiver</h3>
<p>Every waiver &mdash; <b>Edit report</b>, or <i>Exclude this fault</i> from
the table's right-click menu &mdash; can be taken back with
<code>Ctrl+Z</code> (<b>Edit &rarr; Undo Last Waiver</b>), or with the
<b>Undo</b> button on the notice that appears. The last 20 are kept until the
next Analyze or Load Report.</p>

<a name="status"></a><h3>Status bar and notices</h3>
<p>When the application starts and a GitHub token is already available
(saved on the Authentication tab, or in <code>COPILOT_GITHUB_TOKEN</code> /
<code>GH_TOKEN</code> / <code>GITHUB_TOKEN</code>), the Copilot sign-in is
checked in the background, so Agent Smith is ready to run without pressing
<b>Check authentication</b>. The agent item in the status bar shows the
result; if the check fails, a notice says so and its <b>Fix sign-in</b>
button opens the Authentication tab.</p>
<p>The right end of the status bar always shows the loaded design with its
coverage-loss count and test coverage, whether Agent Smith is ready to run,
and whether a Tessent Visualizer session is live. Click any of them to go to
that tab. Short confirmations (files assigned, waiver applied, report loaded)
appear as a notice in the bottom-right corner that fades on its own; only
real errors still open a dialog. When a long analysis finishes while you are
in another window, the task-bar entry flashes.</p>

<a name="appearance"></a><h3>Light and Dark theme, text size</h3>
<p><b>View &rarr; Theme</b> chooses <b>Light</b> or <b>Dark</b> (modelled on
VS&nbsp;Code's Dark+); <code>Ctrl+K, Ctrl+T</code> and the &#9790;/&#9728;
button in the status bar switch between them. Every view follows the theme,
including the Summary report, this guide and the agent's answers.
<b>Exported and browser reports always stay light</b>, so a file you share
looks the same for everyone. <code>Ctrl+=</code> / <code>Ctrl+-</code> make
the text larger or smaller and <code>Ctrl+0</code> resets it. Both choices are
remembered per user.</p>

<a name="preferences"></a><h3>Preferences</h3>
<p><b>Edit &rarr; Preferences&hellip;</b> (<code>Ctrl+,</code>) collects the
per-user choices in one dialog: theme, text size, auto-save of the report,
the advanced tabs, the Getting Started checklist and whether the guided tour
runs again after the next analysis. They are stored in
<code>~/.atpg_debug_agent/settings.json</code>.</p>

<a name="install"></a><h3>Installing on another machine</h3>
<p>A colleague, or you on another host, needs a personal copy: the tool,
its Python packages and the GitHub Copilot CLI all live inside one folder.</p>
<p><b>Single-prompt installation.</b> Open the folder that should hold the
tool in VS&nbsp;Code, open a chat in agent mode and paste this. The assistant
clones the repository, follows its README and opens this GUI:</p>
<pre>Take this github repo: https://github.com/talzilbe/ATPG_Coverage_Debug_Agent

Clone it to the current directory.
Go over the README file in the repo and install all the "Agent Smith" requirements and addons.
Make sure the CLI is installed and the paths in the GUI are filled with the local installation.
Once you are done - open the GUI and make sure it stays open even if i close the vs-code or chat session</pre>
<p><b>By hand.</b> The same steps, in bash or tcsh:</p>
<pre>git clone https://github.com/talzilbe/ATPG_Coverage_Debug_Agent.git
cd ATPG_Coverage_Debug_Agent
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p tools/copilot-cli
curl -fsSL https://github.com/github/copilot-cli/releases/latest/download/copilot-linux-x64.tar.gz | tar -xz -C tools/copilot-cli
.venv/bin/python -m atpg_coverage_debug_agent</pre>
<p>To keep the GUI open after VS&nbsp;Code or the terminal is closed, start it
detached instead (tcsh first, then bash):</p>
<pre>( setsid nohup .venv/bin/python -m atpg_coverage_debug_agent &lt; /dev/null &gt;&amp; /tmp/agent_smith_gui.log &amp; )
setsid nohup .venv/bin/python -m atpg_coverage_debug_agent &lt; /dev/null &gt; /tmp/agent_smith_gui.log 2&gt;&amp;1 &amp;</pre>
<p>Either way, the <b>Copilot CLI</b> and <b>CLI home</b> boxes on the Agent
Smith tab are already filled in when the GUI opens: a <code>copilot</code>
installed under <code>tools/copilot-cli/</code> of the copy you run is found
by itself. What is left is one first-time sign-in. With the default free
Cth.ai model it is the <b class="k">Log in&hellip;</b> button on the readiness
line (see <b>6. Agent Smith, Free Cth.ai models</b>); those models need
nothing installed, because the app runs the site's own Cth.ai
<code>copilot</code> command, not the one under
<code>tools/copilot-cli/</code>. With a GitHub Copilot model it is the GitHub
sign-in &mdash; see <b>6. Agent Smith, Step&nbsp;2</b>.</p>

<a name="updates"></a><h3>Updates &mdash; getting the newest version</h3>
<p>The app checks GitHub for a newer version when it starts and every 30
minutes while it is open; the version you are running is in the window title.
When there is one, a notice appears in the corner, a blue banner above the
tabs says which version is available with an <b>Update and restart</b>
button right on it, and a <b>&#11014; Update</b>
button sits in the status bar until you act. <b>Later</b> on the banner hides
it for this session only (the status-bar button stays). Click any of them to
see <i>what's new</i> and choose:</p>
<ul>
<li><b>Update and restart</b> &mdash; saves your work first, then downloads
the new version (and any new
Python packages it needs), checks that it starts, then opens it on your work.
Your reports and partitions, the partitions still queued, edits and waivers,
the agent's diagnosis and
chat, a question typed but not sent, the compared runs, the open tab, your
sign-in (the GitHub token or the API key) and the
connection to a running Tessent Visualizer session
are carried over; this window closes once the new one has loaded them. If
anything fails, this window keeps running and nothing is lost; if the work
cannot be saved, nothing is downloaded.</li>
<li><b>Restart now</b> &mdash; shown when the newer version is already on disk
(for example someone updated a shared copy while your window was open).</li>
<li><b>Later</b> keeps the status-bar button; <b>Skip this version</b> hides
it until the next version is published.</li>
</ul>
<p>The app never overwrites your own changes: if the copy you run has local
edits, local commits, is on another branch, or belongs to another user, it
tells you why and gives you the exact command to run (or to send to the
owner). <b>Help &rarr; Check for Updates&hellip;</b> checks on demand.
Set <code>ATPG_UPDATE_CHECK=0</code> to turn the automatic check off.</p>

<a name="help_buttons"></a><h3>Help for the screen you are on</h3>
<p>The round <b>?</b> button at the right end of the tab bar opens this guide at
the section for the current tab; the round <b>?</b> buttons next to
<i>Analyze several partitions</i> and next to <i>Auto-save report</i> do the
same for the input files and the action buttons.</p>

<a name="shortcuts"></a><h3>Keyboard shortcuts &mdash; the complete map</h3>
<p>Every shortcut the application defines. The menus show the same keys next
to each command.</p>
<!--SHORTCUT_TABLE-->

<a name="machine"></a><h3>Machine Check &mdash; is this machine big enough?</h3>
<p>Large partitions need a lot of memory: peak use is roughly ten times the
uncompressed fault list plus netlist (a 4-million-fault partition takes about
12 GB), and a Tessent session on a large design can need 16 GB or more. On a
small machine the app and the agent can fail in unexpected ways.</p>
<ul>
  <li>The <b>Machine</b> chip in the status bar shows the memory available
      now; click it (or <b>Help &rarr; Machine Check&hellip;</b>) for the
      host, its memory, any memory cap, and roughly what fits.</li>
  <li>At start-up a host with less than 32 GB (or a cap below that) gets
      one notice; tick <b>Don't warn me again on this host</b> to silence
      it.</li>
  <li>Before <b>Analyze</b> or a comparison that analyses files, the app
      estimates the memory needed and asks first when it will not fit.
      Before a local Tessent launch it offers <i>heavy mode</i> instead.</li>
  <li>While you work, a notice appears when less than 10% of memory is
      left, and an analysis that runs out of memory says so plainly.</li>
</ul>

<a name="reopen"></a><h3>Reopen on a heavier machine</h3>
<p><b>Help &rarr; Reopen on a Heavier Machine&hellip;</b> (also in the Machine
Check and in the memory warnings) moves the app to a bigger machine with
everything you loaded: the reports and partitions, the comparison of both
runs, the agent conversation and each Tessent session's launch form.</p>
<ul>
  <li><b>Netbatch</b>: pick the memory (preselected from the estimate) and
      cores; the old window shows the job's queue status and closes once
      the new window has loaded your work. Cancel removes the job.</li>
  <li><b>A host I name</b>: needs password-less ssh; <b>Check host</b> shows
      its memory first.</li>
  <li>The work is saved in the run's workarea or the agent's folder (never
      your quota-limited home folder); both machines must see it. Your
      GitHub token travels in a private file readable only by you, deleted
      as soon as the new window has read it.</li>
  <li>The new window opens on your display, so start the app from a VNC or
      desktop session (an ssh-forwarded <code>localhost</code> display
      cannot be reached from another machine).</li>
  <li>Tessent sessions stay open on the old machine but only answer the
      machine that launched them: relaunch them from the Tessent Visualizer
      tab, whose forms are already filled in.</li>
</ul>
"""

#: User Guide section anchors, inserted before these headings.
_HELP_ANCHORS = [
    ("<h2>Finding your way around", "findyourway"),
    ("<h2>1. Input files", "inputs"),
    ("<h2>2. Action buttons", "actions"),
    ("<h3>Summary</h3>", "summary"),
    ("<h3>Triage &amp; Fix Plan</h3>", "triage"),
    ("<h3>Coverage Loss Table</h3>", "table"),
    ("<h3>Logs / Warnings</h3>", "logs"),
    ("<h3>Skills</h3>", "skills"),
    ("<h2>4. Edit Report", "edit"),
    ("<h2>6. Agent Smith", "agent"),
    ("<h2>7. Tessent Visualizer", "visualizer"),
    ("<h2>8. Compare Runs", "compare"),
]


def _build_help_html(base: str) -> str:
    for heading, name in _HELP_ANCHORS:
        base = base.replace(heading, f'<a name="{name}"></a>{heading}', 1)
    extra = _EVERYDAY_HELP.replace("<!--SHORTCUT_TABLE-->",
                                   shortcuts.help_table_html())
    marker = '<a name="inputs"></a>'
    return base.replace(marker, '<a name="everyday"></a>' + extra + marker, 1)


HELP_HTML = _build_help_html(_HELP_HTML)
