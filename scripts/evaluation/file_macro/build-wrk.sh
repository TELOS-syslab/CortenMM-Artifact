#!/bin/bash
# In an unpacked wrk 4.1.0 source tree. Nonblocking reads can also return EAGAIN.
set -eu
sed -i '/ssize_t r = read(c->fd/a\    if (r < 0 \&\& errno == EAGAIN) return RETRY;' src/net.c
make -j8 VER=4.1.0 WITH_OPENSSL=/usr
# Use the named C form to avoid a truncated symbol in LuaJIT's ELF emitter.
obj/bin/luajit -b -t c -n wrk src/wrk.lua obj/bytecode.c
cc -c obj/bytecode.c -o obj/bytecode.o
make VER=4.1.0 WITH_OPENSSL=/usr
