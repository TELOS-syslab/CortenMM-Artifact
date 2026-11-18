"""Opt-in Linux RSS collection through the complete owned descendant lifetime."""
import ctypes
import json
import os
from pathlib import Path
import platform
import resource
import select
import selectors
import shutil
import signal
import subprocess
import time
FIELDS = ('VmRSS', 'VmHWM', 'VmSize', 'VmPTE', 'RssAnon', 'RssFile', 'RssShmem')
PR_SET_CHILD_SUBREAPER = 36
PR_GET_CHILD_SUBREAPER = 37

def identity(pid):
    raw = (Path('/proc') / str(pid) / 'stat').read_text()
    fields = raw.rsplit(') ', 1)[1].split()
    return dict(pid=int(pid), start_ticks=int(fields[19]), ppid=int(fields[1]), state=fields[0], process_group=int(fields[2]), session=int(fields[3]), raw_stat=raw)

def key(row):
    return (row['pid'], row['start_ticks'])

class UnownedBaseline:
    """Hold identities that existed while the collector had no children.

    Such processes cannot become descendants of a subsequently launched root.
    A live pidfd keeps the exclusion tied to that process, rather than its
    reusable numeric PID. New processes always undergo normal discovery.
    """

    def __init__(self, rows, collector_pid):
        self.entries = {}
        self.identities = []
        self.pending = select.poll()
        self.by_fd = {}
        try:
            for pid, row in rows.items():
                if pid == collector_pid:
                    continue
                fd = None
                try:
                    fd = os.pidfd_open(pid)
                    after = identity(pid)
                    if key(after) != key(row):
                        continue
                    poller = select.poll()
                    poller.register(fd, select.POLLIN)
                    if poller.poll(0):
                        continue
                    self.pending.register(fd, select.POLLIN)
                    self.entries[pid] = (fd, poller)
                    self.by_fd[fd] = pid
                    self.identities.append(row)
                    fd = None
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    # Unavailable pidfds leave that PID on the full discovery
                    # path. They never authorize a numeric-PID exclusion.
                    pass
                finally:
                    if fd is not None:
                        os.close(fd)
        except BaseException:
            self.close()
            raise

    def excludes(self, pid):
        entry = self.entries.get(pid)
        if entry is None:
            return False
        fd, poller = entry
        if not poller.poll(0):
            return True
        self.remove(pid)
        return False

    def remove(self, pid):
        fd, _ = self.entries.pop(pid)
        self.pending.unregister(fd)
        del self.by_fd[fd]
        os.close(fd)

    def retired(self):
        result = set()
        for fd, _ in self.pending.poll(0):
            pid = self.by_fd[fd]
            self.remove(pid)
            result.add(pid)
        return result

    def live_snapshot(self):
        self.retired()
        return set(self.entries)

    def close(self):
        for pid in list(self.entries):
            self.remove(pid)

def children(pid, fallback=None):
    """Read native children, with PPID discovery when that proc API is absent.

    Linux builds can omit task/*/children. An unavailable API must not turn a
    live owned workload into an empty RSS observation. Share a single fallback
    scan across one complete tree traversal; recheck identities before use.
    """
    if fallback is not None and 'by_parent' in fallback:
        return fallback['by_parent'].get(pid, set())
    result = set()
    try:
        tasks = list((Path('/proc') / str(pid) / 'task').iterdir())
    except (FileNotFoundError, ProcessLookupError):
        return result
    available = False
    for task in tasks:
        if not task.name.isdecimal():
            continue
        try:
            raw = (task / 'children').read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue
        available = True
        result.update(int(value) for value in raw.split())
    if available:
        return result
    if fallback is None:
        fallback = {}
    if 'by_parent' not in fallback:
        by_parent = {}
        identities = {}
        baseline = fallback.get('unowned_baseline')
        exclusions = baseline.live_snapshot() if baseline is not None else set()
        skipped = set()

        def observe(candidate_pid):
            try:
                row = identity(candidate_pid)
            except (FileNotFoundError, ProcessLookupError):
                return
            by_parent.setdefault(row['ppid'], set()).add(row['pid'])
            identities[row['pid']] = row

        # Most entries are live unrelated baseline processes. Keep their
        # directory names as strings; constructing Path objects for every
        # excluded PID adds work to every sampling tick.
        for name in os.listdir('/proc'):
            if not name.isdecimal():
                continue
            candidate_pid = int(name)
            if candidate_pid in exclusions:
                skipped.add(candidate_pid)
                continue
            observe(candidate_pid)
        if baseline is not None:
            # Recheck all held identities after traversal. If an excluded
            # process exited while its numeric PID was being skipped, reread
            # that PID now so a replacement is not hidden by the old snapshot.
            for candidate_pid in baseline.retired() & skipped:
                observe(candidate_pid)
        fallback['by_parent'] = by_parent
        fallback['identities'] = identities
    return fallback['by_parent'].get(pid, set())

def subreaper(value=None):
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    if libc.prctl(PR_GET_CHILD_SUBREAPER, ctypes.byref(previous), 0, 0, 0):
        raise OSError(ctypes.get_errno(), 'PR_GET_CHILD_SUBREAPER')
    if value is not None and libc.prctl(PR_SET_CHILD_SUBREAPER, int(value), 0, 0, 0):
        raise OSError(ctypes.get_errno(), 'PR_SET_CHILD_SUBREAPER')
    return previous.value

def selected_status(row):
    # Discovery already captured this pass's pre-status identity. Keep that
    # observation and check the identity again after reading status; another
    # read before status adds procfs work without another safety boundary.
    try:
        raw = (Path('/proc') / str(row['pid']) / 'status').read_text()
        after = identity(row['pid'])
    except (FileNotFoundError, ProcessLookupError):
        return None
    if key(after) != key(row):
        return None
    result = {**after, 'raw_stat_before': row['raw_stat'], 'raw_status_fields': {}}
    for line in raw.splitlines():
        name, _, value = line.partition(':')
        if name in FIELDS:
            parts = value.split()
            if len(parts) != 2 or parts[1] != 'kB' or int(parts[0]) < 0:
                raise ValueError('Invalid native proc RSS field')
            result['raw_status_fields'][name] = value.strip()
            result[name + '_bytes'] = int(parts[0]) * 1024
        elif name == 'Threads':
            result['raw_status_fields'][name] = value.strip()
            result['thread_count'] = int(value)
        elif name in ['Cpus_allowed_list', 'Mems_allowed_list']:
            result[name] = value.strip()
    return result

class OwnedTree:

    def __init__(self, events):
        self.self = identity(os.getpid())
        initial = {}
        if children(os.getpid(), initial):
            raise ValueError('Full descendant collector must start without children')
        self.baseline = UnownedBaseline(initial.get('identities', {}), self.self['pid'])
        try:
            self.original_subreaper = subreaper(True)
        except BaseException:
            self.baseline.close()
            raise
        self.events = events
        self.known = {}
        self.root = None
        self.proc = None
        self.reaped = {}
        self.all_reaped = False
        self.event('subreaper_enabled', collector=self.self, original=self.original_subreaper)

    def event(self, kind, **values):
        self.events.write(json.dumps(dict(event=kind, monotonic_ns=time.monotonic_ns(), **values)) + '\n')
        self.events.flush()

    def register(self, row, parent, adopted=False):
        if key(row) not in self.known:
            self.known[key(row)] = row
            self.event('owned_process_discovered', identity=row, parent_pid=parent, adopted=adopted)

    def start(self, command, out, err):
        self.proc = subprocess.Popen(command, stdout=out, stderr=err, start_new_session=True)
        self.root = identity(self.proc.pid)
        if self.root['ppid'] != self.self['pid'] or self.root['process_group'] != self.root['pid']:
            raise ValueError('Root is not the directly owned process session')
        self.register(self.root, self.self['pid'])
        self.event('root_started', identity=self.root, command=command)

    def discover(self):
        todo = [self.self['pid']]
        visited = set()
        rows = {}
        fallback = {'unowned_baseline': getattr(self, 'baseline', None)}
        while todo:
            parent = todo.pop()
            if parent in visited:
                continue
            visited.add(parent)
            for pid in children(parent, fallback):
                try:
                    snapshot = fallback.get('identities', {}).get(pid)
                    # A known identity from this pass is already owned. New
                    # identities still need a fresh parentage check before
                    # registration. Status sampling and signaling retain their
                    # post-read and pidfd identity checks respectively.
                    row = snapshot if snapshot and key(snapshot) in self.known else identity(pid)
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if row['ppid'] not in [parent, self.self['pid']]:
                    continue
                self.register(row, parent, adopted=row['ppid'] == self.self['pid'] and pid != self.root['pid'])
                rows[key(row)] = row
                todo.append(pid)
        return rows

    def reap(self):
        while True:
            try:
                info = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                if not self.all_reaped:
                    self.event('owned_tree_echild')
                self.all_reaped = True
                return
            if info is None:
                self.all_reaped = False
                return
            row = identity(info.si_pid)
            if row['ppid'] != self.self['pid']:
                raise ValueError('Waitable child is not owned by collector')
            self.register(row, self.self['pid'], adopted=row['pid'] != self.root['pid'])
            pid, status, usage = os.wait4(row['pid'], 0)
            code = os.waitstatus_to_exitcode(status)
            self.reaped[key(row)] = code
            self.event('owned_process_reaped', identity=row, wait_status=status, exit_code=code, usage=dict(user_seconds=usage.ru_utime, system_seconds=usage.ru_stime, maxrss_KiB=usage.ru_maxrss))
            if pid == self.root['pid']:
                if row['start_ticks'] != self.root['start_ticks']:
                    raise ValueError('Root PID was reused')
                self.proc.returncode = code

    def signal_owned(self, row, signum):
        try:
            fd = os.pidfd_open(row['pid'])
        except ProcessLookupError:
            return
        try:
            current = identity(row['pid'])
            if key(current) != key(row):
                self.event('signal_skipped_reused_pid', expected=row, actual=current)
                return
            if key(current) not in self.known:
                raise ValueError('Refuse signal for an undiscovered process')
            signal.pidfd_send_signal(fd, signum)
            self.event('owned_process_signaled', identity=current, signal=signum)
        except (FileNotFoundError, ProcessLookupError):
            pass
        finally:
            os.close(fd)

    def cleanup(self):
        if self.proc is None or self.all_reaped:
            return
        for signum, grace in [(signal.SIGTERM, 5), (signal.SIGKILL, 5)]:
            deadline = time.monotonic() + grace
            sent = set()
            while True:
                rows = self.discover()
                self.reap()
                if self.all_reaped:
                    return
                for ident, row in rows.items():
                    if ident not in sent and row['state'] != 'Z':
                        self.signal_owned(row, signum)
                        sent.add(ident)
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
        raise RuntimeError('Owned descendant cleanup did not reach ECHILD')

    def restore(self):
        try:
            subreaper(self.original_subreaper)
        finally:
            self.baseline.close()

def total(records, field):
    return sum((row[field] for row in records)) if records and all((field in row for row in records)) else None

def file_size(path):
    return Path(path).stat().st_size

def collect(args, command):
    if args.proc_profile != 'linux' or platform.system() != 'Linux' or args.smaps_rollup:
        raise ValueError('Full descendant mode requires Linux status RSS without smaps')
    args.output.mkdir(parents=True, exist_ok=False)
    program = Path(shutil.which(command[0]) or command[0]).resolve(strict=True)
    record = dict(schema_version=3, kind='linux_full_descendant_rss', status='error', workload_id=args.workload_id, command=command, program=dict(path=str(program), bytes=file_size(program)), system_label=args.system_label, proc_profile='linux', boot_run_id=args.boot_run_id, workload_threads=args.threads, replication_unit='process execution within one guest boot', full_descendants=True, process_scope='root and all owned descendants through ECHILD under Linux subreaper', system=platform.uname()._asdict(), guest_boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(), requested_interval_ms=args.interval_ms, timeout_seconds=args.timeout, sampling_enabled=not args.no_sampling, smaps_rollup_enabled=False, sampled_peak_sum_rss_bytes=None, sampled_peak_sum_pte_bytes=None, samples=0, nonempty_samples=0, empty_samples=0, timed_out=False, interrupted_signal=None, all_descendants_reaped=False, sampler_allowed_guest_cpus=sorted(os.sched_getaffinity(0)), limitations=['Summed process RSS can double-count shared pages and is not unique physical memory.', 'Periodic scans can miss short-lived processes and peaks; a sampled peak is a lower bound.', 'Unsampled control only waits/reaps; periodic ownership/RSS scans are off, with discovery reserved for interruption cleanup.', 'Sequential status observations are not an atomic memory snapshot.'])
    tree = None
    old_handlers = {}
    begin = time.monotonic_ns()
    previous = None
    intervals = []
    scan_ns = []
    record['begin_monotonic_ns'] = begin

    def interrupted(signum, frame):
        record['interrupted_signal'] = signum
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise InterruptedError('RSS collection interrupted')
    for signum in [signal.SIGTERM, signal.SIGINT]:
        old_handlers[signum] = signal.signal(signum, interrupted)
    with (args.output / 'stdout').open('xb') as out, (args.output / 'stderr').open('xb') as err, (args.output / 'samples.jsonl').open('x') as samples, (args.output / 'process-events.jsonl').open('x') as events:
        try:
            tree = OwnedTree(events)
            tree.start(command, out, err)
            record['collector_identity'] = tree.self
            record['root_identity'] = tree.root
            record['unowned_before_workload'] = tree.baseline.identities
            while True:
                stamp = time.monotonic_ns()
                rows = {} if args.no_sampling else tree.discover()
                tree.reap()
                if tree.all_reaped:
                    if tree.proc.returncode is None:
                        raise ValueError('Root did not have a native exit status')
                    break
                if stamp - begin > args.timeout * 1000000000.0:
                    record['timed_out'] = True
                    raise TimeoutError('Complete descendant lifetime timeout')
                if not args.no_sampling:
                    observed = [value for row in rows.values() if (value := selected_status(row)) is not None]
                    rss = total(observed, 'VmRSS_bytes')
                    pte = total(observed, 'VmPTE_bytes')
                    end_scan = time.monotonic_ns()
                    samples.write(json.dumps(dict(monotonic_ns=stamp, scan_end_monotonic_ns=end_scan, scan_duration_ns=end_scan - stamp, processes=observed, sum_rss_bytes=rss, sum_pte_bytes=pte)) + '\n')
                    samples.flush()
                    record['samples'] += 1
                    record['nonempty_samples'] += rss is not None
                    record['empty_samples'] += rss is None
                    if rss is not None:
                        record['sampled_peak_sum_rss_bytes'] = max(record['sampled_peak_sum_rss_bytes'] or 0, rss)
                    if pte is not None:
                        record['sampled_peak_sum_pte_bytes'] = max(record['sampled_peak_sum_pte_bytes'] or 0, pte)
                    scan_ns.append(end_scan - stamp)
                    if previous is not None:
                        intervals.append(stamp - previous)
                    previous = stamp
                remaining = args.interval_ms / 1000 - (time.monotonic_ns() - stamp) / 1000000000.0
                if remaining > 0:
                    time.sleep(remaining)
            record['exit_status'] = tree.proc.returncode
            record['all_descendants_reaped'] = tree.all_reaped
            record['status'] = 'passed' if tree.proc.returncode == 0 and all((code == 0 for code in tree.reaped.values())) else 'failed'
        except (Exception, KeyboardInterrupt) as error:
            record['error'] = f'{type(error).__name__}: {error}'
        finally:
            if tree is not None:
                try:
                    tree.cleanup()
                    record['all_descendants_reaped'] = tree.all_reaped
                except Exception as error:
                    record['status'] = 'error'
                    record['cleanup_error'] = str(error)
                record['exit_status'] = tree.proc.returncode if tree.proc else None
                record['owned_processes'] = [dict(pid=pid, start_ticks=ticks) for pid, ticks in sorted(tree.known)]
                record['reaped_processes'] = [dict(pid=pid, start_ticks=ticks, exit_code=code) for (pid, ticks), code in sorted(tree.reaped.items())]
                tree.restore()
    record['end_monotonic_ns'] = time.monotonic_ns()
    record['elapsed_seconds'] = (record['end_monotonic_ns'] - begin) / 1000000000.0
    record['mean_actual_interval_ms'] = sum(intervals) / len(intervals) / 1000000.0 if intervals else None
    record['max_actual_interval_ms'] = max(intervals) / 1000000.0 if intervals else None
    record['max_scan_ms'] = max(scan_ns) / 1000000.0 if scan_ns else None
    record['total_scan_seconds'] = sum(scan_ns) / 1000000000.0
    record['artifacts'] = [dict(path=name, bytes=(args.output / name).stat().st_size) for name in ['stdout', 'stderr', 'samples.jsonl', 'process-events.jsonl']]
    (args.output / 'summary.json').write_text(json.dumps(record, indent=2) + '\n')
    for signum, handler in old_handlers.items():
        signal.signal(signum, handler)
    return 0 if record['status'] == 'passed' else 124 if record['timed_out'] else 1
