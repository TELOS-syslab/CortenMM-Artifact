// Optional local-only transport for the isolated Apache and wrk guests.
// Both programs use IPv4 APIs. Translate their loopback endpoints to
// abstract Unix sockets. All I/O, polling and file mapping stay in the
// applications and the guest kernel. Do not preload in other programs.
#define _GNU_SOURCE
#include <errno.h>
#include <netinet/in.h>
#include <stddef.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <unistd.h>

// The single listener is bound before Apache starts worker threads.
static in_port_t port;

int socket(int domain, int type, int proto) {
    if (domain == AF_INET && (type & 15) == SOCK_STREAM &&
        (!proto || proto == IPPROTO_TCP))
        return syscall(SYS_socket, AF_UNIX, type, 0);
    return syscall(SYS_socket, domain, type, proto);
}

static int endpoint(int op, int fd, const struct sockaddr *a, socklen_t n) {
    if (!a || a->sa_family != AF_INET || n != sizeof(struct sockaddr_in))
        return syscall(op, fd, a, n);
    const struct sockaddr_in *addr = (const void *)a;
    if (addr->sin_addr.s_addr != htonl(INADDR_LOOPBACK)) {
        errno = EADDRNOTAVAIL;
        return -1;
    }
    struct sockaddr_un un = {.sun_family = AF_UNIX, .sun_path = "\0http"};
    memcpy(un.sun_path + 5, &addr->sin_port, 2);
    if (op == SYS_bind) port = addr->sin_port;
    return syscall(op, fd, &un, offsetof(struct sockaddr_un, sun_path) + 7);
}

int bind(int fd, const struct sockaddr *a, socklen_t n) {
    return endpoint(SYS_bind, fd, a, n);
}

int connect(int fd, const struct sockaddr *a, socklen_t n) {
    return endpoint(SYS_connect, fd, a, n);
}

// APR expects IPv4 names. Unix clients have no source port. Supply a
// placeholder for the unused peer port, never for access control.
static void name(struct sockaddr *a, socklen_t *n, int peer) {
    struct sockaddr_in s = {.sin_family = AF_INET,
                            .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
                            .sin_port = peer ? htons(50000) : port};
    if (a && n) {
        memcpy(a, &s, *n < sizeof(s) ? *n : sizeof(s));
        *n = sizeof(s);
    }
}

int accept4(int fd, struct sockaddr *a, socklen_t *n, int flags) {
    int ret = syscall(SYS_accept4, fd, NULL, NULL, flags);
    if (ret >= 0) name(a, n, 1);
    return ret;
}

int getsockname(int fd, struct sockaddr *a, socklen_t *n) {
    int r = syscall(SYS_getsockname, fd, a, n);
    if (!r && port && a->sa_family == AF_UNIX) name(a, n, 0);
    return r;
}

int getpeername(int fd, struct sockaddr *a, socklen_t *n) {
    int r = syscall(SYS_getpeername, fd, a, n);
    if (!r && port && a->sa_family == AF_UNIX) name(a, n, 1);
    return r;
}

int setsockopt(int fd, int level, int opt, const void *v, socklen_t n) {
    // TCP options such as TCP_NODELAY have no Unix-stream equivalent.
    if (level == IPPROTO_TCP) return 0;
    return syscall(SYS_setsockopt, fd, level, opt, v, n);
}
