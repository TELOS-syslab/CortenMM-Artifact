#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

/* Park every worker before each observation, including its initial stack/affinity. */
static pthread_barrier_t initialized, begin, ready, finish;
static unsigned char *mapping;
static size_t pages, threads;
static enum { BALANCED, FLOOR, STRIDED } layout;
static int pin, cpus[CPU_SETSIZE];
static atomic_int affinity_error;
static void *worker(void *argument) {
    size_t id = (size_t)argument;
    if (pin) {
        cpu_set_t mask;
        CPU_ZERO(&mask);
        CPU_SET(cpus[id], &mask);
        int error = pthread_setaffinity_np(pthread_self(), sizeof(mask), &mask);
        if (error) atomic_store(&affinity_error, error);
    }
    pthread_barrier_wait(&initialized);
    pthread_barrier_wait(&begin);
    if (layout == STRIDED) {
        for (size_t page = id; page < pages; page += threads) mapping[page * 4096] = 1;
    } else {
        size_t count = pages / threads;
        size_t first = id * count;
        if (layout == BALANCED) {
            size_t remainder = pages % threads;
            first += id < remainder ? id : remainder;
            count += id < remainder;
        }
        for (size_t page = first; page < first + count; ++page) mapping[page * 4096] = 1;
    }
    pthread_barrier_wait(&ready);
    pthread_barrier_wait(&finish);
    return NULL;
}
static void handshake(const char *phase) {
    printf("%s %ld\n", phase, (long)getpid());
    fflush(stdout);
    if (getchar() != 'x') { fprintf(stderr, "Missing controller acknowledgement\n"); exit(2); }
}
int main(int argc, char **argv) {
    if (argc != 3 && argc != 5) {
        fprintf(stderr, "Usage: memory_probe THREADS BYTES [contiguous-balanced|contiguous-floor|strided distinct|none]\n");
        return 2;
    }
    char *end;
    threads = strtoul(argv[1], &end, 10);
    if (*end || threads < 1 || threads > 384) return 2;
    size_t bytes = strtoul(argv[2], &end, 10);
    if (*end || bytes < 4096 || bytes % 4096 || bytes > (1ULL << 40)) return 2;
    pages = bytes / 4096;
    if (threads > pages) return 2;
    const char *policy = argc == 5 ? argv[3] : "contiguous-balanced";
    if (!strcmp(policy, "contiguous-balanced")) layout = BALANCED;
    else if (!strcmp(policy, "contiguous-floor")) layout = FLOOR;
    else if (!strcmp(policy, "strided")) layout = STRIDED;
    else return 2;
    const char *affinity = argc == 5 ? argv[4] : "distinct";
    if (!strcmp(affinity, "distinct")) pin = 1;
    else if (strcmp(affinity, "none")) return 2;
    if (pin) {
        cpu_set_t allowed;
        if (sched_getaffinity(0, sizeof(allowed), &allowed)) { perror("sched_getaffinity"); return 1; }
        size_t count = 0;
        for (int cpu = 0; cpu < CPU_SETSIZE; ++cpu) if (CPU_ISSET(cpu, &allowed)) cpus[count++] = cpu;
        if (count < threads) { fprintf(stderr, "Distinct affinity requires at least %zu allowed CPUs\n", threads); return 2; }
        fprintf(stderr, "WORKER_CPUS");
        for (size_t i = 0; i < threads; ++i) fprintf(stderr, " %d", cpus[i]);
        fprintf(stderr, "\n");
    }
    pthread_t *workers = calloc(threads, sizeof(*workers));
    if (!workers || pthread_barrier_init(&initialized, NULL, threads + 1) ||
        pthread_barrier_init(&begin, NULL, threads + 1) ||
        pthread_barrier_init(&ready, NULL, threads + 1) ||
        pthread_barrier_init(&finish, NULL, threads + 1)) return 1;
    for (size_t i = 0; i < threads; ++i) {
        int error = pthread_create(&workers[i], NULL, worker, (void *)i);
        if (error) { errno = error; perror("pthread_create"); return 1; }
    }
    pthread_barrier_wait(&initialized);
    if ((errno = atomic_load(&affinity_error))) { perror("pthread_setaffinity_np"); return 1; }
    handshake("BASELINE");
    mapping = mmap((void *)0x100000000ULL, bytes, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (mapping == MAP_FAILED) { perror("mmap"); return 1; }
    /* Request base pages without altering global host/guest THP settings. */
    int advice = madvise(mapping, bytes, MADV_NOHUGEPAGE);
    fprintf(stderr, "NOHUGEPAGE_ADVICE_ERRNO %d\n", advice ? errno : 0);
    pthread_barrier_wait(&begin);
    pthread_barrier_wait(&ready);
    handshake("READY");
    pthread_barrier_wait(&finish);
    for (size_t i = 0; i < threads; ++i) if (pthread_join(workers[i], NULL)) return 1;
    if (munmap(mapping, bytes)) { perror("munmap"); return 1; }
    free(workers);
    puts("MEMORY_PROBE_PASS");
    return 0;
}
