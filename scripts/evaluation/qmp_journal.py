"""Persist actual QMP replies before checking realized VM properties."""
import json
from pathlib import Path


class QMPJournal:
    def __init__(self, stream, output, greeting=None):
        self.stream = stream
        self.output = Path(output)
        if self.output.exists():
            raise ValueError('Refuse to replace an existing QMP observation')
        self.rows = []
        if greeting is None:
            line = stream.readline()
            if not line:
                raise RuntimeError('QMP closed before its greeting')
            greeting = json.loads(line)
        self.rows.append({'greeting': greeting})
        self.save()
        if 'QMP' not in greeting:
            raise RuntimeError('Missing native QMP greeting')

    def save(self):
        temporary = self.output.with_name(self.output.name + '.tmp')
        temporary.write_text(json.dumps(self.rows, indent=2) + '\n')
        temporary.replace(self.output)

    def execute(self, command, arguments=None):
        request = {'execute': command, 'id': len(self.rows)}
        if arguments is not None:
            request['arguments'] = arguments
        row = {'request': request, 'replies': []}
        self.rows.append(row)
        self.save()
        self.stream.write(json.dumps(request).encode() + b'\n')
        self.stream.flush()
        while True:
            line = self.stream.readline()
            if not line:
                row['error'] = 'QMP closed before response'
                self.save()
                raise RuntimeError(row['error'])
            reply = json.loads(line)
            row['replies'].append(reply)
            self.save()
            if 'event' in reply:
                continue
            if reply.get('id') != request['id'] or 'return' not in reply:
                raise RuntimeError('QMP rejected request or returned a different identity')
            return reply['return']


def require_frequency(actual, expected=2250000000):
    if type(actual) is not int or actual != expected:
        raise ValueError(f'Realized TSC frequency {actual!r} differs from {expected}')
