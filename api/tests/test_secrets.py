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
            self.assertEqual(FileSource(p).get(), ' fixture ')
            p.chmod(0o640)
            with self.assertRaises(SecretError):
                FileSource(p).get()
            p.chmod(0o600)
            link = Path(d) / 'link'
            link.symlink_to(p)
            with self.assertRaises(SecretError):
                FileSource(link).get()

    def _read(self, raw):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'token'
            p.write_bytes(raw)
            p.chmod(0o600)
            return FileSource(p).get()

    def test_file_newlines_are_not_normalized(self):
        # ровно один завершающий перевод строки не входит в значение, остальное байт в байт
        self.assertEqual(self._read(b'abc'), 'abc')
        self.assertEqual(self._read(b'abc\n'), 'abc')
        self.assertEqual(self._read(b'abc\r\n'), 'abc')
        self.assertEqual(self._read(b'abc\n\n'), 'abc\n')
        self.assertEqual(self._read(b'abc\r\n\r\n'), 'abc\r\n')
        self.assertEqual(self._read(b'abc\r'), 'abc\r')
        # внутренние CRLF, CR и LF не превращаются в LF
        self.assertEqual(self._read(b'a\r\nb\rc\nd'), 'a\r\nb\rc\nd')
        self.assertEqual(self._read(b'a\r\nb\rc\nd\r\n'), 'a\r\nb\rc\nd')

    def test_file_invalid_or_empty_content_is_rejected(self):
        for raw in (b'\xff\xfe', b'ab\x80c\n', b'', b'\n', b'\r\n', b' \n'):
            with self.assertRaises(SecretError, msg=repr(raw)):
                self._read(raw)

    def test_file_size_limit_in_bytes(self):
        self.assertEqual(len(self._read(b'a' * 65536)), 65536)
        self.assertEqual(len(self._read(b'a' * 65536 + b'\n')), 65536)
        self.assertEqual(len(self._read(b'a' * 65536 + b'\r\n')), 65536)
        with self.assertRaises(SecretError):
            self._read(b'a' * 65536 + b'\n\n')
        with self.assertRaises(SecretError):
            self._read(b'a' * 65537)
        # многобайтные символы считаются байтами
        with self.assertRaises(SecretError):
            self._read('я'.encode('utf-8') * 40000)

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
