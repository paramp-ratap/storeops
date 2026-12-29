#!/usr/bin/env bash
set -euo pipefail
umask 077

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/storeops"
install -d -m 700 "$state_dir"

if [[ -z "${FDE_LOCAL_MODEL:-}" ]]; then
  export FDE_LOCAL_MODEL=qwen2.5-coder:1.5b
  export FDE_MODEL_PORT="${FDE_MODEL_PORT:-11434}"
  bash "$root_dir/.devcontainer/start-model.sh" "$state_dir" "$FDE_MODEL_PORT"
fi

health_url=http://127.0.0.1:8765/api/health
if curl -fsS --max-time 2 "$health_url" >/dev/null 2>&1; then
  exit 0
fi

cd "$root_dir"
nohup setsid python "$root_dir/.devcontainer/serve.py" "$state_dir" >"$state_dir/server.log" 2>&1 </dev/null &
server_pid=$!

for ((attempt = 0; attempt < 30; attempt++)); do
  if curl -fsS --max-time 2 "$health_url" >/dev/null 2>&1; then
    exit 0
  fi
  if ! kill -0 "$server_pid" 2>/dev/null; then
    break
  fi
  sleep 1
done

cat "$state_dir/server.log" >&2
exit 1
