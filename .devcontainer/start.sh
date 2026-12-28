#!/usr/bin/env bash
set -euo pipefail
umask 077

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/storeops"
install -d -m 700 "$state_dir"

if curl -fsS --max-time 2 http://127.0.0.1:8765/api/health >/dev/null; then
  exit 0
fi

cd "$root_dir"
nohup python "$root_dir/.devcontainer/serve.py" "$state_dir" >"$state_dir/server.log" 2>&1 </dev/null &
