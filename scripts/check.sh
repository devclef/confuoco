#!/usr/bin/env bash
# One entry point for "is this change OK?": the Crew Task Runner runs it after
# every agent step (taskrunner.test_command), and agents' work must pass it.
# The CI job runs the same script. Owner-only: agents must not edit it.
#
# Needs only python3: the planner and its tests use the standard library, so
# the Crew image needs no pandas, scipy or InfluxDB client.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1

step() { echo; echo "==> $*"; }

step "every Python file parses"
python3 - <<'PY'
import ast, pathlib, sys
bad = 0
for path in sorted(pathlib.Path(".").rglob("*.py")):
    if any(part.startswith(".") or part in ("venv", "node_modules") for part in path.parts):
        continue
    try:
        ast.parse(path.read_text(), filename=str(path))
    except SyntaxError as err:
        print(f"{path}: {err}")
        bad += 1
sys.exit(1 if bad else 0)
PY

step "tests"
python3 -W ignore -m unittest discover -s tests -t . -q

echo
echo "All checks passed."
