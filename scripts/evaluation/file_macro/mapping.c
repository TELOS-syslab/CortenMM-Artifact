// Separate diagnostic launches only. Exclude the client and dynamic loader.
// The parent reads the counters even if httpd is stopped by a signal.
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdatomic.h>
#include <stdint.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static _Atomic uint64_t *counts;

__attribute__((constructor)) static void start(void) {
    int fd = open("/tmp/mapcounts", O_RDWR);
    void *mem = (void *)syscall(SYS_mmap, NULL, 4096, PROT_READ | PROT_WRITE,
                                MAP_SHARED, fd, 0);
    if (mem == MAP_FAILED) _exit(71);
    close(fd);
    counts = mem;
}

static uint64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

void *mmap(void *addr, size_t len, int prot, int flags, int fd, off_t off) {
    uint64_t before = now();
    void *p = (void *)syscall(SYS_mmap, addr, len, prot, flags, fd, off);
    if (counts && p != MAP_FAILED && !(flags & MAP_ANONYMOUS)) {
        uint64_t duration = now() - before;
        counts[0]++;
        counts[1] += duration;
        if (len == 65536) counts[4]++;
    }
    return p;
}

int munmap(void *addr, size_t len) {
    uint64_t before = now();
    int result = syscall(SYS_munmap, addr, len);
    if (counts && !result) {
        uint64_t duration = now() - before;
        counts[2]++;
        counts[3] += duration;
    }
    return result;
}
