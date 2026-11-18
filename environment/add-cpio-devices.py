#!/usr/bin/env python3
"""Insert console/null character devices into a newc stream without mknod."""
import sys

source, target = sys.stdin.buffer, sys.stdout.buffer

def exact(size):
    data = source.read(size)
    if len(data) != size:
        raise ValueError('Truncated newc archive')
    return data

def node(name, minor, inode, permissions):
    name = name.encode() + b'\0'
    values = [inode, 0o020000 | permissions, 0, 0, 1, 0, 0, 0, 0, 5 if minor == 1 else 1, minor, len(name), 0]
    header = b'070701' + ''.join(f'{value:08x}' for value in values).encode()
    target.write(header + name + b'\0' * (-(len(header) + len(name)) % 4))

while True:
    header = exact(110)
    if header[:6] != b'070701':
        raise ValueError('Expected unchecksummed newc archive')
    fields = [int(header[index:index + 8], 16) for index in range(6, 110, 8)]
    size, namesize = fields[6], fields[11]
    name = exact(namesize)
    padding = exact(-(110 + namesize) % 4)
    if name == b'TRAILER!!!\0':
        node('./dev/console', 1, 0xffffff01, 0o600)
        node('./dev/null', 3, 0xffffff02, 0o666)
        target.write(header + name + padding)
        # Drain the original block padding so cpio does not receive SIGPIPE.
        while source.read(65536):
            pass
        break
    target.write(header + name + padding)
    remaining = size + (-size % 4)
    while remaining:
        data = exact(min(remaining, 1024 * 1024))
        target.write(data)
        remaining -= len(data)
