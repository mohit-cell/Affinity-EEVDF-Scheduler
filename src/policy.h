/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef AFFINITY_POLICY_H
#define AFFINITY_POLICY_H

#define MAX_CPUS 4
#define SCAN_LIMIT 64
#define NORMAL_WEIGHT 100U
#define SLICE_NS 3000000ULL
/* Leaves ample room for 65 products with sched_ext weights up to 10000. */
#define MAX_OFFSET (1LL << 40)

static inline unsigned long long virtual_service(unsigned long long ns, unsigned int weight)
{
	return ns * NORMAL_WEIGHT / (weight ? weight : 1);
}

static inline long long clamp_offset(long long value, long long limit)
{
	if (value < -limit)
		return -limit;
	return value > limit ? limit : value;
}

/* Unsigned clocks wrap naturally. Signed differences give a local ordering. */
static inline unsigned long long translate_time(unsigned long long vruntime,
		unsigned long long source, unsigned long long dest, long long credit_limit)
{
	return dest + clamp_offset((long long)(vruntime - source), credit_limit);
}

static inline long long average_offset(long long sum, unsigned int weights)
{
	if (!weights)
		return 0;
	/* Floor division matters for eligibility when the average is negative. */
	if (sum < 0)
		return -(long long)(((unsigned long long)-sum + weights - 1) / weights);
	return (unsigned long long)sum / weights;
}

static inline unsigned int placement_cost(unsigned int load, int cpu,
		int previous, unsigned int penalty)
{
	return load + (previous >= 0 && cpu != previous ? penalty : 0);
}

struct cpu_state {
	unsigned long long clock, dispatched, kept, skipped, fallback, migrations, pulls;
	unsigned int busy;
} __attribute__((aligned(64)));
#endif
