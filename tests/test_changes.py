"""Changes that a user adds to the settings log, and the rows of hidden keys."""
import unittest
from unittest.mock import patch

from illuminate import db, query, settings, settings_log
from illuminate.query import tabs
from tests.helpers import DbTest


class UserChangeTests(DbTest):
    def add(self, ts, key, value):
        with db.connect() as c:
            settings_log.add_change(c, ts, key, value)

    def test_a_change_is_logged_with_the_source_user_and_can_be_filtered_on(self):
        self.add(100.0, 'harness', 'changed to pi from vscode')
        with db.connect() as c:
            self.assertEqual(settings_log.history(c, 0, 200, 10, 0)['rows'],
                             [{'ts': 100.0, 'source': 'user', 'key': 'harness', 'value': 'changed to pi from vscode'}])
            self.assertEqual(settings_log.options(c), {'harness': ['"changed to pi from vscode"']})

    def test_two_changes_of_a_key_at_one_time_are_both_kept_in_order(self):
        self.add(100.0, 'agents.md', 'one')
        self.add(100.0, 'agents.md', 'two')
        with db.connect() as c:
            rows = settings_log.history(c, 0, 200, 10, 0)['rows']
        self.assertEqual([r['value'] for r in rows], ['one', 'two'])
        self.assertLess(rows[0]['ts'], rows[1]['ts'])
        self.assertAlmostEqual(rows[1]['ts'], 100.0, delta=.01)

    def test_a_change_is_checked_and_trimmed(self):
        self.assertEqual(settings.validate_change({'ts': 5, 'key': ' harness ', 'value': ' pi '}), (5.0, 'harness', 'pi'))
        good = {'ts': 5, 'key': 'k', 'value': 'v'}
        for bad in ([], {}, {**good, 'more': 1}, {**good, 'ts': 'now'}, {**good, 'ts': 0}, {**good, 'ts': 1e12},
                    {**good, 'key': '  '}, {**good, 'key': 5}, {**good, 'key': 'k' * 201},
                    {**good, 'value': ''}, {**good, 'value': None}, {**good, 'value': 'v' * 4001}):
            with self.assertRaises(ValueError, msg=bad):
                settings.validate_change(bad)


class OwnKeyTests(DbTest):
    def rows(self):
        return self.sql('SELECT ts, source, key, value FROM settings_log ORDER BY ts, key')

    def add(self, ts, key, value):
        with db.connect() as c:
            settings_log.add_change(c, ts, key, value)

    def edit(self, old, ts, key, value):
        with db.connect() as c:
            settings_log.edit_change(c, old, ts, key, value)

    def test_a_key_that_illuminate_logs_cannot_be_added_to_or_taken(self):
        with db.connect() as c:
            settings_log.record(c, 50, 'config', {'config.file': '/x'})
        self.add(100, 'harness', 'pi')
        with self.assertRaisesRegex(ValueError, 'Illuminate logs config.file itself'):
            self.add(100, 'config.file', 'y')
        with self.assertRaisesRegex(ValueError, 'Illuminate logs config.file itself'):
            self.edit((100, 'harness'), 100, 'config.file', 'pi')
        with db.connect() as c:
            self.assertEqual(settings_log.user_keys(c), ['harness'])

    def test_a_key_that_illuminate_starts_to_log_leaves_your_rows_editable(self):
        self.add(100, 'config.file', 'mine')
        with db.connect() as c:
            settings_log.record(c, 150, 'config', {'config.file': '/x'})
            self.assertEqual(settings_log.user_keys(c), [])
        self.edit((100, 'config.file'), 101, 'config.file', 'still mine')
        self.assertEqual(self.rows()[0], (101, 'user', 'config.file', '"still mine"'))

    def test_edit_changes_the_time_and_value_of_one_row(self):
        self.add(100, 'harness', 'pi')
        self.add(200, 'harness', 'vscode')
        self.edit((100, 'harness'), 90, 'harness', 'pi 2')
        self.assertEqual(self.rows(), [(90, 'user', 'harness', '"pi 2"'), (200, 'user', 'harness', '"vscode"')])
        self.edit((90, 'harness'), 200, 'harness', 'same time as the other')
        self.assertEqual([r[0] for r in self.rows()], [200, 200.001])

    def test_a_new_key_name_renames_all_your_rows_of_the_old_one(self):
        self.add(100, 'harnes', 'pi')
        self.add(200, 'harnes', 'vscode')
        self.edit((200, 'harnes'), 210, 'harness', 'code')
        self.assertEqual(self.rows(), [(100, 'user', 'harness', '"pi"'), (210, 'user', 'harness', '"code"')])

    def test_the_name_of_another_of_your_keys_moves_only_that_row(self):
        self.add(100, 'harness', 'pi')
        self.add(200, 'plugins', 'a')
        self.add(300, 'plugins', 'wrong key')
        self.edit((300, 'plugins'), 100, 'harness', 'vscode')
        self.assertEqual([(r[0], r[2], r[3]) for r in self.rows()],
                         [(100, 'harness', '"pi"'), (100.001, 'harness', '"vscode"'), (200, 'plugins', '"a"')])

    def test_delete_takes_one_of_your_rows_and_nothing_else(self):
        with db.connect() as c:
            settings_log.record(c, 50, 'config', {'config.file': '/x'})
        self.add(100, 'harness', 'pi')
        self.add(200, 'harness', 'vscode')
        with db.connect() as c:
            settings_log.delete_change(c, (100, 'harness'))
            for gone in ((100, 'harness'), (50, 'config.file')):
                with self.assertRaisesRegex(ValueError, 'not there'):
                    settings_log.delete_change(c, gone)
        with self.assertRaisesRegex(ValueError, 'not there'):
            self.edit((50, 'config.file'), 50, 'config.file', 'x')
        self.assertEqual([(r[0], r[2]) for r in self.rows()], [(50, 'config.file'), (200, 'harness')])

    def test_the_row_to_edit_is_checked(self):
        self.assertEqual(settings.validate_row({'ts': 5, 'key': 'k'}), (5.0, 'k'))
        for bad in (None, {}, {'ts': 5}, {'ts': 'x', 'key': 'k'}, {'ts': 5, 'key': 7}):
            with self.assertRaises(ValueError, msg=bad):
                settings.validate_row(bad)


class HiddenRowTests(DbTest):
    def test_each_hidden_key_gives_its_changes_or_the_last_one_before_the_range(self):
        with db.connect() as c:
            for ts, key, value in ((10, 'old', 'a'), (20, 'old', 'b'), (110, 'busy', 'c'), (120, 'busy', 'd'),
                                   (130, 'busy', 'e'), (900, 'later', 'f')):
                settings_log.add_change(c, ts, key, value)
            rows = settings_log.rows_of(c, ['old', 'busy', 'later', 'never'], 100, 200, 2)
        self.assertEqual([(r['ts'], r['value']) for r in rows], [(20, 'b'), (120, 'd'), (130, 'e')])

    def test_the_analysis_tab_keeps_the_newest_changes_when_there_are_too_many(self):
        with db.connect() as c:
            for ts in (100, 110, 120):
                settings_log.add_change(c, ts, 'harness', str(ts))
        with patch.object(tabs, 'CHANGE_ROWS', 2):
            changes = query.dashboard({'tab': 'Analysis', 'start': '0', 'end': '200'}, now=200)['settings_changes']
        self.assertEqual([r['value'] for r in changes['rows']], ['120', '110'])
        self.assertEqual(changes['next_offset'], 2)

    def test_the_analysis_tab_sends_hidden_rows_apart(self):
        with db.connect() as c:
            settings_log.add_change(c, 100, 'harness', 'pi')
            settings_log.add_change(c, 110, 'noise', 'n')
        db.save_settings({'hidden_setting_keys': ['noise']})
        changes = query.dashboard({'tab': 'Analysis', 'start': '0', 'end': '200'}, now=200)['settings_changes']
        self.assertEqual([r['key'] for r in changes['rows']], ['harness'])
        self.assertEqual([r['key'] for r in changes['hidden_rows']], ['noise'])
        self.assertEqual(changes['user_keys'], ['harness', 'noise'])


if __name__ == '__main__':
    unittest.main()
