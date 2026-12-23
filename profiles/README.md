# Launch profiles

One JSON file per project.  A profile describes how to reach the vendor viewer:
the project-setup wrapper, the environment it needs, the tool binary, and the
ordered commands that load a design.

**Adding a project is dropping a file in here.**  No code changes, and no
project identifier belongs anywhere in `atpg_coverage_debug_agent/` — a test
enforces that.

Two complete, launchable profiles are shipped:

- `ttlc.json` &mdash; the TTLC project (Cheetah `cth_psetup` wrapper,
  `-proj ttlcdie/TS2026.6_TTLC.HF`, `-cfg ttlc78a0.cth`, the Siemens licence
  servers and `/p/hdk/cad/tessent/2026.1/bin/tessent -shell`).
- `hml.json` &mdash; the HML project (`-proj hml/TS2026.7_hml_iter.7`,
  `-cfg hmlc78a0.cth`, Tessent 2026.2). It reloads a closed SAGE run: tool
  database, ICL, PDL, flat model of one ATPG phase and the fault list, with
  the patterns and the team debug procedures as options. The Netbatch launch
  is switched off for it.

The project, config and setup-wrapper version in a profile are only the
fallback: when a run directory is given, they are read from the setup command
the run's workarea recorded (`psetup.reopen_file`), and the profile itself is
chosen by matching that project against `psetup.proj_match`.

To target another project, copy one, change `name`/`display_name`, and adjust
the setup wrapper, `-proj`/`-cfg`, licence server and tool path.

Profiles are searched in this order, first match per `name` wins:

1. every directory in `ATPG_TOOL_PROFILES` (colon separated);
2. `~/.atpg_debug_agent/profiles` — the GUI's **Load profile…** button copies
   a chosen JSON file here after validating it, so it is found again on the
   next start;
3. this directory.

A file here (other than `ttlc.json` and `hml.json`) is ignored by git, so a
local profile can
live here without being published.

## Fields

| Field | Meaning |
| --- | --- |
| `name` | Identifier used by `--vis-profile` and stored in settings. |
| `display_name` | Shown in the GUI profile picker. |
| `shell` | Interpreter for the generated scripts. |
| `psetup.executable` | Project-setup wrapper. |
| `psetup.proj` / `.cfg` | Defaults for the `-proj` / `-cfg` arguments. |
| `psetup.command_flag` | Flag that runs a command inside the setup shell. `-x` keeps the shell open afterwards; `-cmd` exits. |
| `psetup.active_env` | Variables the setup exports. If any is set when you launch, the launch is already inside the setup and runs the tool directly instead of entering it again. Empty = always enter it. |
| `psetup.setup_cmd_env` | Variable holding the setup command line in effect; parsed with the flags above to learn the active project/config/workarea, for the mismatch warning. |
| `psetup.ward_env` | Variable holding the active workarea. |
| `psetup.reopen_file` | Name of the file a workarea keeps its own setup command line in (e.g. `sd.reopen`). It is looked for at and above the run directory; its `-proj`/`-cfg` replace the defaults above, and its wrapper is used when it exists and is another version of `psetup.executable` (same path apart from one directory). |
| `psetup.proj_match` | Globs of the project names this profile serves, e.g. `["hml/*"]`. The GUI selects the profile whose pattern matches the project a workarea recorded. |
| `heavy_enabled` | `false` hides the Netbatch (heavy machine) launch for this project. Default `true`. |
| `phases` | For flows with one tool-database entry per ATPG phase: `glob` (relative to the run directory, one match per phase), `regex` (first group = phase name) and `default`. The chosen phase replaces `{phase}` in a `run_dir_glob`. |
| `options[]` | Per-launch yes/no choices shown as checkboxes: `key`, `label`, `tooltip`, `default`. A load command with `"option": "<key>"` runs only when that box is ticked. |
| `environment` | `setenv` lines written into the inner script. A variable whose name contains `LICENSE`/`LICENCE` is the one the GUI's licence field overrides. |
| `tool.executable` | Vendor tool binary. |
| `tool.dofile_flag` / `.logfile_flag` / `.replace_flag` | How the tool is pointed at the generated dofile and log. |
| `commands.context` | First command inside the tool. |
| `commands.load[]` | Ordered design-loading commands — see below. |
| `commands.open` | The command that opens the viewer. |
| `commands.fault_inspect[]` | Templates for "Inspect in Visualizer". `{fault}` and `{stuck}` are substituted; `{fault}` is brace-quoted for Tcl. |
| `commands.signal_inspect[]` | Structured actions for "Open signal in Tessent Visualizer" — see below. |
| `control` | The live command channel opened inside the running session — see below. |
| `terminal_preference` | Terminal emulators to try, in order. |

## `commands.signal_inspect[]`

Each entry is a **verb plus options**, never a command string:

```json
{ "verb": "add_schematic_objects",
  "label": "Show in the flat schematic",
  "options": { "-display": "flat_schematic", "-highlight": "red" } }
```

The object is supplied at run time and is transmitted as its own field, so
nothing in an object name can be interpreted as code. The first entry is the
default action.

## `control`

| Field | Meaning |
| --- | --- |
| `enabled` | Set `false` to launch without a live channel. |
| `allowed_commands` | Verbs the listener will run. **Enforced inside the tool** — this is the last line of defence, so keep it to viewing commands. |
| `allowed_options` | Option names the listener will pass through. |
| `allow_agent_eval` | `true` lets Agent Smith ask to run free-form Tcl in the session. Every script is shown in the GUI and runs only after the user approves it; the agent never holds the token. Default `false`. |

The listener binds loopback only, on an OS-assigned port, and every request
carries a per-session token. Widening `allowed_commands` is a deliberate,
recorded act.

Each `commands.load[]` entry:

| Field | Meaning |
| --- | --- |
| `key` | Identifier for the path, used in settings and by the run-directory auto-fill. |
| `command` | Tool command, e.g. `read_faults`. |
| `label` | Shown in the GUI form and in error messages. |
| `switches` | Appended **after** the path, e.g. `["-retain"]`. |
| `required` | Whether a launch may proceed without it. |
| `run_dir_glob` | Glob relative to an ATPG run directory (the ATPG mode folder), used by the "derive from run directory" mode. Optional. May be a list: later patterns are tried when earlier ones match nothing. `{phase}` is replaced by the chosen ATPG phase. Two names of one file (a symlink beside the real file) count as one match. |
| `kind` | `file` (default), `dir` (the path is a folder, e.g. `open_tsdb`), `static` (the command is written as is and takes no path; `{run_dir}` in it is replaced by the run directory) or `replay` (see below). |
| `prefer` / `exclude` | Among several matches, `prefer` lists name fragments to pick by (first hit wins) and `exclude` lists name globs to ignore. |
| `option` | Key of the `options[]` entry that switches this command on. |
| `default` | Path used when the run directory supplies none, e.g. a shared script. |
| `pattern` | `replay` only: a regex with one group. |

The generated command is `<command> {<path>} <switches...>` — the path is always
brace-quoted so Tcl performs no substitution on it.

A `replay` command re-runs one command of a dofile the run left behind. The
path is that dofile; inside the tool, its first line matching `pattern` is
found and `<command> <group>` is run, the group passed as a single word that
is never evaluated. Use it for a value that must not be copied into a profile
or shown in the GUI, such as the access code a flow passes to
`set_access_code`: the value is read by the tool, not by this application.

## `cthai/free_models.json` — free Cth.ai models

Site settings for the **Free · Cth.ai** group in Agent Smith's model list. It
lives in a sub-folder so the launch-profile loader never reads it. Point
`$ATPG_CTHAI_CONFIG` at your own copy to change it.

| Field | Meaning |
| --- | --- |
| `setup_command` | The Cth setup command entered when no Cth.ai `copilot` command can be run directly. |
| `command_flag` | How the setup runs the call. `-cmd` (default) exits afterwards; `-x` would leave a Cth.ai shell behind, and that shell opens a VS Code window on every call. |
| `catalog` | The shared Cth.ai model catalogue. Only model ids, names and login scopes are read from it, never its provider keys. |
| `tool_versions` | `[toolversion]` pins written into the `-cfg_ov` file; they must provide `copilot --cth.model`. `$ATPG_CTHAI_CFG_OV` replaces the whole file. |
| `tool_roots` | Where each pinned tool is installed (`<root>/<version>`). Used to notice a pinned version the site has removed. |
| `fallback_versions` | Version names tried, in order, when a pinned version is no longer installed. |
| `wrapper_tool`, `wrapper_path` | The tool and the path inside it of the Cth.ai `copilot` command. When `<root>/<version>/<wrapper_path>` exists it is run directly from any shell, so a request does not enter the setup. `$ATPG_CTHAI_WRAPPER` names another copy, or `0` switches this off. |
| `wrapper_noise` | Line beginnings that command prints about itself; removed from answers. |
| `home_env` | Variables a Cth.ai shell sets to its installation; `<value>/bin/copilot` is used when `PATH` no longer has it (a terminal of a Cth.ai VS Code window). |
| `workarea_env` | Variables that command reads its work area from. A direct call points them at the app's private folder, so nothing is written into your home or project. |
| `session_env` | Variables that mark an active Cth setup. They are removed for a call that enters the setup, which refuses to start inside another one. |

A request tries, in order: a Cth.ai `copilot` on `PATH`, the one under
`home_env`, the site's installed copy, then the setup. One that fails while a
later one answers is not used again in that session.

Nothing is installed by the user for any of these: the Cth.ai `copilot`
command, its Python and the Copilot CLI it starts all belong to the site's
Cth.ai installation. The user's only first-time step is the Cth.ai login
(**Log in…** on Agent Smith's readiness line). Every route sends the request
to the Cth.ai service with that login and without a GitHub token.

When the setup command or the catalogue is missing on a host, the free group is
not shown.
