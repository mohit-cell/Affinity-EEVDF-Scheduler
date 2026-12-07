"""Worker-only Linux scheduler trace in a private tracefs instance."""
from collections import Counter
from contextlib import contextmanager
from math import ceil
from pathlib import Path
import re
from uuid import uuid4

EVENT = re.compile(r"\[(\d+)\].*?\s(\d+)\.(\d+):\s+(sched_\w+):\s+(.*)")


def quantiles(values):
    ordered = sorted(values)
    return {f"p{p}": ordered[ceil(p * len(ordered) / 100) - 1] / 1000
            if ordered else None for p in (50, 95, 99)}


def analyze(lines, tids, ncpu, start, end):
    """Pair exact TIDs on a common monotonic clock; censor both window edges."""
    wakes, runnable, waiting_cpu = {}, {}, {}
    wake_samples, runnable_samples = [], []
    imbalance_area, last = 0, start
    for line in lines:
        m = EVENT.search(line)
        if not m:
            continue
        ts = int(m[2]) * 10**9 + int(m[3].ljust(9, "0"))
        if ts > end:
            break
        if ts > last:
            loads = Counter(waiting_cpu.values())
            queues = [loads[i] for i in range(ncpu)]
            imbalance_area += (max(queues) - min(queues)) * (ts - last)
            last = ts
        fields = dict(re.findall(r"\b(\w+)=(\S+)", m[5]))
        if m[4] in ("sched_wakeup", "sched_wakeup_new"):
            pid = int(fields["pid"])
            if pid in tids:
                wakes[pid] = runnable[pid] = ts
                waiting_cpu[pid] = int(fields["target_cpu"])
        elif m[4] == "sched_migrate_task":
            pid = int(fields["pid"])
            if pid in waiting_cpu:
                waiting_cpu[pid] = int(fields["dest_cpu"])
        elif m[4] == "sched_switch":
            prev, nxt = int(fields["prev_pid"]), int(fields["next_pid"])
            if prev in tids and fields["prev_state"].startswith("R"):
                runnable[prev] = ts
                waiting_cpu[prev] = int(m[1])
            if nxt in tids:
                waiting_cpu.pop(nxt, None)
                for pending, samples in ((wakes, wake_samples), (runnable, runnable_samples)):
                    since = pending.pop(nxt, None)
                    if since is not None and start <= since <= ts:
                        samples.append(ts - since)
    loads = Counter(waiting_cpu.values())
    queues = [loads[i] for i in range(ncpu)]
    imbalance_area += (max(queues) - min(queues)) * (end - last)
    return {"wake_samples": len(wake_samples), "wakeup_us": quantiles(wake_samples),
            "runnable_samples": len(runnable_samples), "runnable_us": quantiles(runnable_samples),
            "mean_queue_spread": imbalance_area / (end - start)}


@contextmanager
def recording(tids):
    path = Path("/sys/kernel/tracing/instances") / ("affinity_" + uuid4().hex)
    path.mkdir()
    try:
        (path / "tracing_on").write_text("0")
        (path / "trace_clock").write_text("mono")
        (path / "buffer_size_kb").write_text("2048")
        if (path / "options/nsecs").exists():
            (path / "options/nsecs").write_text("1")
        for name in ("sched_switch", "sched_wakeup", "sched_wakeup_new", "sched_migrate_task"):
            event = path / "events/sched" / name
            columns = ("prev_pid", "next_pid") if name == "sched_switch" else ("pid",)
            (event / "filter").write_text(" || ".join(f"{col} == {pid}" for col in columns for pid in tids))
            (event / "enable").write_text("1")
        (path / "tracing_on").write_text("1")
        yield path
    finally:
        (path / "tracing_on").write_text("0")
        path.rmdir()


def finish(path, tids, ncpu, start, end):
    (path / "tracing_on").write_text("0")
    for stats in path.glob("per_cpu/cpu*/stats"):
        counters = dict(line.split(":", 1) for line in stats.read_text().splitlines() if ":" in line)
        if any(int(counters.get(k, "0")) for k in ("overrun", "commit overrun", "dropped events")):
            raise RuntimeError(f"trace overflow on {stats.parent.name}")
    with (path / "trace").open() as lines:
        return analyze(lines, tids, ncpu, start, end)
