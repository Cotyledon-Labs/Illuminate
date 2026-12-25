"""The schema of a new database."""
import os
import tempfile
import unittest

from illuminate import db


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_a_request_has_one_column_per_field(self):
        db.init(os.path.join(self._tmp.name, 'new.db'))
        with db.connect() as c:
            self.assertEqual([r[1] for r in c.execute('PRAGMA table_info(requests)')],
                             ['epoch', 'id', 'at', 'ttft', 'tps', 'pf', 'ctx', 'out', 'prompt'])

    def test_a_kept_connection_stays_open_until_an_error_then_starts_clean(self):
        db.init(os.path.join(self._tmp.name, 'new.db'))
        kept = db.Kept()
        self.addCleanup(kept.close)
        with kept.connect() as first:
            first.execute("INSERT INTO settings VALUES ('a', '1')")
        with db.connect() as c:  # committed, so every other connection sees it
            self.assertEqual(c.execute("SELECT value FROM settings WHERE key='a'").fetchall(), [('1',)])
        with self.assertRaises(ValueError), kept.connect() as second:
            self.assertIs(second, first)
            second.execute("INSERT INTO settings VALUES ('b', '2')")
            raise ValueError
        with kept.connect() as third:
            self.assertIsNot(third, first)
            self.assertEqual(third.execute("SELECT count(*) FROM settings WHERE key='b'").fetchone(), (0,))


if __name__ == '__main__':
    unittest.main()
