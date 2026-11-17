"""Read exact newc payload bytes and resolve actual application input paths."""
import gzip
import json
from pathlib import Path
import stat
import application_protocol as rules

PATHS = ['/test/corten_bench' + family + '.sh' for family in rules.FAMILIES] + [
    '/test/scale/jvm_thread.class', '/usr/lib/jvm/lib/openjdk/bin/java', '/usr/bin/python3',
    '/benchmark/bin/metis/wrmem', '/benchmark/bin/dedup/dedup', '/benchmark/bin/dedup/dedup-tc',
    '/benchmark/bin/psearchy/pedsort', '/benchmark/bin/psearchy/pedsort-tc', '/benchmark/bin/psearchy/linux_files_index']


def exact(stream, count):
    value = stream.read(count)
    rules.require(len(value) == count, 'Truncated newc record')
    return value


def normalized(name):
    parts = []
    for part in name.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            rules.require(parts, 'Payload path escapes root')
            parts.pop()
        else:
            parts.append(part)
    return '/'.join(parts)


def inventory(path):
    entries, bodies = {}, {}
    with gzip.open(path, 'rb') as stream:
        while True:
            header = exact(stream, 110)
            rules.require(header[:6] == b'070701', 'Only exact newc format supported')
            fields = [int(header[6 + i * 8:14 + i * 8], 16) for i in range(13)]
            inode, mode, uid, gid, links, mtime, size, major, minor, _, _, namesize, check = fields
            rules.require(namesize > 0 and check == 0, 'Invalid newc header')
            raw = exact(stream, namesize)
            rules.require(raw.endswith(b'\0') and b'\0' not in raw[:-1], 'Invalid newc name')
            name = normalized(raw[:-1].decode())
            exact(stream, (-(110 + namesize)) % 4)
            if name == 'TRAILER!!!':
                rules.require(size == 0 and not stream.read().strip(b'\0'), 'Invalid newc trailer or unaccounted trailing bytes')
                break
            rules.require(name not in entries, 'Duplicate payload path')
            body = exact(stream, size)
            exact(stream, (-size) % 4)
            row = dict(mode=mode, bytes=size, inode=(major, minor, inode), nlink=links)
            if stat.S_ISREG(mode):
                if size or links == 1:
                    key = row['inode']
                    rules.require(key not in bodies or bodies[key] == body, 'Inconsistent hardlink body bytes')
                    bodies[key] = body
            elif stat.S_ISLNK(mode):
                row['symlink'] = body.decode()
            entries[name] = row
    for row in entries.values():
        if stat.S_ISREG(row['mode']):
            body = bodies.get(row['inode'], b'')
            row.update(body=body, bytes=len(body))
    return entries


def resolve(entries, path):
    name, seen = normalized(path), set()
    for _ in range(64):
        rules.require(name not in seen, 'Payload symlink cycle')
        seen.add(name)
        parts = name.split('/')
        for index in range(len(parts)):
            prefix = '/'.join(parts[:index + 1])
            rules.require(prefix in entries, 'Missing payload path: ' + prefix)
            row = entries[prefix]
            if 'symlink' in row:
                target = row['symlink']
                base = '' if target.startswith('/') else '/'.join(parts[:index]) + '/'
                name = normalized(base + target + '/' + '/'.join(parts[index + 1:]))
                break
        else:
            rules.require(stat.S_ISREG(row['mode']), 'Application input is not a regular file')
            return name, row
    raise ValueError('Too many payload symlink resolutions')


def prepare(payload, source_root):
    entries = inventory(payload)
    files, resolutions = {}, {}
    for path in PATHS:
        name, row = resolve(entries, path)
        files[path] = row['bytes']
        resolutions[path] = dict(target=name, bytes=row['bytes'], mode=row['mode'])
    for family in rules.FAMILIES:
        source = Path(source_root) / 'test/initramfs/src/apps/scripts' / ('corten_bench' + family + '.sh')
        name, row = resolve(entries, '/test/corten_bench' + family + '.sh')
        rules.require(row['body'] == source.read_bytes(), 'Actual payload script bytes differ from accepted source')
        rules.require(row['mode'] & 0o111 == source.stat().st_mode & 0o111, 'Actual payload script executable mode differs')
    return dict(kind='application_original_payload_inputs', payload=rules.item(payload), files=files, resolution=resolutions,
                original_script_bytes_and_executable_modes_compared=True,
                working_sets='Original JVM16GiB heap/Metis1600MiB/Dedup800MB/Psearchy512MB; full disk bytes compared separately',
                observer_scope='Guest literal file sizes checked outside ROI after direct common payload/ISO/source comparisons; no input changes')
