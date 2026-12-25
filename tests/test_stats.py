import random
import unittest

from illuminate import stats


class SummaryTests(unittest.TestCase):
    def test_summary_uses_nearest_rank_and_ignores_non_numbers(self):
        result = stats.summarize([5, 1, None, float('nan'), True, 3, 'x', 2, 4])
        self.assertEqual(result, {'n': 5, 'mean': 3, 'p50': 3, 'p95': 4, 'p99': 4, 'max': 5})
        self.assertEqual(stats.summarize([]), {'n': 0})

    def test_trim_drops_both_ends(self):
        values = list(range(100)) + [10_000]
        self.assertEqual(stats.summarize(values, .05)['max'], 95)


class SortedSummaryTests(unittest.TestCase):
    def test_matches_summarize(self):
        values = [3, 1, 2, 5, 4] * 30
        self.assertEqual(stats.summarize_sorted(sorted(values), .05), stats.summarize(values, .05))
        self.assertEqual(stats.summarize_sorted([]), {'n': 0})


class WorkloadTests(unittest.TestCase):
    def test_time_weighted_context(self):
        samples = [(100, {'running': 2, 'decode': 100, 'prefill': 20}),
                   (105, {'running': 4, 'decode': 200, 'prefill': 0})]
        result = stats.request_context(100, 110, samples, max_gap=10)
        self.assertNotIn('coverage', result)
        self.assertNotIn('field_coverage', result)
        self.assertEqual(result['concurrency_mean'], 3)
        self.assertEqual(result['concurrency_peak'], 4)
        self.assertEqual(result['mixed_fraction'], .5)
        self.assertNotIn('aggregate_decode_mean', result)

    def test_a_request_alone_is_never_mixed(self):
        # Its own prefill ends and its decode starts in the same second: in turn, never in one step.
        samples = [(100, {'running': 1, 'decode': 50, 'prefill': 3000}), (101, {'running': 1, 'decode': 200, 'prefill': 0}),
                   (104, {'running': 2, 'decode': 300, 'prefill': 900}), (105, {'running': 2, 'decode': 300, 'prefill': 0})]
        self.assertEqual(stats.request_context(100, 106, samples)['mixed_fraction'], 1 / 6)
        self.assertEqual(stats.request_context(100, 104, samples)['mixed_fraction'], 0)

    def test_the_request_itself_counts_while_it_runs(self):
        # The engine snapshots `running` once a second, so an edge snapshot can miss this request.
        samples = [(100, {'running': 0}), (101, {'running': 1}), (103, {'running': 0})]
        result = stats.request_context(100.5, 104, samples)
        self.assertEqual((result['concurrency_mean'], result['concurrency_peak']), (1, 1))

    def test_gap_and_unknown_fields(self):
        result = stats.request_context(100, 120, [(100, {'running': 1})], max_gap=5)
        self.assertIsNone(result['mixed_fraction'])
        # A sample holds for at most max_gap: 5 s of 1, then 5 s of 3 (not 12 s and 8 s, which would give 1.8).
        capped = stats.request_context(100, 120, [(100, {'running': 1}), (112, {'running': 3})], max_gap=5)
        self.assertEqual(capped['concurrency_mean'], 2)
        self.assertIsNone(stats.request_context(None, 5, [])['concurrency_mean'])

    def test_trimmed_samples_match_full_scan(self):
        # requests.workload_samples loads only the last sample at or before start, then up to end.
        rng = random.Random(42)
        samples = [(i * 5, {'running': rng.randrange(5), 'decode': rng.randrange(200),
                            'prefill': rng.choice([0, 20])}) for i in range(80)]
        for start, end in [(0, 30), (2, 47), (130, 240), (370, 420), (-20, 3)]:
            before = [s for s in samples if s[0] <= start][-1:]
            trimmed = before + [s for s in samples if start < s[0] < end]
            self.assertEqual(stats.request_context(start, end, trimmed),
                             stats.request_context(start, end, samples))


if __name__ == '__main__':
    unittest.main()
