import subprocess
import unittest
from unittest.mock import patch

from illuminate import db, power, sensors, state
from tests.helpers import DbTest, FakeSys, Stop

SETTINGS = dict(db.SETTING_DEFAULTS)


class ModelTests(unittest.TestCase):
    def test_component_model_interpolates_and_flags_missing(self):
        values = power.component_power_model({'ram': .75, 'nvme': .5, 'network': 1, 'fans': 0}, 20)
        self.assertAlmostEqual(values['ram'], 3.375)
        self.assertAlmostEqual(values['nvme'], 4.25)
        self.assertAlmostEqual(values['network'], 4.8)
        self.assertAlmostEqual(values['fans'], 2.6)
        self.assertEqual(values['missing'], [])
        missing = power.component_power_model({'ram': 2}, 20)
        self.assertEqual(set(missing['missing']), {'ram', 'nvme', 'network', 'fans'})
        self.assertAlmostEqual(sum(missing[k] for k in power.COMPONENT_RANGES), power.FALLBACK_OTHER_W)

    def test_psu_curve_interpolates_and_refuses_extrapolation(self):
        self.assertAlmostEqual(power.rm1000x_efficiency(39.993), 79.286)
        self.assertAlmostEqual(power.rm1000x_efficiency((39.993 + 59.993) / 2), (79.286 + 82.17) / 2)
        self.assertIsNone(power.rm1000x_efficiency(19))
        self.assertIsNone(power.rm1000x_efficiency(1000))
        self.assertIsNone(power.rm1000x_efficiency(None))

    def test_settings_validation(self):
        self.assertTrue(power.valid_estimate_settings({}))
        self.assertTrue(power.valid_estimate_settings({'estimate_efficiency_pct': None}))
        for data in ({'estimate_efficiency_mode': 'x'}, {'estimate_other_w': -1},
                     {'estimate_efficiency_pct': 0}, {'estimate_efficiency_pct': 5e-324},
                     {'estimate_efficiency_pct': 101}, {'estimate_board_w': 600, 'estimate_other_w': 600}):
            self.assertFalse(power.valid_estimate_settings(data), data)

    def test_estimate_adds_the_cpu_and_every_reporting_gpu(self):
        gpus = [{'device': 'a', 'watts': 100}, {'device': 'b', 'watts': 200}]
        self.assertEqual(power.system_estimate(50, gpus, 20, 90), {'dc_w': 370, 'ac_w': 370 / .9})
        self.assertEqual(power.system_estimate(50, gpus, 20, None), {'dc_w': 370, 'ac_w': None})
        self.assertEqual(power.system_estimate(50, gpus[:1], 20, None), {'dc_w': 170, 'ac_w': None})
        self.assertIsNone(power.system_estimate(None, gpus, 20, 90))
        self.assertIsNone(power.system_estimate(50, [gpus[0], gpus[0]], 20, 90))
        self.assertIsNone(power.system_estimate(50, [gpus[0], {'device': 'b', 'watts': -1}], 20, 90))
        self.assertIsNone(power.system_estimate(50, gpus, -5, 90))
        self.assertIsNone(power.system_estimate(1e308, [{'device': 'a', 'watts': 1e308}], 20, 90))
        self.assertIsNone(power.system_estimate(1e308, [{'device': 'a', 'watts': 1}], 20, 1))

    def test_cards_without_a_reading_are_named(self):
        cards = [{'pci_address': 'a', 'name': 'ASUS R9700'}, {'pci_address': 'b', 'name': 'ASUS R9700'},
                 {'pci_address': 'c', 'name': 'Old Card'}, {'pci_address': 'd'}]
        warning = 'Card {} is not reporting power usage, estimates may not be accurate.'
        self.assertEqual(power.silent_cards(cards, [{'device': 'a', 'watts': 1}]),
                         [warning.format(n) for n in ('ASUS R9700 (b)', 'Old Card', 'd')])

    def test_issue_messages(self):
        issues = power.estimate_issues(None, [], ['Permission denied'], None, 'rm1000x_115v', None)
        self.assertIn('permission denied', issues[0])
        self.assertIn('no RAPL', power.estimate_issues(None, [], [], None, 'fixed', 90)[0])
        waiting = power.estimate_issues(None, [{'name': 'package-0'}], [], None, 'fixed', 90)
        self.assertEqual(waiting, ['CPU power: waiting for a second counter reading.'])
        self.assertIn('outside the PSU curve', power.estimate_issues(5, [], [], 1200, 'rm1000x_115v', None)[0])
        self.assertEqual(power.estimate_issues(5, [], [], 300, 'none', None), [])


class SamplerTests(DbTest):
    def setUp(self):
        super().setUp()
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)
        for n, (address, watts) in enumerate((('0000:2f:00.0', 100), ('0000:32:00.0', 200))):
            self.sys.hwmon(n, 'amdgpu', device=f'devices/{address}', power1_label='PPT', power1_average=watts * 10**6)
        self.sys.hwmon(5, 'psu', power1_input=400 * 10**6)
        self.package = self.sys.rapl('intel-rapl:0', 'package-0', 1_000_000, 65_000_000)
        self.activity = patch.object(power.activity_mod, 'component_activity', return_value=({'ram': .75}, {}))
        self.activity.start()
        self.addCleanup(self.activity.stop)
        self.cards = [{'pci_address': '0000:2f:00.0'}, {'pci_address': '0000:32:00.0'}]
        cached = patch.object(power.gpus_mod, 'cached', side_effect=lambda: self.cards)
        cached.start()
        self.addCleanup(cached.stop)

    def test_two_ticks_record_cpu_gpus_and_estimate(self):
        sampler = power.HardwareSampler(self.sys.root)
        first = sampler.sample(100, SETTINGS)
        self.assertIsNone(first['dc_w'])
        self.assertIn('waiting for a second', first['components']['issues'][0])
        with open(self.package + '/energy_uj', 'w') as f:
            f.write('11000000')
        second = sampler.sample(105, SETTINGS)
        # 2 W CPU + 300 W GPUs + 5 W board + 3.375 RAM + 0.75 NVMe + 4.15 network + 3.6 fans
        self.assertAlmostEqual(second['dc_w'], 318.875)
        self.assertAlmostEqual(second['ac_w'], 318.875 / (power.rm1000x_efficiency(318.875) / 100))
        self.assertEqual(second['components']['issues'], [])
        rows = self.sql('SELECT cpu_w, ts, dc_w FROM estimate ORDER BY ts')
        self.assertIsNone(rows[0][2])
        self.assertEqual(rows[1][0], 2)
        self.assertEqual(self.sql('SELECT s.device FROM estimate_gpus g JOIN gpu_sources s ON s.id=g.source WHERE g.ts=105 '
                                  'ORDER BY g.position'), [('0000:2f:00.0',), ('0000:32:00.0',)])
        self.assertEqual(self.sql('SELECT watts FROM powercap ORDER BY ts'), [(None,), (2.0,)])
        self.assertEqual(state.status['powercap_domains'], ['package-0'])
        self.assertIsNone(state.status['power_error'])

    def test_selected_meter_replaces_the_estimate(self):
        sampler = power.HardwareSampler(self.sys.root)
        sensor = next(s['id'] for s in power.hwmon.power_sensors(self.sys.root) if s['driver'] == 'psu')
        settings = {**SETTINGS, 'estimate_efficiency_mode': 'fixed', 'estimate_efficiency_pct': 50, 'power_sensor': sensor}
        sampler.sample(100, settings)
        with open(self.package + '/energy_uj', 'w') as f:
            f.write('11000000')
        result = sampler.sample(105, settings)
        self.assertEqual(self.sql('SELECT watts FROM power_readings ORDER BY ts'), [(400,), (400,)])
        # The meter is the wall power; what CPU and GPUs do not explain is everything else.
        self.assertEqual((result['ac_w'], result['dc_w']), (400, None))
        self.assertEqual(result['components'], {'source': 'meter', 'issues': []})
        self.assertEqual(self.sql('SELECT board_w, other_w, efficiency_pct, ac_w FROM estimate WHERE ts=105'),
                         [(None, 400 - 2 - 300, None, 400)])
        # Each tick refreshes the current hardware minute.
        self.assertEqual(self.sql("SELECT ts, n, energy FROM hw_1m WHERE key='estimate_ac_w'"), [(60, 2, 2000)])
        missing = sampler.sample(106, {**settings, 'power_sensor': 'missing'})
        self.assertIn('unavailable', state.status['power_error'])
        self.assertIsNone(missing['ac_w'])
        self.assertIn('power meter has no reading', ' '.join(missing['components']['issues']))

    def test_meter_rest_is_what_the_cpu_and_gpus_do_not_explain(self):
        self.assertEqual(power.meter_rest(200, 50, [{'device': 'a', 'watts': 80}]), (70, []))
        self.assertEqual(power.meter_rest(200, None, []), (None, []))
        self.assertIn('no reading', power.meter_rest(None, 50, [])[1][0])

    def test_a_low_meter_warns_only_when_it_stays_low(self):
        sampler = power.HardwareSampler(self.sys.root)
        sensor = next(s['id'] for s in power.hwmon.power_sensors(self.sys.root) if s['driver'] == 'psu')

        def tick(now, meter):
            self.sys.hwmon(5, 'psu', power1_input=meter * 10**6)
            with patch.object(power.powercap, 'cpu_package_watts', return_value=50):  # with 300 W of GPUs
                parts = sampler.sample(now, {**SETTINGS, 'power_sensor': sensor})['components']
            return self.sql(f'SELECT other_w FROM estimate WHERE ts={now}')[0][0], [i for i in parts['issues'] if 'reads less' in i]
        # A load starts: the meter follows a few seconds later.
        self.assertEqual([tick(100, 340), tick(105, 345), tick(110, 360)], [(None, []), (None, []), (10, [])])
        for now in range(115, 175, 5):
            self.assertEqual(tick(now, 340), (None, []), now)
        self.assertEqual(tick(175, 340), (None, ['The power meter reads less than the CPU and GPUs together (340 W against 350 W).']))
        self.assertEqual(tick(180, 360), (10, []))
        self.assertEqual(tick(185, 340), (None, []))

    def test_a_fixed_efficiency_gives_the_wall_power_without_a_meter(self):
        sampler = power.HardwareSampler(self.sys.root)
        settings = {**SETTINGS, 'estimate_efficiency_mode': 'fixed', 'estimate_efficiency_pct': 50}
        with patch.object(power.powercap, 'cpu_package_watts', return_value=2):
            result = sampler.sample(100, settings)
        self.assertAlmostEqual(result['ac_w'], 318.875 / .5)

    def test_gpu_power_is_the_mean_since_the_last_tick(self):
        recent = sensors.RecentPower()
        sampler = power.HardwareSampler(self.sys.root, recent=recent)
        gpus = lambda now: [g['watts'] for g in sampler.sample(now, SETTINGS)['gpus']]  # noqa: E731
        for now, watts in ((94, 999), (96, 400), (97, 100)):
            recent.add(now, {'0000:2f:00.0': watts})
        self.assertEqual(gpus(105), [250, 200])  # the second card has no recent reading: its reading of this moment
        recent.add(106, {'0000:2f:00.0': 40})
        self.assertEqual(gpus(110), [40, 200])
        self.assertEqual(gpus(115), [100, 200])

    def test_a_silent_card_warns_but_still_estimates(self):
        sampler = power.HardwareSampler(self.sys.root)
        self.cards.append({'pci_address': '0000:41:00.0', 'name': 'Quiet Card'})
        sampler.sample(100, SETTINGS)
        with open(self.package + '/energy_uj', 'w') as f:
            f.write('11000000')
        result = sampler.sample(105, SETTINGS)
        self.assertIsNotNone(result['ac_w'])
        self.assertEqual(result['components']['issues'],
                         ['Card Quiet Card is not reporting power usage, estimates may not be accurate.'])
        self.assertEqual(self.sql('SELECT gpu_count FROM estimate WHERE ts=105'), [(3,)])
        # A whole-system meter already includes the card, so there is nothing to warn about.
        sensor = next(s['id'] for s in power.hwmon.power_sensors(self.sys.root) if s['driver'] == 'psu')
        metered = sampler.sample(110, {**SETTINGS, 'power_sensor': sensor})
        self.assertNotIn('Quiet Card', ' '.join(metered['components']['issues']))

    def test_gpu_power_errors_are_issues_and_intel_counters_add_watts(self):
        self.sys.hwmon(7, 'i915', device='devices/0000:41:00.0', energy1_input=0)
        self.sys.pci_device('0000:51:00.0', 'nvidia')
        self.cards += [{'pci_address': '0000:41:00.0'}, {'pci_address': '0000:51:00.0'}]
        sampler = power.HardwareSampler(self.sys.root)
        with patch.object(power.gpupower.subprocess, 'run', side_effect=FileNotFoundError('nvidia-smi')):
            result = sampler.sample(100, SETTINGS)
        self.assertIn('NVIDIA GPU power unavailable', ' '.join(result['components']['issues']))
        self.sys.write('class/hwmon/hwmon7/energy1_input', 150 * 10**6)
        smi = BmcLoopTests.Result('00000000:51:00.0, 60\n')
        with patch.object(power.gpupower.subprocess, 'run', return_value=smi):
            result = sampler.sample(105, SETTINGS)
        self.assertEqual([(g['device'], g['watts']) for g in result['gpus']],
                         [('0000:2f:00.0', 100), ('0000:32:00.0', 200), ('0000:41:00.0', 30), ('0000:51:00.0', 60)])

    def test_loop_notifies_when_engine_is_quiet_and_survives_errors(self):
        sampler = power.HardwareSampler(self.sys.root)
        before = state.stream.revision
        with patch.object(power.time, 'sleep', side_effect=Stop):
            with self.assertRaises(Stop):
                power.collect_hardware_forever(sampler)
        self.assertEqual(state.stream.revision, before + 1)
        with patch.object(sampler, 'sample', side_effect=OSError('disk gone')), \
                patch.object(power.time, 'sleep', side_effect=Stop):
            with self.assertRaises(Stop):
                power.collect_hardware_forever(sampler)
        self.assertEqual(state.status['powercap_error'], 'disk gone')

    def test_loop_survives_unexpected_errors(self):
        # Malformed settings or sensor data must not kill the collector thread.
        sampler = power.HardwareSampler(self.sys.root)
        with patch.object(sampler, 'sample', side_effect=KeyError('gpus')), \
                patch.object(power.time, 'sleep', side_effect=Stop), self.assertLogs(power.log):
            with self.assertRaises(Stop):
                power.collect_hardware_forever(sampler)
        self.assertIn('gpus', state.status['powercap_error'])


class BmcLoopTests(DbTest):
    class Result:
        def __init__(self, stdout='', stderr='', returncode=0):
            self.stdout, self.stderr, self.returncode = stdout, stderr, returncode

    def test_stores_readings_and_reports_errors(self):
        ok = self.Result('X570 Temp | 32.000 | degrees C | ok | na\n')
        with patch.object(power.bmc.subprocess, 'run', return_value=ok), patch.object(power.time, 'sleep', side_effect=Stop):
            with self.assertRaises(Stop):
                power.collect_bmc_forever()
        self.assertIsNone(state.status['bmc_error'])
        self.assertEqual(self.sql('SELECT count(*) FROM bmc'), [(1,)])
        timeout = subprocess.TimeoutExpired(['ipmitool'], 15)
        with patch.object(power.bmc.subprocess, 'run', side_effect=timeout), \
                patch.object(power.time, 'sleep', side_effect=Stop):
            with self.assertRaises(Stop):
                power.collect_bmc_forever()
        self.assertIn('timed out', state.status['bmc_error'])


if __name__ == '__main__':
    unittest.main()
