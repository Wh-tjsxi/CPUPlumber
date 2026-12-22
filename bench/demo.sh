#!/bin/sh
# Three "agents" start a 4-core test suite at the same moment.
# CPUPlumber starts one, holds the others with a reason, then runs them in turn.
# Uses a temporary state folder, so your own queue is not touched.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
CPUPLUMBER_STATE_DIR=$(mktemp -d)
CPUPLUMBER_CONFIG="$CPUPLUMBER_STATE_DIR/no-config.toml"
PYTHONPATH="$here/src"
export CPUPLUMBER_STATE_DIR CPUPLUMBER_CONFIG PYTHONPATH
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$CPUPLUMBER_STATE_DIR"' EXIT
rounds=${ROUNDS:-150000000}

for agent in 1 2 3; do
  printf '$ cpuplumber run --label agent-%s-tests --cpu 4 -- python3 bench/contention.py job --workers 4 --rounds %s &\n' "$agent" "$rounds"
  python3 -m cpuplumber run --label "agent-$agent-tests" --cpu 4 -- \
    python3 "$here/bench/contention.py" job --workers 4 --rounds "$rounds" &
done
sleep 4
printf '\n$ cpuplumber status\n'
python3 -m cpuplumber status
wait
printf '\n$ cpuplumber history\n'
python3 -m cpuplumber history
