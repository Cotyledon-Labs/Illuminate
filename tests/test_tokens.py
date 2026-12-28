from unittest.mock import patch

from illuminate import db, settings, state, tiers, query
from tests.test_query import Base, dash, NOW


class TokenTests(Base):
    def test_models_history_and_filters(self):
        old = NOW - 100 * 86400
        with db.connect() as c:
            tiers.model_suffix(c, 'first')
            tiers.model_suffix(c, 'new@2')
        self.add_requests(('1', 'a', old, '{"prompt":20,"out":3}'),
                          ('2@new@2', 'b', NOW, '{"prompt":30,"out":7}'),
                          ('3', 'c', NOW, '{"prompt":10,"out":5}'))
        self.sql("UPDATE requests SET cached=12 WHERE id='b'")
        self.sql("UPDATE requests SET cached=11 WHERE id='c'")
        data = dash(tab='Tokens', all='true')
        self.assertEqual(data['range']['start'], old)
        usage = data['tokens']
        self.assertEqual((usage['input'], usage['output'], usage['cached'], usage['unknown']), (60, 15, 12, 30))
        self.assertEqual(usage['minutes'], {int(old // 60): 3, int(NOW // 60): 12})
        self.assertEqual(usage['models']['new@2']['cached'], 12)
        self.assertEqual(dash(all='true')['tokens']['input'], 60)
        self.assertEqual(dash()['tokens']['output'], 12)
        self.assertEqual(dash(tab='Tokens', start=old, end=NOW, model='first')['tokens']['input'], 30)
        self.assertEqual(dash(tab='Tokens', epoch='2@new@2')['tokens']['input'], 30)
        self.assertEqual(dash(version='unknown')['tokens']['input'], 40)
        self.assertEqual(dash(tab='Tokens', start=old)['tokens']['input'], 60)
        self.assertEqual(dash(tab='Tokens', settings='{"absent":"1"}')['tokens']['count'], 0)

    def test_empty_partial_and_invalid(self):
        self.assertEqual(dash(tab='Tokens', all='true')['tokens']['count'], 0)
        self.add_requests(('1', 'a', NOW, '{"prompt":2}'), ('1', 'b', NOW, '{"out":9}'))
        usage = dash(tab='Tokens')['tokens']
        self.assertEqual((usage['input'], usage['output'], usage['missing']), (2, 9, 2))
        for args in [dict(start=NOW, end=NOW), dict(start=-1, end=NOW), dict(start=1, end=1e20)]:
            with self.assertRaises(query.BadRequest):
                dash(tab='Tokens', **args)

    def test_rates(self):
        rates = {'first': {'input': 1.5, 'cached': 0, 'output': 3}}
        db.save_settings(settings.validate({'token_prices': rates}, db.settings()))
        self.assertEqual(dash(tab='Tokens')['token_prices'], rates)
        db.save_settings({'token_prices': {'second': rates['first']}})
        self.assertEqual(set(db.setting('token_prices')), {'first', 'second'})
        for invalid in [[], {'a': None}, {'a': {}}, {'a': dict(rates['first'], cached=-1)}]:
            with self.assertRaises(ValueError):
                settings.validate({'token_prices': invalid}, db.settings())

    def test_all_time_includes_host_history_and_keeps_request_minutes(self):
        self.add_estimates((NOW - 1000000, 5, [], 0, 0, 0, 90, 5, 6))
        self.add_requests(('1', 'a', NOW - 10, '{"prompt":10,"out":5}'))
        self.sql("UPDATE requests SET model='Orchid'")
        data = dash(tab='Tokens', all='true')
        self.assertEqual(data['range']['start'], NOW - 1000000)
        self.assertEqual(data['tokens']['minutes'], {int((NOW - 10) // 60): 5})
        self.assertEqual(data['tokens']['models']['Orchid']['output'], 5)

    def test_every_history_tab_and_csv_keep_long_ranges(self):
        old = NOW - 120 * 86400
        self.add_requests(('1', 'old', old, '{"prompt":5,"out":4}'), ('1', 'recent', NOW, '{"out":8}'))
        self.insert('settings_log', (old - 60, 'user', 'test', '1'))
        for tab in ('Overview', 'Tokens', 'Requests', 'Performance', 'Memory', 'Hardware', 'Analysis'):
            with self.subTest(tab=tab):
                full = dash(tab=tab, all='true')
                self.assertTrue(full['range']['all'])
                self.assertEqual(full['range']['start'], old - 60)
                custom = dash(tab=tab, start=old, end=NOW - 1)
                self.assertEqual((custom['range']['start'], custom['range']['end']), (old, NOW - 1))
                if tab == 'Requests':
                    self.assertEqual(full['request_stats']['count'], 2)
                    self.assertEqual(custom['request_stats']['count'], 1)
        with patch('illuminate.query.raw.time.time', return_value=NOW):
            self.assertIn(b'old', query.export_csv({'all': 'true'}))

    def test_remote_history_excludes_local_power(self):
        self.add_estimates((NOW - 1000000, 5, [], 0, 0, 0, 90, 5, 6))
        self.add_requests(('1', 'a', NOW - 10, '{"prompt":10,"out":5}'))
        with patch.dict(state.servers, {'': {'local': False}}):
            self.assertEqual(dash(tab='Performance', all='true')['range']['start'], NOW - 10)
