"""Join actual read-only Podman PID1 facts and native firmware configuration."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import rss_owned_process as owned

def image_id(value):
    value = value.removeprefix('sha256:').lower()
    if not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Require full immutable image/container ID')
    return value

def containerenv(raw, require_ids=True):
    result = {}
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator or not re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*', key):
            raise ValueError('Invalid Podman containerenv assignment')
        values = shlex.split(value)
        if len(values) != 1 or key in result:
            raise ValueError('Ambiguous containerenv value')
        result[key] = values[0]
    for key in ['id', 'imageid']:
        if key in result or require_ids:
            result[key] = image_id(result[key])
    return result

def inventory(directory):
    directory = Path(directory).resolve(strict=True)
    entries = []
    directories = []
    if not directory.is_dir():
        raise ValueError('QEMU datadir must be a directory')
    for path in sorted(directory.rglob('*')):
        relative = str(path.relative_to(directory))
        if path.is_symlink() and path.is_dir():
            raise ValueError('Directory symlink requires an explicit flattened QEMU datadir')
        if path.is_dir():
            directories.append(relative)
            continue
        if not path.is_file():
            raise ValueError('Unsupported QEMU data file kind: ' + relative)
        bound = owned.item(path)
        row = dict(path=relative, bytes=path.stat().st_size)
        if path.is_symlink():
            row['symlink'] = path.readlink().as_posix()
        entries.append(row)
    if not entries:
        raise ValueError('Empty QEMU datadir')
    return dict(kind='native_qemu_data_inventory', data_dir=str(directory), files=entries, directories=directories)

def validate_context(context, verify_files=True):
    image = context['container_image']
    owned.check_item(image['inspect'])
    raw = owned.read(image['inspect']['path'])
    record = raw[0] if isinstance(raw, list) and len(raw) == 1 else raw
    if not isinstance(record, dict) or record.get('HostConfig', {}).get('ReadonlyRootfs') is not True or record.get('State', {}).get('Running') is not True or (record['State'].get('Pid', 0) <= 0) or (image_id(record['Image']) != image_id(image['id'])):
        raise ValueError('Require actual running read-only Podman inspect bound to immutable image')
    firmware = context['firmware']
    owned.check_item(firmware['bios'])
    owned.check_item(firmware['data_inventory'])
    data = owned.read(firmware['data_inventory']['path'])
    if data.get('kind') != 'native_qemu_data_inventory':
        raise ValueError('Require QEMU datadir byte inventory')
    if verify_files and inventory(data['data_dir']) != data:
        raise ValueError('QEMU firmware/datadir bytes or membership changed')
    owned.check_item(context['runtime_pid1'])
    pid1 = owned.read(context['runtime_pid1']['path'])
    if (pid1['kind'] != 'actual_readonly_container_pid1' or pid1['cid'] != record['Id']
            or image_id(pid1['image']) != image_id(record['Image']) or pid1['host_pid'] != record['State']['Pid']
            or type(pid1['start_ticks']) is not int or pid1['start_ticks'] <= 0
            or set(pid1['namespaces']) != {'pid', 'mnt', 'uts', 'ipc', 'net', 'user', 'cgroup'}):
        raise ValueError('Actual inspected host PID1 configuration is incomplete or belongs to another runtime')
    for name, value in pid1['namespaces'].items():
        if not re.fullmatch(re.escape(name) + r':\[[0-9]+\]', value):
            raise ValueError('Invalid actual PID1 namespace configuration')
    return dict(container_id=image_id(record['Id']), image_id=image_id(record['Image']), container_name=record.get('Name'),
                readonly_rootfs=True, inspect=image['inspect'], runtime_pid1=context['runtime_pid1'], pid1=pid1,
                identity_method='Actual host inspect PID1 namespace/start-time join',
                firmware=dict(bios=firmware['bios'], data_inventory=firmware['data_inventory'], data_dir=data['data_dir']))


def verify_runtime_facts(proof, raw, stat, namespaces, physical_boot):
    actual = containerenv(raw, require_ids=False)
    for key, expected in [('id', proof['container_id']), ('imageid', proof['image_id'])]:
        if key in actual and actual[key] != expected:
            raise ValueError('Available native containerenv ID differs from actual inspect')
    fields = stat.rsplit(') ', 1)[1].split()
    if (int(stat.split(' ', 1)[0]) != 1 or int(fields[19]) != proof['pid1']['start_ticks']
            or namespaces != proof['pid1']['namespaces'] or physical_boot != proof['pid1']['physical_boot']):
        raise ValueError('Actual runtime PID1 session/namespaces/physical boot differs from inspected host PID1')
    return actual

def capture(context_path, containerenv_path=Path('/run/.containerenv')):
    context = owned.read(context_path)
    proof = validate_context(context)
    raw = Path(containerenv_path).read_text()
    stat = Path('/proc/1/stat').read_text()
    namespaces = {name: os.readlink('/proc/1/ns/' + name) for name in proof['pid1']['namespaces']}
    physical_boot = Path('/host-boot-id').read_text().strip()
    actual = verify_runtime_facts(proof, raw, stat, namespaces, physical_boot)
    readonly = bool(os.statvfs('/').f_flag & os.ST_RDONLY)
    if not readonly:
        raise ValueError('Actual container root filesystem is writable')
    return dict(kind='native_runtime_context', context=owned.item(context_path), containerenv_raw=raw,
                containerenv_parsed=actual, rootfs_readonly=readonly, pid1_stat_raw=stat,
                actual_pid1_namespaces=namespaces, actual_physical_boot=physical_boot, **proof)

def verify_saved(proof, context_binding):
    owned.check_item(context_binding)
    expected = validate_context(owned.read(context_binding['path']))
    actual = verify_runtime_facts(expected, proof['containerenv_raw'], proof['pid1_stat_raw'],
                                  proof['actual_pid1_namespaces'], proof['actual_physical_boot'])
    reconstructed = dict(kind='native_runtime_context', context=context_binding, containerenv_raw=proof['containerenv_raw'],
                         containerenv_parsed=actual, rootfs_readonly=True, pid1_stat_raw=proof['pid1_stat_raw'],
                         actual_pid1_namespaces=proof['actual_pid1_namespaces'], actual_physical_boot=proof['actual_physical_boot'], **expected)
    if proof != reconstructed:
        raise ValueError('Saved runtime container/firmware join differs')
    return True

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data-dir', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    value = inventory(a.data_dir)
    with a.output.open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
if __name__ == '__main__':
    main()
