# Instructions for coding agents

## Every user-visible change MUST bump `release.json`

The GUI announces updates to users by comparing the `"version"` in the
repo-root `release.json` with the one on GitHub `origin/main`. A change pushed
without a version bump is **never announced**, so users who already have the
GUI open (or closed) will not know about it.

When a change affects what users see or get (GUI, analysis, reports, agent,
Visualizer, CLI, requirements):

1. Bump `"version"` in `release.json` (patch for fixes, minor for features).
2. Add an entry at the **top** of `"releases"` with the same `version`,
   today's `date` (YYYY-MM-DD) and 1-4 short, user-facing `notes`.
3. Keep `"releases"` newest first with unique versions; the first entry must
   equal `"version"` (`tests/test_updater.py` checks this).

Skip the bump only for changes users cannot notice (tests, comments, internal
refactors).

## Other rules

- Run tests with the repo venv: `env PYTHONPATH=. .venv/bin/python -m pytest tests -p no:cacheprovider -q`.
- This repository is public: never commit site profiles, licence hosts, tokens
  or real design names.
