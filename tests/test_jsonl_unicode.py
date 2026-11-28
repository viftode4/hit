import tempfile
import unittest
from pathlib import Path

from hit import store


class JsonlUnicodeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "posts.jsonl"

    def test_writers_round_trip_unicode_separators_in_captions(self):
        caption = "line\u2028paragraph\u2029next\u0085end"
        rows = [{"id": "1", "caption": caption}, {"id": "2", "caption": "second"}]

        for writer in (store.append_jsonl, store.write_jsonl):
            with self.subTest(writer=writer.__name__):
                self.path.unlink(missing_ok=True)
                writer(self.path, rows)
                self.assertIn(caption.encode("utf-8"), self.path.read_bytes())
                self.assertEqual(store.read_jsonl(self.path), rows)

    def test_reads_lf_and_crlf_records_with_blank_lines(self):
        self.path.write_bytes(b'\n{"id": "1"}\r\n \t\r\n{"id": "2"}\n')

        self.assertEqual(store.read_jsonl(self.path), [{"id": "1"}, {"id": "2"}])

    def test_reports_corruption_on_second_physical_line(self):
        self.path.write_bytes('{"caption": "first\u2028line"}\n{invalid}\n'.encode("utf-8"))

        with self.assertRaises(store.HitError) as caught:
            store.read_jsonl(self.path)

        self.assertEqual(caught.exception.code, "corrupt_file")
        self.assertTrue(caught.exception.message.startswith(f"{self.path}:2: "),
                        caught.exception.message)
