"""ATPG/DFT coverage-loss debugging agent.

This package provides a structural analysis engine, GUI, CLI and reporting
utilities to help hardware engineers understand *where* and *why* test
coverage is lost when running ATPG (Automatic Test Pattern Generation) on a
hierarchical gate-level Verilog netlist.

The tool is intentionally a *structural* analyzer. It does not simulate the
design nor implement a full Verilog language front-end. Every diagnosis it
emits is accompanied by evidence and a confidence level so that the engineer
can decide how much to trust each conclusion.
"""

from __future__ import annotations

import json as _json
import os as _os

#: repo-root release.json; the maintainer bumps it when publishing an update.
RELEASE_FILE = _os.path.join(
    _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
    "release.json")


def _read_version() -> str:
    try:
        with open(RELEASE_FILE, encoding="utf-8") as fh:
            return str(_json.load(fh)["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return "0.0.0"


#: Read once at import, so it is the version of the code that is RUNNING.
__version__ = _read_version()

__all__ = ["__version__", "RELEASE_FILE"]
