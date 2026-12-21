#!/usr/bin/env bash
# Upgrade all Python packages listed in requirements.txt (and their dependencies), check the
# result and run the test suite.
# Usage: deploy/update-requirements.sh [--no-tests]
# Env:   VENV  virtual environment to use (default: the active one, else .venv, else venv)
#
# Upgrades pip itself and pytest (the test runner, not listed in requirements.txt) too.
# Packages installed in the environment but not required by requirements.txt are left alone.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"

run_tests=1
for arg in "$@"; do
	case "$arg" in
		--no-tests) run_tests=0 ;;
		-h | --help) sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
		*) echo "unknown argument: $arg" >&2; exit 2 ;;
	esac
done

venv="${VENV:-${VIRTUAL_ENV:-}}"
if [ -z "$venv" ]; then
	for candidate in .venv venv; do
		[ -x "$candidate/bin/python" ] && { venv="$repo/$candidate"; break; }
	done
fi
if [ -z "$venv" ] || [ ! -x "$venv/bin/python" ]; then
	echo "no virtual environment found. Create one: python -m venv .venv (or set VENV=/path)" >&2
	exit 1
fi
py="$venv/bin/python"
echo ">> using $venv ($("$py" --version))"

before="$("$py" -m pip freeze --all)"

echo ">> upgrading pip, pytest and requirements.txt"
"$py" -m pip install --upgrade pip pytest
"$py" -m pip install --upgrade -r requirements.txt

echo ">> changes:"
after="$("$py" -m pip freeze --all)"
if [ "$before" = "$after" ]; then
	echo "   nothing changed"
else
	diff <(echo "$before") <(echo "$after") | grep '^[<>]' | sed 's/^/   /' || true
fi

echo ">> checking dependencies"
"$py" -m pip check

if [ "$run_tests" -eq 1 ]; then
	echo ">> running tests"
	"$py" -m pytest tests -q
fi
