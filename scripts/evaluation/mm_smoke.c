#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

/* Functional regression test, never a performance measurement. */
#define PAGE 4096
#define WORKERS 8
#define LOOPS 100

#define CHECK(expr) do { \
    if (!(expr)) { \
        fprintf(stderr, "FAIL %s:%d: %s (errno=%d)\n", __FILE__, __LINE__, #expr, errno); \
        exit(1); \
    } \
} while (0)

static unsigned char *arena;

static void *worker(void *arg)
{
    size_t id = (size_t)arg;
    unsigned char *slot = arena + id * 4 * PAGE;
    for (int repeat = 0; repeat < LOOPS; repeat++) {
        unsigned char pattern = (unsigned char)(id + repeat);
        CHECK(mmap(slot, 4 * PAGE, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) == slot);
        memset(slot, pattern, 4 * PAGE);
        CHECK(mprotect(slot + PAGE, 2 * PAGE, PROT_READ) == 0);
        for (size_t byte = 0; byte < 4 * PAGE; byte++)
            CHECK(slot[byte] == pattern);
        CHECK(mprotect(slot + PAGE, 2 * PAGE, PROT_READ | PROT_WRITE) == 0);
        memset(slot + PAGE, pattern ^ 0xff, 2 * PAGE);
        CHECK(munmap(slot + PAGE, 2 * PAGE) == 0);
        CHECK(mmap(slot + PAGE, 2 * PAGE, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) == slot + PAGE);
        CHECK(slot[PAGE] == 0 && slot[3 * PAGE - 1] == 0);
        CHECK(slot[0] == pattern && slot[4 * PAGE - 1] == pattern);
    }
    return NULL;
}

int main(void)
{
    CHECK(sysconf(_SC_PAGESIZE) == PAGE);
    unsigned char *ptr = mmap(NULL, 4 * PAGE, PROT_READ | PROT_WRITE,
                              MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(ptr != MAP_FAILED);
    memset(ptr, 0x5a, 4 * PAGE);
    errno = 0;
    CHECK(mmap(ptr, PAGE, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE,
               -1, 0) == MAP_FAILED);
    CHECK(errno == EEXIST);
    CHECK(ptr[0] == 0x5a);
    ptr = mremap(ptr, 4 * PAGE, 16 * PAGE, MREMAP_MAYMOVE);
    CHECK(ptr != MAP_FAILED);
    for (size_t byte = 0; byte < 16 * PAGE; byte++)
        CHECK(ptr[byte] == (byte < 4 * PAGE ? 0x5a : 0));
    pid_t child = fork();
    CHECK(child >= 0);
    if (child == 0) {
        ptr[0] = 0x33;
        CHECK(mprotect(ptr + PAGE, PAGE, PROT_READ) == 0);
        CHECK(ptr[PAGE] == 0x5a);
        _exit(0);
    }
    int status;
    CHECK(waitpid(child, &status, 0) == child);
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    CHECK(ptr[0] == 0x5a);
    CHECK(munmap(ptr, 16 * PAGE) == 0);

    int fd = memfd_create("corten-mm-smoke", 0);
    CHECK(fd >= 0);
    CHECK(ftruncate(fd, 2 * PAGE) == 0);
    unsigned char *shared = mmap(NULL, 2 * PAGE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    CHECK(shared != MAP_FAILED);
    child = fork();
    CHECK(child >= 0);
    if (child == 0) {
        shared[PAGE] = 0x42;
        _exit(0);
    }
    CHECK(waitpid(child, &status, 0) == child);
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    CHECK(shared[PAGE] == 0x42);
    CHECK(munmap(shared, 2 * PAGE) == 0);
    CHECK(close(fd) == 0);

    arena = mmap(NULL, WORKERS * 4 * PAGE, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(arena != MAP_FAILED);
    pthread_t threads[WORKERS];
    for (size_t i = 0; i < WORKERS; i++)
        CHECK(pthread_create(&threads[i], NULL, worker, (void *)i) == 0);
    for (size_t i = 0; i < WORKERS; i++)
        CHECK(pthread_join(threads[i], NULL) == 0);
    CHECK(munmap(arena, WORKERS * 4 * PAGE) == 0);
    printf("MM_SMOKE_PASS: fixed/noreplace, partial protection/unmap, remap, COW, shared fork, %d threads x %d reuse loops\n", WORKERS, LOOPS);
    return 0;
}
