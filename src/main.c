// SPDX-License-Identifier: GPL-2.0-only
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <bpf/libbpf.h>
#include "policy.h"
#include "affinity.skel.h"

static volatile sig_atomic_t stopping;
static void stop(int sig) { (void)sig; stopping = 1; }

static int online_count(void)
{
	FILE *f = fopen("/sys/devices/system/cpu/online", "r");
	char buf[64], expected[16];
	if (!f)
		return 0;
	int ok = fgets(buf, sizeof(buf), f) != NULL;
	fclose(f);
	if (!ok)
		return 0;
	buf[strcspn(buf, "\n")] = 0;
	for (int n = 1; n <= MAX_CPUS; n++) {
		if (n == 1)
			strcpy(expected, "0");
		else
			snprintf(expected, sizeof(expected), "0-%d", n - 1);
		if (!strcmp(buf, expected))
			return n;
	}
	return 0;
}

int main(int argc, char **argv)
{
	char *end;
	long penalty_value = 1;
	if (argc == 3 && !strcmp(argv[1], "--penalty")) {
		errno = 0;
		penalty_value = strtol(argv[2], &end, 10);
		if (errno || end == argv[2] || *end || penalty_value < 0 || penalty_value > 64)
			goto usage;
	} else if (argc != 1) {
usage:
		fprintf(stderr, "usage: %s [--penalty 0..64]\n", argv[0]);
		return 2;
	}
	int n = online_count();
	if (!n) {
		fprintf(stderr, "Expected 1–4 online vCPUs numbered from 0.\n");
		return 1;
	}
	signal(SIGINT, stop);
	signal(SIGTERM, stop);
	struct affinity_bpf *skel = affinity_bpf__open();
	if (!skel) {
		perror("open scheduler");
		return 1;
	}
	skel->rodata->nr_cpus = n;
	skel->rodata->penalty = penalty_value;
	int err = affinity_bpf__load(skel);
	if (err)
		goto out;
	struct bpf_link *link = bpf_map__attach_struct_ops(skel->maps.affinity_ops);
	if (!link) {
		err = -errno;
		goto out;
	}
	printf("ready name=affinity_eevdf cpus=%d penalty=%ld slice_ns=%llu\n",
	       n, penalty_value, SLICE_NS);
	fflush(stdout);
	while (!stopping && !skel->bss->exit_kind)
		usleep(50000);
	if (skel->bss->exit_kind) {
		fprintf(stderr, "Kernel detached scheduler: kind=%d %s\n",
			skel->bss->exit_kind, skel->bss->exit_reason);
		err = -ECANCELED;
	}
	bpf_link__destroy(link);
	for (int i = 0; i < n; i++) {
		const struct cpu_state *s = &skel->bss->cpus[i];
		printf("cpu=%d dispatched=%llu kept=%llu skipped_ineligible=%llu "
		       "fallback=%llu migrations_in=%llu pulls=%llu\n", i, s->dispatched,
		       s->kept, s->skipped, s->fallback, s->migrations, s->pulls);
	}
out:
	if (err)
		fprintf(stderr, "scheduler: %s\n", strerror(-err));
	affinity_bpf__destroy(skel);
	return err != 0;
}
