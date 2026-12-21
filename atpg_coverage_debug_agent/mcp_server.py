"""Minimal Model Context Protocol (MCP) stdio server exposing the ATPG
investigative tools.

The GitHub Copilot CLI launches this module as a subprocess (configured via
``--additional-mcp-config``) and talks JSON-RPC 2.0 over newline-delimited
stdio. The server loads a serialised *evidence* file (path in the
``ATPG_EVIDENCE_FILE`` environment variable), rehydrates it, and answers
``tools/call`` requests using the exact same deterministic query core
(:mod:`atpg_coverage_debug_agent.analysis.investigate`) that backs the HTTP
tool-calling agent — so both backends behave identically.

This module has **no third-party dependencies**: the small slice of the MCP
protocol needed (initialize / tools/list / tools/call / ping) is implemented
with the standard library so it is easy to run and unit-test.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from . import session
from .analysis import investigate
from .analysis.findings import FINDINGS_FILE, FindingsSink
from .analysis.fix_plan_edits import FIX_EDITS_FILE, FixEditsSink
from .launcher import agent_bridge
from .parser import netlist_cache

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "atpg-coverage-debug"
SERVER_VERSION = "1.1.0"

#: Every ``tools/call`` is appended here (one JSON object per line) inside the
#: session directory, so the GUI can show which evidence the agent actually
#: looked at -- the Copilot CLI's own loop is opaque to the parent process.
TOOL_LOG_FILE = "tool_calls.jsonl"

_JSON_TYPES = {"int": "integer", "float": "number", "bool": "boolean",
               "str": "string", "list": "array"}

#: Largest tool response, in characters, that is returned inline. Beyond it
#: the response is shrunk and the complete payload is spilled to a file. The
#: default is deliberately generous; override with
#: ``ATPG_MCP_MAX_INLINE_CHARS`` to match a client's own limit.
DEFAULT_MAX_INLINE_CHARS = 60000

#: Keys carrying prose, samples or per-fault detail. These are dropped FIRST,
#: in this order, because a complete set of counts with no samples is worth
#: far more to a reader than three verbose entries out of twenty-five. The
#: reverse choice is what produced a 500-character preview of a census.
VERBOSE_KEYS: Tuple[str, ...] = (
    "evidence", "observed_facts", "inferred_conclusions", "mapping_evidence",
    "mapping_candidates", "scan_evidence", "instantiation", "raw_text",
    "samples", "sample_faults", "fan_in", "fan_out", "commands", "caveats",
    "rationale", "expected_effect", "note", "notes", "description",
    "instruction", "acknowledged", "retrieval_hint",
)

#: Keys that must survive every level of shrinking. Counts and the checks
#: computed over them are the whole point of the payload.
PROTECTED_KEYS: Tuple[str, ...] = (
    "count", "counts", "total", "totals", "census", "census_check",
    "reconciliation", "classes", "categories", "roles", "coverage_metrics",
    "metrics", "subclass", "subclasses", "family", "role", "pct", "sa0",
    "sa1", "delta", "reconciles", "total_faults", "error", "verdict",
)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
def load_state(evidence_path: Optional[str] = None) -> Dict[str, Any]:
    """Load and rehydrate the evidence file into a server state dict."""
    path = evidence_path or os.environ.get("ATPG_EVIDENCE_FILE", "")
    faults: List[Any] = []
    constraints: List[Any] = []
    adjacency: Dict[str, List[str]] = {}
    triage: Optional[Dict[str, Any]] = None
    context: Optional[Dict[str, Any]] = None
    design: Optional[Dict[str, Any]] = None
    stamp: Optional[Dict[str, Any]] = None
    skills: Optional[Dict[str, Any]] = None
    load_error = ""
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                evidence = json.load(fh)
            faults, constraints, adjacency = investigate.rehydrate(evidence)
            compare = evidence.get("compare")
            triage = evidence.get("triage")
            context = evidence.get("context")
            design = evidence.get("design")
            stamp = evidence.get("stamp")
            skills = evidence.get("skills")
        except Exception as exc:  # noqa: BLE001
            load_error = f"Failed to load evidence file '{path}': {exc}"
            compare = None
    else:
        load_error = f"Evidence file not found: {path!r}"
        compare = None
    work_dir = os.environ.get(session.SESSION_DIR_ENV, "")
    if work_dir and not os.path.isdir(work_dir):
        work_dir = ""
    return {
        "faults": faults,
        "constraints": constraints,
        "adjacency": adjacency,
        "compare": compare,
        "triage": triage,
        "context": context,
        "design": design,
        "stamp": stamp,
        "skills": skills,
        "evidence_path": path,
        "load_error": load_error,
        "initialized": False,
        # The parsed netlist is loaded on the first call that needs it (see
        # ``investigate.NETLIST_TOOLS``): from the pickle the parent handed
        # over, else by re-parsing the source the design handle names.
        "netlist": None,
        "netlist_path": os.environ.get(netlist_cache.NETLIST_FILE_ENV, ""),
        "netlist_origin": "not_loaded",
        "findings": FindingsSink(
            os.path.join(work_dir, FINDINGS_FILE) if work_dir else None),
        "fix_edits": FixEditsSink(
            os.path.join(work_dir, FIX_EDITS_FILE) if work_dir else None),
        "tool_log_path": (os.path.join(work_dir, TOOL_LOG_FILE)
                          if work_dir else ""),
        "work_dir": work_dir,
    }


def ensure_netlist(state: Dict[str, Any]) -> Any:
    """Load the parsed netlist into *state* once, recording where it came from.

    Order: the pickle named by ``ATPG_NETLIST_FILE``; then the netlist cache
    or a fresh parse of the source path recorded in the design handle. A
    failure leaves ``netlist`` ``None`` and the tools answer from recorded
    evidence exactly as before, saying so in ``netlist_origin``.
    """
    if state.get("netlist") is not None or state.get("netlist_origin") not in (
            "not_loaded", None):
        return state.get("netlist")
    netlist = netlist_cache.load(state.get("netlist_path") or "")
    origin = "handoff_pickle" if netlist is not None else ""
    if netlist is None:
        source = ((state.get("design") or {}).get("sources") or {}).get(
            "netlist") or ""
        if source and os.path.isfile(source):
            try:
                netlist, origin = netlist_cache.load_or_parse(source)
            except Exception as exc:  # noqa: BLE001 - fall back to evidence
                origin = f"unavailable: {exc}"
        else:
            origin = "unavailable: no pickle handed over and the netlist " \
                     "source path is not readable from this process"
    state["netlist"] = netlist
    state["netlist_origin"] = origin
    design = state.get("design")
    if isinstance(design, dict):
        design["netlist_live"] = netlist is not None
        design["netlist_origin"] = origin
    return netlist


def log_tool_call(state: Dict[str, Any], name: str, arguments: Dict[str, Any],
                  ok: bool, chars: int, truncated: bool,
                  elapsed_ms: float) -> None:
    path = state.get("tool_log_path") or ""
    if not path:
        return
    row = {"ts": time.strftime("%H:%M:%S"), "tool": name,
           "args": arguments, "ok": ok, "chars": chars,
           "truncated": truncated, "ms": round(elapsed_ms, 1)}
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except OSError:
        pass


def max_inline_chars() -> int:
    """The inline response budget, overridable from the environment."""
    raw = os.environ.get("ATPG_MCP_MAX_INLINE_CHARS", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_INLINE_CHARS
    return value if value > 0 else DEFAULT_MAX_INLINE_CHARS


# ---------------------------------------------------------------------------
# Self-describing truncation
# ---------------------------------------------------------------------------
def _encode(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def _drop_verbose(node: Any, key: str, removed: List[str],
                  path: str = "") -> Any:
    """Remove every occurrence of *key* from *node*, recording where."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            here = f"{path}.{k}" if path else k
            if k == key and k not in PROTECTED_KEYS:
                removed.append(here)
                continue
            out[k] = _drop_verbose(v, key, removed, here)
        return out
    if isinstance(node, list):
        return [_drop_verbose(v, key, removed, f"{path}[]") for v in node]
    return node


def _longest_list(node: Any, path: str = "") -> Tuple[str, int]:
    """Locate the longest unprotected list in *node*, for shortening."""
    best = ("", 0)
    if isinstance(node, dict):
        for k, v in node.items():
            here = f"{path}.{k}" if path else k
            if isinstance(v, list) and k not in PROTECTED_KEYS:
                if len(v) > best[1]:
                    best = (here, len(v))
            deeper = _longest_list(v, here)
            if deeper[1] > best[1]:
                best = deeper
    elif isinstance(node, list):
        for i, v in enumerate(node):
            deeper = _longest_list(v, f"{path}[{i}]")
            if deeper[1] > best[1]:
                best = deeper
    return best


def _shorten_list_at(node: Any, target: str, keep: int, path: str = "") -> bool:
    """Truncate the list at dotted *target* to *keep* entries, in place."""
    if isinstance(node, dict):
        for k, v in node.items():
            here = f"{path}.{k}" if path else k
            if here == target and isinstance(v, list):
                del v[keep:]
                return True
            if _shorten_list_at(v, target, keep, here):
                return True
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if _shorten_list_at(v, target, keep, f"{path}[{i}]"):
                return True
    return False


def shrink_payload(data: Dict[str, Any], limit: int,
                   spill_dir: Optional[str] = None,
                   tool_name: str = "tool") -> Dict[str, Any]:
    """Return *data* small enough to send inline, saying what it dropped.

    A truncation that does not describe itself is worse than no answer: the
    reader cannot tell an abridged census from a complete one, and closes the
    arithmetic on a subset. So the complete payload is written to a file, the
    inline copy is shrunk by dropping the *least* informative content first,
    and the result carries a ``_truncation`` block naming what was removed and
    where the whole thing lives.

    Shrinking order, cheapest information first:

    1. prose and per-fault detail (:data:`VERBOSE_KEYS`);
    2. the longest remaining list, repeatedly;
    3. never counts. Keys in :data:`PROTECTED_KEYS` are exempt at every
       stage, so a census keeps all of its rows while its samples go.

    Args:
        data: The tool result.
        limit: Inline character budget.
        spill_dir: Where to write the complete payload. When omitted, no
            spill file is written and the response says so.
        tool_name: Used in the spill file name.

    Returns:
        The inline payload, unchanged when it already fits.
    """
    text = _encode(data)
    if len(text) <= limit:
        return data

    spill_path = ""
    if spill_dir:
        try:
            os.makedirs(spill_dir, mode=0o700, exist_ok=True)
            spill_path = os.path.join(
                spill_dir, f"{session.safe_name(tool_name, 'tool')}"
                           f"_{os.getpid()}_{abs(hash(text)) % 10**8}.json")
            with open(spill_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError:
            spill_path = ""

    shrunk = copy.deepcopy(data)
    omitted: List[str] = []
    for key in VERBOSE_KEYS:
        if len(_encode(shrunk)) <= limit:
            break
        removed: List[str] = []
        shrunk = _drop_verbose(shrunk, key, removed)
        if removed:
            omitted.append(f"{key} (x{len(removed)})")

    # Still too big: shorten the longest non-count list, repeatedly. Halving
    # rather than clipping to a fixed size keeps the shape of the data
    # recognisable for as long as possible.
    guard = 0
    while len(_encode(shrunk)) > limit and guard < 40:
        guard += 1
        target, length = _longest_list(shrunk)
        if not target or length <= 1:
            break
        keep = max(1, length // 2)
        if _shorten_list_at(shrunk, target, keep):
            omitted.append(f"{target}[{keep}:] ({length - keep} entries)")

    shrunk["_truncation"] = {
        "truncated": True,
        "reason": (f"The complete response is {len(text)} characters, over "
                   f"the {limit}-character inline limit."),
        "omitted_fields": omitted or ["(nothing could be dropped safely)"],
        "counts_preserved": True,
        "spill_path": spill_path or None,
        "retrieval_hint": (
            f"Call read_spill(path='{spill_path}') for the complete payload "
            f"before drawing any conclusion from this response."
            if spill_path else
            "The complete payload was not written to disk. Re-query "
            "with a narrower filter, or page with offset / next_offset."),
        "warning": (
            "THIS IS A TRUNCATED RESULT, NOT A READ RESULT. Counts, "
            "categories and the census were preserved; samples, prose and "
            "per-fault detail were dropped first. Do not treat any list here "
            "as exhaustive unless it is a count list, and do not report a "
            "question as unresolved on the strength of a truncated "
            "response -- retrieve the spill first."),
    }
    return shrunk


# ---------------------------------------------------------------------------
# Tool schema
# ---------------------------------------------------------------------------
def build_tools_list() -> List[Dict[str, Any]]:
    """Build MCP tool definitions from the shared TOOL_SPECS."""
    tools: List[Dict[str, Any]] = []
    specs = list(investigate.TOOL_SPECS.items())
    specs += list(agent_bridge.TESSENT_TOOL_SPECS.items())
    for name, spec in specs:
        properties: Dict[str, Any] = {}
        for pname, pspec in spec.get("params", {}).items():
            prop = {
                "type": _JSON_TYPES.get(pspec.get("type", "str"), "string"),
                "description": pspec.get("description", ""),
            }
            if prop["type"] == "array":
                prop["items"] = {"type": "string"}
            if "default" in pspec:
                prop["description"] += f" (default: {pspec['default']})"
            properties[pname] = prop
        tools.append({
            "name": name,
            "description": spec.get("description", name),
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": [],
            },
        })
    return tools


# ---------------------------------------------------------------------------
# JSON-RPC handling
# ---------------------------------------------------------------------------
def _result(msg_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _spill_dir(state: Dict[str, Any]) -> str:
    return os.path.join(session.session_dir(
        (state.get("stamp") or {}).get("design")), "spill")


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code,
                                                       "message": message}}


def handle_message(msg: Dict[str, Any],
                   state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC message. Returns a response dict, or None for
    notifications (messages without an ``id``)."""
    method = msg.get("method", "")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    is_notification = "id" not in msg

    if method == "initialize":
        state["initialized"] = True
        return _result(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })

    if method in ("notifications/initialized", "initialized"):
        return None

    if method == "ping":
        return _result(msg_id, {})

    if method == "tools/list":
        return _result(msg_id, {"tools": build_tools_list()})

    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        if name in agent_bridge.TESSENT_TOOL_SPECS:
            return _call_tessent_tool(msg_id, name, arguments, params, state)
        if (name not in investigate.TOOL_SPECS
                and name not in investigate.TOOL_ALIASES):
            return _error(msg_id, -32602, f"Unknown tool '{name}'.")
        started = time.monotonic()
        spill_dir = _spill_dir(state)
        netlist = (ensure_netlist(state) if name in investigate.NETLIST_TOOLS
                   else state.get("netlist"))
        try:
            data = investigate.run_tool(
                name, arguments,
                fault_results=state["faults"],
                constraints=state["constraints"],
                netlist=netlist,
                adjacency=state["adjacency"],
                compare=state.get("compare"),
                triage=state.get("triage"),
                context=state.get("context"),
                design=state.get("design"),
                findings=state.get("findings"),
                fix_edits=state.get("fix_edits"),
                skills=state.get("skills"),
                spill_dir=spill_dir,
            )
        except Exception as exc:  # noqa: BLE001
            log_tool_call(state, name, arguments, False, 0, False,
                          (time.monotonic() - started) * 1000)
            return _result(msg_id, {
                "content": [{"type": "text", "text": f"ERROR: {exc}"}],
                "isError": True,
            })
        if name in investigate.NETLIST_TOOLS and isinstance(data, dict):
            data.setdefault("netlist_origin", state.get("netlist_origin"))
        data = shrink_payload(
            data, max_inline_chars(),
            # A spill page must never itself be spilled again.
            spill_dir=None if name == "read_spill" else spill_dir,
            tool_name=name)
        text = _encode(data)
        log_tool_call(state, name, arguments, True, len(text),
                      bool(isinstance(data, dict) and data.get("_truncation")),
                      (time.monotonic() - started) * 1000)
        return _result(msg_id, {"content": [{"type": "text", "text": text}]})

    if is_notification:
        return None
    return _error(msg_id, -32601, f"Method not found: {method}")


def _call_tessent_tool(msg_id: Any, name: str, arguments: Dict[str, Any],
                       params: Dict[str, Any],
                       state: Dict[str, Any]) -> Dict[str, Any]:
    """Hand a ``tessent_*`` call to the GUI through the bridge and wait."""
    started = time.monotonic()
    token = (params.get("_meta") or {}).get("progressToken")
    notify = state.get("notify")

    # Waiting for a person can take minutes; progress keeps the client from
    # treating the call as hung.
    def _tick(elapsed: float) -> None:
        if token is None or notify is None:
            return
        notify({"jsonrpc": "2.0", "method": "notifications/progress",
                "params": {"progressToken": token,
                           "progress": round(elapsed, 1),
                           "message": "waiting for the user in the GUI"}})

    try:
        if name == "tessent_collect_evidence":
            data = collect_live_evidence(arguments, state, on_tick=_tick)
        else:
            data = agent_bridge.call_tool(name, arguments,
                                          state.get("work_dir") or "",
                                          on_tick=_tick)
    except Exception as exc:  # noqa: BLE001
        log_tool_call(state, name, arguments, False, 0, False,
                      (time.monotonic() - started) * 1000)
        return _result(msg_id, {
            "content": [{"type": "text", "text": f"ERROR: {exc}"}],
            "isError": True,
        })
    text = _encode(data)
    ok = data.get("status") in ("ok", "completed")
    log_tool_call(state, name, arguments, ok, len(text), False,
                  (time.monotonic() - started) * 1000)
    return _result(msg_id, {"content": [{"type": "text", "text": text}]})


def _wants_baseline(run: str, state: Dict[str, Any]) -> bool:
    """*run* names the comparison's baseline (A), not the open run."""
    run = (run or "").strip().lower()
    if not run or run in ("b", "current", "new"):
        return False
    comp = (state.get("compare") or {}).get("comparison") or {}
    names = {"a", "baseline", "other"}
    if comp.get("a_label"):
        names.add(str(comp["a_label"]).strip().lower())
    return run in names


def collect_live_evidence(arguments: Dict[str, Any], state: Dict[str, Any],
                          on_tick=None) -> Dict[str, Any]:
    """Build the measurement script, run it through the approval bridge,
    parse the transcript and leave the evidence for the GUI."""
    from .analysis import tool_evidence as te

    run = str(arguments.get("run") or "")
    baseline = _wants_baseline(run, state)
    if baseline and not (state.get("compare") or {}).get("faults"):
        return {"status": "error",
                "message": "No compared baseline run is loaded, so there is "
                           "no run A to measure."}
    faults = (investigate.rehydrate(
        {"faults": state["compare"]["faults"]})[0] if baseline
        else state.get("faults") or [])
    subclasses = arguments.get("subclasses") or None
    if isinstance(subclasses, str):
        subclasses = [s.strip() for s in subclasses.split(",") if s.strip()]
    targets = te.collect_targets(
        faults, subclasses,
        int(arguments.get("samples") or te.DEFAULT_SAMPLES),
        state.get("triage"))
    want_stats = arguments.get("statistics", True) not in (False, "false", 0)
    if not targets and not want_stats:
        return {"status": "error",
                "message": "No fault with a stuck-at value was found in the "
                           "requested categories, and statistics were off."}
    script = te.build_collect_script(targets, statistics=want_stats)
    reason = str(arguments.get("reason") or "").strip() or (
        "Measure coverage and sample analyze_fault for: "
        + (", ".join(f"{k} ({len(v)})" for k, v in targets.items()) or
           "statistics only"))
    work_dir = state.get("work_dir") or ""
    data = agent_bridge.call_tool("tessent_run",
                                  {"script": script, "reason": reason,
                                   "run": "A" if baseline else run},
                                  work_dir, on_tick=on_tick)
    if data.get("status") != "completed":
        return data
    text = data.get("transcript") or ""
    full = data.get("transcript_full_path")
    if data.get("transcript_truncated") and full and os.path.isfile(full):
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    evidence = te.evidence_from_transcript(text)
    out_path = os.path.join(work_dir, agent_bridge.BASELINE_EVIDENCE_FILE
                            if baseline else agent_bridge.LIVE_EVIDENCE_FILE)
    previous = None
    if os.path.isfile(out_path):
        try:
            with open(out_path, "r", encoding="utf-8") as fh:
                previous = te.ToolEvidence.from_dict(json.load(fh))
        except (OSError, ValueError):
            previous = None
    merged = te.merge_evidence(previous, evidence)
    tmp = f"{out_path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(merged.as_dict(), fh, default=str)
    os.replace(tmp, out_path)
    summary = te.summarize_for_agent(evidence, state.get("triage"),
                                     state.get("context"))
    summary.update(status="completed", script_ran=data.get("script_ran"),
                   edited=data.get("edited"), ok=data.get("ok"),
                   requested_samples={k: len(v) for k, v in targets.items()},
                   note=("Measured by the ATPG tool itself. The GUI folds this "
                         "into the report; quote these figures over the "
                         "structural estimates where they differ."))
    if baseline:
        summary.update(
            run="A", note=("Measured in run A's (baseline) session. Kept with "
                           "the comparison; it does not change run B's "
                           "report or fix plan."))
    return summary


def serve(stdin=None, stdout=None, state: Optional[Dict[str, Any]] = None) -> int:
    """Run the newline-delimited JSON-RPC stdio loop until stdin closes."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    if state is None:
        state = load_state()

    def _notify(message: Dict[str, Any]) -> None:
        stdout.write(json.dumps(message) + "\n")
        stdout.flush()

    state.setdefault("notify", _notify)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            response = handle_message(msg, state)
        except Exception as exc:  # noqa: BLE001
            response = _error(msg.get("id"), -32603, f"Internal error: {exc}")
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
    return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
