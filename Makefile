CC ?= cc
CLANG ?= clang-21
BPFTOOL ?= bpftool
BTF ?= /sys/kernel/btf/vmlinux
CPPFLAGS += -Isrc -Ibuild
CFLAGS += -O2 -g -Wall -Wextra
.DELETE_ON_ERROR:
.PHONY: all test

all: build/affinity_eevdf build/worker

build:
	mkdir -p $@

build/vmlinux.h: $(BTF) | build
	$(BPFTOOL) btf dump file $< format c > $@.tmp && mv $@.tmp $@

build/affinity.bpf.o: src/affinity.bpf.c src/policy.h build/vmlinux.h
	$(CLANG) -target bpf -mcpu=v3 -O2 -g -Wall -Werror -DBPF_NO_KFUNC_PROTOTYPES $(CPPFLAGS) -c $< -o $@

build/affinity.skel.h: build/affinity.bpf.o
	$(BPFTOOL) gen skeleton $< > $@.tmp && mv $@.tmp $@

build/affinity_eevdf: src/main.c src/policy.h build/affinity.skel.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $< -o $@ $$(pkg-config --cflags --libs libbpf) -lelf -lz

build/test_policy: tests/test_policy.c src/policy.h | build
	$(CC) $(CPPFLAGS) $(CFLAGS) $< -o $@

build/worker: bench/worker.c | build
	$(CC) $(CFLAGS) $< -o $@

test: build/test_policy
	./build/test_policy
	python3 -m unittest discover -s tests -p 'test_*.py'
