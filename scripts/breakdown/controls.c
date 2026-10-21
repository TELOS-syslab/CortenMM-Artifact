// SPDX-License-Identifier: MPL-2.0
// Diagnostic controls. Build: cc -O2 -Wall -Wextra controls.c -o controls
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static uint64_t ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) { perror("clock_gettime"); exit(1); }
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static uint64_t cpu_ns(const struct rusage *r) {
    return ((uint64_t)r->ru_utime.tv_sec + r->ru_stime.tv_sec) * 1000000000
           + ((uint64_t)r->ru_utime.tv_usec + r->ru_stime.tv_usec) * 1000;
}
static void busy(uint64_t duration) {
    volatile uint64_t x = 1;
    uint64_t stop = ns() + duration;
    while (ns() < stop) for (int i = 0; i < 1000; ++i) x = x * 33 + 7;
}
int main(int argc, char **argv) {
    if (argc < 2 || argc > 3) { fprintf(stderr, "usage: controls cpu|fault|mmap|sleep|fork|failure [memory_repeats]\n"); return 2; }
    int repeats = argc == 3 ? atoi(argv[2]) : 128;
    if (repeats < 1 || repeats > 4096) return 2;
    struct rusage before, after, children_before, children;
    if (getrusage(RUSAGE_SELF, &before) || getrusage(RUSAGE_CHILDREN, &children_before)) return 1;
    uint64_t start = ns();
    if (!strcmp(argv[1], "cpu")) busy(500000000);
    else if (!strcmp(argv[1], "sleep")) {
        busy(30000000);
        struct timespec delay = { .tv_sec = 0, .tv_nsec = 500000000 };
        while (nanosleep(&delay, &delay) && errno == EINTR) {}
    } else if (!strcmp(argv[1], "fork")) {
        pid_t child = fork();
        if (child < 0) return 1;
        if (!child) { busy(300000000); _exit(0); }
        busy(300000000);
        int status;
        if (waitpid(child, &status, 0) != child || status) return 1;
    } else if (!strcmp(argv[1], "fault") || !strcmp(argv[1], "mmap")) {
        for (int repeat = 0; repeat < repeats; ++repeat) {
            size_t len = 16 * 1024 * 1024;
            char *p = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
            if (p == MAP_FAILED) return 1;
            if (!strcmp(argv[1], "fault")) for (size_t i = 0; i < len; i += 4096) p[i] = 1;
            if (mprotect(p, len, PROT_READ) || madvise(p, len, MADV_DONTNEED) || munmap(p, len)) return 1;
        }
    } else if (!strcmp(argv[1], "failure")) {
        for (int i = 0; i < 10000; ++i) {
            if (mmap(NULL, 0, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0) != MAP_FAILED) return 1;
            if (munmap((void *)1, 4096) != -1) return 1;
        }
    } else return 2;
    uint64_t end = ns();
    if (getrusage(RUSAGE_SELF, &after) || getrusage(RUSAGE_CHILDREN, &children)) return 1;
    printf("{\"control\":\"%s\",\"region_wall_ns\":%llu,\"region_cpu_ns\":%llu,\"child_cpu_ns\":%llu,\"minor_faults\":%ld}\n",
           argv[1], (unsigned long long)(end-start), (unsigned long long)(cpu_ns(&after)-cpu_ns(&before)),
           (unsigned long long)(cpu_ns(&children)-cpu_ns(&children_before)), after.ru_minflt-before.ru_minflt);
    return 0;
}
