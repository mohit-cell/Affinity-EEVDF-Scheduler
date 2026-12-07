#!/usr/bin/env python3
"""Run matched Linux, load-only, and soft-affinity trials at one boot topology."""
import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import selectors
import subprocess
import time

from trace import recording, finish

ROOT = Path(__file__).resolve().parents[1]
SCX = Path("/sys/kernel/sched_ext")
CPU = Path("/sys/devices/system/cpu")
SCHED = ROOT / "build/affinity_eevdf"
WORKER = ROOT / "build/worker"
MODES = ("linux", "load", "affinity")
KINDS = ("cpu", "sleep", "mixed", "memory")


def read(path):
    return path.read_text().strip()


def check_mode(mode, sequence):
    wanted = "disabled" if mode == "linux" else "enabled"
    if read(SCX / "state") != wanted or int(read(SCX / "enable_seq")) != sequence:
        raise RuntimeError("scheduler changed during the trial")
    if mode != "linux" and read(SCX / "root/ops") != "affinity_eevdf":
        raise RuntimeError("unexpected sched_ext scheduler")


@contextmanager
def scheduler(mode, penalty, log):
    seq = int(read(SCX / "enable_seq"))
    check_mode("linux", seq)
    if mode == "linux":
        yield seq
        check_mode(mode, seq)
        return
    proc = subprocess.Popen([SCHED, "--penalty", str(0 if mode == "load" else penalty)],
                            stdout=subprocess.PIPE, text=True)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            if not sel.select(10) or not proc.stdout.readline().startswith("ready "):
                raise RuntimeError("scheduler failed to start")
        check_mode(mode, seq + 1)
        yield seq + 1
        check_mode(mode, seq + 1)
    finally:
        proc.terminate()
        try:
            output = proc.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError("scheduler did not detach cleanly")
        if proc.returncode:
            raise RuntimeError(f"scheduler exited {proc.returncode}")
        log.extend(dict((k, int(v)) for k, v in (field.split("=") for field in line.split()))
                   for line in output.splitlines() if line.startswith("cpu="))
        check_mode("linux", seq + 1)


def workload(args, count, kind):
    procs, tids = [], []
    try:
        for i in range(count):
            k = ("cpu" if i % 2 == 0 else "sleep") if kind == "mixed" else kind
            p = subprocess.Popen([WORKER, k, str(args.seed + i), str(args.memory_kib), str(args.period_us)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            procs.append(p)
            if p.stdout.readline().strip() != "ready":
                raise RuntimeError(f"worker {i} failed before the start barrier")
            if args.pinned:
                os.sched_setaffinity(p.pid, {i % args.cpus})
            if args.nice_step and i % 2:
                os.setpriority(os.PRIO_PROCESS, p.pid, args.nice_step)
            tids.append(p.pid)
        with recording(tids) if args.trace else nullcontext() as trace:
            warm = time.monotonic_ns() + 30_000_000
            start = warm + int(args.warmup * 10**9)
            end = start + int(args.seconds * 10**9)
            for p in procs:
                p.stdin.write(f"{warm} {start} {end}\n")
                p.stdin.flush()
            workers = []
            for i, p in enumerate(procs):
                out = p.communicate(timeout=max(1, (end - time.monotonic_ns()) / 10**9 + 5))[0]
                if p.returncode:
                    raise RuntimeError(f"worker {p.pid} exited {p.returncode}")
                row = json.loads(out)
                if not row["units"] or not row["cpu_ns"]:
                    raise RuntimeError(f"worker {p.pid} made no measured progress")
                if args.pinned and row["seen_cpus"] != (1 << (i % args.cpus)):
                    raise RuntimeError(f"worker {p.pid} violated its CPU mask")
                workers.append(dict(row, tid=p.pid))
            tracing = finish(trace, set(tids), args.cpus, start, end) if trace else {}
        service = [w["cpu_ns"] for w in workers]
        equal_cpu = kind == "cpu" and args.nice_step == 0
        return dict(workers=workers, throughput=sum(w["units"] for w in workers) / args.seconds,
                    migrations_s=sum(w["migrations"] for w in workers) / args.seconds,
                    switches_s=sum(w["switches"] for w in workers) / args.seconds,
                    worker_cpu_util=sum(service) / (args.seconds * 10**9 * args.cpus),
                    jain=(sum(service)**2 / (count * sum(x*x for x in service))) if equal_cpu else None,
                    **tracing)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpus", type=int, required=True, choices=(1, 2, 4))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    parser.add_argument("--workloads", nargs="+", choices=KINDS, default=KINDS)
    parser.add_argument("--ratios", nargs="+", type=int, choices=(1, 2, 4), default=(1, 2, 4))
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--seconds", type=float, default=3)
    parser.add_argument("--warmup", type=float, default=0.5)
    parser.add_argument("--penalty", type=int, default=1, choices=range(1, 65), metavar="1..64")
    parser.add_argument("--seed", type=int, default=506)
    parser.add_argument("--memory-kib", type=int, default=1024)
    parser.add_argument("--period-us", type=int, default=4000)
    parser.add_argument("--trace", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--pinned", action="store_true", help="hard-mask correctness test")
    parser.add_argument("--nice-step", type=int, default=0, choices=range(0, 20), metavar="0..19")
    args = parser.parse_args()
    if not (0 < args.seconds <= 600 and 0 <= args.warmup <= 60 and 1 <= args.reps <= 100):
        parser.error("invalid run duration or repetition count")
    mask = "0" if args.cpus == 1 else f"0-{args.cpus-1}"
    if any(read(CPU / f) != mask for f in ("present", "online")):
        parser.error(f"expected {mask} in both the present and online CPU masks; change the VM hardware")
    if os.sched_getaffinity(0) != set(range(args.cpus)):
        parser.error("controller CPU mask must cover the configured guest CPUs")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    metadata = {k: v for k, v in vars(args).items() if k not in ("out", "modes", "ratios", "workloads")}
    metadata.update(kernel=platform.release(), arch=platform.machine(), present=mask,
                    boot_id=read(Path("/proc/sys/kernel/random/boot_id")),
                    binary_sha256=hashlib.sha256(SCHED.read_bytes()).hexdigest(),
                    worker_sha256=hashlib.sha256(WORKER.read_bytes()).hexdigest())
    # Exclusive creation retains partial data after failures and never overwrites a previous run.
    with SCHED.open("rb") as lock, args.out.open("x") as output:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for case, (kind, ratio) in enumerate(itertools.product(args.workloads, args.ratios)):
            for rep in range(args.reps):
                off = (case + rep) % len(args.modes)
                order = list(args.modes[off:]) + list(args.modes[:off])
                for position, mode in enumerate(order):
                    counters = []
                    with scheduler(mode, args.penalty, counters) as seq:
                        result = workload(args, args.cpus * ratio, kind)
                    row = dict(metadata, mode=mode, active_penalty={"linux": None, "load": 0,
                               "affinity": args.penalty}[mode], workload=kind, ratio=ratio,
                               rep=rep+1, order=position+1, enable_seq=seq, counters=counters, **result)
                    output.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")
                    output.flush()
            print(f"{args.cpus} vCPU, {kind}, {args.cpus*ratio} workers: complete", flush=True)


if __name__ == "__main__":
    main()
