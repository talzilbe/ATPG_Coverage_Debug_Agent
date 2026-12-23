# Agent Smith — ATPG Coverage Debug Agent

A local Python application that helps a hardware/DFT engineer understand **where
ATPG test coverage is lost** and **why**, starting from three artefacts:

1. a **hierarchical gate-level Verilog netlist**,
2. a **Tessent-style ATPG fault list**, and
3. a **constraint file**.

It correlates undetected faults back to netlist objects, ranks the categories
worth debugging, names what is blocking them, and proposes concrete fixes with
runnable commands &mdash; surfaced through a **GUI**, a **CLI**,
**Markdown/CSV/HTML reports**, and **Agent Smith**, an AI agent that investigates through the
same deterministic tools.

> **Important:** This is a *structural* analyzer, not a logic simulator or a
> full Verilog compiler. Every conclusion is conservative and carries a
> **confidence level** and **evidence**. It never predicts a coverage gain:
> only re-running ATPG can establish that. Verify diagnoses before acting on
> them.

---

## Features

**Triage and fixes**

- **Fault-subclass taxonomy** &mdash; dotted Tessent classes (`AU.PC`, `AU.TC`,
  `AU.SEQ`, `AU.BB`, `AU.UDN`, `AU.CC`, `UC/UO.AAB`, `UC/UO.EAB`) are the ATPG
  tool's own root-cause labels, so they drive the analysis instead of
  structural guesswork.
- **Derived coverage statistics** &mdash; per-class and per-subclass counts,
  percentages and stuck-at split, computed from the fault list.
- **Hierarchy clustering** with automatic depth selection, to show *where* the
  loss concentrates (a pointer, never a root cause).
- **Scored verdicts** &mdash; concentration, symmetry, stuck-at asymmetry and
  depth produce a reproducible `true` / `partial` / `false` actionability call
  with an explicit confidence level.
- **Blocking-source attribution** &mdash; traces fan-in cones to name the tie
  cell, test data register, unscanned flop or constrained pin responsible.
- **Structural site profiling** &mdash; estimates why aborted faults were hard
  to test: low controllability, hard observability gap, observability
  bottleneck, reconvergent complexity or sequential depth explosion. A fan-out
  cone too large to walk within the search bound is reported as such rather
  than being given a verdict its partial measurements cannot support.
- **Fix catalogue** &mdash; ranked, evidence-backed proposals with
  preconditions, caveats and copyable Tessent commands. The tool never runs
  them.
- **Honesty guardrails** &mdash; every emitted hierarchy path must trace back
  to an input file, and no coverage gain is ever predicted without a measured
  re-run.
- **Per-category fault dumps** &mdash; each category selected for
  investigation gets its own CSV and JSON holding *every* fault in it, so a
  bucket can be debugged, loaded into pandas, or read by Agent Smith without
  re-deriving which faults belong to it.
- **Stuck-at and at-speed (transition) runs** &mdash; the fault model is read
  from the fault list header, the run's dofiles or the file names (or picked
  in the GUI / with `--fault-model`). At-speed reports use slow-to-rise /
  slow-to-fall, list the run's at-speed settings and propose at-speed fixes;
  stuck-at results are unchanged.

**Core analysis**

- Structural parser for the common gate-level Verilog subset (modules,
  instances, cell types, pin/net connectivity, driver/load relationships).
- Flexible Tessent fault-list parser: the MTFI structured format and several
  flat layouts, preserving dotted subclasses and stuck-at values.
- Keyword-driven constraint parser (force / constant / disable / block /
  constrain / clock / reset / test-enable, plus Tessent
  `add_input_constraints ... C0|C1|CX`).
- Connectivity model with immediate fan-in/fan-out and bounded cone tracing
  (uses `networkx` when available, with a pure-Python fallback).
- Tiered fault-to-netlist **mapper** with `high` / `medium` / `low` /
  `unresolved` confidence and candidate lists (no hidden ambiguity).
- Conservative **root-cause engine** that separates *observed facts* from
  *inferred conclusions* and attaches evidence to every diagnosis.

**Interfaces**

- PySide6 GUI: file pickers, non-blocking analysis, a **Triage &amp; Fix Plan**
  tab, sortable/filterable fault table, per-fault details, multi-partition
  queueing, report waivers, and save/load/compare of sessions.
- CLI with console triage and fix plan, plus Markdown / CSV / HTML export.
- **Agent Smith**, an AI agent that investigates through deterministic tools, over a
  local MCP server or an OpenAI-compatible endpoint.
- One-click **Tessent Visualizer launch**: opens the vendor viewer on the same
  design, so a structural conclusion can be confirmed in the tool that owns
  the authoritative answer.

### Opening the design in Tessent Visualizer

Everything this tool concludes is structural. The **Tessent Visualizer** tab
builds the whole chain &mdash; project setup, licence environment, tool shell,
`read_icl` / `read_flat_model` / `read_faults`, `open_visualizer` &mdash; and
runs it in its own terminal. The session is detached, so it outlives the
application and the tool prompt stays usable after the viewer appears.

Projects are **data**: one JSON file per project in `profiles/`, so adding a
project needs no code change. Two complete profiles are shipped,
`profiles/ttlc.json` (TTLC) and `profiles/hml.json` (HML): project setup,
licence servers, `tessent -shell` path and the commands that reload a run.
You normally do not choose between them: give the tab an ATPG run directory
at any level (workarea, run folder or ATPG mode folder) and it reads the
setup command the workarea recorded for itself (`sd.reopen`), selects the
profile of that project, and takes the project, config and setup version from
the record. The HML session reloads a closed SAGE run &mdash; tool database,
ICL, PDL, flat model of the chosen ATPG phase and the fault list &mdash; with
the patterns and the team's debug procedures as two options that are off by
default. Point
`$ATPG_TOOL_PROFILES` at your own directory, or use **Load profile&hellip;** in
the tab to import a JSON file into `~/.atpg_debug_agent/profiles`. See
[profiles/README.md](profiles/README.md) for the schema.

The launch form itself &mdash; project, config, workarea, licence server and
every design path &mdash; can be written to a JSON file with **Save
as&hellip;** (you choose the location) and brought back with **Load&hellip;**,
so a setup can be kept beside a run directory or handed to a colleague.

The exact dofile is shown before it runs and can be edited; **Copy commands**
puts the whole chain on the clipboard for hosts where the launch is not
available. Right-click any row in the Coverage Loss Table &rarr; *Inspect in
Tessent Visualizer* to open the session already looking at that fault.

### Opening a signal in a session that is already running

The generated dofile also opens a small control channel inside the tool, so a
signal can be sent to a session that is **already open** &mdash; no relaunch.
Right-click a signal and choose *Open signal in Tessent Visualizer*, from the
*Where the loss is* tree, the blocking signals of a category, a fix proposal's
hotspot, or the Coverage Loss Table.

On a *cluster prefix* the entry is greyed out on purpose: a prefix is a string
the triage computed to show where faults concentrate, not an object the tool
can resolve.

The channel is deliberately narrow. It listens on loopback only, on an
OS-assigned port; every request carries a per-session token; **no command text
is transmitted** &mdash; a verb, one object and option pairs are sent
separately and the command is rebuilt inside the tool, so a bracket or `$` in
an object name stays data; and the verb must appear in the profile's
`control.allowed_commands`, which the shipped profile limits to viewing
commands. Set `control.enabled` to `false` to switch it off entirely.

From the CLI, `--list-vis-profiles` lists the profiles and
`--emit-visualizer-script DIR` writes the launch scripts and prints the chain
without running anything.
- `pytest` suite (250+ tests) and synthetic sample inputs.

---

## Root-cause categories

Assigned by the structural engine when the fault list carries no subtype, and
used to corroborate it when one is present:

- `constraint_induced_controllability_loss`
- `constraint_induced_observability_loss`
- `scan_to_non_scan_boundary` — only ever from a **sequential** neighbour
- `non_scan_blocks_propagation` — likewise
- `scan_capable_but_not_chain_connected` — the cell has a scan-data input and
  a shift-enable but its scan-in/scan-out is dangling; re-stitch it, do not
  add a wrapper
- `tied_or_constant_hardware`
- `clock_reset_or_test_enable_blocking`
- `structural_masking_or_reconvergence`
- `unresolved_connectivity`
- `other_structural_cause`

---

## Coverage metrics

The analyzer assigns every fault class a **coverage role**, and the role — never
the class label — drives the numbers:

| Role | Meaning | Default classes | Effect |
| --- | --- | --- | --- |
| `DT` | detected | `DS`, `DI.*` | numerator, full credit |
| `PD` | possibly detected | `PT`, `PU` | numerator, `posdet_credit` (default `0`) |
| `UD` | undetectable | `UU`, `TI`, `BL`, `RE` | removed from the test-coverage denominator |
| `AU` | ATPG untestable | `AU.*` | stays in the denominator |
| `ND` | not detected | `UO.*`, `UC.*` | coverage loss |

```
test_coverage      = (DT + posdet_credit*PD) / (FU - UD)
fault_coverage     = (DT + posdet_credit*PD) / FU
atpg_effectiveness = (DT + PU + UD + AU) / FU
```

`posdet_credit` defaults to **0**, matching the ATPG tool: a possibly-detected
fault earns no test- or fault-coverage credit. ATPG effectiveness follows a
separate rule — it credits `PU` (possibly detected, *untestable*) and **not**
`PT`, because a posdet-untestable fault is as resolved as ATPG can make it.
Both are configurable (`posdet_credit`, `effectiveness_posdet_families`) and
both are printed in the report header.

### Two populations: total and total relevant

A run that performs a **fault disposition** reclassifies a block of faults into
a waiver subclass and excludes it from the relevant coverage column
(`set_relevant_coverage -exclude <subclass>`). The report reproduces both
columns. ATPG effectiveness is reported over the *total* population in both,
since the waived faults were resolved by ATPG — re-basing it would understate
how much of the design ATPG settled. This is configurable via
`effectiveness_basis`.

The disposition step also **rewrites the ATPG-untestable subclass
distribution**, which is what the category ranking and fix plan are built from.
The report therefore names the fault list it parsed and states whether it is
`pre-disposition`, `post-disposition` or `undetermined`. The verdict comes from
the file's *contents* — is the waiver subclass present? — with the phase tag in
the file name only breaking ties. Point `--faults` at a **directory** and the
best candidate is selected by pattern; name a file explicitly and it is always
honoured, with any better-looking sibling reported rather than silently
substituted.

Every percentage is printed next to the counts it came from, and a metric that
is undefined for the population (no faults, or every fault undetectable) is
reported as `n/a` rather than as a fabricated number. After parsing, the
analyzer asserts `DT + PD + UD + AU + ND == records parsed`; a census that does
not reconcile aborts instead of shipping plausible-looking wrong figures.

A class the role map does not describe is **never** merged into a catch-all: it
keeps its verbatim token, is warned about by name with retained sample records,
is excluded from every metric, and past a configurable threshold it fails the
run outright.

---

## Configuration — onboarding a new partition

Everything design-specific lives in one JSON file, so a different design,
hierarchy depth, cell library, Tessent version or fault model is a
configuration change and never a code change. Point `ATPG_ANALYSIS_CONFIG` at
it, or pass `config=` to `run_analysis`.

| Key | Default | What it controls |
| --- | --- | --- |
| `class_roles` | `DS,DI→DT`, `PT,PU→PD`, `UU,TI,BL,RE→UD`, `AU→AU`, `UO,UC→ND` | Fault class → coverage role |
| `posdet_credit` | `0.5` | Credit given to a `PD` fault |
| `unknown_class_threshold_pct` | `0.1` | Unrecognised-class share that fails the run |
| `unknown_class_fatal` | `true` | Whether that threshold raises |
| `unresolved_constraint_threshold_pct` | `10.0` | Unknown-directive share before escalation |
| `unresolved_constraint_fatal` | `false` | Whether that threshold raises |
| `unmapped_object_threshold_pct` | `100.0` | Unmapped-fault-object share before escalation |
| `unmapped_object_fatal` | `false` | Whether that threshold raises |
| `sample_limit` | `20` | Verbatim samples kept per unrecognised token |
| `scan_in_pins` | `si, sd, ti, sin, scan_in, scanin, sdi, test_si, tie` | Scan-data input pin names |
| `scan_out_pins` | `so, to, sout, scan_out, scanout, sdo, test_so, q_so` | Scan-data output pin names |
| `shift_enable_pins` | `se, ssb, sen, scan_en, scan_enable, shift_en, test_se, sh, smc` | Shift-enable pin names |
| `clock_pins` | `clk, ck, clock, cp, gclk, clkin, clkb, ckn, clk_n` | Clock pin names (what makes a cell sequential) |
| `unconnected_net_patterns` | `SYNOPSYS_UNCONNECTED*, *_UNCONNECTED*, *UNCONNECTED*, *_OPEN*, *_DANGLING*` | Dangling-net naming (globs) |
| `tie_high_patterns` | `tiehi, tihi, tieh, thi\b, tie1, logic1, const1` | Tie-high cell naming (regex) |
| `tie_low_patterns` | `tielo, tilo, tiel, tlo\b, tie0, logic0, const0` | Tie-low cell naming (regex) |
| `constraint_directives` | Tessent `add_*` / `set_*` set | Dofile directive → constraint kind |
| `constraint_value_codes` | `C0/C1/CX`, `T0/T1/TX`, `0/1/X` | Constraint value token → logical value |
| `use_constraint_reports` | `true` | Read the constraints Tessent reported it applied, when the run folder holds those reports |
| `replace_defaults` | `false` | Replace the defaults instead of merging into them |

Maps and lists are **merged** into the defaults, so a partition only names what
differs:

```json
{
  "class_roles": { "NC": "UD" },
  "scan_in_pins": ["chain_data_in"],
  "shift_enable_pins": ["shiftctl"],
  "clock_pins": ["clkin"],
  "unconnected_net_patterns": ["nc_house_style_*"],
  "tie_high_patterns": ["mylib_tiehi"]
}
```

Scan-ness, sequential-ness and tie-ness are decided from **pin lists and
connectivity**, never from instance or cell-type names; the vocabularies above
only say what a pin is called. The active configuration is recorded in every
report, so a reader can tell "this library has no scan cells" apart from "we
were never told what this library calls its scan pins".

---

## What the triage produces

Running the shipped demo dataset:

```
Coverage triage (derived from the fault list):
  detected     : 34 (28.81%)
  coverage loss: 84 (71.19%)

  Category      Faults        %   sa0/sa1   Imbalance
  UO.AAB           32   27.12%   16/16   0.00
  AU.TC            27   22.88%    0/27   1.00
  AU.PC            12   10.17%    6/6    0.00
  AU.SEQ           12   10.17%    6/6    0.00
  AU.BB             1    0.85%    1/0    1.00

  What is blocking them (structural estimate, not the tool's own attribution):
    AU.TC        configurable_register (27/27 traced)
          18  uf_tdr_out_inter_reg [test_data_register]
           9  uf_tie_lo [tie_cell tied 0]
    AU.PC        user_configured (12/12 traced)
          12  pi_hold = 1 [constrain]
```

Each conclusion carries its evidence source: `fault_list`, `constraint_file`,
`netlist`, `structural_inference` or `clustering_hint`. The first three are
direct readings of an input file; the last two are this tool's own reasoning
and are labelled as such.

---

## Installation

### Single-prompt installation (VS Code chat)

Paste this into a VS Code chat in agent mode, with the folder you want the
tool in open. The assistant follows
[Install everything inside the clone](#install-everything-inside-the-clone)
below, so nothing has to be typed by hand:

```text
Take this github repo: https://github.com/talzilbe/ATPG_Coverage_Debug_Agent

Clone it to the current directory.
Go over the README file in the repo and install all the "Agent Smith" requirements and addons.
Make sure the CLI is installed and the paths in the GUI are filled with the local installation.
Once you are done - open the GUI and make sure it stays open even if i close the vs-code or chat session
```

When the GUI is open, one first-time step is left. With the default free
Cth.ai model it is the one-time Cth.ai login (see
[Free Cth.ai models: nothing to install](#free-cthai-models-nothing-to-install));
for a GitHub Copilot model it is
[Signing in to GitHub Copilot](#signing-in-to-github-copilot).

### Free Cth.ai models: nothing to install

On a site where Cth.ai is installed, Agent Smith's default model is a free
one, and it needs nothing installed by you. The app runs the site's own Cth.ai
`copilot` command, which brings its own Python and its own Copilot CLI; where
it is installed is site data in `profiles/cthai/free_models.json`. It is not
the `copilot` this README installs under `tools/copilot-cli/`, and it cannot
be downloaded.

- **First time only:** on the **Agent Smith** tab click **Log in…** on the
  readiness line and sign in with your Intel account (the steps are in
  **Help → Agent Smith → Free Cth.ai models**). No GitHub account is involved.
- **Cost:** free-model requests go to the Cth.ai service, never to GitHub
  Copilot, and are sent without your GitHub token, so they use no Copilot
  premium requests. If a free model cannot be reached, the request fails with
  a message; a GitHub Copilot model is never used in its place.
- **Not offered here?** The **Free · Cth.ai** group is shown only when your
  account can read the site's Cth.ai model catalogue. Without it, use a GitHub
  Copilot model (below) or the HTTP backend.

The GitHub Copilot CLI and the GitHub sign-in described below are needed only
for the models under **GitHub Copilot · premium requests**.

### Prerequisites

- **Python 3.11+** (developed and tested on CPython 3.11).
- **pip** and the standard-library **`venv`** module (to create a virtual
  environment).
- **PySide6** (installed from `requirements.txt`) — required for the GUI.
- Optional: **networkx** (faster connectivity graph) and **pandas**
  (CSV/table convenience). Both degrade gracefully if absent.
- Optional, **only** for Agent Smith's *GitHub Copilot* models:
  **Node.js 18+ / npm** (or a prebuilt `copilot` binary). See
  [Installing the GitHub Copilot CLI](#installing-the-github-copilot-cli-for-agent-smith).
  The free Cth.ai models need neither.
- **Memory:** peak use is about ten times the uncompressed fault list plus
  netlist (measured: 0.9 M faults ≈ 3.4 GB, 4.1 M ≈ 12.8 GB, 6.1 M at-speed
  ≈ 16.5 GB). Use a machine with **32 GB or more** for real partitions; a
  local Tessent session on a large design needs 16 GB or more on top. The GUI
  warns on smaller machines and can reopen itself on a heavier one (see
  [Machine check](#machine-check-and-reopening-on-a-heavier-machine)).

### Set up the Python environment

From the project root (the folder containing `requirements.txt`):

**Linux / macOS (bash/zsh):**
```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Linux (tcsh / csh):**
```tcsh
python3.11 -m venv .venv
source .venv/bin/activate.csh
pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`requirements.txt` installs:

| Package | Version | Purpose |
| --- | --- | --- |
| `PySide6` | `>=6.5` | GUI framework (**required for the GUI**) |
| `networkx` | `>=3.0` | Optional — faster connectivity graph |
| `pandas` | `>=2.0` | Optional — CSV/table generation (stdlib fallback exists) |
| `pytest` | `>=7.0` | Running the test suite |

The CLI and the analysis engine work without `networkx`/`pandas`; only the GUI
strictly needs `PySide6`.

### Install everything inside the clone

The whole tool, including the GitHub Copilot CLI that Agent Smith uses, fits
inside the clone. These commands work in bash and in tcsh:

```sh
git clone https://github.com/talzilbe/ATPG_Coverage_Debug_Agent.git
cd ATPG_Coverage_Debug_Agent

# Python environment and packages
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt

# GitHub Copilot CLI, inside the clone (tools/ is git-ignored); Linux x64
mkdir -p tools/copilot-cli
curl -fsSL https://github.com/github/copilot-cli/releases/latest/download/copilot-linux-x64.tar.gz | tar -xz -C tools/copilot-cli
tools/copilot-cli/copilot --version

# Open the GUI
.venv/bin/python -m atpg_coverage_debug_agent
```

To keep the GUI open after VS Code, the chat session or the terminal is
closed, start it detached from the terminal instead:

```sh
# tcsh
( setsid nohup .venv/bin/python -m atpg_coverage_debug_agent < /dev/null >& /tmp/agent_smith_gui.log & )
# bash
setsid nohup .venv/bin/python -m atpg_coverage_debug_agent < /dev/null > /tmp/agent_smith_gui.log 2>&1 &
```

- On another platform, GitHub's install script does the same with
  `curl -fsSL https://gh.io/copilot-install | env PREFIX="$PWD/tools/copilot-cli" bash`
  (it asks whether to add the folder to your `PATH`; answer `N`), and
  `npm install --prefix tools/copilot-cli @github/copilot` works where npm is
  available.
- **The GUI fills in both paths by itself.** On the Agent Smith tab,
  **Copilot CLI** shows the `copilot` found under `tools/copilot-cli/`
  (`copilot`, `bin/copilot` or `node_modules/.bin/copilot`) and **CLI home**
  shows `copilot-home/` in the clone, or `$COPILOT_HOME` when that is set.
  Nothing has to be typed or browsed for.
- A CLI path saved by an earlier installation (in
  `~/.atpg_debug_agent/settings.json`) is kept only while that file still
  exists; otherwise the copy in this clone is used.
- The last step left is the one-time sign-in: the Cth.ai login for the free
  models
  ([Free Cth.ai models: nothing to install](#free-cthai-models-nothing-to-install)),
  or [Signing in to GitHub Copilot](#signing-in-to-github-copilot) for the
  GitHub Copilot models.

---

## Running the GUI

```bash
python -m atpg_coverage_debug_agent
```

Then:

1. Click **Open run folder&hellip;** and pick an ATPG run &mdash; its
   workarea, its run folder or one ATPG mode folder. The **netlist**,
   **fault list** and **constraints** boxes and the Tessent Visualizer tab
   are filled in from it (TTLC and HML run layouts are both recognised). Or
   browse to the three files yourself; entering the netlist alone also fills
   the other two from its run folder.
   To see what the tool does, load the `demo_*` files from `sample_data/`.
2. Optionally pick an **output directory**. It is remembered as soon as it is
   set. **Auto-save report** is ticked by default, so Analyze saves the JSON
   report there; with no output directory set, Analyze asks for one first.
3. Click **Analyze**. Analysis runs on a worker thread; progress is shown in the
   status bar. Within seconds the **Summary** tab shows an **executive
   summary** built from the fault list alone — headline coverage numbers, the
   loss categories in plain words with a share bar, where the loss sits in the
   hierarchy and the first actions to take — marked *Preliminary* until the
   netlist stages finish, when it becomes *Final* and gains the mapped and
   actionable counts. **Full technical report** on the same tab switches to
   the complete evidence-level document Agent Smith works from (rendered on
   first use); **Export ▾ → Executive summary (HTML)** writes the one-page
   view for sharing. On very large fault lists the Coverage Loss Table fills
   in the background so the Summary is never held up by it.
4. Work the **Triage &amp; Fix Plan** tab &mdash; *Categories* for what is
   losing coverage and whether it is worth acting on, *Where the loss is* for
   the hierarchy hotspots, and *Fix Plan* for ranked proposals with copyable
   commands.
5. Drill into individual faults in the **Coverage Loss Table**; select a row to
   see full evidence in the details panel.
6. Use **Export Markdown Report** / **Export CSV**, or **Open Report in
   Browser** for the full HTML document.

The in-app **Help** (the round **?** buttons, or `F1`) documents every tab and
explains how each conclusion is reached.

### Comparing two runs

The **Compare Runs** tab (`Ctrl+6`) compares run **A** (baseline) with run
**B** (new); each can be a set of files to analyse (netlist, fault list,
constraints), a saved report, or the analysis open in the main window. It
shows coverage A → B, every fault that became or stopped being coverage loss
with its cause (fault-list scope, constraint change, constant driver, scan,
ATPG effort, netlist change, or "no input difference found"), the constraint
and netlist differences, the hierarchy hotspots that moved and a gap plan.
Renamed or wrapped hierarchy (`top/core` → `top/core_wrap/core`) is detected
and can be switched off or edited. **Ask Agent Smith** starts the agent
on the comparison straight away (no need to run it first; follow-up chat
works as usual, tool `compare_runs`), and **Export** writes it as
HTML or Markdown. The tab walks through four numbered steps; Help section 8
has the full walkthrough.

**A Tessent session for each run.** The *Tessent Visualizer for each run* row
opens the real tool on run A, run B or both (one after another, or both at
once — you choose). The main session belongs to the analysed run (or run A);
when it is open only the other run is offered. The Tessent Visualizer tab gets
a *Session* selector, and Agent Smith can target a run
(`tessent_run` with `run='A'`/`'B'`), run one script in both with a single
approval (`tessent_run_both`), and measure run A with
`tessent_collect_evidence run='A'` — kept with the comparison, never folded
into run B's report.

### Machine check and reopening on a heavier machine

The status bar's **Machine** chip shows the memory available now; click it
(or **Help → Machine Check…**) for details. The GUI warns once at start-up on
a host below 32 GB (per host, can be silenced), estimates the memory an
analysis needs before it starts, warns when memory is nearly exhausted, and
offers heavy mode before a local Tessent launch on a small machine.
`ATPG_MACHINE_CHECK=0` turns the checks off; `ATPG_MACHINE_MIN_GB` changes
the 32 GB threshold.

**Help → Reopen on a Heavier Machine…** saves everything loaded (reports,
partitions and the ones still queued, both compared runs, the agent
conversation and a question typed but not sent, the Tessent launch
forms) to the run's workarea or the clone's `.handoffs/` folder (never the
quota-limited home), then starts the app there through **Netbatch** (memory
class preselected from the estimate; the old window shows the queue status
and closes when the new one has loaded the work) or **ssh** to a host you name
(password-less ssh). The GitHub token and an HTTP API key travel in 0600 files
that the new window deletes on reading. Start the GUI from a VNC/desktop session: an
ssh-forwarded `localhost` display cannot be reached from another machine.
Tessent sessions stay on the old machine; relaunch them from the prefilled
forms.

### Updates

The GUI checks `origin/main` on GitHub at start-up and every 30 minutes. When a
newer version is published, a window still running the old one shows a
banner above the tabs (and a status-bar button) with **Update and restart**
(`git pull --ff-only`, `pip install -r requirements.txt` when it
changed, an import check, then a restart that keeps the open work, including
the GitHub token from the Authentication tab — passed to the new process in
memory, never written into the hand-over files); **What's
new** shows the release notes. A shared
copy the user cannot write to only offers **Restart now** once its owner has
updated it. `ATPG_UPDATE_CHECK=0` disables the check.

**Publishing an update (maintainer):** bump `"version"` in `release.json`, add
a matching entry with short user-facing `notes` at the top of `"releases"`,
commit and push to `main`. Pushes that do not bump the version are not
announced.

> **Every change users can notice must bump `release.json`** — whether you
> edit the code yourself or a coding agent does (see `AGENTS.md`). Without the
> bump, users with the GUI open or closed are never told about the change.

---

## Using Agent Smith

The GUI includes an **Agent Smith** tab that turns the structural report into
a natural-language, evidence-driven diagnosis and lets you **chat** about it.
Two backends are supported:

- **GitHub Copilot CLI** (default) — runs a local `copilot` subprocess; no
  endpoint URL to configure.
- **OpenAI-compatible HTTP endpoint** — e.g. an internal LLM gateway
  (`base URL` + `model` + optional API key).

### Installing the GitHub Copilot CLI (for Agent Smith)

The Copilot CLI is a large binary and is **not** committed to the repo
(git-ignored). You only need it if you want the default **GitHub Copilot CLI**
backend — the OpenAI-compatible **HTTP** backend needs no CLI at all.

**Prerequisite:** Node.js 18+ and npm (for the npm install method).

The simplest place for it is inside the clone, where the GUI finds it without
any path being set: see
[Install everything inside the clone](#install-everything-inside-the-clone).
To install it system-wide instead, use **one** of the following:

```bash
# 1) npm (recommended) — puts a `copilot` command on your PATH
npm install -g @github/copilot
copilot --version                 # verify the install

# 2) Prebuilt binary — download from the releases page, then mark it executable
#    https://github.com/github/copilot-cli/releases
chmod +x /path/to/copilot
/path/to/copilot --version
```

Keep the CLI's config/state **off** a quota-limited home directory (recommended
on shared NFS hosts, where `$HOME` is small):

```bash
export COPILOT_HOME=/path/with/space/copilot-home     # bash / zsh
```
```tcsh
setenv COPILOT_HOME /path/with/space/copilot-home     # tcsh / csh
```

Then point the GUI at it: **Agent Smith → Backend = *GitHub Copilot CLI*** →
set the **Copilot CLI** field to your `copilot` executable via **Browse…**
(or leave it if `copilot` is already on your PATH), and authenticate once on the
**Authentication** tab (see [Using Agent Smith](#using-agent-smith)).

> **Authentication needs a Copilot-enabled GitHub account.** Paste a
> **fine-grained token** with the *Copilot Requests* permission on the
> **Authentication** tab (the main way), or use its browser sign-in. Classic
> `ghp_` tokens are **not** supported.

### Signing in to GitHub Copilot

Needed once, and only for the GitHub Copilot CLI backend. The free Cth.ai
models and the HTTP backend do not use it.

**Option A - GitHub token (the main way).** Works on every host.

1. In a browser, open <https://github.com/settings/personal-access-tokens/new>
   (GitHub: your picture, **Settings**, **Developer settings**, **Personal
   access tokens**, **Fine-grained tokens**, **Generate new token**).
2. Give the token a name and an expiration date.
3. Under **Permissions**, click **Add permissions** and select **Copilot
   Requests**.
4. Click **Generate token** and copy it. GitHub shows it only once.
5. In the GUI open **Agent Smith**, then the **Authentication** sub-tab, and
   paste it into **GitHub token** under Option A. Leave **Remember this token
   for my account on this machine** ticked.
6. Click **Check authentication**. *Authentication OK - the Copilot CLI is
   ready to use* means you are signed in, now and on every later start.

**Option B - sign in with a browser.** No token to create, but it needs a host
with a system keychain.

1. On the same sub-tab click **Sign in with device code...**.
2. A one-time code and a URL appear in the box at the bottom. Open the URL in
   a browser, sign in to GitHub, enter the code and authorise.
3. Wait for *Signed in successfully*, then click **Check authentication**.

If Option B reports that the token could not be saved (a host with no
keychain), use Option A.

### Default model: the newest free Gemini

Where the shared Cth.ai catalogue is readable, the **CLI model** starts on
**Newest free Gemini** (today *Gemini 4 Neon*). It is free (not counted toward
the Copilot premium budget) and follows the catalogue: when a newer Gemini is
added, the agent uses it without an update. Among models of the same version
the first one listed wins. Pick another model to stay on it. Settings that
still had the old default `auto` move to it once. Free models need the one-time
Cth.ai login instead of the GitHub sign-in. They answer without delay from any
window: the app runs the Cth.ai `copilot` command directly (a Cth.ai shell's, a
Cth.ai VS Code terminal's, or the site's installed copy) and falls back to the
next way by itself when one fails. Only where none can be run does each request
enter the Cth.ai setup (5-15 seconds more); the app then offers once at
start-up to reopen inside Cth.ai (**Reopen now**, **Later**, **Don't ask
again**). Without the catalogue the default stays `auto`.

### Steps

1. Run an analysis first (see **Running the GUI**) so a report exists.
2. Open the **Agent Smith** tab → set **Backend** to *GitHub Copilot CLI*.
3. Optionally pick a **CLI model** (the default, *Newest free Gemini*, is
   fine; the list is editable). With a free Cth.ai model, click **Log in…** on
   the readiness line the first time and skip to step 5. With a GitHub
   Copilot model, check that **Copilot CLI** shows your `copilot` executable
   (use **Browse…**).
4. Open the **Authentication** tab and sign in once (GitHub Copilot models
   only;
   the steps are in [Signing in to GitHub Copilot](#signing-in-to-github-copilot)):
   - paste a **fine-grained token** (with the *Copilot Requests* permission)
     into **Option A**. Classic `ghp_` tokens are not supported; **or**
   - **Sign in with device code** — open the shown URL, enter the code. On a
     headless host with no system keychain use Option A, or run
     `copilot login` in a terminal and **accept plaintext storage**.
   - Click **Check authentication** to confirm.
5. Tick **Agentic mode** and click **Run Agent Smith**. The analysis skills
   run and the agent produces its A–F diagnosis. (Untick it for a single-shot
   run, or use **Build Prompt Only** to copy the prompt into your own chat.)
6. Use the **Follow-up Chat** box to ask questions about the diagnosis — the
   conversation keeps the full analysis context **and the investigation
   tools**: after an agentic run the local MCP server (with the parsed
   netlist handed to it) stays alive for every follow-up, and each tool call
   the model makes is shown live in the **Agent Tool Trace** pane. The chat
   box can be popped out into its own window; the "agent is replying"
   indicator travels with it.
7. Every finished run is kept (the last 10 per report): the **Showing** box
   above the answer lets you read an earlier run again while the chat keeps
   going from the latest one; the history is saved with the report.

> A run that shows nothing for a while is not stopped on your behalf. After
> **Idle notice after** (default 15 minutes, 0 = off) a notice says the agent
> has been silent, so you can decide; free models and deep investigations can
> legitimately take 10 minutes or more, so the default is generous.

> With the Copilot CLI backend, **Agentic tools** must stay ticked for a real
> investigation loop. Unticked, the enabled skills run once locally and the
> model gets a single pass with no way to request further evidence — the run
> log says so explicitly.

### The offline ↔ agent loop

The offline analysis and the agent review each other rather than the agent
merely restating the report:

- **The analysis says where it is weakest.** Every place it recorded reduced
  confidence, a blocker only partly traced, a structurally mixed category, a
  truncated cone, an unreconciled census or a pre-disposition snapshot becomes
  an **Open Question**, ordered by priority and naming the tool that would
  settle it (`list_open_questions`; also in the reports). The agent is told to
  spend its budget there first.
- **The two classifications are cross-checked.** For every mapped fault the
  ATPG tool's own subclass (`AU.TC`, `AU.PC`, `UO.AAB` …) is compared with the
  structural root cause derived here. Pairs are judged *agree*, *disagree*,
  *unconfirmed* (the tool names a mechanism the structural walk did not find)
  or *uninformative*; contradictions come with verbatim sample faults as leads
  (`classification_crosscheck`). It never decides which side is right.
- **What the agent establishes comes back structured.** `record_finding` lets
  it record a correction, confirmation, new lead or gap against a fault,
  category or report section, with the evidence it cites. Findings are saved
  with the session and listed in the reports under **Agent review** beside the
  offline value — nothing offline is ever overwritten.
- **The tools see the real design.** The parsed netlist is handed to the
  out-of-process tool server (as a pickle, reused from a cache keyed on the
  netlist file), so `scan_status`, `trace_path` and `verify_paths` answer from
  the netlist itself rather than from recorded evidence.

### How the agent is kept honest

- **Every answer is checked** — the first one and every follow-up — against the
  same guardrails the offline analysis applies to itself: hierarchy paths must
  trace back to an input file, and no coverage gain may be predicted without a
  measured re-run.
- **A flagged answer is corrected, not just annotated.** The model gets one
  corrective round-trip; anything still unsupported afterwards is listed
  beneath the answer. Annotating a fabricated path leaves the fabricated path
  in front of you, and you may act on it.
- **"Not determined" is an action it can take.** The `report_insufficient_evidence`
  tool lets the agent declare that the evidence does not settle a question and
  say what would settle it, rather than reaching for a plausible answer.
- **It can check its own footing.** `report_context` reports how much of the
  coverage loss actually mapped onto the netlist, how much sits on hard
  constants, and whether you have waived faults — so a percentage computed
  over mostly unmapped faults is not read at face value.

> Data leaves your machine only when you explicitly configure a backend. With
> the Copilot CLI, prompts go through GitHub Copilot's authenticated service;
> for an internal-only setup, use the HTTP backend pointed at your own gateway.

---

## Running the CLI

```bash
python -m atpg_coverage_debug_agent.cli \
  --netlist sample_data/demo_netlist.v \
  --faults sample_data/demo_faults.mtfi \
  --constraints sample_data/demo_constraints.do \
  --report-md report.md \
  --report-csv report.csv
```

The CLI prints the fault-class summary, the coverage triage (categories,
hierarchy hotspots, blocking sources and structural signatures) and the ranked
fix plan, optionally writes Markdown/CSV reports, and returns a non-zero exit
code on fatal errors (`2` for bad inputs, `1` for unexpected failures).

| Option | Effect |
| --- | --- |
| `--fix-limit N` | How many fix proposals to print (default 5). |
| `--fault-model auto\|stuck\|transition` | Fault model of the list (default `auto`: header, then the run's dofiles, then the file names). Also applies to `--explain`. |
| `--explain SUBCLASS` | Explain a class such as `AU.TC` &mdash; what it means, its usual causes, the evidence that would confirm it and the fixes that apply &mdash; then exit. Needs no input files. |

```bash
python -m atpg_coverage_debug_agent.cli --explain AU.TC
```

### Per-category fault files

Writing a Markdown report also writes a sidecar folder beside it holding the
faults behind each selected category, and the report links to them:

```
report.md
report_categories/
  index.json      # manifest: every category, its files and its counts
  AU.TC.csv       # all 27 AU.TC faults, same columns as --report-csv
  AU.TC.json      # the same faults with full evidence + the category's
                  # verdict, clusters, blocking sources and site profile
  UO.AAB.csv
  UO.AAB.json
  ...
```

The CSV always holds every fault in the category. The JSON is capped at 5000
faults &mdash; one constant driver can hold far more &mdash; and says so,
pointing at its CSV for the remainder. The same folder is produced by
**Export category faults&hellip;** on the GUI's *Triage &amp; Fix Plan* tab,
and by **Save Report**, so a saved session is self-contained. Agent Smith can
read a category in-band with the `list_category_faults` tool instead of
opening files.

---

## Expected input formats

### Verilog netlist
Structural gate-level Verilog. Supported constructs:

```verilog
module top (a, b, y);
  input a, b;
  output y;
  wire n1;
  AND2 U1 ( .A(a), .B(b), .Y(n1) );
  INV  U2 ( .A(n1), .Y(y) );
endmodule
```

### Fault list

Two shapes are supported. The **Tessent MTFI** structured format is detected
automatically and is the one to prefer, because it carries the dotted subclass
and the stuck-at value that the triage depends on:

```
FaultInformation {
 FaultType (Stuck) {
  FaultList {
   Format : Identifier, Class, Location;
   Instance ("") {
    1,  AU.TC,   "/top/u_fifo/uf_and_0/A";
    0,  UO.AAB,  "/top/u_crypto/uc_m0/Y";
    0,  DS,      "/top/u_good/ug_head/A";
```

A **flat** whitespace-delimited list also works; the parser locates the class
token and the path-like object token on each line. Dotted subclasses are
accepted here too:

```
AU.TC 1 top/u_alu/U5/Y
top/u_ctrl/U4/Y UO
UC top/u_alu/reg_scan/SE
```

> Without dotted subclasses the tool still works, but it falls back to
> structural inference alone and reports `reduced` confidence. Use an MTFI
> list where you can.

### Constraint file
Intent detected by keyword:

```
force sel 0
constrain test_se C0
clock clk
reset rst_n
block din
scan_en = 0
```

**Constraints the tool applied.** A real dofile is a program (loops,
conditions, `get_ports` queries) that Tessent evaluates once per ATPG phase.
When the fault list sits in a run folder whose `reports` folder holds Tessent's
own constraint reports (`*pin_constraints_report.txt`,
`*.input_constraints.rpt`, `*atpg_constraints_report.txt`, per phase where the
flow writes them so), the applied constraints are read from there, with or
without a constraint file. Each is listed with its value, the phases it held
in and what set it (a line of the constraint file, or the flow). A constraint
that held in only some phases is listed but never counted as blocking a fault.
Set `use_constraint_reports` to `false` in the analysis config to switch this
off; `pin_constraint_report_globs`, `atpg_constraint_report_globs` and
`constraint_report_exclude_patterns` say where the reports are.

See [sample_data/](sample_data) for complete examples. Two sets are shipped:

| Set | Use |
| --- | --- |
| `demo_netlist.v` + `demo_faults.mtfi` + `demo_constraints.do` | **Start here.** Dotted subclasses and a design built to exercise every part of the triage: a test data register and a hardwired tie holding cones constant, a constrained input, a reconvergent cone, a long unscanned chain, and a cone with no capture point. |
| `sample_netlist.v` + `sample_faults.txt` + `sample_constraints.txt` | A minimal set using bare fault classes, kept for the parser tests. |

---

## Example

```bash
python -m atpg_coverage_debug_agent.cli \
  --netlist sample_data/demo_netlist.v \
  --faults sample_data/demo_faults.mtfi \
  --constraints sample_data/demo_constraints.do
```

produces the fault-class summary, the coverage triage with named blocking
sources, and the ranked fix plan shown earlier, plus per-fault evidence in the
exported reports.

---

## Running the tests

```powershell
pip install -r requirements.txt
pytest
```

The tests cover fault parsing, constraint parsing, Verilog parsing,
connectivity, mapping, root-cause classification, the coverage triage
(statistics, clustering, scoring, attribution, structural profiling and fix
ranking), the honesty guardrails, report generation and the GUI panels, using
the synthetic files in `sample_data/`.

Two of them are worth knowing about:

- a **self-audit** that runs a full analysis and asserts the tool's own output
  quotes no fabricated path and predicts no unmeasured coverage gain;
- a **help-drift** check that fails if an investigative tool is added without
  being documented in the in-app Help.

---

## Project structure

```
atpg_coverage_debug_agent/
  __init__.py
  __main__.py          # `python -m atpg_coverage_debug_agent` launches the GUI
  models.py            # typed dataclasses / enums
  app.py               # orchestration shared by CLI and GUI
  cli.py               # command-line interface
  mcp_server.py        # stdio MCP server exposing the investigative tools
  knowledge/
    subclasses.py      # fault-subclass taxonomy (meanings, causes, evidence)
    fixes.py           # catalogue of candidate fixes and their commands
  parser/
    verilog_parser.py  # structural Verilog parser
    fault_parser.py    # Tessent fault-list parser (MTFI + flat)
    constraint_parser.py
  analysis/
    connectivity.py    # driver/load graph + fan-in/out + cone tracing
    mapper.py          # fault-object -> netlist-object correlation
    root_cause.py      # conservative root-cause classification
    statistics.py      # derived coverage breakdown + category selection
    cluster.py         # hierarchy clustering with auto-depth
    scoring.py         # score factors, patterns, actionability verdicts
    attribution.py     # traces what is blocking AU.TC / AU.PC faults
    reachability.py    # structural profiling of aborted fault sites
    recommend.py       # ranked fix proposals with evidence
    guardrails.py      # copy-exact paths + no unmeasured claims
    investigate.py     # deterministic query core shared by skills and MCP
    report_edit.py     # waivers, with the triage recomputed
    regression.py      # baseline comparison
    summarizer.py      # summary, patterns, pipeline orchestration
  reporting/
    markdown_report.py
    csv_report.py
    category_dump.py   # one file per category, holding all of its faults
    html_report.py     # print-style document, also shown in the GUI
    session_report.py  # save / load a full analysis as JSON
  skills/              # deterministic and on-demand analysis skills
  launcher/
    profiles.py        # launch profiles, loaded from profiles/*.json
    visualizer.py      # builds the viewer launch chain (runs nothing itself)
    terminals.py       # terminal-emulator discovery
  agent/
    debug_agent.py     # LLM backends (Copilot CLI / OpenAI-compatible)
  gui/
    main_window.py     # PySide6 main window
    triage_panel.py    # Triage & Fix Plan tab
    agent_panel.py     # Agent Smith tab
    visualizer_panel.py # Tessent Visualizer tab
    workers.py         # QThread analysis worker
    details_panel.py   # per-fault evidence panel
tests/                 # pytest suite
profiles/              # one JSON launch profile per project (data, not code)
sample_data/           # demo and minimal netlist / faults / constraints
requirements.txt
README.md
```

---

## Limitations (first version)

- **Structural only.** No simulation; conclusions are heuristic, not formal
  proofs. The engine is intentionally conservative and labels unproven items.
- **Blocking sources and site profiles are estimates.** Cone tracing cannot
  reason about Boolean satisfiability, multi-driver resolution or
  mode-dependent gating the way ATPG does. Confirm them in a real tool session
  before acting on anything expensive.
- **Reconvergence is only visible from above the fan-out.** It is counted where
  paths re-merge, so a site *inside* a reconvergent cone sees one narrow path
  and reads as an observability bottleneck instead. The two call for opposite
  fixes &mdash; more abort budget helps a bottleneck and is wasted on
  reconvergence &mdash; so every bottleneck verdict states this explicitly.
- **Coverage percentages are fault-list ratios**, not the ATPG tool's
  test-coverage figure, which also accounts for fault collapsing and
  untestable-fault credit.
- **No measured coverage gain.** The benefit of a proposed fix can only be
  established by re-running ATPG; the tool proposes hypotheses to test and
  never predicts a number.
- **Verilog subset.** Behavioural RTL, generate loops, parameter elaboration,
  macros and complex bus expressions are not elaborated.
- **Flat-name ambiguity.** Mapping flattened fault names back to hierarchy can
  be ambiguous; such cases are returned as `unresolved` with candidates rather
  than guessed.
- **Scan detection heuristics.** Scan vs non-scan is detected from cell-type and
  signal naming conventions unless scan cells are explicitly identifiable.
- **Constraint mapping** depends on signal names lining up with netlist nets.
- **The viewer launch needs a terminal emulator and an X display.** It is
  built for a Linux workstation with `xterm`, `gnome-terminal` or
  `xfce4-terminal`; elsewhere, use *Copy commands* and run the chain by hand.

---

## Future improvements

- Ingest `report_statistics -detailed_analysis` and `analyze_fault` logs when
  they are available, upgrading the estimated attribution and site profiles to
  the tool's own authoritative findings.
- Connect to a live Tessent shell, and validate a proposed fix by submitting
  baseline and cut-point runs and diffing the measured coverage.
- Compare two revisions: coverage swing, class deltas and cluster movers.
- Integrate a real Verilog elaboration library for accurate hierarchy.
- Use formal/structural justification (e.g. SAT-based controllability cones).
- Cross-module net tracing through port connections for full-chip cones.
- Configurable, vendor-specific fault/constraint dialect profiles.
- Richer GUI visualisation (schematic/cone views).
