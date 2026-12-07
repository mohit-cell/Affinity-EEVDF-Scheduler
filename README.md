# Affinity-aware EEVDF-inspired scheduler

This project implements a Linux sched_ext scheduler for the ARM64 Ubuntu VM
used in the CSE 506 project. It combines two decisions.

* Tasks are placed on an allowed CPU using the runnable queue estimate and a
  configurable penalty for leaving the task's previous CPU.
* Each CPU has a priority DSQ ordered by an EEVDF-inspired virtual deadline.
  Dispatch computes a weighted virtual-time average and skips tasks whose
  virtual runtime is ahead of that average. Sleeping credit and migration
  offsets are bounded so a wakeup or migration cannot create an unbounded
  priority jump.

The implementation is deliberately described as EEVDF-inspired. Linux's full
EEVDF implementation has additional details that are outside this student
prototype. sched_ext keeps its fail-safe behavior, so an invalid BPF scheduler
is detached and the normal scheduler resumes.

## Build on the VM

The project targets the VM's kernel BTF and therefore builds inside the VM.
The required packages are build-essential, clang-21, libbpf-dev, libelf-dev,
zlib1g-dev, and pkg-config.

~~~sh
make
make test
~~~

To load the scheduler manually, use a root shell:

~~~sh
sudo ./build/affinity_eevdf --penalty 1
~~~

The penalty is measured in runnable-queue units. Use --penalty 0 for the
load-only comparison. Ctrl-C detaches the BPF scheduler and prints per-CPU
dispatch, eligibility, fallback, migration, and idle-pull counters.

## Evaluation

bench/worker provides CPU-bound, periodic-sleeper, mixed, and memory-reuse
workers. bench/run.py keeps the workload and timing barrier identical across
three modes.

* linux leaves the production scheduler active.
* load runs this scheduler with affinity penalty zero.
* affinity runs this scheduler with a positive affinity penalty.

The runner records migrations, context switches, per-worker CPU service,
throughput, Jain's fairness index for equal CPU-bound workers, and trace-based
wakeup and runnable-to-running latency. It checks the sched_ext state and
operation name before and after every trial. A separate --pinned run checks
that hard CPU masks are respected.

Run a short comparison in the four-vCPU VM with:

~~~sh
sudo python3 bench/run.py --cpus 4 --workloads cpu mixed sleep memory \
  --ratios 1 2 4 --reps 5 --seconds 3 --out results/4cpu.jsonl
~~~

Repeat after shutting down the VM and changing UTM to two and one vCPUs:

~~~sh
sudo python3 bench/run.py --cpus 2 --out results/2cpu.jsonl
sudo python3 bench/run.py --cpus 1 --out results/1cpu.jsonl
~~~

Each output row contains the kernel release, architecture, boot ID, binary
hashes, CPU topology, scheduler mode, workload, worker ratio, repetition,
measurement values, and scheduler counters. Results are JSON Lines so they can
be aggregated without losing individual repetitions.

## Correctness checks

tests/test_policy.c checks virtual-service arithmetic, migration translation,
bounded credit, weighted averages, and placement costs. tests/test_trace.py
checks migration-aware event pairing, left-edge censoring, latency quantiles,
and queue-spread accounting. The BPF image is loaded in a diskless matching
kernel boot before running the matrix, so verifier errors and sched_ext
registration failures are caught before collecting results.
