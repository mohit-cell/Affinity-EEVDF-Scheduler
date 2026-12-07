#!/bin/sh
# Runs inside the diskless VM created by lab_image.py.
set -eu
n=$(python3 -c 'import os; print(os.cpu_count())')
export PYTHONUNBUFFERED=1
./build/test_policy
emit() {
    echo "RESULTS_BEGIN $1"
    gzip -c "$2" | base64
    echo "RESULTS_END $1"
}
case "$(cat /proc/cmdline)" in
    *affinity_smoke=1*)
        python3 bench/run.py --cpus "$n" --workloads mixed --ratios 2 --reps 2 \
            --seconds 0.5 --warmup 0.15 --out /tmp/smoke.jsonl
        emit smoke /tmp/smoke.jsonl
        exit
        ;;
esac
python3 bench/run.py --cpus "$n" --reps 5 --seconds 0.6 --warmup 0.2 --out /tmp/matrix.jsonl
emit matrix /tmp/matrix.jsonl
python3 bench/run.py --cpus "$n" --reps 5 --seconds 0.6 --warmup 0.2 \
    --workloads mixed --ratios 4 --no-trace --out /tmp/untraced.jsonl
emit untraced /tmp/untraced.jsonl
python3 bench/run.py --cpus "$n" --workloads cpu --ratios 2 --pinned --reps 1 \
    --seconds 0.6 --warmup 0.2 --out /tmp/pinned.jsonl
emit pinned /tmp/pinned.jsonl
if [ "$n" = 1 ]; then
    python3 bench/run.py --cpus 1 --workloads cpu --ratios 2 --nice-step 5 --reps 2 \
        --seconds 1 --warmup 0.2 --out /tmp/weighted.jsonl
    emit weighted /tmp/weighted.jsonl
fi
cat /sys/kernel/sched_ext/state
