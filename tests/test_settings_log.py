import json
import os
import time
import unittest
from unittest.mock import patch

from illuminate import db, settings_log, state
from illuminate.adapters.radiance import collector as engine
from illuminate.hardware import tuning
from tests.helpers import DbTest, FakeSys, Stop
from tests.test_radiance_collector import Reply, cfg
from illuminate.adapters.radiance import host_settings
from illuminate.host import redact

KEY = b'k' * 32

# Copied from the R9700 at 0000:2f:00.0 on the server (2026-12-19). OD_VDDGFX_OFFSET follows OD_RANGE.
OD_RDNA4 = '''OD_SCLK_OFFSET:
0Mhz
OD_MCLK:
0: 97Mhz
1: 1259MHz
OD_RANGE:
SCLK_OFFSET:    -500Mhz       1000Mhz
MCLK:      97Mhz       1500Mhz
VDDGFX_OFFSET:    -200mv          0mv
OD_VDDGFX_OFFSET:
-40mV
'''

# Column layout of other kernels and GPU generations (not seen on the server).
PROFILES_NEW = '''                              BOOTUP_DEFAULT  3D_FULL_SCREEN  POWER_SAVING    VIDEO           VR              COMPUTE*        CUSTOM
FPS                           0               1               1               0               0               0               0
'''
# Start of the R9700's pp_power_profile_mode on the server (2026-12-19).
PROFILES_OLD = '''PROFILE_INDEX(NAME) CLOCK_TYPE(NAME) FPS MinActiveFreqType MinActiveFreq BoosterFreqType BoosterFreq PD_Data_limit_c PD_Data_error_coeff PD_Data_error_rate_coeff
 0 BOOTUP_DEFAULT*:
                    0(       GFXCLK)       0       1       0       4     800 4587520  -65536       0
                    1(         FCLK)       0       3       0       1       0 5898240   -6553   -6553
 1 3D_FULL_SCREEN :
                    0(       GFXCLK)       0       1       0       1       0 5570560    -655   -6553
 5        COMPUTE :
                    0(       GFXCLK)       0       4     600       1       0 4587520  -16384       0
'''


class RecordTests(DbTest):
    def rows(self):
        return self.sql('SELECT ts, source, key, value FROM settings_log ORDER BY ts, key')

    def test_stores_first_values_then_only_changes(self):
        settings_log.record_values(100, 'gpu', {'gpu.2f:00.power_cap_w': 300, 'gpu.2f:00.perf_level': 'auto'})
        settings_log.record_values(130, 'gpu', {'gpu.2f:00.power_cap_w': 300, 'gpu.2f:00.perf_level': 'auto'})
        settings_log.record_values(160, 'gpu', {'gpu.2f:00.power_cap_w': 250, 'gpu.2f:00.perf_level': 'auto'})
        self.assertEqual(self.rows(), [(100, 'gpu', 'gpu.2f:00.perf_level', '"auto"'),
                                       (100, 'gpu', 'gpu.2f:00.power_cap_w', '300'),
                                       (160, 'gpu', 'gpu.2f:00.power_cap_w', '250')])

    def test_a_key_that_disappears_is_logged_as_null_and_can_return(self):
        settings_log.record_values(1, 'models', {'engine.models.a.state': 'resident', 'engine.models.b.state': 'resident'})
        settings_log.record_values(2, 'models', {'engine.models.a.state': 'resident'})
        settings_log.record_values(3, 'models', {'engine.models.a.state': 'resident'})
        settings_log.record_values(4, 'models', {'engine.models.a.state': 'resident', 'engine.models.b.state': 'resident'})
        self.assertEqual([r for r in self.rows() if r[2] == 'engine.models.b.state'],
                         [(1, 'models', 'engine.models.b.state', '"resident"'),
                          (2, 'models', 'engine.models.b.state', None),
                          (4, 'models', 'engine.models.b.state', '"resident"')])

    def test_sources_do_not_null_each_other_and_empty_readings_change_nothing(self):
        settings_log.record_values(1, 'engine', {'engine.version': '2.8.0'})
        settings_log.record_values(2, 'build', {'engine.container': 'abc'})
        settings_log.record_values(3, 'engine', {})
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(settings_log.current(), {'engine.version': '2.8.0', 'engine.container': 'abc'})

    def test_history_gives_values_in_effect_at_start_and_changes_in_the_window(self):
        settings_log.record_values(10, 'cpu', {'cpu.governor': 'powersave'})
        settings_log.record_values(20, 'cpu', {'cpu.governor': 'performance'})
        settings_log.record_values(30, 'cpu', {'cpu.governor': 'schedutil'})
        settings_log.record_values(40, 'cpu', {'cpu.governor': 'powersave'})
        with db.connect() as c:
            result = settings_log.history(c, 25, 35, limit=10, offset=0)
            self.assertEqual(result['in_effect'], [{'ts': 20, 'source': 'cpu', 'key': 'cpu.governor', 'value': 'performance'}])
            self.assertEqual(result['rows'], [{'ts': 30, 'source': 'cpu', 'key': 'cpu.governor', 'value': 'schedutil'}])
            self.assertIsNone(result['next_offset'])
            first = settings_log.history(c, 0, 50, limit=1, offset=0)
            self.assertEqual((len(first['rows']), first['next_offset']), (1, 1))

    def test_hidden_keys_are_left_out_of_rows_and_in_effect_values(self):
        settings_log.record_values(10, 'cpu', {'cpu.governor': 'powersave', 'cpu.c2_disabled': '0/24'})
        settings_log.record_values(30, 'cpu', {'cpu.governor': 'schedutil', 'cpu.c2_disabled': '24/24'})
        with db.connect() as c:
            result = settings_log.history(c, 20, 40, limit=10, offset=0, hidden=['cpu.c2_disabled'])
            self.assertEqual([r['key'] for r in result['rows']], ['cpu.governor'])
            self.assertEqual([r['key'] for r in result['in_effect']], ['cpu.governor'])
            self.assertEqual(len(settings_log.history(c, 20, 40, limit=10, offset=0)['rows']), 2)


class SpanTests(DbTest):
    """Time spans in which a setting had one value, for the settings filters and the comparison table."""

    def setUp(self):
        super().setUp()
        settings_log.record_values(10, 'cpu', {'cpu.governor': 'powersave', 'cpu.boost': 1})
        settings_log.record_values(20, 'cpu', {'cpu.governor': 'performance', 'cpu.boost': 1})
        settings_log.record_values(30, 'cpu', {'cpu.governor': 'powersave'})  # boost stops: NULL
        settings_log.record_values(40, 'cpu', {'cpu.governor': 'schedutil'})

    def test_spans_run_from_a_change_to_the_next_change_of_the_key(self):
        inf = float('inf')
        with db.connect() as c:
            self.assertEqual(settings_log.spans(c, 'cpu.governor', '"powersave"', 0, 100), [(10, 20), (30, 40)])
            self.assertEqual(settings_log.spans(c, 'cpu.governor', '"schedutil"', 0, 100), [(40, inf)])
            # Only spans that reach into the range; the value in effect at the start counts.
            self.assertEqual(settings_log.spans(c, 'cpu.governor', '"powersave"', 25, 100), [(30, 40)])
            self.assertEqual(settings_log.spans(c, 'cpu.governor', '"performance"', 25, 100), [(20, 30)])
            self.assertEqual(settings_log.spans(c, 'cpu.governor', '"performance"', 31, 100), [])
            # None selects the time when the source stopped reporting the key.
            self.assertEqual(settings_log.spans(c, 'cpu.boost', None, 0, 100), [(30, inf)])
            self.assertEqual(settings_log.spans(c, 'cpu.nothing', '1', 0, 100), [])

    def test_values_in_range_and_filter_options(self):
        with db.connect() as c:
            self.assertEqual(settings_log.values_in(c, 'cpu.governor', 25, 35), ['"performance"', '"powersave"'])
            self.assertEqual(settings_log.values_in(c, 'cpu.boost', 0, 100), ['1', None])
            self.assertEqual(settings_log.values_in(c, 'cpu.governor', 0, 5), [])
            self.assertEqual(settings_log.options(c), {'cpu.boost': ['1'],
                                                       'cpu.governor': ['"performance"', '"powersave"', '"schedutil"']})


class FileTests(DbTest):
    def keep(self, ts, path, text):
        with db.connect() as c:
            settings_log.record_file(c, ts, path, text)

    def test_keeps_a_version_only_when_the_text_changes(self):
        self.keep(10, '/c.yaml', 'a: 1\nb: 2\n')
        self.keep(40, '/c.yaml', 'a: 1\nb: 2\n')
        self.keep(70, '/c.yaml', 'a: 1\nb: 3\n')
        self.keep(70, '/t.jinja', '{{ x }}')
        with db.connect() as c:
            self.assertEqual([(v['path'], v['ts']) for v in settings_log.file_versions(c)],
                             [('/c.yaml', 70), ('/t.jinja', 70), ('/c.yaml', 10)])
            diff = settings_log.file_diff(c, '/c.yaml', None, 70)
            self.assertEqual((diff['before'], diff['after']), (10, 70))
            self.assertEqual(diff['lines'], ['@@ -1,2 +1,2 @@', ' a: 1', '-b: 2', '+b: 3'])
            first = settings_log.file_diff(c, '/c.yaml', None, 10)
            self.assertEqual((first['before'], first['lines'][1:]), (None, ['+a: 1', '+b: 2']))
            self.assertEqual(settings_log.file_diff(c, '/c.yaml', 70, 10)['lines'][1:], [' a: 1', '-b: 3', '+b: 2'])
            with self.assertRaises(ValueError):
                settings_log.file_diff(c, '/c.yaml', None, 11)
        with patch.object(settings_log, 'MAX_DIFF_LINES', 3):  # difflib can take seconds on huge files
            with db.connect() as c:
                big = settings_log.file_diff(c, '/c.yaml', None, 70)
        self.assertEqual((big['lines'], big['note']), ([], 'Too large to compare: 4 lines.'))


class GpuTuningTests(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)

    def amd_card(self, address, **files):
        base = self.sys.pci_device(address, 'amdgpu')
        rel = os.path.relpath(base, self.sys.root)
        for name, value in files.items():
            self.sys.write(f'{rel}/{name}', value)
        return rel

    def test_reads_power_cap_profile_level_and_overdrive(self):
        rel = self.amd_card('0000:2f:00.0', power_dpm_force_performance_level='auto\n',
                            pp_power_profile_mode=PROFILES_NEW, pp_od_clk_voltage=OD_RDNA4)
        self.sys.write(f'{rel}/hwmon/hwmon3/power1_cap', '300000000')
        self.sys.write(f'{rel}/hwmon/hwmon3/power1_cap_default', '300500000')
        self.amd_card('0000:32:00.0', pp_power_profile_mode=PROFILES_OLD)
        self.sys.pci_device('0000:c2:00.0', 'ast')
        values, errors = tuning.gpu_settings(self.sys.root)
        self.assertEqual(errors, [])
        self.assertEqual(values, {
            'gpu.2f:00.power_cap_w': 300, 'gpu.2f:00.power_cap_default_w': 300.5,
            'gpu.2f:00.perf_level': 'auto', 'gpu.2f:00.power_profile': 'COMPUTE',
            'gpu.2f:00.od.sclk_offset': '0Mhz', 'gpu.2f:00.od.mclk.0': '97Mhz', 'gpu.2f:00.od.mclk.1': '1259MHz',
            'gpu.2f:00.od.vddgfx_offset': '-40mV',
            'gpu.32:00.power_profile': 'BOOTUP_DEFAULT'})

    def test_other_pci_domains_keep_their_domain_and_permission_errors_are_reported(self):
        rel = self.amd_card('0001:03:00.0', pp_od_clk_voltage='')
        self.sys.write(f'{rel}/hwmon/hwmon1/power1_cap', 'junk')
        real_open = open

        def guarded(path, *args, **kwargs):
            if str(path).endswith('pp_od_clk_voltage'):
                raise PermissionError(13, 'Permission denied', path)
            return real_open(path, *args, **kwargs)
        with patch('builtins.open', guarded):
            values, errors = tuning.gpu_settings(self.sys.root)
        self.assertEqual(values, {})
        self.assertEqual(len(errors), 1)
        self.assertIn('Permission denied', errors[0])
        self.assertIn('0001:03:00', errors[0])

    def test_parsers(self):
        self.assertEqual(tuning.parse_profiles('no marker here'), None)
        self.assertEqual(tuning.parse_profiles('COMPUTE* VIDEO VR*'), 'COMPUTE+VR')
        self.assertEqual(tuning.parse_overdrive('stray line\n\nOD_FAN_CURVE:\n0: 25C 30%\nOD_ACOUSTIC_LIMIT:\n2450\n2500\n'),
                         {'fan_curve.0': '25C 30%', 'acoustic_limit': '2450; 2500'})
        self.assertEqual((tuning.watts('12345678'), tuning.watts('junk'), tuning.watts(None)), (12.346, None, None))


class CpuTuningTests(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)

    def policy(self, n, **files):
        for name, value in files.items():
            self.sys.write(f'devices/system/cpu/cpufreq/policy{n}/{name}', value)

    def test_reads_rapl_limits_cpufreq_boost_pstate_and_c2(self):
        for part in ('intel-rapl:0', 'intel-rapl:1'):
            n = part[-1]
            self.sys.rapl(part, f'package-{n}', 1)
            self.sys.write(f'class/powercap/{part}/constraint_0_name', 'long_term')
            self.sys.write(f'class/powercap/{part}/constraint_0_power_limit_uw', '280000000')
            self.sys.write(f'class/powercap/{part}/constraint_1_name', 'short_term')
            self.sys.write(f'class/powercap/{part}/constraint_1_power_limit_uw', 'bad')
            self.sys.rapl(f'{part}:0', 'core', 1)
            self.sys.write(f'class/powercap/{part}:0/constraint_0_name', 'long_term')
            self.sys.write(f'class/powercap/{part}:0/constraint_0_power_limit_uw', '0')
        self.sys.write('class/powercap/intel-rapl:9/energy_uj', '1')  # no name: skipped
        for n in range(3):
            self.policy(n, scaling_governor='performance', scaling_driver='amd-pstate-epp',
                        energy_performance_preference='performance' if n else 'balance_power')
        self.sys.write('devices/system/cpu/cpufreq/boost', '1')
        self.sys.write('devices/system/cpu/amd_pstate/status', 'active')
        for n, disabled in enumerate((1, 1, 0)):
            self.sys.write(f'devices/system/cpu/cpu{n}/cpuidle/state2/disable', disabled)
        values = tuning.cpu_settings(self.sys.root)
        self.assertEqual(values, {
            'cpu.rapl.package-0.long_term_w': 280, 'cpu.rapl.package-0/core.long_term_w': 0,
            'cpu.rapl.package-1.long_term_w': 280, 'cpu.rapl.package-1/core.long_term_w': 0,
            'cpu.governor': 'performance', 'cpu.driver': 'amd-pstate-epp',
            'cpu.epp': 'balance_power: 1, performance: 2', 'cpu.boost': 1, 'cpu.pstate_status': 'active',
            'cpu.c2_disabled': '2/3'})

    def test_boost_falls_back_to_policies_then_intel_no_turbo(self):
        self.policy(0, boost='1')
        self.policy(1, boost='0')
        self.assertEqual(tuning.cpu_settings(self.sys.root), {'cpu.boost': '0: 1, 1: 1'})
        other = FakeSys()
        self.addCleanup(other.cleanup)
        other.write('devices/system/cpu/intel_pstate/no_turbo', '1')
        other.write('devices/system/cpu/intel_pstate/status', 'passive')
        self.assertEqual(tuning.cpu_settings(other.root), {'cpu.boost': 0, 'cpu.pstate_status': 'passive'})


class CollectorTests(DbTest):
    def models_reply(self, req, timeout):
        self.requests.append(req)
        return Reply(json.dumps({'data': [
            {'id': 'flashnext', 'root': '/models/flash.gguf', 'max_model_len': 180000, 'state': 'resident',
             'priority': 1, 'pinned': False}, {'id': 'no-extras'}, 'junk']}).encode())

    def setUp(self):
        super().setUp()
        self.requests = []

    def test_engine_models_reads_state_file_and_context_limit(self):
        with patch.object(settings_log.urllib.request, 'urlopen', self.models_reply):
            values = host_settings.engine_models(cfg(engine_url='http://e:1'))
        self.assertEqual(values, {'engine.models.flashnext.state': 'resident',
                                  'engine.models.flashnext.root': '/models/flash.gguf',
                                  'engine.models.flashnext.max_model_len': 180000})
        self.assertEqual(self.requests[0].full_url, 'http://e:1/v1/models')
        self.assertEqual(self.requests[0].get_header('Authorization'), 'Bearer secret')

    def collect(self, now, gpu=({}, []), cpu=None, build=None, config=({}, [], []), find=None, settings=None):
        def stub(value):
            return {'side_effect': value} if isinstance(value, Exception) else {'return_value': value}
        with patch.object(settings_log.urllib.request, 'urlopen', self.models_reply), \
                patch.object(settings_log.tuning, 'gpu_settings', **stub(gpu)), \
                patch.object(settings_log.tuning, 'cpu_settings', **stub(cpu or {})), \
                patch.object(host_settings, 'find_engine', **stub(find)), \
                patch.object(host_settings, 'build_values', **stub(build or {})), \
                patch.object(host_settings, 'engine_config', **stub(config)) as read_config:
            host_settings.collect_once(settings or cfg(), now)
        return read_config

    def test_collect_once_records_every_source_and_reports_errors(self):
        read_config = self.collect(50, gpu=OSError('sysfs gone'), cpu={'cpu.governor': 'performance'},
                                   build={'engine.container': 'abc'}, find=(7, ['radiance']),
                                   config=({'config.file': '/c.yaml'}, [('/c.yaml', 'a: 1')], ['template missing']),
                                   settings=cfg(engine_config_path='/c.yaml'))
        read_config.assert_called_once_with('/proc', (7, ['radiance']), '/c.yaml')
        self.assertEqual(settings_log.current(), {'engine.models.flashnext.state': 'resident',
                                                  'engine.models.flashnext.root': '/models/flash.gguf',
                                                  'engine.models.flashnext.max_model_len': 180000,
                                                  'cpu.governor': 'performance', 'engine.container': 'abc',
                                                  'config.file': '/c.yaml'})
        self.assertEqual(self.sql('SELECT path, ts, text FROM config_files'), [('/c.yaml', 50, 'a: 1')])
        self.assertEqual((state.status['settings_error'], state.status['settings_last']),
                         ('config: template missing; gpu: sysfs gone', 50))
        self.collect(80, gpu=({}, ['gpu 2f:00: Permission denied']), find=OSError('no /proc'))
        self.assertEqual(state.status['settings_error'], 'build: no /proc; gpu 2f:00: Permission denied')
        self.collect(90)
        self.assertIsNone(state.status['settings_error'])

    def test_collect_server_logs_the_process_environment_file_and_host_settings(self):
        from illuminate.adapter import ServerEntry
        from illuminate.adapters.basalt import BasaltAdapter
        sys = FakeSys()
        self.addCleanup(sys.cleanup)
        proc = os.path.join(sys.root, 'proc')
        config = sys.write('c.json', '{"slots": 4, "api_key": "hunter2"}')
        sys.write('proc/5/cmdline', f'basalt\0serve\0--config\0{config}\0--port\0{8080}\0')
        sys.write('proc/5/environ', 'BASALT_I8_RASTER=4\0HOME=/root\0')
        sys.write('proc/5/cgroup', f'0::/docker-{"d" * 64}.scope\n')
        entry = ServerEntry('b', 'basalt', 'http://127.0.0.1:8080')
        with patch.object(settings_log.tuning, 'gpu_settings', return_value=({'gpu.2f:00.power_cap_w': 300}, [])), \
                patch.object(settings_log.tuning, 'cpu_settings', return_value={'cpu.governor': 'performance'}):
            errors = settings_log.collect_server(BasaltAdapter(entry), entry, 70, proc)
        self.assertEqual(errors, [])
        self.assertEqual(settings_log.current(), {
            'engine.cmdline': f'basalt serve --config {config} --port 8080', 'engine.container': 'd' * 12,
            'env.BASALT_I8_RASTER': '4', 'config.file': config, 'config.slots': 4, 'config.api_key': redact.hidden('hunter2'),
            'config.sha256': redact.digest(self.sql('SELECT text FROM config_files')[0][0]),
            'gpu.2f:00.power_cap_w': 300, 'cpu.governor': 'performance'})
        self.assertNotIn('hunter2', repr(self.sql('SELECT * FROM settings_log')) + repr(self.sql('SELECT * FROM config_files')))

    def test_collect_server_reports_problems_and_a_missing_process_changes_nothing(self):
        from illuminate.adapter import ServerEntry
        from illuminate.adapters.ollama import OllamaAdapter
        entry = ServerEntry('o', 'ollama', 'http://127.0.0.1:11434', options={'config_file': '/missing.json'})
        server = OllamaAdapter(entry)
        with patch.object(settings_log.tuning, 'gpu_settings', return_value=({}, ['gpu 2f:00: Permission denied'])), \
                patch.object(settings_log.tuning, 'cpu_settings', return_value={}):
            errors = settings_log.collect_server(server, entry, 70, '/no/such/proc')
        self.assertEqual(len(errors), 3)  # no /proc, the missing file, the GPU
        self.assertIn('build:', errors[0])
        self.assertTrue(any(e.startswith('config:') or e.startswith('gpu 2f') for e in errors))
        self.assertEqual(settings_log.current(), {})

    def test_collect_forever_survives_unexpected_failures(self):
        with patch.object(host_settings, 'collect_once', side_effect=RuntimeError('boom')), \
                patch.object(host_settings.log, 'exception'), \
                patch.object(host_settings.time, 'sleep', side_effect=Stop) as sleep, self.assertRaises(Stop):
            host_settings.collect_forever(cfg())
        self.assertEqual(state.status['settings_error'], 'RuntimeError: boom')
        sleep.assert_called_once_with(settings_log.INTERVAL_S)

    def test_engine_poll_logs_version_and_start_time(self):
        now = time.time()
        lives = [{'version': '2.8.0', 'started_at': 1766100000, 'model': 'flashnext'},
                 {'version': '2.8.0', 'started_at': 1766100000}, {'version': '2.9.0', 'started_at': 1766200000},
                 {}]  # engine down or no live state: nothing logged
        with db.connect() as c:
            for i, live in enumerate(lives):
                engine.record_engine_settings(c, now + 5 * i, live)
        self.assertEqual(self.sql('SELECT key, value FROM settings_log ORDER BY ts, key'),
                         [('engine.started_at', '1766100000'), ('engine.version', '"2.8.0"'),
                          ('engine.started_at', '1766200000'), ('engine.version', '"2.9.0"')])


if __name__ == '__main__':
    unittest.main()
