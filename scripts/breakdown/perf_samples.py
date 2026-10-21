#!/usr/bin/env python3
"""Classify sampled privilege and conservative Linux x86_64 frame domains."""
import re
from collections import Counter
from account import PHASES, template

HEADER = re.compile(r'^\s*(\d+)/(\d+)\s+\[(\d+)\]\s+([A-Za-z?]+)\s+(\d+)\.(\d+):\s+(\d+)\s+(\S+):\s*$')
FRAME = re.compile(r'^\s+[0-9a-fA-F]+\s+(.+?)\s+\((.+)\)\s*$')
# Match semantic syscall/fault boundaries. remove_vm_area is deliberately absent.
BOUNDARIES = [
    ('interrupt', re.compile(r'^(?:common_interrupt|asm_common_interrupt|__?do_softirq|irq_exit_rcu|handle_irq_event.*|sysvec_.*)$')),
    ('page_fault', re.compile(r'^(?:.*handle_mm_fault|do_user_addr_fault|do_kern_addr_fault|exc_page_fault|asm_exc_page_fault)$')),
    ('mmap', re.compile(r'^(?:(?:__x64_sys_|__ia32_sys_|__se_sys_|__do_sys_|ksys_|vm_|do_)mmap(?:_pgoff)?|mmap_region)$')),
    ('munmap', re.compile(r'^(?:(?:__x64_sys_|__ia32_sys_|__se_sys_|__do_sys_|vm_|do_)munmap)$')),
    ('madvise', re.compile(r'^(?:(?:__x64_sys_|__ia32_sys_|__se_sys_|__do_sys_|do_)madvise)$')),
    ('mprotect', re.compile(r'^(?:(?:__x64_sys_|__ia32_sys_|__se_sys_|__do_sys_)mprotect|do_mprotect_pkey)$')),
    ('scheduler', re.compile(r'^(?:__schedule|schedule|schedule_idle|preempt_schedule.*|finish_task_switch.*)$')),
]


def frame_domain(ip, architecture):
    # Intersection of Linux x86_64 4/5-level layouts, not all LA57 addresses.
    # See Documentation/arch/x86/x86_64/mm.rst. Do not guess from DSO names.
    if architecture != 'x86_64' or type(ip) is not int:
        return 'unknown'
    if 0 < ip < (1 << 47) - 4096:
        return 'user'
    # Exclude the userspace legacy vsyscall page and perf context sentinels.
    if (0xffff800000000000 <= ip < (1 << 64) - 4095
            and not 0xffffffffff600000 <= ip < 0xffffffffff601000):
        return 'kernel'
    return 'unknown'


def classify(sample, max_stack, architecture=None):
    if sample['misc'] == 'U':
        return 'user', 'privilege_user'
    if sample['misc'] != 'K':
        return 'unknown', 'unsupported_privilege'
    frames = sample['frames']
    ips = sample.get('frame_ips', [])
    unknown = ('unknown', 'unresolved_or_truncated_kernel_chain')
    if not frames or len(frames) >= max_stack or len(ips) != len(frames):
        return unknown
    kernel_frames, in_user = [], False
    for index, ((symbol, dso), ip) in enumerate(zip(frames, ips)):
        domain = frame_domain(ip, architecture)
        if domain == 'kernel':
            if in_user or symbol == '[unknown]' or dso != '[kernel.kallsyms]':
                return unknown
            kernel_frames.append((symbol, dso))
        elif domain == 'user':
            # Address evidence establishes user domain even for unresolved/JIT
            # frames. A contradictory explicit kernel DSO still fails closed.
            if not kernel_frames or dso == '[kernel.kallsyms]':
                return unknown
            in_user = True
        elif not (in_user and type(ip) is int and ip == 0
                  and symbol == '[unknown]' and dso == '[unknown]'
                  and index == len(frames) - 1):
            return unknown
    for symbol, _ in kernel_frames:  # perf callchains are leaf first
        symbol = re.sub(r'\+0x[0-9a-f]+(?:/0x[0-9a-f]+)?$', '', symbol)
        symbol = symbol.split('.isra.')[0].split('.constprop.')[0]
        for phase, pattern in BOUNDARIES:
            if pattern.fullmatch(symbol):
                return phase, 'innermost_semantic_frame'
    return 'other_kernel', 'resolved_kernel_chain'


def parse(text):
    samples, problems, lost = [], [], 0
    current = None
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = HEADER.match(line)
        if m:
            pid, tid, cpu, misc, sec, frac, period, event = m.groups()
            current = dict(pid=int(pid), tid=int(tid), cpu=int(cpu), misc=misc,
                           ts_ns=int(sec) * 10**9 + int(frac.ljust(9, '0')), period=int(period),
                           event=event, frames=[], frame_ips=[])
            samples.append(current)
            continue
        frame = FRAME.match(line)
        if frame and current is not None:
            current['frames'].append(frame.groups())
            current['frame_ips'].append(int(line.split()[0], 16))
        elif 'PERF_RECORD_LOST' in line or 'lost events' in line.lower():
            # Exact formatting varies by perf release; retain record and reject, don't guess count.
            lost += 1
            problems.append(f'loss record line {n}: {line}')
            current = None
        else:
            problems.append(f'unparsed line {n}: {line}')
            current = None
    return samples, problems, lost


def summarize(meta, text, max_stack=127):
    out = template(meta, 'perf_cpu_clock_samples')
    samples, problems, lost = parse(text)
    counts, weights, diagnostics = Counter(), Counter(), Counter()
    tids, cpus = set(), set()
    selected = []
    uname = meta.get('uname', {})
    architecture = uname.get('machine') if uname.get('system') == 'Linux' else None
    for s in samples:
        if not meta['window']['begin_ns'] <= s['ts_ns'] <= meta['window']['end_ns']:
            continue
        if s['event'] != 'cpu-clock':
            problems.append('unexpected sampled event ' + s['event'])
        phase, diagnostic = classify(s, max_stack, architecture)
        counts[phase] += 1
        weights[phase] += s['period']
        diagnostics[diagnostic] += 1
        tids.add(s['tid'])
        cpus.add(s['cpu'])
        selected.append(dict(s, phase=phase, classification=diagnostic,
                             frame_domains=[frame_domain(ip, architecture) for ip in s['frame_ips']]))
    total = sum(weights.values())
    out['phases'] = [dict(id=p, exclusive_cpu_ns=None, inclusive_cpu_ns=None,
                          entries=None, errors=None, sample_count=counts[p], sample_weight=weights[p],
                          fraction_active_cpu=None, estimated_fraction_active_cpu=weights[p] / total if total else None)
                     for p in PHASES]
    out['accounting'] = dict(active_cpu_ns=None, idle_cpu_ns=None, unrelated_cpu_ns=None,
                             unknown_cpu_ns=None, offcpu_ns=None, lost_events=None,
                             lost_record_count=lost, samples=sum(counts.values()), sample_weight=total,
                             invariant_error_ns=None)
    out['scope'] = dict(meta.get('scope', {}), observed_tids=sorted(tids), observed_cpu_ids=sorted(cpus))
    out['classification_diagnostics'] = dict(diagnostics)
    out['uncertainty'] = {'method': 'independent repeated runs required; no IID confidence assumption',
                          'sample_count': len(selected), 'correlation_adjusted_interval': None}
    out['invalid_reasons'] += problems
    if not selected:
        out['invalid_reasons'].append('no samples in window')
    out['validity'] = 'valid' if not out['invalid_reasons'] else 'invalid'
    return out, selected
