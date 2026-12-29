#!/usr/bin/env bash
set -euo pipefail
umask 077

cache_dir="$1/qwen"
port="$2"
runtime_version=b13792
runtime_archive="llama-${runtime_version}-bin-ubuntu-x64.tar.gz"
runtime_url="https://github.com/ggml-org/llama.cpp/releases/download/$runtime_version/$runtime_archive"
runtime_sha=7529fb6e7737c5cabea88703ca02d604482d3557c81c079ae6a5c9054fac32b5
weights_name=qwen2.5-coder-1.5b-instruct-q4_k_m.gguf
weights_revision=f86cb2c1fa58255f8052cc32aeede1b7482d4361
weights_url="https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/$weights_revision/$weights_name"
weights_sha=cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046
runtime_dir="$cache_dir/$runtime_version"
weights_path="$cache_dir/$weights_name"
health_url="http://127.0.0.1:$port/health"

install -d -m 700 "$cache_dir"
exec 9>"$cache_dir/start.lock"
flock 9

if curl -fsS --max-time 2 "$health_url" >/dev/null 2>&1; then
  exit 0
fi

if [[ "$(uname -m)" != x86_64 ]]; then
  printf '%s\n' 'The bundled Codespaces model runtime requires x86_64.' >&2
  exit 1
fi

download_dir="$(mktemp -d "$cache_dir/install.XXXXXXXX")"
trap 'rm -rf -- "$download_dir"' EXIT

download() {
  curl --fail --location --silent --show-error --retry 3 --connect-timeout 15 \
    --max-time 300 --output "$2" "$1"
  printf '%s  %s\n' "$3" "$2" | sha256sum --check --status
}

if [[ ! -x "$runtime_dir/llama-server" ]]; then
  printf '%s\n' 'Installing the pinned llama.cpp CPU runtime.'
  download "$runtime_url" "$download_dir/$runtime_archive" "$runtime_sha"
  mkdir "$download_dir/runtime"
  tar -xzf "$download_dir/$runtime_archive" -C "$download_dir/runtime" --strip-components=1
  mv "$download_dir/runtime" "$runtime_dir"
fi

if [[ ! -s "$weights_path" ]]; then
  printf '%s\n' 'Downloading and verifying the Qwen model weights.'
  download "$weights_url" "$download_dir/$weights_name" "$weights_sha"
  mv "$download_dir/$weights_name" "$weights_path"
fi

nohup setsid "$runtime_dir/llama-server" --model "$weights_path" --host 127.0.0.1 \
  --port "$port" --alias qwen2.5-coder:1.5b --ctx-size 4096 --parallel 1 --threads 2 \
  --n-gpu-layers 0 >"$cache_dir/server.log" 2>&1 </dev/null 9>&- &
model_pid=$!

for ((attempt = 0; attempt < 60; attempt++)); do
  if curl -fsS --max-time 2 "$health_url" >/dev/null 2>&1; then
    exit 0
  fi
  if ! kill -0 "$model_pid" 2>/dev/null; then
    break
  fi
  sleep 1
done

tail -n 40 "$cache_dir/server.log" >&2
if kill -0 "$model_pid" 2>/dev/null; then
  kill "$model_pid"
fi
exit 1
