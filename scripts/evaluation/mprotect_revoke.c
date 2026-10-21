#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <setjmp.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

/* Private correctness regression; never a performance measurement.
 * No syscall or voluntary yield occurs between the worker's writable warm
 * access and its forbidden store. Keep the control words off the test page.
 */
#define ITERATIONS 256
#define DEADLINE_SECONDS 30

#define CHECK(expr) do { \
    if (!(expr)) { \
        fprintf(stderr, "MPROTECT_REVOKE_FAIL line=%d check=%s errno=%d\n", \
                __LINE__, #expr, errno); \
        exit(1); \
    } \
} while (0)

struct test_state {
    volatile unsigned char *page;
    int worker_cpu;
    atomic_uint start;
    atomic_uint warmed;
    atomic_uint revoked;
    atomic_uint finished;
    unsigned faults; /* Worker owns this; main reads only after pthread_join. */
};

static _Thread_local sigjmp_buf fault_return;
static _Thread_local volatile sig_atomic_t armed;
static _Thread_local volatile sig_atomic_t caught;
static _Thread_local _Atomic(void *) fault_address;

static void protection_fault(int signal_number, siginfo_t *info, void *context)
{
    (void)context;
    if (signal_number == SIGSEGV && armed == 1 && caught == 0 &&
        info->si_code == SEGV_ACCERR &&
        info->si_addr == atomic_load_explicit(&fault_address, memory_order_relaxed)) {
        armed = 0;
        caught = 1;
        siglongjmp(fault_return, 1);
    }

    /* An unrelated fault is fatal, including faults in the controller. */
    static const char message[] = "MPROTECT_REVOKE_FAIL unexpected SIGSEGV\n";
    if (write(STDERR_FILENO, message, sizeof(message) - 1) != (ssize_t)(sizeof(message) - 1))
        _exit(3);
    _exit(2);
}

static void pin_here(int cpu)
{
    cpu_set_t one, actual;
    unsigned current_cpu;
    const struct timespec delay = { .tv_sec = 0, .tv_nsec = 1000000 };
    CPU_ZERO(&one);
    CPU_SET(cpu, &one);
    CHECK(sched_setaffinity(0, sizeof(one), &one) == 0);
    CHECK(syscall(SYS_getcpu, &current_cpu, NULL, NULL) == 0);
    /* Corten stores the mask without immediate migration. A blocking sleep
     * lets wakeup choose an allowed CPU. If the timer fires before dequeue,
     * retry with a bound; all of this precedes the worker's warm access.
     * Use the syscall, not libc's potentially cached/vDSO CPU lookup.
     */
    for (unsigned attempt = 0; current_cpu != (unsigned)cpu && attempt < 1000;
         attempt++) {
        CHECK(nanosleep(&delay, NULL) == 0);
        CHECK(syscall(SYS_getcpu, &current_cpu, NULL, NULL) == 0);
    }
    CHECK(sched_getaffinity(0, sizeof(actual), &actual) == 0);
    CHECK(CPU_COUNT(&actual) == 1 && CPU_ISSET(cpu, &actual));
    CHECK(current_cpu == (unsigned)cpu);
}

static void wait_for(atomic_uint *word, unsigned epoch)
{
    while (atomic_load_explicit(word, memory_order_acquire) != epoch) {
#if defined(__x86_64__) || defined(__i386__)
        __asm__ volatile("pause" ::: "memory");
#else
        atomic_signal_fence(memory_order_seq_cst);
#endif
    }
}

static void probe_iteration(struct test_state *state, unsigned epoch)
{
    unsigned char pattern = (unsigned char)epoch;

    caught = 0;
    /* Save the unblocked mask BEFORE warming the translation: sigsetjmp may
     * call sigprocmask. siglongjmp restores it after the expected fault.
     */
    if (sigsetjmp(fault_return, 1) == 0) {
        *state->page = pattern;
        CHECK(*state->page == pattern);
        atomic_store_explicit(&state->warmed, epoch, memory_order_release);
        wait_for(&state->revoked, epoch);

        armed = 1;
        atomic_signal_fence(memory_order_seq_cst);
        *state->page = (unsigned char)(pattern ^ 0xff);
        atomic_signal_fence(memory_order_seq_cst);
        armed = 0;
        CHECK(0 && "write succeeded after mprotect(PROT_READ)");
    }

    CHECK(caught == 1 && armed == 0);
    CHECK(*state->page == pattern);
    state->faults++;
    /* No page access after this release until next iteration's start. */
    atomic_store_explicit(&state->finished, epoch, memory_order_release);
}

static void *worker(void *argument)
{
    struct test_state *state = argument;
    pin_here(state->worker_cpu);
    CHECK(atomic_is_lock_free(&fault_address));
    atomic_store_explicit(&fault_address, (void *)state->page, memory_order_relaxed);
    for (unsigned epoch = 1; epoch <= ITERATIONS; epoch++) {
        wait_for(&state->start, epoch);
        probe_iteration(state, epoch);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    (void)argv;
    CHECK(argc == 1);

    /* A lost handshake or stuck operation must not produce a skip/pass.
     * The runtime supervisor also needs its own outer deadline.
     */
    struct sigaction alarm_action = { .sa_handler = SIG_DFL };
    CHECK(sigemptyset(&alarm_action.sa_mask) == 0);
    CHECK(sigaction(SIGALRM, &alarm_action, NULL) == 0);
    sigset_t unblock;
    CHECK(sigemptyset(&unblock) == 0);
    CHECK(sigaddset(&unblock, SIGALRM) == 0);
    CHECK(sigaddset(&unblock, SIGSEGV) == 0);
    CHECK(pthread_sigmask(SIG_UNBLOCK, &unblock, NULL) == 0);
    alarm(DEADLINE_SECONDS);

    cpu_set_t allowed;
    CHECK(sched_getaffinity(0, sizeof(allowed), &allowed) == 0);
    int cpus[2] = { -1, -1 };
    for (int cpu = 0, count = 0; cpu < CPU_SETSIZE && count < 2; cpu++) {
        if (CPU_ISSET(cpu, &allowed))
            cpus[count++] = cpu;
    }
    CHECK(cpus[0] >= 0 && cpus[1] >= 0 && cpus[0] != cpus[1]);

    long page_size = sysconf(_SC_PAGESIZE);
    CHECK(page_size > 0);
    struct test_state state = { .worker_cpu = cpus[1] };
    atomic_init(&state.start, 0);
    atomic_init(&state.warmed, 0);
    atomic_init(&state.revoked, 0);
    atomic_init(&state.finished, 0);
    CHECK(atomic_is_lock_free(&state.start));
    CHECK(atomic_is_lock_free(&state.warmed));
    CHECK(atomic_is_lock_free(&state.revoked));
    CHECK(atomic_is_lock_free(&state.finished));
    state.page = mmap(NULL, (size_t)page_size, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(state.page != MAP_FAILED);

    struct sigaction action = {
        .sa_sigaction = protection_fault,
        .sa_flags = SA_SIGINFO,
    };
    CHECK(sigemptyset(&action.sa_mask) == 0);
    CHECK(sigaction(SIGSEGV, &action, NULL) == 0);

    pthread_t thread;
    CHECK(pthread_create(&thread, NULL, worker, &state) == 0);
    pin_here(cpus[0]);
    printf("MPROTECT_REVOKE_START controller_cpu=%d worker_cpu=%d iterations=%d\n",
           cpus[0], cpus[1], ITERATIONS);
    CHECK(fflush(stdout) == 0);
    for (unsigned epoch = 1; epoch <= ITERATIONS; epoch++) {
        atomic_store_explicit(&state.start, epoch, memory_order_release);
        wait_for(&state.warmed, epoch);
        CHECK(mprotect((void *)state.page, (size_t)page_size, PROT_READ) == 0);
        atomic_store_explicit(&state.revoked, epoch, memory_order_release);
        wait_for(&state.finished, epoch);
        CHECK(mprotect((void *)state.page, (size_t)page_size,
                       PROT_READ | PROT_WRITE) == 0);
    }
    CHECK(pthread_join(thread, NULL) == 0);
    CHECK(state.faults == ITERATIONS);
    /* Verify the final restoration too; previous restorations are checked by
     * the next worker warm access while its expected-fault handler is disarmed.
     */
    *state.page = 0x5a;
    CHECK(*state.page == 0x5a);
    CHECK(munmap((void *)state.page, (size_t)page_size) == 0);
    printf("MPROTECT_REVOKE_PASS iterations=%d faults=%u\n", ITERATIONS, state.faults);
    CHECK(fflush(stdout) == 0);
    alarm(0);
    return 0;
}
