import json
import os
import subprocess
import time
import unittest
from unittest.mock import patch

from illuminate.hardware import activity, bmc, gpupower, gpus, hwmon, normalize_pci, powercap
from tests.helpers import FakeSys


class Result:
    def __init__(self, stdout='', stderr='', returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class SysTest(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)


class PciTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_pci('0000:2F:00.0'), '0000:2f:00.0')
        self.assertEqual(normalize_pci('00000000:03:00.0'), '0000:03:00.0')
        self.assertIsNone(normalize_pci('card0'))
        self.assertIsNone(normalize_pci(None))


class GpuDiscoveryTests(SysTest):
    def run_tools(self, lspci='Vendor:\tAMD\nDevice:\tNavi 48\nSVendor:\tASRock\nSDevice:\tCreator\n', rocm=None):
        def run(args, **kwargs):
            if args[0] == 'lspci':
                if lspci is None:
                    raise FileNotFoundError('lspci')
                return Result(lspci)
            if rocm is None:
                raise subprocess.CalledProcessError(1, args)
            return Result(json.dumps(rocm))
        return patch.object(gpus.subprocess, 'run', side_effect=run)

    def test_only_compute_drivers_count_so_bmc_vga_is_ignored(self):
        self.sys.pci_device('0000:03:00.0', 'amdgpu', vendor='0x1002', device='0x7551')
        self.sys.write('bus/pci/devices/0000:03:00.0/drm/card1/dev', '')
        self.sys.pci_device('0000:c2:00.0', 'ast', vendor='0x1a03')
        self.sys.pci_device('0000:03:00.1', 'snd_hda_intel')
        os.makedirs(os.path.join(self.sys.root, 'bus/pci/devices/0000:04:00.0'))  # no driver bound
        with self.run_tools():
            cards = gpus.discover(self.sys.root)
        self.assertEqual([c['pci_address'] for c in cards], ['0000:03:00.0'])
        card = cards[0]
        self.assertEqual((card['card'], card['vendor'], card['board'], card['name']), ('card1', '0x1002', 'Creator', 'ASRock Creator'))
        self.assertEqual(card['name_source'], 'PCI database')
        self.assertIsNone(card['product_name'])

    def test_intel_discrete_gpus_count_but_integrated_ones_do_not(self):
        self.sys.pci_device('0000:00:02.0', 'i915', vendor='0x8086', device='0x4680')  # iGPU: no hwmon
        self.sys.pci_device('0000:03:00.0', 'i915', vendor='0x8086', device='0x56a0')
        self.sys.write('bus/pci/devices/0000:03:00.0/hwmon/hwmon4/name', 'i915')
        self.sys.pci_device('0000:04:00.0', 'xe', vendor='0x8086', device='0xe20b')
        self.sys.write('bus/pci/devices/0000:04:00.0/hwmon/hwmon5/name', 'xe')
        self.sys.pci_device('0000:05:00.0', 'nvidia', vendor='0x10de', device='0x2684')
        with self.run_tools(lspci=None):
            cards = gpus.discover(self.sys.root)
        self.assertEqual([(c['pci_address'], c['driver']) for c in cards],
                         [('0000:03:00.0', 'i915'), ('0000:04:00.0', 'xe'), ('0000:05:00.0', 'nvidia')])

    def test_rocm_series_wins_and_hex_model_is_skipped(self):
        self.sys.pci_device('0000:03:00.0', 'amdgpu')
        rocm = {'card0': {'PCI Bus': '0000:03:00.0', 'Card Model': '0x7551', 'Card Series': 'AMD Radeon AI PRO R9700'},
                'system': 'not a card', 'card9': {'PCI Bus': 'n/a'}}
        with self.run_tools(lspci=None, rocm=rocm):
            card = gpus.discover(self.sys.root)[0]
        self.assertEqual(card['name'], 'AMD Radeon AI PRO R9700')
        self.assertEqual((card['rocm_index'], card['name_source']), ('card0', 'sysfs identifiers'))

    def test_display_name_fallbacks(self):
        self.assertEqual(gpus.display_name({'rocm_model': 'ASRock Creator', 'rocm_series': '0x7551'}), 'ASRock Creator')
        self.assertEqual(gpus.display_name({'gpu': 'Navi 48', 'board': ' '}), 'Navi 48')
        self.assertEqual(gpus.display_name({'pci_address': '0000:03:00.0'}), '0000:03:00.0')
        self.assertEqual(gpus.display_name({}), 'GPU')

    def test_names_combine_board_brand_and_marketing_name(self):
        live = {'manufacturer': 'ASUSTeK Computer Inc.', 'board': 'Device 0626', 'gpu': 'Navi 48 [Radeon AI PRO R9700]',
                'subsystem_vendor': '0x1043'}
        self.assertEqual(gpus.display_name(live), 'ASUS Radeon AI PRO R9700')
        self.assertEqual(gpus.display_name({**live, 'manufacturer': 'ASRock Incorporation'}), 'ASRock Radeon AI PRO R9700')
        # Without lspci the subsystem vendor ID names the brand; ROCm's series carries the model.
        self.assertEqual(gpus.display_name({'subsystem_vendor': '0x1849', 'rocm_series': 'AMD Radeon AI PRO R9700'}),
                         'ASRock Radeon AI PRO R9700')
        self.assertEqual(gpus.display_name({'subsystem_vendor': '0x1002', 'rocm_series': 'AMD Radeon AI PRO R9700'}),
                         'AMD Radeon AI PRO R9700')
        self.assertEqual(gpus.display_name({'manufacturer': 'NVIDIA Corporation', 'gpu': 'AD102 [GeForce RTX 4090]',
                                            'board': 'Device 167c'}), 'NVIDIA GeForce RTX 4090')
        self.assertEqual(gpus.display_name({'manufacturer': 'Micro-Star International Co., Ltd. [MSI]',
                                            'gpu': 'GA102 [GeForce RTX 3090]'}), 'MSI GeForce RTX 3090')
        self.assertEqual(gpus.display_name({'manufacturer': 'Shiny Cards Ltd.', 'gpu': 'DG2 [Arc A770]'}), 'Shiny Arc A770')
        self.assertEqual(gpus.display_name({'subsystem_vendor': '0xffff', 'gpu': 'Navi 31 [Radeon RX 7900 XTX]'}),
                         'Radeon RX 7900 XTX')
        self.assertEqual(gpus.brand({'manufacturer': 'Inc.'}), None)

    def test_parse_lspci(self):
        out = 'Slot:\t0000:03:00.0\nVendor:\tAdvanced Micro Devices\nDevice:\tRadeon GPU\nSVendor:\tASUS\nSDevice:\tTURBO\n'
        self.assertEqual(gpus.parse_lspci(out), {'manufacturer': 'ASUS', 'board': 'TURBO', 'gpu': 'Radeon GPU'})

    def test_cache_reuses_recent_result(self):
        with patch.object(gpus, 'discover', return_value=[{'card': 'card0'}]) as discover, \
                patch.object(gpus, '_cache', (0.0, [])):
            self.assertEqual(gpus.cached(), [{'card': 'card0'}])
            self.assertEqual(gpus.cached(), [{'card': 'card0'}])
            self.assertEqual(discover.call_count, 1)
            gpus.cached(force=True)
            self.assertEqual(discover.call_count, 2)

    def test_without_a_card_discovery_runs_again_in_the_background(self):
        # Requests must not wait on lspci/rocm-smi once a result exists.
        started = []

        class InlineThread:
            def __init__(self, target, daemon):
                self.target = target

            def start(self):
                started.append(self)

        stale = (time.monotonic() - gpus.RETRY_S - 1, [])
        with patch.object(gpus, 'discover', return_value=[{'card': 'new'}]) as discover, \
                patch.object(gpus, '_cache', stale), patch.object(gpus.threading, 'Thread', InlineThread):
            self.assertEqual(gpus.cached(), [])
            self.assertEqual(gpus.cached(), [])
            self.assertEqual(len(started), 1)  # one refresh at a time
            self.assertEqual(discover.call_count, 0)
            started[0].target()
            self.assertEqual(gpus.cached(), [{'card': 'new'}])
            self.assertEqual(discover.call_count, 1)

    def test_found_cards_are_never_looked_up_again(self):
        old = (time.monotonic() - 100 * gpus.RETRY_S, [{'card': 'card0'}])
        with patch.object(gpus, '_cache', old), patch.object(gpus.threading, 'Thread') as thread:
            self.assertEqual(gpus.cached(), [{'card': 'card0'}])
        thread.assert_not_called()


class ResolveTests(unittest.TestCase):
    ids = {'vendor': '0x1002', 'device': '0x7551', 'subsystem_vendor': '0x1849', 'subsystem_device': '0x5300'}
    cards = [{'pci_address': '0000:03:00.0', 'name': 'R9700', 'board': 'Creator', **ids},
             {'pci_address': '0000:2f:00.0', 'name': 'R9700', 'board': 'Taichi', **ids}]

class HwmonTests(SysTest):
    def test_power_sensors_read_labels_devices_and_averages(self):
        self.sys.hwmon(0, 'amdgpu', device='devices/pci0000:00/0000:03:00.0', power1_label='PPT',
                       power1_average='237000000', power1_input='240000000')
        self.sys.hwmon(1, 'board', power1_input='125000000')
        self.sys.hwmon(2, 'broken', power1_input='garbage')
        sensors = hwmon.power_sensors(self.sys.root)
        self.assertEqual(len(sensors), 3)
        board = next(s for s in sensors if s['driver'] == 'board')
        self.assertEqual((board['watts'], board['label'], board['measurement']), (125, 'power1', 'input'))
        average = next(s for s in sensors if s['measurement'] == 'average')
        self.assertEqual(json.loads(average['id'])[1:], ['amdgpu', 'power1', 'PPT', 'average'])

    def test_one_reading_per_gpu_prefers_average(self):
        sensors = [{'driver': 'amdgpu', 'device': '/pci/0000:03:00.0', 'label': 'PPT', 'measurement': 'input', 'watts': 100},
                   {'driver': 'amdgpu', 'device': '/pci/0000:03:00.0', 'label': 'PPT', 'measurement': 'average', 'watts': 105},
                   {'driver': 'amdgpu', 'device': '/gpu/b', 'label': 'PPT', 'measurement': 'average', 'watts': 200},
                   {'driver': 'amdgpu', 'device': '/gpu/c', 'label': 'PPT', 'measurement': 'input', 'watts': -1},
                   {'driver': 'amdgpu', 'device': '/gpu/c', 'label': 'vddgfx', 'measurement': 'input', 'watts': 5},
                   {'driver': 'cpu', 'device': '/cpu', 'label': 'PPT', 'measurement': 'average', 'watts': 300}]
        result = hwmon.gpu_power_readings(sensors + [sensors[0]])
        self.assertEqual([(r['device'], r['watts']) for r in result], [('/gpu/b', 200), ('0000:03:00.0', 105)])


class GpuPowerTests(SysTest):
    def test_intel_energy_counters(self):
        self.sys.hwmon(0, 'i915', device='devices/pci0000:00/0000:03:00.0', energy1_input='5000000')
        self.sys.hwmon(1, 'xe', device='devices/pci0000:00/0000:04:00.0', energy1_input='garbage')
        self.sys.hwmon(2, 'xe', device='devices/platform/thing', energy1_input='7')
        self.sys.hwmon(3, 'amdgpu', device='devices/pci0000:00/0000:05:00.0', energy1_input='9')
        self.assertEqual(gpupower.intel_energy(self.sys.root), {'0000:03:00.0': 5000000})

    def test_parse_nvidia_smi(self):
        out = '00000000:01:00.0, 312.45\n00000000:02:00.0, [N/A]\nbogus, 5\n00000000:03:00.0, -1\n\n'
        self.assertEqual(gpupower.parse_nvidia_smi(out),
                         [{'device': '0000:01:00.0', 'watts': 312.45, 'measurement': 'nvidia-smi'}])

    def test_nvidia_runs_only_with_the_driver_loaded(self):
        with patch.object(gpupower.subprocess, 'run') as run:
            self.assertEqual(gpupower.nvidia_power(self.sys.root), ([], None))
            run.assert_not_called()
        self.sys.pci_device('0000:01:00.0', 'nvidia')
        with patch.object(gpupower.subprocess, 'run', return_value=Result('00000000:01:00.0, 100\n')) as run:
            readings, error = gpupower.nvidia_power(self.sys.root)
        self.assertEqual(run.call_args.args[0], gpupower.NVIDIA_QUERY)
        self.assertEqual((readings[0]['watts'], error), (100, None))
        with patch.object(gpupower.subprocess, 'run', side_effect=subprocess.TimeoutExpired('nvidia-smi', 3)):
            readings, error = gpupower.nvidia_power(self.sys.root)
        self.assertEqual(readings, [])
        self.assertIn('NVIDIA GPU power unavailable', error)

    def test_reader_merges_vendors_and_turns_intel_energy_into_watts(self):
        self.sys.hwmon(0, 'i915', device='devices/pci0000:00/0000:03:00.0', energy1_input='1000000')
        self.sys.pci_device('0000:01:00.0', 'nvidia')
        amd = [{'driver': 'amdgpu', 'device': '/pci/0000:02:00.0', 'label': 'PPT', 'measurement': 'average', 'watts': 50}]
        reader = gpupower.GpuPower(self.sys.root)
        smi = Result('00000000:01:00.0, 100\n')
        with patch.object(gpupower.subprocess, 'run', return_value=smi):
            first, errors = reader.read(100, amd)
            self.assertEqual([r['device'] for r in first], ['0000:01:00.0', '0000:02:00.0'])  # Intel needs two reads
            self.assertEqual(errors, [])
            self.sys.write('class/hwmon/hwmon0/energy1_input', '201000000')
            second, _ = reader.read(105, amd)
            self.assertEqual([(r['device'], r['watts']) for r in second],
                             [('0000:01:00.0', 100), ('0000:02:00.0', 50), ('0000:03:00.0', 40)])
            self.sys.write('class/hwmon/hwmon0/energy1_input', '5')  # counter reset: skip one reading
            self.assertEqual(len(reader.read(110, amd)[0]), 2)
        with patch.object(gpupower.subprocess, 'run', side_effect=OSError('no nvidia-smi')):
            self.assertIn('no nvidia-smi', reader.read(115, amd)[1][0])


class PowercapTests(SysTest):
    def test_reads_package_and_core_domains_once(self):
        self.sys.rapl('intel-rapl:0', 'package-0', 28333618369)
        self.sys.rapl('intel-rapl:0:0', 'core', 34267468576)
        self.sys.rapl('intel-rapl:0:1', 'uncore', 1)
        self.sys.rapl('intel-rapl:1', 'package-1', 'bad')
        self.sys.link('class/powercap/amd-rapl:0', 'class/powercap/intel-rapl:0')
        rows, errors = powercap.read_powercap(self.sys.root)
        self.assertEqual(sorted(r['name'] for r in rows), ['core', 'package-0'])
        self.assertEqual(len(errors), 1)

    def test_permission_error_is_reported(self):
        self.sys.rapl('intel-rapl:0', 'package-0', 1)
        with patch.object(powercap, 'read_text', side_effect=[ 'package-0', PermissionError('Permission denied')]):
            rows, errors = powercap.read_powercap(self.sys.root)
        self.assertEqual(rows, [])
        self.assertIn('Permission denied', errors[0])

    def test_watts_from_counter_deltas(self):
        self.assertAlmostEqual(powercap.energy_power_watts(10_000_000, 20_000_000, 65_000_000, 2), 5)
        self.assertIsNone(powercap.energy_power_watts(64_000_000, 4_000_000, 65_000_000, 2))
        self.assertIsNone(powercap.energy_power_watts(1, 2, 100, 0))
        self.assertIsNone(powercap.energy_power_watts(1, 2, 100, 31))
        self.assertIsNone(powercap.energy_power_watts(101, 2, 100, 2))
        self.assertIsNone(powercap.energy_power_watts(None, 2, 100, 2))

    def test_tracker_and_socket_sum(self):
        t = powercap.Tracker()
        a = [{'name': 'package-0', 'path': '/a', 'energy_uj': 0, 'max_uj': 10**9},
             {'name': 'package-1', 'path': '/b', 'energy_uj': 0, 'max_uj': 10**9}]
        first = t.update(a, 100)
        self.assertIsNone(powercap.cpu_package_watts(first))
        second = t.update([{**a[0], 'energy_uj': 500_000_000}, {**a[1], 'energy_uj': 250_000_000}], 105)
        self.assertEqual(powercap.cpu_package_watts(second), 150)
        self.assertIsNone(powercap.cpu_package_watts([{'name': 'core', 'watts': 5}]))


class BmcTests(unittest.TestCase):
    def test_parse_keeps_units_and_unavailable(self):
        text = 'X570 Temp | 32.000 | degrees C | ok | na\nPSU1 PIN | na | Watts | na | na\nbad line\n | 1 | x | ok\n'
        data = bmc.parse_sensors(text)
        self.assertEqual(data['X570 Temp'], {'value': 32.0, 'unit': 'degrees C', 'status': 'ok'})
        self.assertIsNone(data['PSU1 PIN']['value'])
        self.assertEqual(len(data), 2)

    def test_read_errors(self):
        with patch.object(bmc.subprocess, 'run', return_value=Result(stderr='Permission denied', returncode=1)):
            with self.assertRaisesRegex(ValueError, 'Permission denied'):
                bmc.read_sensors()
        with patch.object(bmc.subprocess, 'run', return_value=Result(stdout='')):
            with self.assertRaisesRegex(ValueError, 'no sensors'):
                bmc.read_sensors()


class ActivityTests(SysTest):
    def test_memory_occupancy(self):
        self.assertEqual(activity.memory_occupancy('MemTotal: 1000 kB\nMemAvailable: 250 kB\n'), .75)
        self.assertEqual(activity.memory_occupancy('MemTotal: 1000 kB\nMemAvailable: 1000 kB\n'), 0.0)
        self.assertIsNone(activity.memory_occupancy('invalid'))
        self.assertIsNone(activity.memory_occupancy('MemTotal: 0 kB\nMemAvailable: 0 kB\n'))
        self.assertIsNone(activity.memory_occupancy('MemTotal: x kB\n'))

    def test_counter_deltas_and_fan_pwm(self):
        meminfo = self.sys.write('meminfo', 'MemTotal: 1000 kB\nMemAvailable: 250 kB\n')
        disk = self.sys.write('block/nvme0n1/stat', '0 0 0 0 0 0 0 0 0 1000 0')
        self.sys.write('block/nvme1n1/stat', 'short')
        net = 'class/net/eth0'
        self.sys.link(net + '/device/driver', 'drivers/ixgbe')
        self.sys.write(net + '/speed', '10000')
        rx = self.sys.write(net + '/statistics/rx_bytes', '1000')
        self.sys.write(net + '/statistics/tx_bytes', '1000')
        self.sys.link('class/net/wlan0/device/driver', 'drivers/iwlwifi')
        self.sys.link('class/net/eth1/device/driver', 'drivers/i40e')
        self.sys.hwmon(0, 'nct6775', pwm1='128', pwm1_enable='1', pwm2='999')
        self.sys.hwmon(1, 'amdgpu', pwm1='255')
        self.sys.hwmon(2, 'gone', pwm1='x')
        first, counters = activity.component_activity({}, 100, self.sys.root, meminfo)
        self.assertAlmostEqual(first['ram'], .75)
        self.assertNotIn('nvme', first)
        self.sys.write('block/nvme0n1/stat', '0 0 0 0 0 0 0 0 0 3500 0')
        with open(rx, 'w') as f:
            f.write('625001000')
        values, _ = activity.component_activity(counters, 105, self.sys.root, meminfo)
        self.assertAlmostEqual(values['nvme'], .5)
        self.assertAlmostEqual(values['network'], .1)
        self.assertAlmostEqual(values['fans'], 128 / 255)
        self.assertTrue(disk)
        none, _ = activity.component_activity({}, 1, self.sys.root + '/missing', '/missing')
        self.assertEqual(none, {})


if __name__ == '__main__':
    unittest.main()
