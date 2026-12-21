"""Guest-side whole-command profiling. The HTTP client is outside the scope."""
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import time

# Block the owner after wait so the last scoped task can switch out.
# Its unscoped parent sends the acknowledgement after 250 ms.
COUNTERS = """
endpoint=/proc/breakdown-counters
echo 2 > "$endpoint" || exit 2
"$@"
status=$?
echo "$status" > /tmp/file-child-status
read -r drain && [ "$drain" = drained ] || exit 2
echo 0 > "$endpoint" || exit 2
cat "$endpoint" > /tmp/file-counters || exit 2
exit "$status"
"""


class Profile:
    def __init__(self, system, name, n, command):
        self.output = Path('/profiles') / f'{name}-{n}'
        self.output.mkdir()
        self.linux = system == 'linux'
        self.status = Path('/tmp/file-child-status')
        self.status.unlink(missing_ok=True)
        if self.linux:
            command = ['perf', 'record', '--sample-cpu', '--clockid', 'mono',
                       '-e', 'cpu-clock', '-F', '199', '-g', '-o', '/tmp/file.perf',
                       '--', *command]
        else:
            command = ['sh', '-c', COUNTERS, 'collector', *command]
        (self.output / 'argv.json').write_text(json.dumps(command))
        self.begin = time.monotonic_ns()
        with (self.output / 'command.err').open('wb') as err:
            self.proc = sp.Popen(command, stdin=sp.PIPE, stderr=err)

    def finish(self, server=False):
        if server:
            pid = int(Path('/tmp/http.pid').read_text())
            assert pid > 1 and self.proc.poll() is None
            os.kill(pid, signal.SIGTERM)
        if not self.linux:
            deadline = time.monotonic() + 180
            while not self.status.exists():
                assert self.proc.poll() is None and time.monotonic() < deadline
                time.sleep(.01)
            time.sleep(.25)
            self.proc.stdin.write(b'drained\n')
            self.proc.stdin.flush()
        self.proc.wait(timeout=180)
        end = time.monotonic_ns()
        rc = self.proc.returncode
        if rc != 0 and not (server and rc in (-15, 143)):
            print((self.output / 'command.err').read_text(errors='replace')[-900:])
            raise RuntimeError(f'collector failed {rc}')
        meta = dict(window=dict(begin_ns=self.begin, end_ns=end, exit_status=rc),
                    uname=dict(system=os.uname().sysname, machine=os.uname().machine))
        if self.linux:
            stack = int(Path('/proc/sys/kernel/perf_event_max_stack').read_text())
            meta['max_stack'] = stack
            with (self.output / 'perf-script.txt').open('wb') as out, (self.output / 'script.err').open('wb') as err:
                sp.run(['perf', 'script', '-i', '/tmp/file.perf', '--ns', '--show-lost-events',
                        '-F', 'pid,tid,cpu,time,period,event,misc,ip,sym,dso',
                        '--max-stack', str(stack), '--kallsyms', '/proc/kallsyms'],
                       stdout=out, stderr=err, check=True)
            import shutil
            shutil.copyfile('/tmp/file.perf', self.output / 'perf.data')
            Path('/tmp/file.perf').unlink()
        else:
            assert int(self.status.read_text()) == rc
            (self.output / 'counters.jsonl').write_bytes(Path('/tmp/file-counters').read_bytes())
        (self.output / 'window.json').write_text(json.dumps(meta))
