import json
import unittest
from unittest.mock import patch

from illuminate import db, readings, query, settings_log, state, tiers
from tests.helpers import DbTest
from illuminate.hardware import gpus as gpu_inventory
from illuminate.hardware import hwmon
from illuminate.query import params
from illuminate.query import power
from illuminate.query import samples
from illuminate.query import scope

NOW = 1_800_000_000.0


def dash(**params):
    params = {k: str(v) for k, v in params.items()}
    return query.dashboard(params, now=NOW)


class Base(DbTest):
    def setUp(self):
        super().setUp()
        for target in ('cached',):
            p = patch.object(gpu_inventory, target, return_value=[])
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(hwmon, 'power_sensors', return_value=[])
        p.start()
        self.addCleanup(p.stop)


class WindowTests(unittest.TestCase):
    def test_window_and_filter_parsing(self):
        self.assertEqual(params.parse_window({'hours': '2'}, 10_000), (10_000 - 7200, 10_000))
        self.assertEqual(params.parse_window({'hours': '99999'}, 0)[0], -720 * 3600)
        self.assertEqual(params.parse_window({'start': '5', 'end': '9'}, 0), (5, 9))
        self.assertEqual(params.parse_window({'start': '0', 'end': str(40 * 86400)}, 100), (0, 40 * 86400))
        for bad in ({'start': '9', 'end': '5'}, {'hours': 'x'}, {'hours': 'nan'}, {'start': '0', 'end': '0'}):
            with self.assertRaises(query.BadRequest):
                params.parse_window(bad, 100)
        self.assertEqual(params.parse_filters({'concurrent': '3'})['concurrent'], 3)
        with self.assertRaises(query.BadRequest):
            params.parse_filters({'mode': 'nope'})
        self.assertEqual(params.parse_filters({})['settings'], {})
        self.assertEqual(params.parse_filters({'settings': '{"cpu.governor": "\\"powersave\\""}'})['settings'],
                         {'cpu.governor': '"powersave"'})
        for bad in ('x', '[1]', '{"a": 1}', json.dumps({str(i): '1' for i in range(params.MAX_SETTING_FILTERS + 1)})):
            with self.assertRaises(query.BadRequest, msg=bad):
                params.parse_filters({'settings': bad})

    def test_span_intersection(self):
        inf = float('inf')
        self.assertEqual(scope.intersect([(0, 10), (20, 30)], [(5, 25)]), [(5, 10), (20, 25)])
        self.assertEqual(scope.intersect([(-inf, inf)], [(1, 2)]), [(1, 2)])
        self.assertEqual(scope.intersect([(0, 1)], [(1, 2)]), [])
        self.assertEqual(scope.intersect([], [(1, 2)]), [])


class EpochTests(Base):
    def test_versions_events_labels_and_config_changes(self):
        t = NOW - 600
        for i in range(2):
            self.insert('engine_meta', (t + i * 20, f'config{i}', '1.0', None, None, None, None))
            self.insert('config', (f'config{i}', t + i * 20, '1.0', json.dumps({'threads': i + 1})))
        self.insert('config_sources', ('config1', 'engine live response'))
        self.insert('engine_meta', (t + 50, 'old', 'unknown', None, None, None, None),
                    (t + 70, 'new', '2.0', None, None, None, None))
        self.add_requests(('reqonly', '1', t + 80, '{}'))
        db.save_settings({'historical_labels': {'old': '2.4.1'}})
        result = dash(tab='Settings')
        events = {e['epoch']: e for e in result['events']}
        self.assertEqual(events['config0']['kind'], 'first observed')
        self.assertEqual(events['config1']['kind'], 'config')
        self.assertEqual(events['config1']['config_changes'], {'threads': {'before': 1, 'after': 2}})
        self.assertEqual(events['config1']['config_source'], 'engine live response')
        self.assertEqual(events['config0']['config_source'], 'source not recorded')
        self.assertEqual((events['old']['version'], events['old']['provenance']), ('2.4.1', 'user label'))
        self.assertEqual(events['new']['kind'], 'upgrade')
        self.assertNotIn('reqonly', events)
        epoch = next(e for e in result['epochs'] if e['epoch'] == 'reqonly')
        self.assertEqual((epoch['version'], epoch['provenance']), ('unknown', 'request history'))
        self.assertEqual(result['versions'], ['1.0', '2.0', '2.4.1', 'unknown'])

    def test_epoch_starts_update_from_new_rows_only(self):
        self.insert('engine_meta', (NOW - 100, 'a', '1.0', None, None, None, None),
                    (NOW - 90, 'a', '1.0', None, None, None, None))
        self.add_requests(('r', '1', NOW - 80, '{}'))
        starts = lambda: [(e['epoch'], e['ts']) for e in dash(tab='Settings')['epochs']]
        self.assertEqual(starts(), [('a', NOW - 100), ('r', NOW - 80)])
        # Later rows: a new epoch, an older row of a known epoch (a backfill), an earlier request.
        self.insert('engine_meta', (NOW - 50, 'b', '2.0', None, None, None, None),
                    (NOW - 120, 'a', '1.0', None, None, None, None))
        self.add_requests(('r', '2', NOW - 85, '{}'))
        self.assertEqual(starts(), [('a', NOW - 120), ('r', NOW - 85), ('b', NOW - 50)])
        with patch.object(scope, '_scan_epochs', wraps=scope._scan_epochs) as scan:
            starts()  # nothing new: no scan
            self.insert('engine_meta', (NOW - 40, 'b', '2.0', None, None, None, None))
            starts()
        # Only rows added since the last call are read.
        self.assertEqual([call.args[1:] for call in scan.call_args_list], [(4, 2)])

    def test_epoch_cache_resets_for_another_database(self):
        self.insert('engine_meta', (NOW - 100, 'a', '1.0', None, None, None, None))
        self.assertEqual([e['epoch'] for e in dash(tab='Settings')['epochs']], ['a'])
        with db.connect() as c:
            c.execute('DELETE FROM engine_meta')
        self.insert('engine_meta', (NOW - 50, 'b', '1.0', None, None, None, None))
        scope._epoch_cache['meta_rowid'] = 99  # as if another database had more rows
        self.assertEqual([e['epoch'] for e in dash(tab='Settings')['epochs']], ['b'])

    def test_samples_before_any_epoch_get_unknown_epoch(self):
        self.sample(NOW - 100, decode=5)
        self.insert('engine_meta', (NOW - 50, 'e', None, None, None, None, None))
        epochs = {e['epoch']: e['provenance'] for e in dash(tab='Settings')['epochs']}
        self.assertEqual(epochs, {'unknown': 'request history', 'e': 'unknown'})

    def test_request_only_epoch_does_not_claim_samples(self):
        self.insert('engine_meta', (NOW - 60, 'observed', '2.8.0', None, None, None, None))
        self.add_requests(('missing-start', '77', NOW - 30, '{"id":"77"}'))
        self.sample(NOW - 10, decode=200, running=1)
        result = dash(version='2.8.0')
        self.assertEqual(result['charts']['decode']['stats']['mean'], 200)


    def test_labeled_request_only_epoch_claims_samples(self):
        self.insert('engine_meta', (NOW - 100, 'live', '2.11.0', None, None, None, None))
        self.add_requests(('old', '1', NOW - 300, '{}'))
        self.sample(NOW - 250, decode=100, running=1)
        self.sample(NOW - 50, decode=200, running=1)
        db.save_settings({'historical_labels': {'old': '2.8.0'}})
        by_version = dash(tab='Analysis')['by_version']
        self.assertEqual(by_version['2.8.0']['decode']['mean'], 100)
        self.assertEqual(by_version['2.11.0']['decode']['mean'], 200)


class ChartTests(Base):
    def test_points_keep_four_significant_digits_of_the_series_peak(self):
        b = samples.Buckets(0, 700)
        for i, v in enumerate((1234.5678, 0.123456, 0)):
            b.add_group('s', 'big', i, [1, v, v, v])
        for i, v in enumerate((0.0123456, 0.00098765)):
            b.add_group('s', 'small', i, [1, v, v, v])
        self.assertEqual([p[1] for p in b.series('big')], [1235, 0, 0])
        self.assertIsInstance(b.series('big')[0][1], int)  # no '.0' in the JSON
        self.assertEqual([p[1] for p in b.series('small')], [0.01235, 0.00099])
        b.add_group('s', 'zero', 0, [1, 0, 0, 0])
        self.assertEqual(b.series('zero'), [[.5, 0, 0, 0]])

    def test_active_mode_skips_idle_throughput_but_not_hardware_or_queues(self):
        for i, (dec, wait) in enumerate([(100, 0), (0, 2), (200, 0), (0, 0)]):
            self.sample(NOW - 100 + i, decode=dec, waiting=wait, running=1 if dec else 0, power0=50 + i, accept=.5)
        active = dash(tab='Overview')['charts']
        self.assertEqual(active['decode']['stats']['mean'], 150)
        self.assertEqual(active['waiting']['stats']['n'], 4)
        self.assertEqual(dash(tab='Performance')['charts']['accept']['stats']['n'], 2)
        self.assertEqual(dash(tab='Overview', mode='all')['charts']['decode']['stats']['mean'], 75)
        self.assertEqual(dash(tab='Performance', mode='all')['charts']['accept']['stats']['n'], 4)

    def test_non_numbers_are_ignored_and_buckets_fold_all_values(self):
        for i, watts in enumerate([10, True, float('nan'), float('inf'), 'x', None, 30, 20.5]):
            self.sensor_rows((NOW - 100 + i, {'power_0000_03_00_0': watts}))
        chart = dash(tab='Hardware', start=NOW - 100, end=NOW - 90)['charts']['power_0000_03_00_0']
        self.assertEqual(chart['stats']['n'], 3)
        self.assertEqual(chart['stats']['max'], 30)
        self.assertEqual([p[1:] for p in chart['points'] if p][0], [10, 10, 10])
        self.assertEqual(sum(1 for p in chart['points'] if p), 3)
        self.assertAlmostEqual(chart['stats']['mean'], 60.5 / 3)
        # A 5 s row keeps the mean and peak of its seconds; its lowest value is the row mean.
        wide = dash(tab='Hardware', start=NOW - 100, end=NOW + 6000)['charts']['power_0000_03_00_0']
        self.assertEqual([p[1:] for p in wide['points']], [[10, 10, 10], [25.25, 25.25, 30]])

    def test_filters_break_lines_and_workload_filter(self):
        for offset, running in [(2, 1), (5, 2), (8, 1)]:
            self.sample(NOW - 100 + offset, running=running, decode=100)
        points = dash(start=NOW - 100, end=NOW - 88, concurrent=1)['charts']['decode']['points']
        self.assertEqual([p is None for p in points], [False, True, False])
        self.assertEqual(dash(workload='prefill')['charts']['decode']['points'], [])
        self.assertEqual(dash(workload='decode')['charts']['decode']['stats']['n'], 3)

    def test_unrelated_sources_do_not_break_lines_but_time_gaps_do(self):
        self.sample(NOW - 100, decode=10)
        self.add_cpu_power((NOW - 98, 'package-0', 40))
        self.sample(NOW - 95, decode=20)
        self.sample(NOW - 50, decode=30)
        points = dash(start=NOW - 100, end=NOW - 40)['charts']['decode']['points']
        self.assertEqual([p is None for p in points], [False, False, True, False])

    def test_running_overlay_and_chart_limits(self):
        self.sample(NOW - 10, decode=10, running=3)
        db.save_settings({'chart_limits': {'decode': [0, 500]}})
        result = dash()
        self.assertEqual(result['running'][0][1], 3)
        self.assertNotIn('running', result['charts'])
        self.assertEqual(result['chart_limits'], {'decode': [0, 500]})
        self.assertEqual(dash(tab='Performance')['charts']['running']['stats']['n'], 1)

    def test_malformed_running_value_does_not_crash(self):
        self.sample(NOW - 10, decode=10, running='3', flight='x')
        self.assertEqual(dash()['charts']['decode']['stats']['n'], 1)
        self.assertEqual(tiers.classify({'running': 'busy'}), (False, False, 1))

    def test_concurrency_lists_every_level_up_to_the_highest(self):
        for run in (10, 2, None):
            self.sample(NOW - 20 + (run or 0), decode=5, running=run)
        self.sample(NOW - 30, decode=5, running=0)  # the engine counted the request out before its last step
        rows = dash(tab='Overview')['concurrency']
        self.assertEqual([r['running'] for r in rows], list(range(1, 11)))
        self.assertEqual([r['decode']['n'] for r in rows], [0, 1, 0, 0, 0, 0, 0, 0, 0, 1])
        self.assertEqual(dash(tab='Overview', concurrent=2)['concurrency'][-1]['running'], 2)
        self.assertNotIn('concurrency', dash(tab='Memory'))

    def test_hardware_keeps_the_engines_link_rates_but_not_its_gpu_fields(self):
        self.sample(NOW - 10, power1=200, temp1=60, power0=100, lkUp=1, lkAr=2, decode=5)
        result = dash(tab='Hardware')
        self.assertEqual(result['gpu_groups'], [])
        self.assertEqual({k for k in result['charts'] if k.startswith(('power', 'temp', 'lk'))}, {'lkUp', 'lkAr'})
        self.assertNotIn('engine_gpus', result)

    def sensor_rows(self, *values):
        with db.connect() as c:
            for ts, row in values:
                tiers.write(c, [(ts, row)], int(ts) + 1, m=db.SENSOR_SUFFIX)

    def test_hardware_charts_gpu_sensors_per_card_apart_from_engine_rows(self):
        self.sample(NOW - 10, decode=5, running=2)  # engine rows must not be stretched by sensor rows
        self.sensor_rows((NOW - 10, {'power_0000_03_00_0': 200, 'busy_0000_03_00_0': 50, 'temp_x': 1}),
                         (NOW - 9, {'power_0000_03_00_0': 220, 'edge_0000_04_00_0': 60}))
        cards = [{'pci_address': '0000:03:00.0', 'name': 'AMD Radeon AI PRO R9700'}]
        with patch.object(gpu_inventory, 'cached', return_value=cards):
            result = dash(tab='Hardware', concurrent=1)
        self.assertEqual([(g['index'], g['keys']) for g in result['gpu_groups']],
                         [('0000:03:00.0', ['power_0000_03_00_0', 'busy_0000_03_00_0']),
                          ('0000:04:00.0', ['edge_0000_04_00_0'])])
        self.assertEqual(result['gpu_groups'][0]['title'], 'AMD Radeon AI PRO R9700 · 03:00 · sensors')
        self.assertEqual(result['gpu_groups'][1]['title'], 'GPU · 04:00 · sensors')
        self.assertEqual([g['label'] for g in result['gpu_groups']], ['AMD Radeon AI PRO R9700 · 03:00', 'GPU · 04:00'])
        power = result['charts']['power_0000_03_00_0']
        self.assertEqual((power['stats']['n'], power['stats']['mean'], power['stats']['max']), (2, 210, 220))
        self.assertEqual(len(power['points']), 1)

    def test_hardware_without_sensor_rows_has_no_sensor_groups(self):
        self.assertEqual(dash(tab='Hardware')['gpu_groups'], [])

    def test_cpu_power_sums_sockets_per_sample(self):
        self.add_cpu_power((NOW - 4, 'package-0', 60), (NOW - 4, 'package-1', 40), (NOW - 2, 'core', 25),
                           (NOW - 1, 'package-0', 70), (NOW - 1, 'package-1', None), (NOW - 1, 'uncore', 3))
        charts = dash(tab='Hardware')['charts']
        self.assertEqual(charts['cpu_package_w']['stats']['n'], 1)
        self.assertEqual(charts['cpu_package_w']['stats']['mean'], 100)
        self.assertEqual(charts['cpu_core_w']['stats']['mean'], 25)

    def test_memory_tab_includes_experts_others_do_not(self):
        state.view('').latest = {'experts': {'tier': [0]}, 'version': 'x'}
        self.assertIn('experts', dash(tab='Memory')['latest'])
        self.assertNotIn('experts', dash(tab='Overview')['latest'])

    def test_unknown_tab(self):
        with self.assertRaises(query.BadRequest):
            dash(tab='Sessions')


class AnalysisTests(Base):
    def test_concurrency_versions_activity_and_scheduler(self):
        self.insert('engine_meta', (NOW - 300, 'e1', '2.0', 5, 1, 1, 0), (NOW - 100, 'e1', '2.0', 9, 2, 0, 0))
        # Rows outside the hour: an earlier epoch, and e1 before the range start.
        self.insert('engine_meta', (NOW - 9000, 'e0', '1.0', 1, 1, 1, 1), (NOW - 8000, 'e0', '1.0', 2, 2, 2, 2),
                    (NOW - 4000, 'e1', '2.0', 0, 0, 0, 0))
        self.insert('engine_meta', (NOW - 7000, 'gap', '1.0', 1, 1, 1, 1), (NOW + 500, 'gap', '1.0', 2, 2, 2, 2))
        for i, (run, dec, pf) in enumerate([(1, 100, 0), (2, 200, 50), (0, 0, 0), (None, None, None)]):
            self.sample(NOW - 50 + i, running=run, decode=dec, prefillRate=pf)
        self.sample(NOW - 40, other=1)
        result = dash(tab='Analysis')
        self.assertEqual(result['scheduler'], {'e1': {'steps_decode': 4, 'steps_mixed': 1, 'steps_held': 0}})
        one, two = result['concurrency']
        self.assertEqual((one['running'], one['decode']['mean'], one['decode']['p95'], one['decode']['max']), (1, 100, 100, 100))
        self.assertEqual(one['mixed_decode'], {'n': 0})
        # At 2 running the reading decoded and prefilled at once: it counts as mixed, not pure.
        self.assertEqual((two['decode'], two['mixed_decode']['mean'], two['mixed_prefill']['max']), ({'n': 0}, 200, 50))
        self.assertEqual(result['by_version']['2.0']['decode']['mean'], 150)
        self.assertEqual(result['activity'], {'active_pct': 40, 'idle_pct': 20, 'unknown_pct': 40})
        self.assertEqual(result['charts'], {})
        self.assertEqual(dash(tab='Analysis', epoch='other')['scheduler'], {})


class SettingFilterTests(Base):
    """The "Settings" filters and the comparison table (plan section 4)."""

    def setUp(self):
        super().setUp()
        # The governor is powersave from NOW-200 and performance from NOW-50.
        settings_log.record_values(NOW - 200, 'cpu', {'cpu.governor': 'powersave'})
        settings_log.record_values(NOW - 50, 'cpu', {'cpu.governor': 'performance'})
        with db.connect() as c:
            tiers.write(c, [(NOW - 100 + i, {'running': 1, 'decode': 100 if i < 50 else 200}) for i in range(100)],
                        complete_before=NOW)
        self.insert('engine_meta', (NOW - 100, 'e1', '2.0', 0, 0, 0, 0), (NOW - 51, 'e1', '2.0', 5, 0, 0, 0),
                    (NOW - 49, 'e1', '2.0', 5, 0, 0, 0), (NOW - 1, 'e1', '2.0', 25, 0, 0, 0))
        self.add_requests(('e1', '1', NOW - 60, json.dumps({'id': 1, 'out': 10})),
                          ('e1', '2', NOW - 10, json.dumps({'id': 2, 'out': 40})))
        self.add_estimates(*[(NOW - 100 + 5 * i, None, None, 20, None, None, None, None,
                                        300 if i < 10 else 500) for i in range(20)])

    @staticmethod
    def chosen(value):
        return json.dumps({'cpu.governor': json.dumps(value)})

    def test_filter_keeps_engine_rows_requests_and_scheduler_counts_of_the_value(self):
        slow = dash(tab='Overview', settings=self.chosen('powersave'))
        fast = dash(tab='Overview', settings=self.chosen('performance'))
        self.assertEqual(slow['range']['resolution_s'], 1)  # a filter decides per row, so it uses the finest rows
        self.assertEqual(slow['charts']['decode']['stats']['mean'], 100)
        self.assertEqual(fast['charts']['decode']['stats']['mean'], 200)
        self.assertEqual(dash(tab='Requests', settings=self.chosen('performance'))['request_stats']['count'], 1)
        self.assertEqual(dash(tab='Analysis', settings=self.chosen('performance'))['scheduler'],
                         {'e1': {'steps_decode': 20, 'steps_mixed': 0, 'steps_prefill': 0, 'steps_held': 0}})
        # Several choices must all hold; a value that never held selects nothing.
        never = json.dumps({'cpu.governor': '"performance"', 'cpu.boost': '1'})
        self.assertEqual(dash(tab='Overview', settings=never)['charts']['decode']['stats'], {'n': 0})
        # The filter options list each logged value.
        self.assertEqual(slow['setting_options'], {'cpu.governor': ['"performance"', '"powersave"']})

    def test_settings_filter_combines_with_the_engine_start_filter(self):
        self.assertEqual(dash(tab='Overview', epoch='e1', settings=self.chosen('performance'))
                         ['charts']['decode']['stats']['mean'], 200)
        self.assertEqual(dash(tab='Overview', epoch='other', settings=self.chosen('performance'))
                         ['charts']['decode']['stats'], {'n': 0})

    def test_comparison_table_and_change_list(self):
        result = dash(tab='Analysis', compare='cpu.governor')
        rows = {r['value']: r for r in result['comparison']['rows']}
        self.assertEqual(result['comparison']['key'], 'cpu.governor')
        self.assertEqual(result['comparison']['power_source'], 'estimate')
        slow, fast = rows['"powersave"'], rows['"performance"']
        self.assertEqual((slow['seconds'], fast['seconds']), (150, 50))
        self.assertEqual((slow['decode']['mean'], fast['decode']['mean']), (100, 200))
        self.assertEqual((slow['working_watts'], fast['working_watts']), (300, 500))
        self.assertEqual((slow['out_tokens'], fast['out_tokens']), (10, 40))
        self.assertAlmostEqual(fast['tokens_per_joule'], 40 / (fast['kwh'] * 3.6e6))
        self.assertEqual([r['key'] for r in result['settings_changes']['rows']], ['cpu.governor', 'cpu.governor'])
        db.save_settings({'hidden_setting_keys': ['cpu.governor']})
        hidden = dash(tab='Analysis')['settings_changes']
        self.assertEqual((hidden['rows'], hidden['hidden']), ([], ['cpu.governor']))
        db.save_settings({'hidden_setting_keys': []})
        self.assertNotIn('comparison', dash(tab='Analysis'))
        self.assertEqual(dash(tab='Analysis', compare='cpu.none')['comparison']['rows'], [])

    def add_idle_time(self):
        """50 idle seconds at 100 W under powersave, before the 50 working seconds at 300 W."""
        with db.connect() as c:
            tiers.write(c, [(NOW - 150 + i, {'running': 0, 'decode': 0}) for i in range(50)], complete_before=NOW)
        self.add_estimates(*[(NOW - 150 + 5 * i, None, None, 20, None, None, None, None, 100) for i in range(10)])

    def compare(self, **params):
        rows = dash(tab='Analysis', compare='cpu.governor', **params)['comparison']['rows']
        return next(r for r in rows if r['value'] == '"powersave"')

    def test_comparison_keeps_idle_time_out_of_working_power_and_tokens_per_joule(self):
        self.add_idle_time()
        slow = self.compare()
        self.assertEqual((slow['seconds'], slow['working_seconds']), (150, 50))
        self.assertEqual((slow['working_watts'], slow['idle_watts']), (300, 100))
        self.assertAlmostEqual(slow['tokens_per_joule'], 10 / (50 * 300))

    def test_comparison_does_not_count_power_across_a_gap_in_the_readings(self):
        self.add_idle_time()
        self.sql('DELETE FROM estimate WHERE ts>=? AND ts<?', NOW - 100, NOW - 60)  # -105 to -60: 45 s apart
        slow = self.compare()
        self.assertAlmostEqual(slow['kwh'] * 3.6e6, 5 * 300)  # only the reading at -55
        self.assertEqual(slow['working_watts'], 300)

    def test_comparison_power_follows_the_concurrency_and_workload_filters(self):
        self.add_idle_time()
        one, two = self.compare(concurrent='1'), self.compare(concurrent='2')
        self.assertEqual((one['working_seconds'], one['working_watts'], one['idle_watts']), (50, 300, 100))
        self.assertEqual((two['working_seconds'], two['working_watts'], two['idle_watts']), (0, None, 100))
        # A request runs through several levels and workloads, so its tokens do not belong to one of them.
        self.assertIsNone(one['tokens_per_joule'])
        self.assertIsNone(self.compare(workload='decode')['tokens_per_joule'])

    def test_comparison_idle_power_leaves_out_time_in_which_another_model_worked(self):
        self.add_idle_time()
        with db.connect() as c:
            tiers.model_suffix(c, 'flashnext')
            tiers.model_suffix(c, 'other')
            tiers.write(c, [(NOW - 125 + i, {'running': 1, 'decode': 10}) for i in range(25)], NOW, m='_m2')
            c.execute('UPDATE estimate SET ac_w=900 WHERE ts>=? AND ts<?', (NOW - 125, NOW - 100))
        slow = self.compare(model='flashnext')
        self.assertEqual((slow['idle_watts'], slow['working_watts']), (100, 300))
        self.assertEqual(slow['shared_pct'], 0)  # of the working time

    def test_comparison_offers_only_settings_that_changed_in_the_range(self):
        self.insert('settings_log', (NOW - 5000, 'cpu', 'cpu.old', '1'), (NOW - 4000, 'cpu', 'cpu.old', '2'),
                    (NOW - 5000, 'cpu', 'cpu.boost', '1'),  # one value all the time
                    (NOW - 60, 'cpu', 'cpu.new', '1'),  # first logged in the range: no other value to compare
                    (NOW - 5000, 'cpu', 'cpu.gone', '1'), (NOW - 60, 'cpu', 'cpu.gone', None),
                    (NOW - 5000, 'cpu', 'cpu.later', '1'), (NOW + 60, 'cpu', 'cpu.later', '2'))
        self.assertEqual(dash(tab='Analysis', hours=1)['compare_keys'], ['cpu.gone', 'cpu.governor'])
        self.assertEqual(dash(tab='Analysis', hours=2)['compare_keys'], ['cpu.gone', 'cpu.governor', 'cpu.old'])
        self.assertIn('cpu.boost', dash(tab='Analysis', hours=1)['setting_options'])  # the filter keeps every key

    def test_a_setting_that_flaps_too_often_is_refused_cleanly(self):
        self.insert('settings_log', *[(NOW - 700 + i, 'gpu', 'gpu.flap', '"a"' if i % 2 else '"b"') for i in range(700)])
        with self.assertRaises(query.BadRequest):
            dash(tab='Overview', settings=json.dumps({'gpu.flap': '"a"'}))
        with self.assertRaises(query.BadRequest):
            dash(tab='Analysis', compare='gpu.flap')
        # Spans that touch merge into one, so a run of engine starts of one version stays one span.
        self.assertEqual(scope.span_clause([(0, 1), (1, 2), (3, 4)])[1], [0, 2, 3, 4])

    def test_scheduler_spans_end_before_the_next_change(self):
        self.insert('engine_meta', (NOW - 90, 'e2', '2.0', 0, 0, 0, 0), (NOW - 50, 'e2', '2.0', 10, 0, 0, 0),
                    (NOW - 20, 'e2', '2.0', 30, 0, 0, 0))
        slow = dash(tab='Analysis', settings=self.chosen('powersave'))['scheduler']['e2']
        fast = dash(tab='Analysis', settings=self.chosen('performance'))['scheduler']['e2']
        self.assertEqual((slow['steps_decode'], fast['steps_decode']), (0, 20))  # the row at the change is the new value's

    def test_comparison_gives_the_shared_time_with_other_models_and_coarser_rows_for_long_ranges(self):
        with db.connect() as c:
            tiers.model_suffix(c, 'flashnext')
            tiers.model_suffix(c, 'other')
            tiers.write(c, [(NOW - 20 + i, {'running': 1, 'decode': 10}) for i in range(20)], NOW, m='_m2')
        rows = {r['value']: r for r in dash(tab='Analysis', compare='cpu.governor', model='flashnext')['comparison']['rows']}
        self.assertEqual((rows['"powersave"']['shared_pct'], rows['"performance"']['shared_pct']), (0, 40))
        self.assertNotIn('approximate', rows['"performance"']['decode'])
        long = dash(tab='Analysis', hours=96, compare='cpu.governor', model='flashnext')['comparison']['rows']
        self.assertEqual([r['decode'].get('approximate') for r in long], [True, True])  # 5 s rows

    def test_filter_choices_keep_the_values_seen_last(self):
        settings_log.record_values(NOW - 30, 'cpu', {'cpu.governor': 'schedutil'})
        with patch.object(settings_log, 'MAX_OPTIONS', 2):
            self.assertEqual(dash(tab='Overview')['setting_options'], {'cpu.governor': ['"performance"', '"schedutil"']})

    def measure(self, start, watts):
        """A meter chosen at `start`: the sampler stores its reading as the wall power, without a motherboard value."""
        self.sql('UPDATE estimate SET board_w=NULL, ac_w=? WHERE ts>=?', watts, start)

    def test_comparison_keeps_the_estimates_from_before_a_meter_was_chosen(self):
        self.add_idle_time()
        db.save_settings({'power_sensor': 'wall'})
        self.measure(NOW - 50, 500)
        result = dash(tab='Analysis', compare='cpu.governor')['comparison']
        rows = {r['value']: r for r in result['rows']}
        slow, fast = rows['"powersave"'], rows['"performance"']
        self.assertEqual((slow['working_watts'], slow['idle_watts'], fast['working_watts']), (300, 100, 500))
        self.assertAlmostEqual(slow['tokens_per_joule'], 10 / (50 * 300))
        self.assertEqual(result['power_source'], 'mixed')
        self.assertEqual((slow['working_estimated'], slow['idle_estimated']), (True, True))
        self.assertEqual((fast['working_estimated'], fast['idle_estimated']), (False, False))

    def test_comparison_marks_a_value_with_some_estimated_time(self):
        self.measure(NOW - 75, 400)  # from the middle of powersave
        rows = {r['value']: r for r in dash(tab='Analysis', compare='cpu.governor')['comparison']['rows']}
        self.assertEqual((rows['"powersave"']['working_estimated'], rows['"performance"']['working_estimated']), (True, False))

    def test_comparison_names_the_meter_and_follows_the_other_filters(self):
        self.measure(NOW - 100, 400)
        result = dash(tab='Analysis', compare='cpu.governor')['comparison']
        self.assertEqual(result['power_source'], 'meter')
        # An engine start that never ran leaves no time for any value.
        empty = dash(tab='Analysis', compare='cpu.governor', epoch='other')['comparison']['rows']
        self.assertEqual([(r['seconds'], r['decode'], r['working_watts'], r['tokens_per_joule']) for r in empty],
                         [(0, {'n': 0}, None, None)] * 2)


class TierTests(Base):
    def fill(self, seconds, per_second=5):
        readings = []
        for i in range(seconds * per_second):
            busy = (i // 37) % 3 != 0
            readings.append((NOW - seconds + i / per_second, {
                'running': i % 4 if busy else 0, 'decode': 100 + i % 50 if busy else 0,
                'prefillRate': (i % 5) * 300 if busy else None, 'waiting': i % 2, 'accept': .7, 'power0': 200 + i % 9}))
        with db.connect() as c:
            tiers.write(c, readings, complete_before=NOW)

    def test_every_tier_gives_the_same_means_peaks_and_activity(self):
        self.fill(2 * 3600)
        forced = {}
        for width, table, _ in tiers.TIERS:
            with patch.object(tiers, 'pick', return_value=(width, table)):
                forced[table] = {mode: dash(tab='Overview', hours=2, mode=mode) for mode in ('active', 'all')}
        fine = forced['engine_1s']
        for table, result in forced.items():
            for mode in ('active', 'all'):
                for key in ('decode', 'prefillRate', 'waiting'):
                    a, b = fine[mode]['charts'][key]['stats'], result[mode]['charts'][key]['stats']
                    self.assertEqual((a['n'], a['max']), (b['n'], b['max']), (table, mode, key))
                    if key != 'waiting':  # a request count averages row peaks, which depend on the row width
                        self.assertAlmostEqual(a['mean'], b['mean'], msg=(table, mode, key))
                concurrency = [(r['running'], r['decode']['n'], r['decode']['max'], r['mixed_prefill']['n'])
                               for r in result[mode]['concurrency']]
                self.assertEqual(concurrency, [(r['running'], r['decode']['n'], r['decode']['max'],
                                                r['mixed_prefill']['n']) for r in fine[mode]['concurrency']])
                self.assertEqual(fine[mode]['activity'], result[mode]['activity'])
            self.assertEqual(result['active']['range']['resolution_s'], {t: w for w, t, _ in tiers.TIERS}[table])
        # Throughput percentiles come from per-second values in every tier (histograms beyond 6 hours).
        for table, result in forced.items():
            for key in ('decode', 'prefillRate'):
                a, b = fine['active']['charts'][key]['stats'], result['active']['charts'][key]['stats']
                self.assertNotIn('approximate', b, (table, key))
                for q in ('p50', 'p95', 'p99'):
                    self.assertEqual(a[q], b[q], (table, key, q))  # 2 hours: exact
        # Active mode leaves idle zeros out; all-samples mode keeps them.
        self.assertGreater(fine['active']['charts']['decode']['stats']['mean'],
                           fine['all']['charts']['decode']['stats']['mean'])

    def test_long_ranges_keep_percentiles_within_one_percent(self):
        self.fill(8 * 3600, per_second=1)
        with patch.object(tiers, 'pick', return_value=(1, 'engine_1s')):
            exact = dash(tab='Overview', hours=24)
        coarse = dash(tab='Overview', hours=24)
        self.assertEqual(coarse['range']['resolution_s'], 60)
        for key in ('decode', 'prefillRate'):
            a, b = exact['charts'][key]['stats'], coarse['charts'][key]['stats']
            self.assertNotIn('approximate', b)
            for q in ('p50', 'p95', 'p99'):
                self.assertLess(abs(a[q] - b[q]) / a[q], .006, (key, q))
        for a, b in zip(exact['concurrency'], coarse['concurrency']):
            for name in ('decode', 'mixed_prefill'):
                if a[name]['n']:
                    self.assertLess(abs(a[name]['p95'] - b[name]['p95']) / a[name]['p95'], .006, (a['running'], name))
        trimmed = dash(tab='Overview', hours=24, mode='trimmed')['charts']['decode']['stats']
        self.assertTrue(trimmed['approximate'])

    def test_buckets_are_whole_tier_rows(self):
        self.fill(600, per_second=1)
        for hours, resolution, bucket in ((1 / 60, 1, 1), (.25, 1, 1), (1, 5, 5), (6, 5, 30), (24, 60, 120),
                                         (168, 600, 600), (720, 3600, 3600)):
            r = dash(tab='Overview', hours=hours)['range']
            self.assertEqual((r['resolution_s'], r['bucket_s']), (resolution, bucket), hours)
        points = dash(tab='Overview', hours=1)['charts']['waiting']['points']
        self.assertEqual(len(points), 120)  # 600 s of data in 5 s buckets
        self.assertEqual(points[0][1:], [1, 1, 1])  # waiting 0,1,0,1,0 is a request count: the bucket shows its peak

    def test_trimmed_and_trimmed_by_version_stats(self):
        self.fill(600, per_second=1)
        trimmed = dash(tab='Overview', hours=1, mode='trimmed')['charts']['decode']['stats']
        self.assertTrue(trimmed['approximate'])
        analysis = dash(tab='Analysis', hours=1)
        self.assertGreater(analysis['by_version']['unknown']['decode']['n'], 0)
        self.assertTrue(analysis['concurrency'])

    def test_empty_database(self):
        result = dash(tab='Hardware')
        self.assertEqual(result['charts']['cpu_package_w']['points'], [])
        self.assertEqual(dash(tab='Overview')['activity'], {'active_pct': None, 'idle_pct': None, 'unknown_pct': None})


class ModelTests(Base):
    """Several models: each has its own tables and epochs, and the dashboard shows one, or their average."""

    def setUp(self):
        super().setUp()
        t = NOW - 600
        with db.connect() as c:
            tiers.model_suffix(c, 'flashnext')
            tiers.model_suffix(c, 'other')
            # flashnext works for 100 s; other works in the last 20 of them.
            tiers.write(c, [(t + i, {'decode': 100, 'power0': 200, 'running': 1}) for i in range(100)], t + 100)
            tiers.write(c, [(t + i, {'decode': 40 if i >= 80 else 0, 'power0': 300, 'running': int(i >= 80)})
                            for i in range(100)], t + 100, m='_m2')
        self.insert('engine_meta', (t, 'e1', '2.11', None, None, None, None),
                    (t - .5, 'e2@other', '2.11', None, None, None, None))
        self.add_requests(('e1', '1', t + 50, json.dumps({'id': '1', 'at': t + 50, 'tps': 100})),
                          ('e2@other', '1', t + 90, json.dumps({'id': '1', 'at': t + 90, 'tps': 40})),
                          ('e2@other', '2', t + 95, json.dumps({'id': '2', 'at': t + 95, 'tps': 41})))

    def test_without_a_choice_the_charts_average_every_model(self):
        result = dash(tab='Performance', hours=1, mode='all')
        self.assertEqual(result['models'], {'available': ['flashnext', 'other'], 'selected': None, 'shared_pct': 0})
        # 100 readings of 100 from one model; 20 of 40 and 80 of 0 from the other.
        self.assertAlmostEqual(result['charts']['decode']['stats']['mean'], (100 * 100 + 20 * 40) / 200)
        self.assertEqual(result['charts']['decode']['stats']['n'], 200)
        self.assertEqual([r['tps'] for r in dash(tab='Requests')['requests']], [41, 40, 100])
        self.assertEqual([r['tps'] for r in dash(tab='Requests', model='*')['requests']], [41, 40, 100])

    def test_each_model_reads_its_own_data(self):
        first = dash(tab='Performance', hours=1, model='flashnext', mode='all')
        self.assertEqual(first['models']['selected'], 'flashnext')
        self.assertEqual(first['charts']['decode']['stats']['mean'], 100)
        self.assertEqual([e['epoch'] for e in first['epochs'] if e['epoch'] != 'unknown'], ['e1'])
        with self.assertRaises(query.BadRequest):
            dash(tab='Performance', model='nope')

    def test_a_model_without_data_is_no_choice(self):
        with db.connect() as c:
            tiers.model_suffix(c, 'default')
        self.assertEqual(dash(tab='Performance', hours=1)['models']['available'], ['flashnext', 'other'])

    def test_one_engine_start_shows_once_and_filters_every_model(self):
        self.insert('engine_meta', (NOW - 300, 'e3', '2.12', None, None, None, None),
                    (NOW - 299, 'e3@other', '2.12', None, None, None, None))
        self.add_requests(('e3', '7', NOW - 200, json.dumps({'id': '7', 'at': NOW - 200, 'tps': 1})),
                          ('e3@other', '7', NOW - 100, json.dumps({'id': '7', 'at': NOW - 100, 'tps': 2})))
        result = dash(tab='Requests', epoch='e3')
        self.assertEqual([r['tps'] for r in result['requests']], [2, 1])
        self.assertEqual([e['epoch'] for e in result['events'] if e['epoch'].startswith('e3')], ['e3'])

    def test_the_tiles_follow_the_chosen_model(self):
        view = state.view(db.current_server())
        view.latest = {'running': 3, 'experts': {}}
        view.latest_by_model.update({'other': (NOW, {'running': 2, 'experts': {}})})
        self.addCleanup(state.reset_views)
        self.assertEqual(query.now_view('Overview')['latest'], {'running': 3})
        self.assertEqual(query.now_view('Overview', 'other')['latest'], {'running': 2})
        self.assertEqual(query.now_view('Overview', 'flashnext')['latest'], {})  # not loaded
        self.assertEqual(dash(tab='Overview', model='other')['latest'], {'running': 2})

    def test_requests_and_scheduler_belong_to_the_selected_model(self):
        self.assertEqual([r['tps'] for r in dash(tab='Requests', model='other')['requests']], [41, 40])
        self.assertEqual([r['tps'] for r in dash(tab='Requests', model='flashnext')['requests']], [100])
        self.assertEqual(list(dash(tab='Analysis', model='other')['scheduler']), ['e2@other'])

    def test_shared_time_is_shown(self):
        result = dash(tab='Hardware', hours=1, model='flashnext', mode='all')
        self.assertAlmostEqual(result['models']['shared_pct'], 100 * 20 / 3600)
        # flashnext worked in every second that other has.
        other = dash(tab='Hardware', hours=1, model='other', mode='all')
        self.assertAlmostEqual(other['models']['shared_pct'], 100 * 100 / 3600)

    def test_model_ids_with_at_signs_match_exactly(self):
        with db.connect() as c:
            tiers.model_suffix(c, 'a@other')
        self.add_requests(('e3@a@other', '9', NOW - 400, json.dumps({'id': '9', 'at': NOW - 400, 'tps': 7})))
        self.assertEqual([r['tps'] for r in dash(tab='Requests', model='other')['requests']], [41, 40])
        self.assertEqual([r['tps'] for r in dash(tab='Requests', model='a@other')['requests']], [7])
        other = dash(tab='Performance', hours=1, model='other')
        self.assertNotIn('unknown', [e['epoch'] for e in other['epochs']])  # unknown belongs to the plain tables

    def test_one_model_needs_no_model_choice(self):
        self.sql('DELETE FROM models WHERE model=?', 'other')
        result = dash(tab='Performance', hours=1)
        self.assertEqual(result['models'], {'available': ['flashnext'], 'selected': 'flashnext', 'shared_pct': 0})


class RequestTests(Base):
    def test_workload_context_and_reused_ids(self):
        t = NOW - 300
        self.insert('engine_meta', (t - 40, 'reuse', 'x', None, None, None, None))
        self.add_requests(('reuse', 'same', t - 30, json.dumps({'id': 'same', 'at': t - 30, 'tps': 40})),
                    ('reuse', 'same', t - 5, json.dumps({'id': 'same', 'at': t - 5, 'tps': 60})),
                    ('reuse', 'nolife', t - 4, json.dumps({'id': 'nolife', 'at': t - 4})),
                    ('other', 'x', t - 3, json.dumps({'id': 'x', 'at': t - 3, 'tps': 999})))
        self.insert('observations', ('reuse', 'same', t - 35, t - 40), ('reuse', 'same', t - 8, t - 10))
        self.sample(t - 10, running=3, decode=100, prefill=0, prefillRate=500)  # mixed uses prefill, not prefillRate
        result = dash(tab='Requests', epoch='reuse', end=NOW)
        rows = {(r['id'], r['at']): r for r in result['requests']}
        latest = rows[('same', t - 5)]
        self.assertNotIn('coverage_pct', latest)
        self.assertEqual(latest['concurrency_mean'], 3)
        self.assertEqual(latest['mixed_pct'], 0)
        self.assertEqual(rows[('nolife', t - 4)]['start_source'], 'unavailable')
        self.assertEqual(result['request_stats']['count'], 3)
        self.assertEqual(result['request_stats']['tps']['mean'], 50)
        nothing = dash(tab='Requests', epoch='nope')
        self.assertEqual((nothing['requests'], nothing['request_stats']['count']), ([], 0))
        self.assertEqual(nothing['request_stats']['tps'], {'n': 0})
        self.assertEqual(dash(tab='Requests', end=NOW)['request_stats']['count'], 4)

    def test_sorting_by_request_id_counts_numbers_not_characters(self):
        # Ids are text: Radiance counts up ("999", "1000"), and a slot request is "<slot>-<count>".
        ids = ['999', '1000', '6563', '0-9', '0-12']
        self.add_requests(*[('e', rid, NOW - 60 + i, json.dumps({'id': rid, 'at': NOW - 60 + i})) for i, rid in enumerate(ids)])
        for direction, expected in (('asc', ['0-9', '0-12', '999', '1000', '6563']), ('desc', ['6563', '1000', '999', '0-12', '0-9'])):
            table = dash(tab='Requests', epoch='e', end=NOW, rq_sort='id', rq_dir=direction)
            self.assertEqual([r['id'] for r in table['requests']], expected)

    def test_the_table_pages_through_every_request_and_the_plots_see_all_of_them(self):
        t = NOW - 600
        self.add_requests(*[('e', f'r{i:02d}', t + i, json.dumps({'id': f'r{i:02d}', 'at': t + i, 'ctx': i * 10, 'tps': 100 + i,
                                                                  'ttft': 0.05 if i < 7 else 40, 'prompt': 30 - i}))
                            for i in range(30)])
        # The slow ones waited 15 s in the queue (r29 never seen running); the plots count from admission.
        self.insert('request_waits', *[('e', f'r{i:02d}', t + i, 0 if i < 7 else 15) for i in range(29)])
        first = dash(tab='Requests', epoch='e', end=NOW)
        self.assertEqual(first['request_page'], {'page': 0, 'pages': 3, 'size': 10, 'total': 30})
        self.assertEqual([r['id'] for r in first['requests']][:2], ['r29', 'r28'])  # newest first
        self.assertEqual(len(first['request_points']), 30)  # more than one page: every request is plotted
        self.assertEqual(first['request_ttft_counts'], [7, 0, 0, 0, 0, 0, 0, 22, 0])  # r29 has no wait: not counted
        self.assertEqual(sum(p[2] is None for p in first['request_points']), 1)
        self.assertEqual((first['requests'][0].get('wait'), first['requests'][1]['wait'], first['requests'][1]['ttft_run']), (None, 15, 25))
        self.assertEqual(first['request_stats']['wait']['n'], 29)
        by_wait = dash(tab='Requests', epoch='e', end=NOW, rq_sort='wait', rq_dir='asc')
        self.assertEqual(by_wait['requests'][0]['wait'], 0)
        self.assertEqual(dash(tab='Requests', epoch='e', end=NOW, rq_sort='ttft_run')['requests'][0]['ttft_run'], 25)
        last = dash(tab='Requests', epoch='e', end=NOW, rq_page='2')
        self.assertEqual([r['id'] for r in last['requests']][-1], 'r00')
        self.assertEqual(dash(tab='Requests', epoch='e', end=NOW, rq_page='99')['request_page']['page'], 2)  # pulled in
        by_ctx = dash(tab='Requests', epoch='e', end=NOW, rq_sort='ctx', rq_dir='asc', rq_size='25')
        self.assertEqual([r['id'] for r in by_ctx['requests']][:2], ['r00', 'r01'])
        self.assertEqual(len(by_ctx['requests']), 25)
        by_prompt = dash(tab='Requests', epoch='e', end=NOW, rq_sort='prompt', rq_dir='asc')
        self.assertEqual(by_prompt['requests'][0]['id'], 'r29')  # prompt 1
        found = dash(tab='Requests', epoch='e', end=NOW, rq_id='r1')
        self.assertEqual((found['request_page']['total'], len(found['requests'])), (10, 10))
        self.assertEqual(found['request_stats']['count'], 30)  # the statistics and plots ignore the id filter
        for bad in ({'rq_size': '7'}, {'rq_page': '-1'}, {'rq_page': '1.5'}, {'rq_sort': 'concurrency_mean'}, {'rq_dir': 'up'}):
            with self.assertRaises(query.BadRequest, msg=bad):
                dash(tab='Requests', **bad)

    def test_plots_use_the_newest_requests_of_the_current_engine_version(self):
        t = NOW - 600
        self.insert('engine_meta', (t - 100, 'old', '2.4.1', None, None, None, None),
                    (t + 10, 'new', '2.8.0', None, None, None, None))
        row = lambda e, i, at: (e, f'{e}{i}', at, json.dumps({'id': f'{e}{i}', 'at': at, 'ctx': i, 'tps': 100, 'ttft': 1}))
        self.add_requests(*[row('old', i, t - 50 + i) for i in range(20)], *[row('new', i, t + 20 + i) for i in range(30)])
        result = dash(tab='Requests', end=NOW)
        self.assertEqual(result['request_plot'], {'max': 5000, 'version': '2.8.0', 'count': 30})
        self.assertEqual(sorted(p[0] for p in result['request_points']), list(range(30)))
        self.assertEqual(sum(result['request_ttft_counts']), 0)  # no request has a known wait
        self.assertEqual(result['request_stats']['count'], 50)  # the statistics and the table cover the range
        self.assertEqual(result['request_page']['total'], 50)
        # A chosen version replaces the current one.
        old = dash(tab='Requests', end=NOW, version='2.4.1')
        self.assertEqual((old['request_plot']['version'], old['request_plot']['count']), ('2.4.1', 20))
        # The setting keeps the newest requests only.
        db.save_settings({'request_plot_max': 10})  # the server only offers the choices, the query takes any number
        capped = dash(tab='Requests', end=NOW)
        self.assertEqual(capped['request_plot']['max'], 10)
        self.assertEqual(sorted(p[0] for p in capped['request_points']), list(range(20, 30)))  # the newest ten

    def test_workload_counts_from_admission_not_arrival(self):
        t = NOW - 300
        self.insert('engine_meta', (t - 40, 'adm', 'x', None, None, None, None))
        self.add_requests(('adm', 'q', t, json.dumps({'id': 'q', 'at': t})),
                          ('adm', 'late', t, json.dumps({'id': 'late', 'at': t})))
        # Both arrived at t - 10. q waited 4 s in the queue while two other requests held the slots.
        self.insert('observations', ('adm', 'q', t - 9, t - 10), ('adm', 'late', t - 9, t - 10))
        self.insert('request_waits', ('adm', 'q', t - 5, 4.0), ('adm', 'late', t - 5, 11.0))
        self.sample(t - 10, running=2, decode=100, prefill=0)
        self.sample(t - 6, running=1, decode=100, prefill=0)
        rows = {r['id']: r for r in dash(tab='Requests', epoch='adm', end=NOW)['requests']}
        self.assertEqual((rows['q']['concurrency_mean'], rows['q']['start_source']), (1, 'admission'))
        # An admission after the finish is not real: the arrival time stays.
        self.assertEqual((rows['late']['concurrency_mean'], rows['late']['start_source']),
                         (1.4, 'active request age estimate'))

    def test_a_request_that_did_not_queue_counts_from_its_arrival(self):
        # A wait of 0 puts admission exactly at the arrival. Absolute times from two polls once put it
        # up to 0.15 s before the arrival, and the request lost its admission (server, 2026-12-19).
        t = NOW - 300
        self.insert('engine_meta', (t - 40, 'jit', 'x', None, None, None, None))
        self.add_requests(('jit', 'near', t, json.dumps({'id': 'near', 'at': t})))
        self.insert('observations', ('jit', 'near', t - 9, t - 10))
        self.insert('request_waits', ('jit', 'near', t - 5, 0.0))
        self.sample(t - 12, running=2, decode=100, prefill=0)
        self.sample(t - 10, running=1, decode=100, prefill=0)
        rows = {r['id']: r for r in dash(tab='Requests', epoch='jit', end=NOW)['requests']}
        self.assertEqual((rows['near']['concurrency_mean'], rows['near']['start_source']), (1, 'admission'))


def reference_energy(samples, max_gap, start, end):
    """The v2.4 Python trapezoid integral, kept as the reference for the SQL version."""
    energy = covered = 0.0
    for (a, x), (b, y) in zip(samples, samples[1:]):
        if not (0 < b - a <= max_gap and x is not None and y is not None and x >= 0 and y >= 0):
            continue
        lo, hi = max(a, start), min(b, end)
        if hi <= lo:
            continue
        left = x + (y - x) * (lo - a) / (b - a)
        right = x + (y - x) * (hi - a) / (b - a)
        energy += (left + right) / 2 * (hi - lo)
        covered += hi - lo
    return energy / 3600000, covered


class EnergyTests(Base):
    def energy(self, points, max_gap, start, end):
        with db.connect() as c:
            c.execute('DELETE FROM estimate')
            c.executemany('INSERT INTO estimate(ts, ac_w) VALUES (?,?)', points)
            return power.energy(c, 'estimate', 'ac_w', start, end, max_gap)

    def test_gaps_are_not_bridged(self):
        self.assertEqual(self.energy([(0, 100), (10, 100), (100, 100)], 20, 0, 200), (1000 / 3600000, 10))

    def test_window_clips_and_interpolates(self):
        self.assertEqual(self.energy([(0, 100), (10, 100), (20, 100)], 30, 5, 15), (1000 / 3600000, 10))
        self.assertEqual(self.energy([(0, 5), (5, 5)], 30, 10, 20), (0, 0))
        kwh, covered = self.energy([(0, 0), (10, 100)], 30, 5, 10)
        self.assertAlmostEqual(kwh * 3600000, 375)
        self.assertEqual(covered, 5)

    def test_invalid_readings_are_skipped_not_bridged(self):
        self.assertEqual(self.energy([(0, -1), (5, 10), (10, None), (15, 10)], 30, 0, 20), (0, 0))

    def test_matches_reference_on_random_data(self):
        import random
        rng = random.Random(7)
        points, t = [], 0.0
        for _ in range(400):
            t += rng.choice([1, 5, 5, 5, 40])
            points.append((t, rng.choice([None, -3, rng.uniform(0, 900)])))
        for start, end in [(0, t), (37.5, 801.2), (t / 2, t / 2 + 3), (-50, 10)]:
            kwh, covered = self.energy(points, 30, start, end)
            want = reference_energy(points, 30, start, end)
            self.assertAlmostEqual(kwh, want[0])
            self.assertAlmostEqual(covered, want[1])


class PowerTests(Base):
    def test_estimate_energy_cost_and_latest(self):
        start = NOW - 50
        db.save_settings({'cents_per_kwh': 30})
        gpus = [{'device': '0000:03:00.0', 'watts': 100}]
        self.add_estimates((start + 10, 50, gpus, 20, 0, 1, 90, 360, 400),
                    (start + 20, 50, gpus, 20, 0, 1, 90, 360, 400), (start + 30, 50, gpus, 20, 0, 1, 90, 360, 400, {'source': 'meter', 'issues': []}))
        with patch.object(gpu_inventory, 'cached', return_value=[{'pci_address': '0000:03:00.0', 'name': 'R9700'}]):
            e = dash(start=start, end=start + 40)['estimate']
        self.assertAlmostEqual(e['covered_seconds'], 20)
        self.assertAlmostEqual(e['kwh'], 400 * 20 / 3600000)
        self.assertAlmostEqual(e['cost'], e['kwh'] * .30)
        self.assertEqual(e['latest']['gpus'][0]['name'], 'R9700')
        self.assertEqual(e['latest']['gpus'][0]['info'], {'pci_address': '0000:03:00.0'})
        self.assertEqual(e['latest']['components'], {'source': 'meter', 'issues': []})

    def test_all_time_energy_and_cost(self):
        db.save_settings({'cents_per_kwh': 30})
        day = 86400
        rows = [(NOW - 40 * day + i * 5, 50, None, 20, 0, 1, 90, 360, 400) for i in range(3)]
        rows += [(NOW - 100 + i * 5, 50, None, 20, 0, 1, 90, 360, 400) for i in range(3)]
        self.add_estimates(*rows)
        with db.connect() as c:
            tiers.hw_refresh(c, NOW - 41 * day, NOW)
        e = dash(hours=1)['estimate']
        total = e['all_time']
        self.assertAlmostEqual(total['kwh'], 2 * 400 * 10 / 3600000)  # two runs of three readings, 10 s each
        self.assertAlmostEqual(total['cost'], total['kwh'] * .30)
        self.assertEqual(total['since'], NOW - 40 * day - (NOW - 40 * day) % 3600)
        self.assertLess(e['kwh'], total['kwh'])

    def test_all_time_energy_is_none_without_hardware_rows(self):
        self.assertIsNone(dash()['estimate']['all_time'])

    def test_no_coverage_means_no_energy(self):
        self.add_estimates((NOW - 15, 50, None, 20, 0, 2, 90, None, None))
        e = dash()['estimate']
        self.assertIsNone(e['kwh'])
        self.assertIsNone(e['cost'])
        self.assertEqual(e['latest']['gpus'], [])
        with db.connect() as c:
            self.assertIsNone(power.latest_estimate(c, 0, []))

    def test_long_ranges_read_hardware_minutes_once_built(self):
        times = [NOW - 7200 + i * 5 for i in range(1440)]
        self.add_estimates(*[(t, 50, None, 20, 0, 1, 90, None, 300 + i % 23) for i, t in enumerate(times)])
        self.add_cpu_power(*[(t, d, w + i % 7) for i, t in enumerate(times)
                             for d, w in (('package-0', 40), ('package-1', 60), ('core', 30))])
        tabs = [(tab, hours) for tab in ('Overview', 'Hardware') for hours in (24, 168, 720)]
        # A 3-hour chart has buckets under a minute, so it reads the 5-second rows.
        raw = {tab: dash(tab=tab, hours=3) for tab in ('Overview', 'Hardware')}
        with db.connect() as c:
            tiers.hw_refresh(c, times[0], NOW + 60)
        minute = {t: dash(tab=t[0], hours=t[1]) for t in tabs}
        series = (('Overview', 'estimate_ac_w'), ('Hardware', 'cpu_package_w'),
                  ('Hardware', 'cpu_core_w'))
        for (tab, key), hours in [(s, h) for s in series for h in (24, 168, 720)]:
            a, b = raw[tab]['charts'][key], minute[tab, hours]['charts'][key]
            self.assertEqual((a['stats']['n'], a['stats']['max']), (b['stats']['n'], b['stats']['max']), (key, hours))
            self.assertAlmostEqual(a['stats']['mean'], b['stats']['mean'], msg=(key, hours))
            self.assertNotIn('approximate', a['stats'])
            self.assertTrue(b['stats']['approximate'])
        for key, hours in [(k, h) for k in ('estimate',) for h in (24, 168, 720)]:
            a, b = raw['Overview'][key], minute['Overview', hours][key]
            self.assertAlmostEqual(a['kwh'], b['kwh'])
        trimmed = dash(tab='Hardware', hours=168, mode='trimmed')['charts']['cpu_core_w']['stats']
        self.assertTrue(trimmed['approximate'])
        self.assertLess(trimmed['n'], minute['Hardware', 168]['charts']['cpu_core_w']['stats']['n'])
        # Short ranges keep reading every sample.
        self.assertNotIn('approximate', dash(tab='Hardware', hours=1)['charts']['cpu_core_w']['stats'])

    def test_bmc_latest_and_now_view(self):
        with db.connect() as c:
            readings.write_bmc(c, NOW - 5, {'T': {'value': 32.0, 'unit': 'C', 'status': 'ok'}})
        self.assertEqual(dash(tab='Hardware')['bmc']['sensors']['T']['value'], 32)
        state.status['ok'] = True
        now = query.now_view('Overview')
        self.assertTrue(now['status']['ok'])
        self.assertIsNone(now['estimate_latest'])


if __name__ == '__main__':
    unittest.main()
