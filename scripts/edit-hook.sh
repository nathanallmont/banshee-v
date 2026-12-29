#!/usr/bin/env bash
# Claude Code edit hook: format, lint and type-check a saved Python file.
set -euo pipefail
cd "$(dirname "$0")/.."
file="$(python -c 'import json,sys; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))')"
case "$file" in *.py) ;; *) exit 0 ;; esac
PY=python
[ -x .venv/Scripts/python ] && PY=.venv/Scripts/python
[ -x .venv/bin/python ] && PY=.venv/bin/python
"$PY" -m ruff format "$file" >/dev/null
"$PY" -m ruff check "$file" 1>&2 || exit 2
"$PY" -m mypy "$file" 1>&2 || exit 2
