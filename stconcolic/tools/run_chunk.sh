#!/bin/bash
# Resumable full re-evaluation in wall-clock chunks (the sandbox kills long-running calls).
# usage: bash tools/run_chunk.sh [seconds_of_wall_time=160]
# Each step is resumable (existing raw results are skipped); a run interrupted by the chunk
# deadline is simply redone in the next chunk.
cd "$(dirname "$0")/.."
export AFL_DIR="$PWD/external/afl"
DEADLINE=$(( $(date +%s) + ${1:-160} ))
SEEDS="0 1 2 3 4"
steps=(
  "python3 run_eval.py --set own --seconds 30 --seeds $SEEDS --jobs 2"
  "python3 run_eval.py --set tc --seconds 30 --seeds $SEEDS --jobs 2"
  "python3 run_eval.py --set uptime --seconds 30 --seeds $SEEDS --jobs 2"
  "python3 run_eval.py --set app --seconds 8 --seeds $SEEDS --jobs 2"
  "python3 tools/afl_eval.py --set own --seconds 30 --seeds $SEEDS --jobs 2"
  "python3 tools/afl_eval.py --set tc --seconds 30 --seeds $SEEDS --jobs 2"
  "python3 tools/afl_eval.py --set uptime --seconds 30 --seeds $SEEDS --jobs 2"
  "python3 tools/afl_eval.py --set app --seconds 8 --seeds $SEEDS --jobs 2"
)
for s in "${steps[@]}"; do
  left=$(( DEADLINE - $(date +%s) ))
  [ $left -le 5 ] && { echo "chunk deadline"; exit 0; }
  setsid bash -c "$s" > /tmp/chunk_step.log 2>&1 &
  pid=$!
  while kill -0 $pid 2>/dev/null && [ $(date +%s) -lt $DEADLINE ]; do sleep 1; done
  if kill -0 $pid 2>/dev/null; then
    kill -KILL -- -$pid 2>/dev/null
    echo "[$s] $(head -1 /tmp/chunk_step.log) ; finished now: $(grep -c 'cov=' /tmp/chunk_step.log)"
    echo "chunk deadline"; exit 0
  fi
  echo "[$s] $(head -1 /tmp/chunk_step.log) ; finished now: $(grep -c 'cov=' /tmp/chunk_step.log)"
done
echo "ALL DONE"
