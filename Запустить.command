#!/bin/zsh
cd -- "${0:A:h}"
if ! curl -fsS http://127.0.0.1:8784/catalog >/dev/null 2>&1; then
  ../.venv-pylog/bin/python server.py &
  pid=$!
  trap 'kill $pid 2>/dev/null' EXIT
  for i in {1..80}; do
    curl -fsS http://127.0.0.1:8784/catalog >/dev/null 2>&1 && break
    sleep 0.25
  done
fi
open http://127.0.0.1:8784/
[[ -n "$pid" ]] && wait "$pid"
exit 0
