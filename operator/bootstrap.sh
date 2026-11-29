#!/bin/sh
set -eu
operator_directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
runtime_directory="$operator_directory/.runtime/venv"
python_command="${PYTHON:-python3}"
if [ ! -x "$runtime_directory/bin/python" ]; then
  "$python_command" -m venv "$runtime_directory"
fi
"$runtime_directory/bin/python" -m pip install --disable-pip-version-check -r "$operator_directory/../mcp/workbench-context/requirements.txt"
