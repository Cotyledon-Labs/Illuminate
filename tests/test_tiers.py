import collections
import math
import sqlite3
import time
import unittest
from unittest.mock import patch

from illuminate import db, state, tiers
from tests.helpers import DbTest
from illuminate.query import power

NOW = 1_800_000_000


class SummaryTests(unittest.TestCase):
    def test_second_keeps_mean_peak_and_working_mean(self):
        row = tiers.summarize_second([
            {'decode': 0, 'prefillRate': 300, 'running': 1, 'accept': .9, 'power0': 100},
            {'decode': 120, 'running': 1, 'accept': .5, 'power0': 400, 'label': 'x', 'ok': True},
            {'decode': 80, 'running': 0, 'accept': .7, 'power0': 100, 'bad-name': 3, 'ts': 9},
            {'running': 0},
        ])
        self.assertEqual((row['n'], row['n_active'], row['n_idle']), (4, 3, 1))
        self.assertEqual((row['power0'], row['power0__max']), (200, 400))
        self.assertEqual((row['decode'], row['decode__on'], row['decode__non']), (200 / 3, 100, 2))
        self.assertEqual((row['accept__on'], row['accept__non']), (.6, 2))  # only while decoding
        self.assertEqual((row['prefillRate__on'], row['prefillRate__non']), (300, 1))
        self.assertNotIn('label', row)
        self.assertNotIn('ok', row)
        self.assertNotIn('bad-name', row)
        self.assertNotIn('ts', row)  # an engine field named like a reserved column is ignored
        # A per-field reading count only where the field was missing from some readings.
        self.assertEqual((row['decode__n'], row['power0__n']), (3, 3))
        self.assertNotIn('running__n', row)

    def test_mix_groups_readings_by_exact_running_count_and_workload(self):
        rows = tiers.summarize_mix([
            {'running': 2, 'decode': 100},                       # pure decode at 2
            {'running': 2.0, 'decode': 300},                     # pure decode at 2
            {'running': 3, 'decode': 90, 'prefillRate': 2000},   # mixed at 3
            {'running': 3, 'prefillRate': 4000},                 # pure prefill at 3
            {'running': 1, 'decode': 0},                         # idle: not counted
            {'running': 'x', 'decode': 50},                      # no usable count: not counted
        ])
        self.assertEqual(rows, {
            (2, tiers.DECODE): [2, 200, 300, None, None],
            (3, tiers.MIXED): [1, 90, 90, 2000, 2000],
            (3, tiers.PREFILL): [1, None, None, 4000, 4000],
        })

    def test_unknown_activity(self):
        self.assertEqual(tiers.summarize_second([{'power0': 1}])['n_idle'], 0)
        self.assertEqual(tiers.classify({'power0': 1})[2], 2)


class StorageTests(DbTest):
    def readings(self, start, seconds, per_second=5, **extra):
        return [(start + i / per_second, {'decode': 100 + i, 'running': 1, 'power0': 200 + i % 7, **extra})
                for i in range(seconds * per_second)]

    def test_write_groups_seconds_and_refreshes_coarse_tiers(self):
        with db.connect() as c:
            written = tiers.write(c, self.readings(NOW, 130), complete_before=NOW + 130)
        self.assertEqual(written, 130)
        self.assertEqual(self.sql('SELECT count(*), min(n), max(n) FROM engine_1s'), [(130, 5, 5)])
        self.assertEqual(self.sql('SELECT count(*), sum(n) FROM engine_5s'), [(26, 650)])
        self.assertEqual(self.sql('SELECT ts, n FROM engine_1m'), [(NOW, 300), (NOW + 60, 300), (NOW + 120, 50)])
        self.assertEqual(self.sql('SELECT ts, n FROM engine_10m'), [(NOW, 650)])
        self.assertEqual(self.sql('SELECT ts, n FROM engine_1h'), [(NOW, 650)])
        # Every tier gives the same overall mean and peak.
        for _, table, _ in tiers.TIERS:
            mean, peak = self.sql(f'SELECT sum(decode * n) / sum(n), max(decode__max) FROM {table}')[0]
            self.assertAlmostEqual(mean, 100 + 649 / 2)
            self.assertEqual(peak, 749)

    def test_each_model_has_its_own_tables_and_the_first_keeps_the_plain_ones(self):
        with db.connect() as c:
            self.assertEqual([tiers.model_suffix(c, m) for m in ('flashnext', 'other', 'flashnext')], ['', '_m2', ''])
            self.assertEqual(tiers.model_suffixes(c), {'flashnext': '', 'other': '_m2'})
            tiers.write(c, self.readings(NOW, 70), complete_before=NOW + 70)
            tiers.write(c, self.readings(NOW, 70, decode=1, waiting=3), complete_before=NOW + 70, m='_m2')
            self.assertEqual((tiers.last_complete(c, '_m2'), tiers.first_ts(c, '_m2')), (NOW + 70, NOW))
            self.assertIn('waiting', tiers.fields(c, '_m2'))
            self.assertNotIn('waiting', tiers.fields(c))
            counts = tiers.hist_counts(c, ['decode'], NOW, NOW + 69, '_m2')
            self.assertEqual(counts['decode'], collections.Counter({1: 70}))
            self.assertEqual(sum(tiers.hist_counts(c, ['decode'], NOW, NOW + 69)['decode'].values()), 70)
            tiers.prune(c, NOW + 31 * tiers.DAY, '_m2')
        for table in ('engine_1m', 'engine_1h', 'mix_1m', 'hist_1h', 'hist_1d'):
            self.assertEqual(self.sql(f'SELECT count(*) > 0 FROM {table}_m2'), [(1,)], table)
        self.assertEqual(self.sql('SELECT max(decode__max) FROM engine_1m_m2'), [(1,)])
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1s_m2'), [(0,)])  # pruned; the plain tables stay
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1s'), [(70,)])

    def test_mix_rows_in_every_tier(self):
        readings = [(NOW + i / 5, {'running': 1 + (i // 50) % 2, 'decode': 100 + i % 7,
                                   'prefillRate': 500 if i % 10 == 0 else None}) for i in range(5 * 120)]
        with db.connect() as c:
            tiers.write(c, readings, complete_before=NOW + 120)
            tiers.write(c, readings, complete_before=NOW + 120)  # a rewrite replaces, never duplicates
        totals = {t: self.sql(f'SELECT running, workload, sum(n), round(sum(decode * n) / sum(n), 6), max(decode_max) '
                              f'FROM {t} GROUP BY 1, 2 ORDER BY 1, 2') for t in tiers.MIX.values()}
        for table in tiers.MIX.values():
            self.assertEqual(totals['mix_1s'], totals[table], table)
        self.assertEqual([(r, w, n) for r, w, n, _, _ in totals['mix_1s']],
                         [(1, tiers.DECODE, 270), (1, tiers.MIXED, 30), (2, tiers.DECODE, 270), (2, tiers.MIXED, 30)])
        with db.connect() as c:
            tiers.prune(c, NOW + 31 * 86400)
        self.assertEqual(self.sql('SELECT count(*) FROM mix_1s'), [(0,)])
        self.assertGreater(self.sql('SELECT count(*) FROM mix_5s')[0][0], 0)

    def test_incomplete_second_waits_and_rewrites_replace(self):
        with db.connect() as c:
            tiers.write(c, self.readings(NOW, 3)[:12], complete_before=NOW + 2.4)
        self.assertEqual(self.sql('SELECT ts FROM engine_1s'), [(NOW,), (NOW + 1,)])
        with db.connect() as c:
            tiers.write(c, self.readings(NOW, 3), complete_before=NOW + 3)
        self.assertEqual(self.sql('SELECT count(*), sum(n) FROM engine_1s'), [(3, 15)])
        self.assertEqual(self.sql('SELECT n FROM engine_1m'), [(15,)])

    def test_new_fields_add_columns_everywhere(self):
        with db.connect() as c:
            tiers.write(c, [(NOW, {'decode': 5})], complete_before=NOW + 1)
            tiers.write(c, [(NOW + 1, {'temp9': 50})], complete_before=NOW + 2)
            self.assertIn('temp9__max', tiers.columns(c, 'engine_1m'))
            self.assertEqual(tiers.fields(c), ['decode', 'temp9'])
        self.assertEqual(self.sql('SELECT temp9 FROM engine_5s'), [(50.0,)])

    def test_retention_per_tier(self):
        with db.connect() as c:
            for age in (100 * 86400, 60 * 86400, 10 * 86400):
                tiers.write(c, [(NOW - age, {'decode': 1})], complete_before=NOW - age + 1)
            tiers.prune(c, NOW)
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1s'), [(1,)])
        self.assertEqual(self.sql('SELECT count(*) FROM engine_5s'), [(2,)])
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1m'), [(3,)])

    def test_pick_uses_coarsest_tier_that_fills_the_chart(self):
        none = {'version': '', 'epoch': '', 'concurrent': None, 'workload': '', 'settings': {}}
        pick = lambda hours, ago=0, **f: tiers.pick(NOW - ago - hours * 3600, NOW - ago, NOW, {**none, **f})[1]
        self.assertEqual([pick(h) for h in (1 / 60, .25, 1, 6, 24, 96, 168, 720)],
                         ['engine_1s', 'engine_1s', 'engine_5s', 'engine_5s', 'engine_1m', 'engine_1m', 'engine_10m',
                          'engine_1h'])
        self.assertEqual(pick(24, concurrent=2), 'engine_1s')        # filters need the finest rows
        self.assertEqual(pick(24, settings={'cpu.governor': '"powersave"'}), 'engine_1s')
        self.assertEqual(pick(1 / 60, ago=40 * 86400), 'engine_5s')  # 1 s rows are gone after 30 days
        self.assertEqual(pick(1, ago=100 * 86400, workload='decode'), 'engine_1m')


class HistogramTests(DbTest):
    """Hourly and daily histograms of per-second throughput, for exact percentiles over long ranges."""

    def fill(self):
        # One reading every 2 s for 50 hours, with idle stretches, two running counts and sparse prefill.
        readings = []
        for i in range(0, 50 * 3600, 2):
            busy = (i // 600) % 4 != 0
            readings.append((NOW - 3600 + i + .3, {
                'decode': 50 + (i * 7919) % 173 if busy else 0, 'running': 1 + (i // 1200) % 2 if busy else 0,
                'prefillRate': 1000 + i % 977 if busy and i % 10 == 0 else None}))
        with db.connect() as c:
            tiers.write(c, readings, complete_before=NOW + 47 * 3600)

    def binned(self, sql, *args):
        return collections.Counter(tiers.hist_bin(v) for (v,) in self.sql(sql, *args))

    def test_hours_and_days_count_every_second(self):
        self.fill()
        with db.connect() as c:
            for table in ('hist_1h', 'hist_1d'):
                totals = tiers.hist_counts_raw(c, table, ['decode__on', 'decode', 'mix:2:0:decode', 'mix:1:2:prefill'])
                self.assertEqual(sum(totals['decode__on'].values()),
                                 self.sql('SELECT count(decode__on) FROM engine_1s')[0][0], table)
                self.assertEqual(totals['decode'][tiers.ZERO_BIN],
                                 self.sql('SELECT count(*) FROM engine_1s WHERE decode=0')[0][0], table)
                self.assertEqual(sum(totals['mix:2:0:decode'].values()),
                                 self.sql('SELECT count(*) FROM mix_1s WHERE running=2 AND workload=0')[0][0], table)
                self.assertEqual(sum(totals['mix:1:2:prefill'].values()),
                                 self.sql('SELECT count(*) FROM mix_1s WHERE running=1 AND workload=2')[0][0], table)
            self.assertGreater(len(self.sql('SELECT DISTINCT ts FROM hist_1d')), 2)

    def test_counts_over_any_range_match_the_seconds(self):
        self.fill()
        start, end = NOW + 1234.5, NOW + 46 * 3600 + 77  # partial hours at both ends and a whole day between
        with db.connect() as c:
            counts = tiers.hist_counts(c, ['decode__on', 'mix:1:0:decode'], start, end)
        for key, sql in (('decode__on', 'SELECT decode__on FROM engine_1s WHERE ts>=? AND ts<=? AND decode__on IS NOT NULL'),
                         ('mix:1:0:decode', 'SELECT decode FROM mix_1s WHERE ts>=? AND ts<=? AND running=1 AND workload=0')):
            exact = sorted(v for (v,) in self.sql(sql, start, end))
            # Every second counts once; each value is exact or within half a bin.
            self.assertEqual(sum(counts[key].values()), len(exact), key)
            rebinned = collections.Counter()
            for v, n in counts[key].items():
                rebinned[tiers.hist_bin(v)] += n
            self.assertEqual(self.binned(sql, start, end), rebinned, key)
        # A range without a whole hour reads only 1 s rows: exact values.
        with db.connect() as c:
            short = tiers.hist_counts(c, ['decode__on'], NOW + 100, NOW + 1900)['decode__on']
        self.assertEqual(short, collections.Counter(v for (v,) in self.sql(
            'SELECT decode__on FROM engine_1s WHERE ts>=? AND ts<=? AND decode__on IS NOT NULL', NOW + 100, NOW + 1900)))
        # Without 1 s rows (older than 30 days) the partial hours count whole.
        with db.connect() as c:
            c.execute('DELETE FROM engine_1s')
            c.execute('DELETE FROM mix_1s')
            counts = tiers.hist_counts(c, ['decode__on'], start, end)
            whole = tiers.hist_counts_raw(c, 'hist_1h', ['decode__on'], math.floor(start / 3600) * 3600,
                                          math.ceil(end / 3600) * 3600)
        self.assertEqual(counts['decode__on'], collections.Counter({tiers.hist_value(b): n for b, n in whole['decode__on'].items()}))

    def test_hours_expire_after_90_days_and_old_ranges_count_whole_days(self):
        self.fill()
        start, end = NOW + 1234.5, NOW + 46 * 3600 + 77
        with db.connect() as c:
            whole_days = tiers.hist_counts_raw(c, 'hist_1d', ['decode__on'], math.floor(start / 86400) * 86400,
                                               math.ceil(end / 86400) * 86400)
            tiers.prune(c, NOW + 200 * 86400)
            self.assertEqual(c.execute('SELECT count(*) FROM hist_1h').fetchone(), (0,))
            self.assertGreater(c.execute('SELECT count(*) FROM hist_1d').fetchone()[0], 0)
            self.assertEqual(tiers.hist_counts(c, ['decode__on'], start, end)['decode__on'],
                             collections.Counter({tiers.hist_value(b): n for b, n in whole_days['decode__on'].items()}))

    def test_summary_is_within_one_percent(self):
        values = [1 + (i * 37) % 997 for i in range(5000)] + [0] * 300
        summary = tiers.hist_summary(collections.Counter(tiers.hist_value(tiers.hist_bin(v)) for v in values))
        ordered = sorted(values)
        for q, key in ((.5, 'p50'), (.95, 'p95'), (.99, 'p99')):
            exact = ordered[int((len(ordered) - 1) * q)]
            self.assertLess(abs(summary[key] - exact) / exact, .01, key)
        self.assertEqual(summary['n'], 5300)
        self.assertAlmostEqual(summary['max'], 997, delta=10)
        self.assertEqual(tiers.hist_summary(collections.Counter()), {'n': 0})
        trimmed = tiers.hist_summary(collections.Counter(range(1, 101)), trim=.1)
        self.assertEqual(trimmed['n'], 80)
        self.assertLess(abs(trimmed['mean'] - 50.5) / 50.5, .01)
        self.assertIsNone(tiers.hist_bin(-1))  # never stored


class HardwareMinuteTests(DbTest):
    def fill(self):
        self.add_estimates(*[(NOW + i * 5, 50, None, 20, 0, 1, 90, None, 100 + i) for i in range(30)],
                    (NOW + 300, 50, None, 20, 0, 1, 90, None, 999))  # after a gap: not bridged
        self.add_cpu_power(*[(NOW + i * 5, d, w) for i in range(30)
                             for d, w in (('package-0', 40), ('package-1', 60), ('core', 30))])

    def test_minutes_hold_series_stats_and_energy(self):
        self.fill()
        with db.connect() as c:
            tiers.hw_refresh(c, NOW, NOW + 301)
            c.commit()
            rows = self.sql("SELECT ts, n, total, low, high FROM hw_1m WHERE key='estimate_ac_w' ORDER BY ts")
            self.assertEqual(rows[:3], [(NOW, 12, sum(range(100, 112)), 100, 111), (NOW + 60, 12, sum(range(112, 124)), 112, 123),
                                        (NOW + 120, 6, sum(range(124, 130)), 124, 129)])
            for (ts, _, _, _, _), (energy, covered) in zip(rows, self.sql(
                    "SELECT energy, covered FROM hw_1m WHERE key='estimate_ac_w' ORDER BY ts")):
                kwh, seconds = power.energy(c, 'estimate', 'ac_w', ts, ts + 60)
                self.assertAlmostEqual(energy / 3600000, kwh)
                self.assertAlmostEqual(covered, seconds)
        self.assertEqual(self.sql("SELECT DISTINCT high FROM hw_1m WHERE key='cpu_package_w'"), [(100,)])
        self.assertEqual(self.sql("SELECT DISTINCT high FROM hw_1m WHERE key='cpu_core_w'"), [(30,)])
        # Coarser rows sum the minutes.
        totals = "SELECT key, sum(n), sum(total), min(low), max(high), round(sum(energy), 6), sum(covered) FROM {} GROUP BY 1"
        for table in ('hw_10m', 'hw_1h'):
            self.assertEqual(self.sql(totals.format(table)), self.sql(totals.format('hw_1m')), table)
        self.assertEqual(self.sql("SELECT ts FROM hw_10m WHERE key='estimate_ac_w'"), [(NOW,)])


class HeldTests(DbTest):
    def setUp(self):
        super().setUp()
        self.kept = db.Kept()
        self.addCleanup(self.kept.close)
        self.hour = math.floor(time.time() / 3600) * 3600

    def held(self):
        return tiers.Held(self.kept, '')

    def add(self, held, *offsets):
        held.add([(self.hour + i, {'decode': 100, 'running': 1}) for i in offsets])

    def binned(self, table='hist_1h'):
        """{hour offset: seconds in the decode histogram}."""
        found = {}
        for ts, blob in self.sql(f"SELECT ts, bins FROM {table} WHERE key='decode'"):
            counts = collections.Counter()
            tiers._unpack(blob, counts)
            found[ts - self.hour] = sum(counts.values())
        return found

    def test_a_save_leaves_the_histograms_to_the_next_regular_write(self):
        held = self.held()
        self.add(held, *range(10))
        held.save()
        self.assertEqual((self.sql('SELECT count(*) FROM engine_1s'), self.binned()), ([(9,)], {}))
        held.write(self.hour + 9, now=1)  # no new second, but the histograms are behind
        self.assertEqual(self.binned(), {0: 9})

    def test_a_save_rebuilds_the_histograms_of_an_hour_that_is_complete(self):
        held = self.held()
        self.add(held, 3597, 3598)
        held.save()
        self.assertEqual(self.binned(), {})
        self.add(held, 3599, 3600)
        held.save()
        self.assertEqual(self.binned(), {0: 3})
        self.assertEqual(sum(self.binned('hist_1d').values()), 3)

    def test_a_crash_before_the_rebuild_is_repaired_by_the_first_write_after_the_start(self):
        held = self.held()
        self.add(held, -20, -10, -9)
        held.save()  # the process dies here
        again = self.held()
        self.add(again, 5, 6)
        again.write(self.hour + 6, now=1)
        self.assertEqual(self.binned(), {-3600: 2, 0: 1})

    def test_an_old_hour_is_not_rebuilt_at_the_start(self):
        self.sample(self.hour - 2 * tiers.DAY, decode=1)
        self.assertIsNone(self.held().behind)  # its 1 s rows may be pruned before the first write

    def test_a_failed_write_keeps_the_readings_and_what_the_histograms_lack(self):
        held = self.held()
        self.add(held, 0, 1, 2)
        with patch.object(tiers, 'hist_refresh', side_effect=sqlite3.OperationalError('locked')), \
                self.assertRaises(sqlite3.OperationalError):
            held.write(self.hour + 2, now=1)
        self.assertEqual((len(held.readings), held.due(2)), (3, True))
        held.write(self.hour + 2, now=2)
        self.assertEqual((self.binned(), held.due(3), held.due(1)), ({0: 2}, False, True))

    def test_the_end_of_the_process_writes_everything_and_one_error_does_not_stop_the_rest(self):
        broken, held = self.held(), self.held()
        self.add(broken, 0)
        self.add(held, 1, 2.5)
        state.held.update({('a', ''): broken, ('b', ''): held})
        with patch.object(broken, 'finish', side_effect=sqlite3.OperationalError('locked')), \
                self.assertLogs(state.log, 'WARNING'):
            state.finish()
        self.assertEqual(self.sql('SELECT ts FROM engine_1s ORDER BY ts'), [(self.hour + 1,), (self.hour + 2,)])
        self.assertEqual((held.readings, self.binned()), ([], {0: 2}))


if __name__ == '__main__':
    unittest.main()


class MergedModelTests(DbTest):
    def test_the_first_time_of_merged_models_reads_an_index_not_every_row(self):
        with db.connect() as c:
            suffixes = [tiers.model_suffix(c, name) for name in ('a', 'b')]
            tiers.write(c, [(5000 + i, {'decode': 1}) for i in range(5000)], 10000, m=suffixes[0])
            tiers.write(c, [(9000 + i, {'decode': 1}) for i in range(5000)], 14000, m=suffixes[1])
        with db.connect() as c:
            merged = tiers.merge_models(c, suffixes)
            steps = []
            c.set_progress_handler(lambda: steps.append(1), 100)
            self.assertEqual(tiers.first_ts(c, merged), 3600)  # the hour row starts before the first second
            self.assertLess(len(steps), 20)  # a scan of the 10000 rows takes hundreds

    def test_merged_percentiles_keep_a_model_whose_seconds_were_pruned(self):
        now = 200 * tiers.DAY
        with db.connect() as c:
            pruned, kept = (tiers.model_suffix(c, name) for name in ('pruned', 'kept'))
            tiers.write(c, [(now - 40 * tiers.DAY + i, {'decode': 10}) for i in range(60)], now, m=pruned)
            tiers.write(c, [(now - 45 * tiers.DAY + i, {'decode': 20}) for i in range(60)], now, m=kept)
            tiers.prune(c, now, pruned)  # only this one: its 1 s rows are gone, the other's are not
        with db.connect() as c:
            merged = tiers.merge_models(c, [pruned, kept])
            # A short range reads the 1 s rows, and a long one the hour histograms. Both keep the two models.
            short = tiers.hist_counts(c, ['decode'], now - 40 * tiers.DAY - 3600, now - 40 * tiers.DAY + 3600, merged)
            long = tiers.hist_counts(c, ['decode'], now - 50 * tiers.DAY, now, merged)
        self.assertEqual((sum(short['decode'].values()), sum(long['decode'].values())), (60, 120))
