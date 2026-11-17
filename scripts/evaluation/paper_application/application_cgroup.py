#!/usr/bin/env python3
"""Read-only effective cgroup-v2 ancestor limits for the application protocol.

A host cgroup namespace plus a full read-only cgroup2 mount is required. A
private namespace's hidden ancestors are not treated as unlimited. No cgroup
file is written. Offline validation recomputes effective limits from raw rows.
"""
from fractions import Fraction
import os
from pathlib import Path, PurePosixPath
import re
from application_protocol import require

FILES=('cpu.max','cpu.max.burst','cpu.weight','memory.max','memory.high','memory.swap.max',
       'cpuset.cpus','cpuset.mems','cpuset.cpus.effective','cpuset.mems.effective',
       'cgroup.controllers','cgroup.subtree_control','cgroup.type')
REQUIRED_CPUS=384
REQUIRED_MEMORY=800*2**30


def cpulist(raw):
    if not raw:return []
    result=set()
    for piece in raw.split(','):
        require(re.fullmatch(r'\d+(?:-\d+)?',piece) is not None,'Malformed effective cpuset')
        values=list(map(int,piece.split('-')));first=values[0];last=values[-1]
        require(0<=first<=last<1048576,'Invalid effective cpuset range')
        expanded=set(range(first,last+1));require(not result&expanded,'Duplicate effective cpuset member');result.update(expanded)
    return sorted(result)


def ancestry(path):
    value=PurePosixPath(path)
    require(path.startswith('/') and '..' not in value.parts and str(value)==path,'Noncanonical unified cgroup path')
    result=[]
    while True:
        result.append(str(value))
        if str(value)=='/':break
        value=value.parent
    require(len(result)<=256,'Unbounded cgroup hierarchy')
    return result


def memory(raw):
    if raw in (None,'max'):return None
    require(re.fullmatch(r'\d+',raw) is not None,'Malformed inherited memory limit')
    return int(raw)


def evaluate(proof,host):
    require(proof['kind']=='application_full_cgroup_v2_limits' and proof['schema_version']==2,'Wrong cgroup proof kind')
    require(proof['cgroup_namespace']==host['cgroup_namespace'],'Cgroup namespace hides physical-host ancestors')
    observation=proof['mount_observation']
    require(observation['actual_readonly']is True,'Actual open cgroup hierarchy is writable')
    visible=visible_mount_id(observation['fdinfo'])
    require(proof['mount']==mount_proof(observation['mountinfo'],visible),'Saved cgroup mount differs from actual visible kernel mount ID')
    mount=proof['mount']
    require(mount['filesystem']=='cgroup2' and mount['root']=='/' and mount['mountpoint']=='/sys/fs/cgroup' and 'ro' in mount['options'],'Require full read-only host cgroup2 hierarchy')
    expected=ancestry(proof['unified_path'])
    require([row['path'] for row in proof['ancestors']]==expected,'Missing/reordered/hidden cgroup ancestor')
    require(proof['pid1_unified_path']==proof['unified_path'],'Runtime exec moved outside container PID1 cgroup')
    selected=set(host['allowed_cpus'][:REQUIRED_CPUS]);require(len(selected)==REQUIRED_CPUS,'Insufficient frozen host allocation')
    affinity=proof['allowed_cpus'];require(affinity==sorted(set(affinity)) and selected<=set(affinity),'Actual process affinity excludes frozen CPUs')
    quotas=[];maxima=[];highs=[];sets=[];memsets=[]
    for row in proof['ancestors']:
        raw=row['raw'];require(set(raw)==set(FILES),'Incomplete raw ancestor limit scope')
        limit=raw['cpu.max']
        if limit is not None:
            fields=limit.split();require(len(fields)==2 and fields[1].isdigit() and int(fields[1])>0,'Malformed inherited CPU period')
            quota,period=fields[0],int(fields[1])
            require(quota=='max' or quota.isdigit(),'Malformed inherited CPU quota')
            if quota!='max':
                quota=int(quota);require(quota>=REQUIRED_CPUS*period,'Inherited CPU quota below384 CPUs');quotas.append(Fraction(quota,period))
        for name,values in [('memory.max',maxima),('memory.high',highs)]:
            limit=memory(raw[name])
            if limit is not None:
                require(limit>=REQUIRED_MEMORY,'Inherited '+name+' below800GiB');values.append(limit)
        for name,values in [('cpuset.cpus.effective',sets),('cpuset.mems.effective',memsets)]:
            if raw[name] is not None:
                parsed=set(cpulist(raw[name]));require(parsed,'Empty effective cpuset');values.append(parsed)
        if raw['cpuset.cpus.effective'] is not None:require(selected<=sets[-1],'Inherited cpuset excludes frozen CPUs')
    require(sets and memsets,'No visible effective CPU/NUMA cpuset proof')
    effective_cpus=set.intersection(*sets);effective_mems=set.intersection(*memsets)
    require(selected<=effective_cpus and effective_mems,'Effective inherited CPU/NUMA set is insufficient')
    quota=min(quotas) if quotas else None
    return dict(minimum_cpu_quota=None if quota is None else dict(numerator=quota.numerator,denominator=quota.denominator),
        minimum_memory_max_bytes=min(maxima) if maxima else None,minimum_memory_high_bytes=min(highs) if highs else None,
        effective_cpuset_cpus=sorted(effective_cpus),effective_cpuset_mems=sorted(effective_mems),
        required_cpus=REQUIRED_CPUS,required_memory_bytes=REQUIRED_MEMORY,complete_ancestor_chain=True)


def validate(proof,host):
    require(proof['effective']==evaluate(proof,host),'Saved effective cgroup limits differ from raw ancestors')
    return True


def unified(raw):
    lines=raw.splitlines();require(len(lines)==1 and lines[0].startswith('0::'),'Require unified cgroup-v2 membership')
    path=lines[0][3:];ancestry(path);return path


def visible_mount_id(raw):
    values=re.findall(r'(?m)^mnt_id:\s*([0-9]+)\s*$',raw)
    require(len(values)==1 and int(values[0])>0,'Missing/ambiguous actual open cgroup mount ID')
    return int(values[0])


def mount_proof(raw,visible_id=None):
    def unescape(value):return re.sub(r'\\([0-7]{3})',lambda match:chr(int(match[1],8)),value)
    found=[]
    for line in raw.splitlines():
        before,separator,after=line.partition(' - ')
        if not separator:continue
        fields=before.split();suffix=after.split()
        if suffix and suffix[0]=='cgroup2' and unescape(fields[4])=='/sys/fs/cgroup':
            found.append(dict(root=unescape(fields[3]),mountpoint=unescape(fields[4]),options=fields[5].split(','),filesystem=suffix[0],raw=line))
    if visible_id is not None:
        require(type(visible_id)is int and visible_id>0,'Invalid actual cgroup mount ID')
        found=[row for row in found if row['raw'].split()[0]==str(visible_id)]
    require(len(found)==1,'Missing/ambiguous actual visible cgroup2 mount')
    return found[0]


def capture(host):
    path=unified(Path('/proc/self/cgroup').read_text())
    fd=os.open('/sys/fs/cgroup',os.O_RDONLY|os.O_DIRECTORY)
    try:
        observation=dict(mountinfo=Path('/proc/self/mountinfo').read_text(),
            fdinfo=Path('/proc/self/fdinfo/'+str(fd)).read_text(),actual_readonly=bool(os.fstatvfs(fd).f_flag&os.ST_RDONLY))
    finally:os.close(fd)
    proof=dict(schema_version=2,kind='application_full_cgroup_v2_limits',unified_path=path,
        pid1_unified_path=unified(Path('/proc/1/cgroup').read_text()),cgroup_namespace=os.readlink('/proc/self/ns/cgroup'),
        mount_observation=observation,mount=mount_proof(observation['mountinfo'],visible_mount_id(observation['fdinfo'])),allowed_cpus=sorted(os.sched_getaffinity(0)),ancestors=[])
    for name in ancestry(path):
        directory=Path('/sys/fs/cgroup')/name.lstrip('/')
        require(directory.is_dir(),'Cgroup ancestor is not visible: '+name)
        raw={}
        for filename in FILES:
            value=directory/filename;raw[filename]=value.read_text().strip() if value.exists() else None
        proof['ancestors'].append(dict(path=name,raw=raw))
    proof['effective']=evaluate(proof,host)
    return proof
