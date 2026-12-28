"""Request ids and engine start keys are stored as numbers when they are numbers, and read back as text."""
import unittest

from illuminate import db, query
from tests.helpers import DbTest

class StoredKeyTests(DbTest):
    def add(self, epoch='1797737148', rid='5955', at=1000.0):
        with db.connect() as c:
            db.insert_requests(c, [(epoch, rid, at, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, None)])

    def test_numbers_are_stored_as_numbers_and_other_keys_as_text(self):
        self.add()
        self.add('1797737148@model', '0-12', 1001.0)
        self.add('unknown', '7', 1002.0)
        self.assertEqual(self.sql('SELECT typeof(epoch), typeof(id) FROM requests ORDER BY at'),
                         [('integer', 'integer'), ('text', 'text'), ('text', 'integer')])
        self.insert('config', ('1797737148', 1.0, 'v', '{}'))
        self.insert('config', ('1797737148@model', 1.0, 'v', '{}'))
        self.assertEqual(self.sql("SELECT count(*) FROM config WHERE epoch='1797737148'"), [(1,)])

    def test_the_api_still_reports_text(self):
        self.add()
        self.insert('engine_meta', (999.0, '1797737148', 'v1', 1, 0, 0, 0), (1000.0, '1797737148', 'v1', 5, 0, 0, 0))
        raw = query.answer('requests', {'start': '0', 'end': '2000'})['rows'][0]
        self.assertEqual((raw['epoch'], raw['data']['id']), ('1797737148', '5955'))
        tab = query.dashboard({'tab': 'Requests', 'start': '0', 'end': '2000', 'epoch': '1797737148', 'id': '95'}, now=2000)
        self.assertEqual([r['id'] for r in tab['requests']], ['5955'])
        self.assertEqual([e['epoch'] for e in tab['epochs']], ['1797737148'])

    def test_step_counters_are_found_by_engine_start(self):
        self.insert('engine_meta', (999.0, '1797737148', 'v1', 1, 0, 0, 0), (1000.0, '1797737148', 'v1', 5, 0, 0, 0))
        tab = query.dashboard({'tab': 'Analysis', 'start': '0', 'end': '2000'}, now=2000)
        self.assertEqual(tab['scheduler']['1797737148']['steps_decode'], 4)



if __name__ == '__main__':
    unittest.main()
