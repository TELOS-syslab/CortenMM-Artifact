#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <unistd.h>

int main(int argc, char **argv)
{
    (void)argc;
    if (strstr(argv[0], "poweroff")) {
        sync();
        if (reboot(RB_POWER_OFF)) perror("reboot");
        return 1;
    }
    /* Kernels may already mount these filesystems before starting init. */
    if (mount("devtmpfs", "/dev", "devtmpfs", 0, NULL)) perror("mount devtmpfs");
    if (mount("proc", "/proc", "proc", 0, NULL)) perror("mount proc");
    if (mount("sysfs", "/sys", "sysfs", 0, NULL)) perror("mount sysfs");
    int console = open("/dev/console", O_RDWR);
    if (console >= 0) {
        for (int fd = 0; fd < 3; fd++)
            if (dup2(console, fd) < 0) return 1;
        if (console > 2) close(console);
    }
    setenv("PATH", "/bin:/test", 1);
    setenv("HOME", "/", 1);
    setenv("PS1", "~ # ", 1);
    puts("CORTEN_SMOKE_READY");
    fflush(stdout);
    execl("/bin/sh", "sh", "-i", NULL);
    perror("exec sh");
    return 1;
}
