"""Raw QMP retention regression; these fixtures are not VM measurements."""
import io
import json
from pathlib import Path
import tempfile
import unittest

from qmp_journal import QMPJournal, require_frequency


class Duplex:
    def __init__(self, replies):
        self.readable = io.BytesIO(b''.join(json.dumps(x).encode() + b'\n' for x in replies))
        self.writable = io.BytesIO()

    def readline(self):
        return self.readable.readline()

    def write(self, value):
        return self.writable.write(value)

    def flush(self):
        pass


class JournalTests(unittest.TestCase):
    def test_failed_frequency_check_keeps_actual_reply_and_request(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'qmp.json'
            stream = Duplex([{'QMP': {'version': {}}}, {'event': 'STOP'},
                             {'return': 2200000000, 'id': 1}])
            journal = QMPJournal(stream, output)
            actual = journal.execute('qom-get', {'path': '/machine/cpu/0', 'property': 'tsc-frequency'})
            with self.assertRaisesRegex(ValueError, '2200000000'):
                require_frequency(actual)
            rows = json.loads(output.read_text())
            self.assertEqual(rows[-1]['request']['arguments']['property'], 'tsc-frequency')
            self.assertEqual(rows[-1]['replies'][-1]['return'], actual)

    def test_error_reply_and_closed_connection_are_retained(self):
        for response in ([{'error': {'class': 'GenericError'}, 'id': 1}], []):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'qmp.json'
                journal = QMPJournal(Duplex([{'QMP': {}}, *response]), output)
                with self.assertRaises(RuntimeError):
                    journal.execute('query-kvm')
                last = json.loads(output.read_text())[-1]
                self.assertEqual(last['request']['execute'], 'query-kvm')
                self.assertTrue(last.get('error') or last['replies'])


if __name__ == '__main__':
    unittest.main()
