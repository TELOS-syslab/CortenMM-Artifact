#!/usr/bin/env python3
"""Bind actual read-only Podman identity and explicit Linux firmware for RSS."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import rss_owned_process as owned


def image_id(value):
    value=value.removeprefix('sha256:').lower()
    if not re.fullmatch('[0-9a-f]{64}',value):raise ValueError('Require full immutable image/container ID')
    return value


def containerenv(raw):
    result={}
    for line in raw.splitlines():
        if not line.strip()or line.lstrip().startswith('#'):continue
        key,separator,value=line.partition('=')
        if not separator or not re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*',key):
            raise ValueError('Invalid Podman containerenv assignment')
        values=shlex.split(value)
        if len(values)!=1 or key in result:raise ValueError('Ambiguous containerenv value')
        result[key]=values[0]
    for key in ['id','imageid']:result[key]=image_id(result[key])
    return result


def inventory(directory):
    directory=Path(directory).resolve(strict=True);entries=[];directories=[]
    if not directory.is_dir():raise ValueError('QEMU datadir must be a directory')
    for path in sorted(directory.rglob('*')):
        relative=str(path.relative_to(directory))
        if path.is_symlink()and path.is_dir():raise ValueError('Directory symlink requires an explicit flattened QEMU datadir')
        if path.is_dir():directories.append(relative);continue
        if not path.is_file():raise ValueError('Unsupported QEMU data file kind: '+relative)
        bound=owned.item(path);row=dict(path=relative,bytes=path.stat().st_size,sha256=bound['sha256'])
        if path.is_symlink():row['symlink']=path.readlink().as_posix()
        entries.append(row)
    if not entries:raise ValueError('Empty QEMU datadir')
    return dict(kind='rss_qemu_data_inventory',data_dir=str(directory),files=entries,directories=directories)


def validate_context(context,verify_files=True):
    image=context['container_image'];owned.check_item(image['inspect'])
    raw=owned.read(image['inspect']['path']);record=raw[0]if isinstance(raw,list)and len(raw)==1 else raw
    if (not isinstance(record,dict)or record.get('HostConfig',{}).get('ReadonlyRootfs')is not True or
        record.get('State',{}).get('Running')is not True or record['State'].get('Pid',0)<=0 or
        image_id(record['Image'])!=image_id(image['id'])):
        raise ValueError('Require actual running read-only Podman inspect bound to immutable image')
    firmware=context['firmware'];owned.check_item(firmware['bios']);owned.check_item(firmware['data_inventory'])
    data=owned.read(firmware['data_inventory']['path'])
    if data.get('kind')!='rss_qemu_data_inventory':raise ValueError('Require QEMU datadir byte inventory')
    if verify_files and inventory(data['data_dir'])!=data:raise ValueError('QEMU firmware/datadir bytes or membership changed')
    return dict(container_id=image_id(record['Id']),image_id=image_id(record['Image']),
        container_name=record.get('Name'),readonly_rootfs=True,inspect=image['inspect'],
        firmware=dict(bios=firmware['bios'],data_inventory=firmware['data_inventory'],data_dir=data['data_dir']))


def capture(context_path,containerenv_path=Path('/run/.containerenv')):
    context=owned.read(context_path);proof=validate_context(context)
    raw=Path(containerenv_path).read_text();actual=containerenv(raw)
    readonly=bool(os.statvfs('/').f_flag&os.ST_RDONLY)
    if not readonly:raise ValueError('Actual container root filesystem is writable')
    if actual['id']!=proof['container_id']or actual['imageid']!=proof['image_id']:
        raise ValueError('Actual /run/.containerenv does not match bound Podman inspect/image')
    return dict(kind='rss_execution_context',context=owned.item(context_path),
        containerenv_raw=raw,containerenv_parsed=actual,rootfs_readonly=readonly,**proof)


def verify_saved(proof,context_binding):
    owned.check_item(context_binding)
    expected=validate_context(owned.read(context_binding['path']))
    actual=containerenv(proof['containerenv_raw'])
    reconstructed=dict(kind='rss_execution_context',context=context_binding,
        containerenv_raw=proof['containerenv_raw'],containerenv_parsed=actual,rootfs_readonly=True,**expected)
    if (proof!=reconstructed or actual['id']!=expected['container_id']or actual['imageid']!=expected['image_id']):
        raise ValueError('Saved runtime container/firmware join differs')
    return True


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data-dir',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args();value=inventory(a.data_dir)
    with a.output.open('x')as stream:json.dump(value,stream,indent=2);stream.write('\n')


if __name__=='__main__':main()
