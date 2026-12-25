import math
import os
import sqlite3
import threading
import unittest
from unittest.mock import patch

from illuminate import db, sensors, state, tiers
from illuminate.hardware import gpusensors
from tests.helpers import DbTest, FakeSys, Stop

ADDRESS = '0000:2f:00.0'


def amd_card(sys, address=ADDRESS, n=0, busy=40, power='power1_average'):
    sys.pci_device(address, 'amdgpu')
    sys.write(f'bus/pci/devices/{address}/gpu_busy_percent', busy)
    sys.write(f'bus/pci/devices/{address}/mem_busy_percent', 12)
    sys.write(f'bus/pci/devices/{address}/mem_info_vram_used', 2 * 1048576)
    for name, value in {
            'temp1_input': 51000, 'temp1_label': 'edge', 'temp2_input': 62000, 'temp2_label': 'junction',
            'temp3_input': 70000, 'temp3_label': 'mem', 'temp4_input': 1, 'temp4_label': 'other',
            power: 250 * 10**6, 'freq1_input': 2400 * 10**6, 'freq2_input': 1000 * 10**6,
            'in0_input': 900, 'fan1_input': 1500}.items():
        sys.write(f'bus/pci/devices/{address}/hwmon/hwmon{n}/{name}', value)


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)

    def test_reads_every_metric_in_its_unit(self):
        amd_card(self.sys)
        self.assertEqual(gpusensors.Reader(self.sys.root).read(1000), {ADDRESS: {
            'edge': 51, 'junction': 62, 'tmem': 70, 'power': 250, 'sclk': 2400, 'mclk': 1000, 'volt': 900,
            'fan': 1500, 'busy': 40, 'membusy': 12, 'vram': 2}})

    def test_power_falls_back_to_the_instant_value(self):
        amd_card(self.sys, power='power1_input')
        self.assertEqual(gpusensors.Reader(self.sys.root).read(1000)[ADDRESS]['power'], 250)

    def test_skips_other_drivers_missing_files_and_bad_values(self):
        self.sys.pci_device('0000:03:00.0', 'nvidia')
        self.sys.pci_device('0000:04:00.0', 'amdgpu')  # no hwmon and no device files: nothing to store
        self.sys.write('bus/pci/devices/0000:05:00.0/gpu_busy_percent', 'n/a')  # no driver link
        amd_card(self.sys, '0000:06:00.0')
        self.sys.write('bus/pci/devices/0000:06:00.0/gpu_busy_percent', 'n/a')
        self.sys.write('bus/pci/devices/0000:06:00.0/hwmon/hwmon0/temp1_input', 'x')
        result = gpusensors.Reader(self.sys.root).read(1000)
        self.assertEqual(list(result), ['0000:06:00.0'])
        self.assertNotIn('busy', result['0000:06:00.0'])
        self.assertNotIn('edge', result['0000:06:00.0'])

    def test_temperature_without_a_label_file_is_skipped(self):
        self.sys.pci_device(ADDRESS, 'amdgpu')
        self.sys.write(f'bus/pci/devices/{ADDRESS}/hwmon/hwmon0/temp1_input', 40000)
        self.sys.write(f'bus/pci/devices/{ADDRESS}/gpu_busy_percent', 1)
        self.assertEqual(gpusensors.Reader(self.sys.root).read(1000), {ADDRESS: {'busy': 1}})


    def test_the_folders_are_searched_once_not_at_every_read(self):
        amd_card(self.sys)
        reader = gpusensors.Reader(self.sys.root)
        with patch.object(gpusensors.glob, 'glob', wraps=gpusensors.glob.glob) as search:
            reader.read(1000)
            first = search.call_count
            self.sys.write(f'bus/pci/devices/{ADDRESS}/gpu_busy_percent', 77)
            self.assertEqual(reader.read(1001)[ADDRESS]['busy'], 77)  # the values are read every time
            reader.read(1_000_000)
            self.assertEqual(search.call_count, first)

    def test_without_a_card_the_search_runs_again_after_a_while(self):
        reader = gpusensors.Reader(self.sys.root)
        self.assertEqual(reader.read(1000), {})
        amd_card(self.sys)  # the driver loaded after Illuminate started
        self.assertEqual(reader.read(1001), {})
        self.assertEqual(list(reader.read(1000 + gpusensors.SEARCH_AGAIN_S)), [ADDRESS])

    def test_a_card_whose_files_moved_is_found_again_at_the_next_read(self):
        amd_card(self.sys)
        reader = gpusensors.Reader(self.sys.root)
        reader.read(1000)
        folder = os.path.join(self.sys.root, f'bus/pci/devices/{ADDRESS}/hwmon')
        os.rename(folder + '/hwmon0', folder + '/hwmon5')  # the driver was loaded again
        self.assertNotIn('power', reader.read(1001)[ADDRESS])
        self.assertEqual(reader.read(1002)[ADDRESS]['power'], 250)

    def test_a_value_that_fails_once_comes_back_at_the_next_read(self):
        amd_card(self.sys, busy='n/a')
        reader = gpusensors.Reader(self.sys.root)
        self.assertNotIn('busy', reader.read(1000)[ADDRESS])
        self.sys.write(f'bus/pci/devices/{ADDRESS}/gpu_busy_percent', 5)
        self.assertEqual(reader.read(1001)[ADDRESS]['busy'], 5)


class OtherVendorTests(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)

    def test_intel_card_gets_watts_from_the_energy_counter_and_its_temperatures(self):
        address = '0000:41:00.0'
        self.sys.pci_device(address, 'xe')
        for name, value in {'temp1_input': 55000, 'temp1_label': 'pkg', 'temp2_input': 60000, 'temp2_label': 'vram',
                            'fan1_input': 900}.items():
            self.sys.write(f'bus/pci/devices/{address}/hwmon/hwmon3/{name}', value)
        self.sys.hwmon(3, 'xe', device=f'bus/pci/devices/{address}', energy1_input=1_000_000)
        reader = gpusensors.Reader(self.sys.root)
        self.assertNotIn('power', reader.read(100)[address])  # the first read has no earlier counter
        self.sys.write('class/hwmon/hwmon3/energy1_input', 31_000_000)
        self.assertEqual(reader.read(110)[address], {'edge': 55, 'tmem': 60, 'fan': 900, 'power': 3.0})
        self.sys.write('class/hwmon/hwmon3/energy1_input', 5)  # the counter wrapped
        self.assertNotIn('power', reader.read(120)[address])

    def test_intel_without_hwmon_has_no_sensors(self):
        self.sys.pci_device('0000:00:02.0', 'i915')
        self.assertEqual(gpusensors.Reader(self.sys.root).read(1), {})

    def test_nvidia_smi_values(self):
        line = '00000000:03:00.0, 250.5, 61, [N/A], 1800, 9501, 35, 97, 12, 20480\nbad\n, 1, 2\n'
        self.assertEqual(gpusensors.parse_nvidia_smi(line), {'0000:03:00.0': {
            'power': 250.5, 'edge': 61, 'sclk': 1800, 'mclk': 9501, 'fanpct': 35, 'busy': 97, 'membusy': 12,
            'vram': 20480}})

    def test_nvidia_reader_runs_nvidia_smi_only_with_the_driver_and_reports_failures(self):
        reader = gpusensors.Reader(self.sys.root)
        with patch.object(gpusensors.subprocess, 'run') as run:
            self.assertEqual(reader.read(1), {})
            run.assert_not_called()
        self.sys.pci_device('0000:03:00.0', 'nvidia')
        ok = type('R', (), {'stdout': '00000000:03:00.0, 100, 50, 1, 1, 1, 1, 1, 1, 1\n'})()
        with patch.object(gpusensors.subprocess, 'run', return_value=ok):
            self.assertEqual(reader.read(2)['0000:03:00.0']['power'], 100)
            self.assertIsNone(reader.error)
        with patch.object(gpusensors.subprocess, 'run', side_effect=FileNotFoundError('nvidia-smi')):
            self.assertEqual(reader.read(3), {})
            self.assertIn('NVIDIA GPU sensors unavailable', reader.error)


class ColumnTests(unittest.TestCase):
    def test_round_trip(self):
        name = sensors.column('power', ADDRESS)
        self.assertEqual(name, 'power_0000_2f_00_0')
        self.assertEqual(sensors.parse_column(name), ('power', ADDRESS))

    def test_other_names_are_not_sensor_columns(self):
        for name in ('power0', 'power_0', 'decode', 'power_0000_2f_00_9'):
            self.assertIsNone(sensors.parse_column(name))


class SamplerTests(DbTest):
    def setUp(self):
        super().setUp()
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)
        amd_card(self.sys)
        amd_card(self.sys, '0000:32:00.0', n=1, busy=80)

    def sampler(self):
        sampler = sensors.Sampler(self.sys.root)
        self.addCleanup(sampler.db.close)
        return sampler

    def test_seconds_are_written_together_and_none_is_lost(self):
        sampler = self.sampler()
        with patch.object(sensors.tiers, 'write', wraps=tiers.write) as write:
            for i in range(tiers.WRITE_S * 2 + 1):
                sampler.sample(1000.02 + i)
        self.assertEqual(write.call_count, 3)  # the first second at once, then every WRITE_S
        self.assertEqual([ts for ts, _ in self.rows()], list(range(1000, 1001 + 2 * tiers.WRITE_S)))

    def test_a_save_writes_the_complete_seconds(self):
        sampler = self.sampler()
        sampler.held.save()  # nothing held yet
        for i in range(3):
            sampler.sample(1000.02 + i)
        thread = threading.Thread(target=sampler.held.save)
        thread.start()
        thread.join(5)
        self.assertEqual([ts for ts, _ in self.rows()], [1000, 1001])

    def test_only_so_many_seconds_are_held(self):
        sampler = self.sampler()
        with patch.object(sensors, 'HELD_MAX', 3):
            for i in range(10):
                sampler.sample(1000.02 + i)
        self.assertEqual([math.floor(t) for t, _ in sampler.held.readings], [1007, 1008, 1009])

    def test_a_failed_write_is_tried_again_with_the_next_second(self):
        sampler = self.sampler()
        with patch.object(sensors.tiers, 'write', side_effect=sqlite3.OperationalError('database is locked')), \
                self.assertRaises(sqlite3.OperationalError):
            sampler.sample(1000.02)
        sampler.sample(1001.02)
        self.assertEqual([ts for ts, _ in self.rows()], [1000, 1001])

    def test_held_seconds_are_written_after_the_cards_are_gone(self):
        sampler = self.sampler()
        sampler.sample(1000.02)
        sampler.sample(1001.02)
        with patch.object(sampler.reader, 'read', return_value={}):
            self.assertEqual(sampler.sample(1060.02), 0)
        self.assertEqual([ts for ts, _ in self.rows()], [1000, 1001])

    def test_a_clock_set_back_does_not_stop_the_writes(self):
        sampler = self.sampler()
        sampler.sample(5000.02)
        sampler.sample(1000.02)
        self.assertEqual([ts for ts, _ in self.rows()], [1000, 5000])

    def rows(self, table='engine_1s_gpu', *names):
        return self.sql(f'SELECT ts, n{"".join(", " + x for x in names)} FROM {table} ORDER BY ts')

    def test_each_second_is_stored_once_in_every_tier(self):
        sampler = self.sampler()
        self.assertEqual(sampler.sample(1000.02), 22)
        sampler.sample(1001.02)
        sampler.sample(1005.02)
        sampler.held.finish()
        self.assertEqual(self.rows('engine_1s_gpu', 'power_0000_2f_00_0', 'busy_0000_32_00_0'),
                         [(1000, 1, 250.0, 80.0), (1001, 1, 250.0, 80.0), (1005, 1, 250.0, 80.0)])
        self.assertEqual(self.rows('engine_5s_gpu', 'power_0000_2f_00_0'), [(1000, 2, 250.0), (1005, 1, 250.0)])
        self.assertEqual(self.rows('engine_1m_gpu', 'power_0000_2f_00_0'), [(960, 3, 250.0)])

    def test_nothing_is_stored_without_amd_cards(self):
        empty = FakeSys()
        self.addCleanup(empty.cleanup)
        self.assertEqual(sensors.Sampler(empty.root).sample(1000.02), 0)
        self.assertEqual(self.rows(), [])

    def test_does_not_touch_the_engine_tables(self):
        self.sampler().sample(1000.02)
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1s'), [(0,)])
        self.assertEqual(self.sql('SELECT count(*) FROM models'), [(0,)])

    def test_old_rows_are_pruned_by_tier(self):
        sampler = self.sampler()
        old = 1000.02
        sampler.sample(old)
        now = old + 31 * 86400
        sampler.sample(now)
        self.assertEqual([r[0] for r in self.rows()], [int(now)])
        self.assertEqual(len(self.rows('engine_5s_gpu')), 2)  # kept 90 days
        # Within 10 minutes of the last prune nothing is deleted again.
        sampler.sample(now + 60)
        self.assertEqual(len(self.rows()), 2)

    def test_loop_records_errors_and_keeps_running(self):
        sampler = self.sampler()
        with patch.object(sensors.time, 'sleep', side_effect=Stop):
            with self.assertRaises(Stop):
                sensors.collect_forever(sampler)
        self.assertIsNone(state.status['sensors_error'])
        self.assertEqual(state.held, {(None, 'sensors'): sampler.held})
        for error, text in ((OSError('gone'), 'gone'), (KeyError('x'), 'KeyError')):
            with patch.object(sampler, 'sample', side_effect=error), \
                    patch.object(sensors.time, 'sleep', side_effect=Stop), self.assertLogs(sensors.log):
                with self.assertRaises(Stop):
                    sensors.collect_forever(sampler)
            self.assertIn(text, state.status['sensors_error'])

    def test_suffix_is_the_documented_one(self):
        self.assertEqual(db.SENSOR_SUFFIX, '_gpu')
