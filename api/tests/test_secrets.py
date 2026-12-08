import os
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo.secrets import SecretError, EnvironmentSource, FileSource, ConnectionSource


class SecretTests(unittest.TestCase):
    def test_environment(self):
        self.assertEqual(EnvironmentSource({'TOKEN': 'fixture'}).get('TOKEN'), 'fixture')
        with self.assertRaises(SecretError):
            EnvironmentSource({}).get('TOKEN')

    def test_file_requires_private_regular_file_and_returns_value(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'token'
            p.write_text(' fixture \n')
            p.chmod(0o600)
            self.assertEqual(FileSource(p).get(), ' fixture \n')
            p.chmod(0o640)
            with self.assertRaises(SecretError):
                FileSource(p).get()
            p.chmod(0o600)
            link = Path(d) / 'link'
            link.symlink_to(p)
            with self.assertRaises(SecretError):
                FileSource(link).get()

    def test_connection_client_scoping_and_sanitized_errors(self):
        calls = []
        def read(client, name):
            calls.append((client, name))
            if client == 'a':
                return 'fixture'
            raise RuntimeError('private fixture')
        source = ConnectionSource(read)
        self.assertEqual(source.get('a', 'yandex'), 'fixture')
        self.assertEqual(calls, [('a', 'yandex')])
        with self.assertRaises(SecretError) as err:
            source.get('b', 'yandex')
        self.assertNotIn('private fixture', str(err.exception))
        with self.assertRaises(SecretError):
            source.get('', 'yandex')

if __name__ == '__main__':
    unittest.main()
