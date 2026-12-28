"""The Tokens tab estimates missing cache splits without changing the stored history."""
from unittest.mock import patch

from illuminate import db, state, tiers
from tests.test_query import Base, NOW, dash


class CacheEstimates(Base):
    def test_timing_only_for_missing_counts_and_the_matching_request(self):
        self.add_requests(('a', 1, NOW - 61, '{"prompt":100,"pf":100,"ttft":1,"out":3}'),
                          ('a', 1, NOW - 5, '{"prompt":100,"pf":100,"ttft":1,"out":7}'),
                          ('a', 2, NOW - 4, '{"prompt":100,"pf":80,"ttft":1,"out":1,"cached":10}'),
                          ('a', 3, NOW - 3, '{"prompt":100,"pf":80,"ttft":1,"out":2,"cached":0}'))
        self.insert('request_waits', ('a', 1, NOW - 62, .75), ('a', 1, NOW - 2, .5),
                    ('a', 2, NOW - 6, .4), ('a', 3, NOW - 5, .4))
        usage = dash(tab='Tokens')['tokens']
        self.assertEqual(usage['minutes'], {int(NOW / 60) - 2: 3, int(NOW / 60) - 1: 10})
        self.assertEqual(usage['cached'], 85)
        self.assertEqual(usage['estimated'], 75)
        self.assertEqual(usage['estimated_input'], 100)
        self.assertEqual(usage['unknown'], 100)
        self.assertEqual(usage['rate_input'], 0)
        self.assertEqual(self.sql('SELECT cached FROM requests WHERE id=1'), [(None,), (None,)])
        self.assertEqual(dash(tab='Tokens', start=NOW - 60)['tokens']['cached'], 10)

    def test_invalid_or_missing_timing_leaves_input_unassigned(self):
        self.add_requests(('a', 1, NOW - 5, '{"prompt":100,"pf":200,"ttft":2}'),
                          ('a', 2, NOW - 4, '{"prompt":100,"pf":100,"ttft":1}'),
                          ('a', 3, NOW - 3, '{"prompt":100,"pf":0,"ttft":1}'))
        self.insert('request_waits', ('a', 1, NOW - 6, 0), ('a', 2, NOW - 6, 1), ('a', 3, NOW - 6, .5))
        usage = dash(tab='Tokens')['tokens']
        self.assertEqual((usage['unknown'], usage['cached'], usage['estimated_input']), (300, 0, 0))

    def test_rate_fallback_only_for_unresolved_input_from_same_model_and_minute(self):
        with db.connect() as c:
            tiers.model_suffix(c, 'first')
            m = tiers.model_suffix(c, 'second')
            tiers.write(c, [(NOW - 5, {'hit': .8})], NOW, m=m)
        self.sample(NOW - 5, hit=.3)
        self.add_requests(('a', 1, NOW - 5, '{"prompt":100,"cached":5}'),
                          ('a', 2, NOW - 4, '{"prompt":100,"pf":80,"ttft":1}'),
                          ('a', 3, NOW - 3, '{"prompt":100}'),
                          ('b@second', 1, NOW - 3, '{"prompt":200}'),
                          ('b@second', 2, NOW - 80, '{"prompt":100}'))
        self.insert('request_waits', ('a', 2, NOW - 5, .25))
        usage = dash(tab='Tokens')['tokens']
        self.assertEqual(usage['models']['first']['cached'], 75)
        self.assertEqual(usage['models']['second']['cached'], 160)
        self.assertEqual(usage['models']['first']['estimated'], 70)
        self.assertEqual(usage['models']['first']['rate_input'], 100)
        self.assertEqual(usage['cached'], 235)
        self.assertEqual(usage['estimated_input'], 400)
        self.assertEqual(usage['rate_input'], 300)
        self.assertEqual(usage['unknown'], 100)
        self.assertEqual(dash(tab='Tokens', model='second')['tokens']['estimated'], 160)

    def test_other_engines_do_not_use_radiance_estimates(self):
        self.sample(NOW - 10, hit=.7)
        self.add_requests(('a', 1, NOW - 5, '{"prompt":100,"pf":100,"ttft":1}'))
        self.insert('request_waits', ('a', 1, NOW - 7, .5))
        with patch.dict(state.servers, {'': {'type': 'basalt'}}):
            usage = dash(tab='Tokens')['tokens']
        self.assertEqual((usage['estimated'], usage['unknown']), (0, 100))
