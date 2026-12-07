// SPDX-License-Identifier: GPL-2.0-only
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wmissing-declarations"
#include "vmlinux.h"
#pragma clang diagnostic pop
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include "policy.h"

char LICENSE[] SEC("license") = "GPL";
const volatile unsigned int nr_cpus = 1;
const volatile unsigned int penalty = 1;
struct cpu_state cpus[MAX_CPUS];
int exit_kind;
char exit_reason[128];

/* These kfunc signatures target the Ubuntu 7.0 guest. */
extern s32 scx_bpf_create_dsq(u64 id, s32 node) __ksym;
extern s32 scx_bpf_dsq_nr_queued(u64 id) __ksym;
extern s32 scx_bpf_task_cpu(const struct task_struct *p) __ksym;
extern bool bpf_cpumask_test_cpu(u32 cpu, const struct cpumask *mask) __ksym;
extern void scx_bpf_kick_cpu(s32 cpu, u64 flags) __ksym;
extern void scx_bpf_dsq_insert(struct task_struct *p, u64 id, u64 slice, u64 flags) __ksym;
extern void scx_bpf_dsq_insert_vtime(struct task_struct *p, u64 id, u64 slice, u64 deadline, u64 flags) __ksym;
extern bool scx_bpf_dsq_move_to_local(u64 id) __ksym;
extern int bpf_iter_scx_dsq_new(struct bpf_iter_scx_dsq *it, u64 id, u64 flags) __ksym;
extern struct task_struct *bpf_iter_scx_dsq_next(struct bpf_iter_scx_dsq *it) __ksym;
extern void bpf_iter_scx_dsq_destroy(struct bpf_iter_scx_dsq *it) __ksym;
extern bool scx_bpf_dsq_move(struct bpf_iter_scx_dsq *it, struct task_struct *p, u64 id, u64 flags) __ksym;

struct task_state {
	u64 vruntime, exec_start;
	u32 weight;
	s32 domain, last_cpu, hint;
	bool sleeping, executing;
};
struct {
	__uint(type, BPF_MAP_TYPE_TASK_STORAGE);
	__uint(map_flags, BPF_F_NO_PREALLOC);
	__type(key, int);
	__type(value, struct task_state);
} tasks SEC(".maps");

static __always_inline bool valid_cpu(s32 cpu)
{
	return (u32)cpu < MAX_CPUS && (u32)cpu < nr_cpus;
}

static __always_inline s32 choose_cpu(struct task_struct *p, s32 previous, s32 fallback)
{
	u32 best_score = ~0U;
	s32 best = fallback;
	/* Equal-cost ties start at a stable task-specific CPU in both modes. */
	u32 start = (u32)p->pid % (nr_cpus ? nr_cpus : 1);
	for (u32 i = 0; i < MAX_CPUS; i++) {
		if (i >= nr_cpus)
			break;
		u32 c = start + i;
		if (c >= nr_cpus)
			c -= nr_cpus;
		if (c >= MAX_CPUS || !bpf_cpumask_test_cpu(c, p->cpus_ptr))
			continue;
		s32 queued = scx_bpf_dsq_nr_queued(c);
		if (queued < 0)
			continue;
		u32 cost = placement_cost(queued + cpus[c].busy, c, previous, penalty);
		if (cost < best_score) {
			best = c;
			best_score = cost;
		}
	}
	return best;
}

SEC("struct_ops.s/aff_init_task")
s32 BPF_PROG(aff_init_task, struct task_struct *p, struct scx_init_task_args *args)
{
	struct task_state *t = bpf_task_storage_get(&tasks, p, 0, BPF_LOCAL_STORAGE_GET_F_CREATE);
	if (!t)
		return -12; /* ENOMEM */
	t->domain = t->last_cpu = t->hint = -1;
	return 0;
}

SEC("struct_ops/aff_select")
s32 BPF_PROG(aff_select, struct task_struct *p, s32 prev, u64 flags)
{
	struct task_state *t = bpf_task_storage_get(&tasks, p, 0, 0);
	if (!t)
		return prev;
	t->hint = choose_cpu(p, t->last_cpu, prev);
	return t->hint;
}

static __always_inline void enter_domain(struct task_state *t, u32 cpu, u64 request)
{
	s32 old = t->domain;
	u64 dest = cpus[cpu].clock;
	if ((u32)old >= MAX_CPUS)
		t->vruntime = dest;
	else if (old != (s32)cpu)
		t->vruntime = translate_time(t->vruntime, cpus[old].clock, dest, request);
	else if (t->sleeping && (s64)(t->vruntime - dest) < -(s64)request)
		t->vruntime = dest - request;
	t->domain = cpu;
	t->sleeping = false;
}

SEC("struct_ops/aff_enqueue")
void BPF_PROG(aff_enqueue, struct task_struct *p, u64 flags)
{
	struct task_state *t = bpf_task_storage_get(&tasks, p, 0, 0);
	if (!t)
		goto global;
	s32 cpu = t->hint;
	t->hint = -1;
	if (!valid_cpu(cpu) || !bpf_cpumask_test_cpu(cpu, p->cpus_ptr))
		cpu = choose_cpu(p, t->last_cpu, scx_bpf_task_cpu(p));
	if (!valid_cpu(cpu) || !bpf_cpumask_test_cpu(cpu, p->cpus_ptr))
		goto global;
	t->weight = p->scx.weight;
	u64 request = virtual_service(SLICE_NS, t->weight);
	enter_domain(t, cpu, request);
	scx_bpf_dsq_insert_vtime(p, cpu, SLICE_NS, t->vruntime + request, flags);
	scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE);
	/* A sleeper can free its CPU after other tasks have already been placed.
	 * Give a second idle CPU a chance to take queued work. */
	if (cpus[cpu].busy || scx_bpf_dsq_nr_queued(cpu) > 1) {
		for (u32 i = 0; i < MAX_CPUS && i < nr_cpus; i++) {
			if (i != (u32)cpu && !cpus[i].busy && !scx_bpf_dsq_nr_queued(i) &&
			    bpf_cpumask_test_cpu(i, p->cpus_ptr)) {
				scx_bpf_kick_cpu(i, SCX_KICK_IDLE);
				break;
			}
		}
	}
	return;
global:
	/* The kernel applies the allowed mask when consuming its global DSQ. */
	scx_bpf_dsq_insert(p, SCX_DSQ_GLOBAL, SLICE_NS, flags);
}

static __always_inline u64 current_vruntime(struct task_state *t, struct task_struct *p)
{
	return t->vruntime + virtual_service(p->se.sum_exec_runtime - t->exec_start, t->weight);
}

/* With no runnable local task, the transferred worker is the sole candidate
 * on arrival. running() translates its virtual time before charging service. */
static __noinline bool pull_to_idle(u32 dst)
{
	for (u32 step = 1; step < MAX_CPUS && step < nr_cpus; step++) {
		u32 src = dst + step;
		if (src >= nr_cpus)
			src -= nr_cpus;
		if (src >= MAX_CPUS)
			continue;
		s32 n = scx_bpf_dsq_nr_queued(src);
		if (n < 1 || (n == 1 && !cpus[src].busy))
			continue;
		struct bpf_iter_scx_dsq it;
		struct task_struct *p;
		u32 count = 0;
		bool moved = false;
		bpf_iter_scx_dsq_new(&it, src, 0);
		while ((p = bpf_iter_scx_dsq_next(&it)) && count++ < SCAN_LIMIT) {
			if (bpf_cpumask_test_cpu(dst, p->cpus_ptr) &&
			    scx_bpf_dsq_move(&it, p, SCX_DSQ_LOCAL, 0)) {
				moved = true;
				break;
			}
		}
		bpf_iter_scx_dsq_destroy(&it);
		if (moved)
			return true;
	}
	return false;
}

SEC("struct_ops/aff_dispatch")
void BPF_PROG(aff_dispatch, s32 cpu, struct task_struct *prev)
{
	if (!valid_cpu(cpu))
		return;
	struct cpu_state *c = &cpus[cpu];
	struct bpf_iter_scx_dsq it;
	struct task_struct *p;
	u64 anchor = c->clock, prev_v = 0, prev_d = 0;
	s64 sum = 0;
	u32 weights = 0, count = 0;
	bool have_prev = false, moved = false;

	/* The current task can still be runnable when its slice expires. Include
	 * its uncharged service, otherwise two unequal weights can just alternate. */
	if (prev && (prev->scx.flags & SCX_TASK_QUEUED)) {
		struct task_state *t = bpf_task_storage_get(&tasks, prev, 0, 0);
		if (t && t->executing) {
			have_prev = true;
			prev_v = current_vruntime(t, prev);
			prev_d = prev_v + virtual_service(SLICE_NS, t->weight);
			weights = t->weight;
			sum = clamp_offset(prev_v - anchor, MAX_OFFSET) * weights;
		}
	}
	bpf_iter_scx_dsq_new(&it, cpu, 0);
	while ((p = bpf_iter_scx_dsq_next(&it))) {
		if (++count > SCAN_LIMIT)
			break;
		struct task_state *t = bpf_task_storage_get(&tasks, p, 0, 0);
		if (t) {
			sum += clamp_offset(t->vruntime - anchor, MAX_OFFSET) * t->weight;
			weights += t->weight;
		}
	}
	bpf_iter_scx_dsq_destroy(&it);
	if (count > SCAN_LIMIT)
		goto fallback;
	u64 average = anchor + average_offset(sum, weights);
	if (weights && (s64)(average - anchor) > 0)
		c->clock = average;
	bool keep = have_prev && (s64)(prev_v - average) <= 0;

	/* The DSQ is already in deadline order. The first eligible entry wins.
	 * A second iterator tolerates concurrent wakeups and dequeues. */
	count = 0;
	bpf_iter_scx_dsq_new(&it, cpu, 0);
	while ((p = bpf_iter_scx_dsq_next(&it)) && count++ < SCAN_LIMIT) {
		struct task_state *t = bpf_task_storage_get(&tasks, p, 0, 0);
		if (!t || (s64)(t->vruntime - average) > 0) {
			c->skipped++;
			continue;
		}
		if (keep && (s64)(prev_d - p->scx.dsq_vtime) < 0)
			break;
		if (scx_bpf_dsq_move(&it, p, SCX_DSQ_LOCAL, 0)) {
			moved = true;
			break;
		}
	}
	bpf_iter_scx_dsq_destroy(&it);
	if (moved) {
		c->dispatched++;
		return;
	}
	if (keep && prev) {
		prev->scx.slice = SLICE_NS;
		c->kept++;
		return;
	}
fallback:
	if (scx_bpf_dsq_move_to_local(cpu))
		c->fallback++;
	else if (!have_prev && pull_to_idle(cpu))
		c->pulls++;
}

SEC("struct_ops/aff_running")
void BPF_PROG(aff_running, struct task_struct *p)
{
	u32 cpu = scx_bpf_task_cpu(p);
	if (cpu >= MAX_CPUS)
		return;
	struct task_state *t = bpf_task_storage_get(&tasks, p, 0, 0);
	cpus[cpu].busy = 1;
	if (t) {
		if (t->last_cpu >= 0 && t->last_cpu != (s32)cpu)
			cpus[cpu].migrations++;
		t->weight = p->scx.weight;
		enter_domain(t, cpu, virtual_service(SLICE_NS, t->weight));
		t->last_cpu = cpu;
		t->exec_start = p->se.sum_exec_runtime;
		t->executing = true;
	}
}

SEC("struct_ops/aff_stopping")
void BPF_PROG(aff_stopping, struct task_struct *p, bool runnable)
{
	u32 cpu = scx_bpf_task_cpu(p);
	if (cpu >= MAX_CPUS)
		return;
	cpus[cpu].busy = 0;
	struct task_state *t = bpf_task_storage_get(&tasks, p, 0, 0);
	if (t && t->executing) {
		t->vruntime = current_vruntime(t, p);
		t->executing = false;
		t->sleeping = !runnable;
	}
}

SEC("struct_ops.s/aff_init")
s32 BPF_PROG(aff_init)
{
	for (u32 cpu = 0; cpu < MAX_CPUS && cpu < nr_cpus; cpu++) {
		s32 err = scx_bpf_create_dsq(cpu, -1);
		if (err)
			return err;
	}
	return 0;
}

SEC("struct_ops/aff_exit")
void BPF_PROG(aff_exit, struct scx_exit_info *ei)
{
	if (ei->msg)
		bpf_probe_read_kernel_str(exit_reason, sizeof(exit_reason), ei->msg);
	exit_kind = ei->kind;
}

SEC(".struct_ops.link")
struct sched_ext_ops affinity_ops = {
	.select_cpu = (void *)aff_select,
	.enqueue = (void *)aff_enqueue,
	.dispatch = (void *)aff_dispatch,
	.running = (void *)aff_running,
	.stopping = (void *)aff_stopping,
	.init_task = (void *)aff_init_task,
	.init = (void *)aff_init,
	.exit = (void *)aff_exit,
	.timeout_ms = 5000,
	.name = "affinity_eevdf",
};
