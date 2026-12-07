// SPDX-License-Identifier: GPL-2.0-only
#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

enum kind { CPU, SLEEPER, MEMORY };
struct job {
	enum kind kind;
	uint32_t value, lines;
	unsigned char *memory;
	uint64_t units, seen_cpus;
};

static uint64_t now(clockid_t clock)
{
	struct timespec t;
	if (clock_gettime(clock, &t)) { perror("clock_gettime"); exit(1); }
	return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void until(uint64_t when)
{
	struct timespec t = { when / 1000000000, when % 1000000000 };
	int err;
	do { err = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL); } while (err == EINTR);
	if (err) { errno = err; perror("clock_nanosleep"); exit(1); }
}

static long migrations(void)
{
	char line[256];
	long n = -1;
	FILE *f = fopen("/proc/self/sched", "r");
	if (!f) { perror("/proc/self/sched"); exit(1); }
	while (fgets(line, sizeof(line), f))
		if (sscanf(line, "se.nr_migrations : %ld", &n) == 1)
			break;
	fclose(f);
	if (n < 0) { fputs("missing task migration counter\n", stderr); exit(1); }
	return n;
}

static void run(struct job *j, uint64_t end, uint64_t period)
{
	uint64_t release = now(CLOCK_MONOTONIC);
	while (now(CLOCK_MONOTONIC) < end) {
		int cpu = sched_getcpu();
		if (cpu >= 0 && cpu < 64)
			j->seen_cpus |= UINT64_C(1) << cpu;
		uint32_t x = j->value;
		unsigned count = j->kind == SLEEPER ? 32768 : 4096;
		for (unsigned i = 0; i < count; i++) {
			x = x * 1664525U + 1013904223U;
			if (j->kind == MEMORY)
				j->memory[64ULL * ((x >> 8) % j->lines)]++;
		}
		j->value = x;
		j->units += count;
		if (j->kind == SLEEPER) {
			release += period;
			uint64_t actual = now(CLOCK_MONOTONIC);
			if (release < actual)
				release += ((actual - release) / period + 1) * period;
			until(release < end ? release : end);
		}
	}
}

/* Controller sends a common warmup/start/end (CLOCK_MONOTONIC ns) on stdin. */
int main(int argc, char **argv)
{
	if (argc != 5) return 2;
	struct job j = { .value = strtoul(argv[2], NULL, 10) };
	if (!strcmp(argv[1], "sleep")) j.kind = SLEEPER;
	else if (!strcmp(argv[1], "memory")) j.kind = MEMORY;
	else if (strcmp(argv[1], "cpu")) return 2;
	unsigned long kib = strtoul(argv[3], NULL, 10), us = strtoul(argv[4], NULL, 10);
	if (kib < 1 || kib > 32768 || us < 100 || us > 1000000) return 2;
	if (j.kind == MEMORY) {
		j.lines = kib * 16;
		j.memory = malloc(kib * 1024);
		if (!j.memory) return 1;
		memset(j.memory, 1, kib * 1024);
	}
	puts("ready");
	fflush(stdout);
	uint64_t warm, start, end;
	if (scanf("%" SCNu64 " %" SCNu64 " %" SCNu64, &warm, &start, &end) != 3 ||
	    warm > start || start >= end) return 2;
	until(warm);
	run(&j, start, us * 1000);
	j.units = j.seen_cpus = 0;
	struct rusage a, b;
	long first_migration = migrations();
	getrusage(RUSAGE_SELF, &a);
	uint64_t initial_cpu = now(CLOCK_THREAD_CPUTIME_ID);
	run(&j, end, us * 1000);
	uint64_t cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - initial_cpu;
	getrusage(RUSAGE_SELF, &b);
	long moved = migrations() - first_migration;
	unsigned checksum = j.value;
	for (uint32_t i = 0; i < j.lines; i++)
		checksum += j.memory[64ULL * i];
	printf("{\"units\":%" PRIu64 ",\"cpu_ns\":%" PRIu64 ",\"migrations\":%ld,"
	       "\"switches\":%ld,\"seen_cpus\":%" PRIu64 ",\"checksum\":%u}\n",
	       j.units, cpu_ns, moved, b.ru_nvcsw+b.ru_nivcsw-a.ru_nvcsw-a.ru_nivcsw,
	       j.seen_cpus, checksum);
	free(j.memory);
	return 0;
}
