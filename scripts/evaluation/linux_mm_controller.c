#define _GNU_SOURCE
/* PID1 protocol controller for the separate minimal diagnostic initramfs.
 * The unchanged memory_probe runs as a child. No target memory is modified. */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static const char *nonce;
static void failure(const char *message) {
    printf("LINUX_MM_FAIL %s %s errno=%d\n", nonce ? nonce : "unknown", message, errno);
    fflush(stdout);
    sync();
    reboot(RB_POWER_OFF);
    _exit(1);
}
static char *read_file(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) failure(path);
    size_t size = 0, capacity = 4096;
    char *data = malloc(capacity);
    if (!data) failure("malloc");
    for (;;) {
        if (size + 1024 >= capacity) {
            capacity *= 2;
            if (capacity > 1048576) failure("oversized proc record");
            char *next = realloc(data, capacity);
            if (!next) failure("realloc");
            data = next;
        }
        size_t got = fread(data + size, 1, capacity - size - 1, f);
        size += got;
        if (!got) break;
    }
    if (ferror(f)) failure("proc read");
    data[size] = 0;
    fclose(f);
    return data;
}
static long vm_pte(const char *status) {
    const char *field = strstr(status, "VmPTE:");
    long kb;
    if (!field || sscanf(field, "VmPTE: %ld kB", &kb) != 1 || kb < 0) failure("missing VmPTE");
    return kb * 1024;
}
static void block(const char *name, const char *data) {
    printf("LINUX_MM_BLOCK %s\n%s", name, data);
    if (*data && data[strlen(data) - 1] != '\n') putchar('\n');
    printf("LINUX_MM_END_BLOCK %s\n", name);
}
static int parked(pid_t child, size_t expected, int emit) {
    char path[128];
    snprintf(path, sizeof(path), "/proc/%d/task", child);
    DIR *directory = opendir(path);
    if (!directory) failure("task directory");
    size_t count = 0;
    int ready = 1;
    struct dirent *entry;
    while ((entry = readdir(directory))) {
        char *end;
        long tid = strtol(entry->d_name, &end, 10);
        if (!*entry->d_name || *end || tid <= 0) continue;
        ++count;
        snprintf(path, sizeof(path), "/proc/%d/task/%ld/stat", child, tid);
        char *stat = read_file(path);
        char *tail = strrchr(stat, ')');
        if (!tail || tail[1] != ' ' || tail[2] != 'S') ready = 0;
        snprintf(path, sizeof(path), "/proc/%d/task/%ld/syscall", child, tid);
        char *syscall = read_file(path);
        long number = -1;
        if (sscanf(syscall, "%ld", &number) != 1 || number != (tid == child ? 0 : 202)) ready = 0;
        snprintf(path, sizeof(path), "/proc/%d/task/%ld/wchan", child, tid);
        char *wchan = read_file(path);
        if (emit) {
            char name[64];
            snprintf(name, sizeof(name), "stat-%ld", tid); block(name, stat);
            snprintf(name, sizeof(name), "syscall-%ld", tid); block(name, syscall);
            snprintf(name, sizeof(name), "wchan-%ld", tid); block(name, wchan);
        }
        free(stat); free(syscall); free(wchan);
    }
    closedir(directory);
    return ready && count == expected;
}
int main(int argc, char **argv) {
    if (argc != 5) failure("usage: NONCE THREADS BYTES LAYOUT");
    nonce = argv[1];
    if (strspn(nonce, "0123456789abcdef") != strlen(nonce) || strlen(nonce) != 32) failure("invalid nonce");
    char *end;
    long workers = strtol(argv[2], &end, 10);
    if (*end || workers < 1 || workers > 384) failure("invalid workers");
    mkdir("/proc", 0755); mkdir("/sys", 0755); mkdir("/dev", 0755);
    if (mount("proc", "/proc", "proc", 0, NULL) || mount("sysfs", "/sys", "sysfs", 0, NULL)) failure("mount proc/sys");
    int input[2], output[2];
    if (pipe(input) || pipe(output)) failure("pipe");
    pid_t child = fork();
    if (child < 0) failure("fork");
    if (!child) {
        if (dup2(input[0], 0) < 0 || dup2(output[1], 1) < 0) failure("dup2");
        close(input[0]); close(input[1]); close(output[0]); close(output[1]);
        execl("/memory_probe", "memory_probe", argv[2], argv[3], argv[4], "distinct", (char *)NULL);
        failure("exec memory_probe");
    }
    close(input[0]); close(output[1]);
    FILE *probe = fdopen(output[0], "r");
    if (!probe) failure("fdopen");
    char line[1024], path[128];
    const char *phases[] = {"BASELINE", "READY"};
    for (size_t phase = 0; phase < 2; ++phase) {
        struct pollfd wait = {.fd = output[0], .events = POLLIN};
        if (poll(&wait, 1, 30000) <= 0 || !fgets(line, sizeof(line), probe)) failure("probe phase timeout");
        char wanted[128];
        snprintf(wanted, sizeof(wanted), "%s %d\n", phases[phase], child);
        if (strcmp(line, wanted)) failure("unexpected probe phase");
        int complete = 0;
        for (size_t attempt = 0; attempt < 5000; ++attempt) {
            if (parked(child, (size_t)workers + 1, 0)) { complete = 1; break; }
            usleep(1000);
        }
        if (!complete) failure("target threads not parked in read/futex");
        snprintf(path, sizeof(path), "/proc/%d/status", child);
        char *status = read_file(path);
        snprintf(path, sizeof(path), "/proc/%d/maps", child);
        char *maps = read_file(path);
        usleep(1000);
        snprintf(path, sizeof(path), "/proc/%d/status", child);
        char *status2 = read_file(path);
        snprintf(path, sizeof(path), "/proc/%d/maps", child);
        char *maps2 = read_file(path);
        if (vm_pte(status) != vm_pte(status2) || strcmp(maps, maps2)) failure("parked proc metadata changed");
        printf("LINUX_MM_BEGIN %s %s %d\n", nonce, phases[phase], child);
        block("status", status); block("maps", maps);
        free(status); free(status2); free(maps); free(maps2);
        char *boot = read_file("/proc/sys/kernel/random/boot_id"); block("boot-id", boot); free(boot);
        if (!parked(child, (size_t)workers + 1, 1)) failure("parked gate changed");
        printf("LINUX_MM_OBSERVE %s %s\n", nonce, phases[phase]);
        fflush(stdout);
        if (!fgets(line, sizeof(line), stdin)) failure("missing host acknowledgement");
        snprintf(wanted, sizeof(wanted), "ACK %s %s\n", nonce, phases[phase]);
        if (strcmp(line, wanted)) failure("invalid host acknowledgement");
        if (write(input[1], "x", 1) != 1) failure("probe acknowledgement");
    }
    close(input[1]);
    int saw_pass = 0;
    while (fgets(line, sizeof(line), probe)) {
        if (!strcmp(line, "MEMORY_PROBE_PASS\n")) saw_pass = 1;
        fputs(line, stdout);
    }
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status) || !saw_pass) failure("probe failed");
    printf("LINUX_MM_GATE_PASS %s\n", nonce);
    fflush(stdout);
    sync();
    reboot(RB_POWER_OFF);
    return 0;
}
