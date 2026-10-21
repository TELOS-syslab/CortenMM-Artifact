#define _GNU_SOURCE
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <sched.h>
#include <time.h>

static int64_t nanos(struct timespec value)
{
    return value.tv_sec * INT64_C(1000000000) + value.tv_nsec;
}

static uint64_t cycles(void)
{
    unsigned low, high;
    __asm__ volatile("lfence; rdtsc" : "=a"(low), "=d"(high) : : "memory");
    return ((uint64_t)high << 32) | low;
}

int main(void)
{
    struct timespec start, finish, delay = { .tv_sec = 0, .tv_nsec = 200000000 };
    for (int sample = 0; sample < 5; sample++) {
        if (clock_gettime(CLOCK_MONOTONIC, &start)) return 1;
        uint64_t first = cycles();
        if (nanosleep(&delay, NULL)) return 1;
        uint64_t last = cycles();
        if (clock_gettime(CLOCK_MONOTONIC, &finish)) return 1;
        int64_t elapsed = (finish.tv_sec - start.tv_sec) * INT64_C(1000000000)
                          + finish.tv_nsec - start.tv_nsec;
        if (elapsed <= 0 || last <= first) return 1;
        printf("{\"sample\":%d,\"elapsed_ns\":%" PRId64 ",\"tsc_cycles\":%" PRIu64
               ",\"estimated_tsc_hz\":%.0f}\n", sample, elapsed, last - first,
               (double)(last - first) * 1e9 / elapsed);
    }
    cpu_set_t original, one;
    if (sched_getaffinity(0, sizeof(original), &original)) return 1;
    int64_t previous_realtime = -1, previous_monotonic = -1;
    int hops = 0;
    delay.tv_nsec = 2000000;
    for (int round = 0; round < 3; round++) {
        for (int cpu = 0; cpu < CPU_SETSIZE; cpu++) {
            if (!CPU_ISSET(cpu, &original)) continue;
            CPU_ZERO(&one);
            CPU_SET(cpu, &one);
            if (sched_setaffinity(0, sizeof(one), &one)) return 1;
            if (nanosleep(&delay, NULL)) return 1;
            if (clock_gettime(CLOCK_REALTIME_COARSE, &start)) return 1;
            if (clock_gettime(CLOCK_MONOTONIC_COARSE, &finish)) return 1;
            if (nanos(start) < previous_realtime || nanos(finish) < previous_monotonic) {
                fprintf(stderr, "Coarse clock moved backwards on CPU %d\n", cpu);
                return 1;
            }
            previous_realtime = nanos(start);
            previous_monotonic = nanos(finish);
            hops++;
        }
    }
    if (sched_setaffinity(0, sizeof(original), &original)) return 1;
    printf("COARSE_CLOCK_PASS: %d affinity hops without backwards time\n", hops);
    return 0;
}
