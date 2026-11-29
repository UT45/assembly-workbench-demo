#!/bin/sh
set -eu

operator_directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
workbench_root=$(CDPATH= cd -- "$operator_directory/.." && pwd)
python_runtime="$operator_directory/.runtime/venv/bin/python"
server="$workbench_root/mcp/workbench-context/workbench_mcp_server.py"

if [ ! -x "$python_runtime" ]; then
  echo "Smart Assembly Workbench operator runtime is missing. Run the operator bootstrap first." >&2
  exit 1
fi
if [ ! -f "$server" ]; then
  echo "Project-local WorkBench MCP server is missing: $server" >&2
  exit 1
fi

export SMART_WORKBENCH_ROOT="$workbench_root"
exec "$python_runtime" "$server"
