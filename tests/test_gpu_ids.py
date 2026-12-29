"""GPUs are tracked by their own ID, so a card keeps its history in another slot."""
import json
import os
import unittest
from unittest.mock import patch

from illuminate import db, gpu_history, power, query, readings, sensors, settings_log, tiers
from illuminate.hardware import gpus, tuning
from tests.helpers import DbTest, FakeSys

A, B = 'b767692a3e2d8901', '514b43a0e4b299bc'
SLOT_A, SLOT_B = '0000:2f:00.0', '0000:32:00.0'
UUID = 'GPU-5a1b2c3d-0011-2233-4455-66778899aabb'
UUID_KEY = '5a1b2c3d00112233445566778899aabb'
CARDS = [{'pci_address': SLOT_A, 'gpu_id': A, 'unique_id': A, 'name': 'R9700'},
         {'pci_address': SLOT_B, 'gpu_id': B, 'unique_id': B, 'name': 'R9700'}]


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)

    def ids(self, smi=None):
        def run(args, timeout):
            if args[0] == 'nvidia-smi' and smi is not None:
                return smi
            raise OSError('missing')
        with patch.object(gpus, '_run', run):
            return gpus.ids(gpus.discover(self.sys.root))

    def intel(self, address, **values):
        self.sys.pci_device(address, 'xe', **values)
        self.sys.write(f'bus/pci/devices/{address}/hwmon/hwmon1/name', 'xe')

    def test_each_maker_has_its_own_source(self):
        self.sys.pci_device(SLOT_A, 'amdgpu', unique_id=A + '\n')
        self.sys.pci_device('0000:41:00.0', 'nvidia')
        self.intel('0000:51:00.0', serial_number='00-80-ee-00-00-00-41-80\n')
        self.assertEqual(self.ids(f'00000000:41:00.0, {UUID}\nbad line\n'),
                         {SLOT_A: A, '0000:41:00.0': UUID_KEY, '0000:51:00.0': '0080ee0000004180'})

    def test_a_card_without_a_usable_id_keeps_its_address(self):
        self.sys.pci_device('0000:01:00.0', 'amdgpu')
        self.sys.pci_device('0000:02:00.0', 'amdgpu', unique_id='')
        self.sys.pci_device('0000:03:00.0', 'amdgpu', unique_id='0' * 16)
        self.sys.pci_device('0000:04:00.0', 'nvidia')
        self.intel('0000:05:00.0')
        self.assertTrue(all(address == key for address, key in self.ids('00000000:04:00.0, [N/A]').items()))
        self.assertTrue(all(address == key for address, key in self.ids().items()))

    def test_an_id_that_two_cards_share_identifies_neither(self):
        for address in ('0000:05:00.0', '0000:06:00.0'):
            self.intel(address, serial_number='00-00-00-00-00-00-00-01')
        self.assertEqual(self.ids(), {a: a for a in ('0000:05:00.0', '0000:06:00.0')})

    def test_short_names(self):
        self.assertEqual([gpus.short_id(k) for k in (A, UUID_KEY, SLOT_A)], ['b767692a', '5a1b2c3d', '2f:00'])

    def test_an_nvidia_card_without_its_uuid_is_looked_up_again(self):
        found = [{'driver': 'nvidia', 'pci_address': SLOT_A, 'unique_id': None}]
        with patch.object(gpus, '_cache', (1.0, found)), patch.object(gpus.time, 'monotonic', return_value=1e6), \
                patch.object(gpus.threading, 'Thread') as thread, patch.object(gpus, '_refreshing', False):
            self.assertEqual(gpus.cached(), found)
            thread.return_value.start.assert_called_once()


class CollectTests(DbTest):
    def setUp(self):
        super().setUp()
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)
        self.cards = CARDS
        cached = patch.object(gpus, 'cached', side_effect=lambda: self.cards)
        cached.start()
        self.addCleanup(cached.stop)

    def test_sensors_follow_the_card_to_another_slot(self):
        sampler = sensors.Sampler(self.sys.root)
        with patch.object(sampler.reader, 'read', return_value={SLOT_A: {'power': 100}, SLOT_B: {'power': 200}}):
            sampler.sample(1000)
            self.cards = [{**CARDS[0], 'pci_address': SLOT_B}, {**CARDS[1], 'pci_address': SLOT_A}]
            sampler.sample(1001)
        sampler.held.finish()
        self.assertEqual(sensors.RECENT_POWER.take(1001), {A: 150, B: 150})
        self.assertEqual(self.sql(f'SELECT power_{A}, power_{B} FROM engine_1s_gpu ORDER BY ts'), [(100, 200), (200, 100)])

    def test_the_estimate_stores_the_card_id(self):
        for n, (slot, watts) in enumerate(((SLOT_A, 100), (SLOT_B, 200))):
            self.sys.hwmon(n, 'amdgpu', device=f'devices/{slot}', power1_label='PPT', power1_average=watts * 10**6)
        result = power.HardwareSampler(self.sys.root).sample(100, {**db.SETTING_DEFAULTS})
        self.assertEqual([(g['device'], g['watts']) for g in result['gpus']], [(B, 200), (A, 100)])  # sorted by ID
        self.assertFalse([i for i in result['components']['issues'] if 'not reporting' in i])

    def test_the_settings_log_names_the_card_id(self):
        self.sys.pci_device(SLOT_A, 'amdgpu', power_dpm_force_performance_level='auto')
        self.assertEqual(tuning.gpu_settings(self.sys.root, {SLOT_A: A})[0], {f'gpu.{A}.perf_level': 'auto'})
        self.assertEqual(tuning.gpu_settings(self.sys.root, {SLOT_A: SLOT_A})[0], {'gpu.2f:00.perf_level': 'auto'})
        with patch.object(settings_log.tuning, 'gpu_settings', return_value=({}, [])) as read:
            settings_log.host_readers([])[0][1]()
        read.assert_called_once_with(ids={SLOT_A: A, SLOT_B: B})


class AdoptTests(DbTest):
    """History from before the IDs goes to the card that is in the slot at the first start."""

    def setUp(self):
        super().setUp()
        self.server = os.path.join(os.path.dirname(db._path), 'llama.db')
        self.addCleanup(lambda: os.path.exists(self.server) and os.remove(self.server))

    def fill(self):
        with db.connect() as c:
            tiers.write(c, [(1000, {'power_0000_2f_00_0': 100, 'power_0000_32_00_0': 200, 'power_0000_99_00_0': 5})], 1002,
                        m=db.SENSOR_SUFFIX)
            readings.write_estimate(c, 1000, 1, [{'device': SLOT_A, 'watts': 100, 'measurement': 'average'}], 1, 1, 1, 90, 1, 1, None)
        self.log()
        db.save_settings({'hidden_setting_keys': ['cpu.governor', 'gpu.2f:00.power_cap_w']})

    def log(self):
        settings_log.record_values(1000, 'gpu', {'gpu.2f:00.power_cap_w': 300, 'gpu.99:00.power_cap_w': 1})

    def test_readings_settings_and_hidden_keys_move(self):
        self.fill()
        db.init_server(self.server)
        with db.use('llama', self.server):
            self.log()
        gpu_history.adopt(CARDS, [self.server, self.server + '.missing'])
        for _, table, _ in tiers.TIERS:
            self.assertEqual(self.sql(f'SELECT power_{A}, power_{A}__max, power_{B}, power_0000_99_00_0 FROM {table}_gpu'),
                             [(100, 100, 200, 5)])
        self.assertEqual(self.sql('SELECT device FROM gpu_sources'), [(A,)])
        expected = {f'gpu.{A}.power_cap_w', 'gpu.99:00.power_cap_w'}
        self.assertEqual({k for k, in self.sql('SELECT key FROM settings_log')}, expected)
        with db.use('llama', self.server), db.connect() as c:
            self.assertEqual({k for k, in c.execute('SELECT key FROM main.settings_log')}, expected)
        self.assertEqual(db.setting('hidden_setting_keys'), ['cpu.governor', f'gpu.{A}.power_cap_w'])
        self.assertEqual(json.loads(self.sql("SELECT value FROM settings WHERE key='_gpu_ids'")[0][0]), {SLOT_A: A, SLOT_B: B})
        self.assertFalse(os.path.exists(self.server + '.missing'))

    def test_it_runs_once(self):
        gpu_history.adopt([], [])  # no driver yet: try again at the next start
        gpu_history.adopt([{'pci_address': SLOT_B, 'gpu_id': SLOT_B}], [])
        self.fill()  # readings of a card without an ID, whose slot another card takes later
        gpu_history.adopt(CARDS, [])
        self.assertEqual(self.sql('SELECT device FROM gpu_sources'), [(SLOT_A,)])
        with db.connect() as c:
            self.assertIn('power_0000_2f_00_0', tiers.fields(c, db.SENSOR_SUFFIX))

    def test_a_card_that_already_has_readings_under_its_id_keeps_both(self):
        self.fill()
        with db.connect() as c:
            tiers.write(c, [(1010, {f'power_{A}': 7})], 1012, m=db.SENSOR_SUFFIX)
            readings.write_estimate(c, 1010, 1, [{'device': A, 'watts': 7, 'measurement': 'average'}], 1, 1, 1, 90, 1, 1, None)
        gpu_history.adopt(CARDS, [])
        self.assertEqual(self.sql(f'SELECT power_0000_2f_00_0, power_{A} FROM engine_1s_gpu ORDER BY ts'), [(100, None), (None, 7)])
        self.assertEqual(len(self.sql('SELECT device FROM gpu_sources')), 2)

    def test_charts_and_power_card_use_the_id(self):
        self.fill()
        gpu_history.adopt(CARDS, [])
        with db.connect() as c:
            buckets = query.power.Buckets(990, 1010, 1)
            groups = query.power.sensor_groups(c, 'engine_1s', 1, buckets, 1010, {'mode': 'all', 'trim': 0}, CARDS, {})
            latest = query.power.latest_estimate(c, 1010, CARDS)
        self.assertEqual([(g['index'], g['label']) for g in groups],
                         [('0000:99:00.0', 'GPU · 99:00'), (B, 'R9700 · 514b43a0'), (A, 'R9700 · b767692a')])
        self.assertEqual((latest['gpus'][0]['name'], latest['gpus'][0]['info']['unique_id']), ('R9700', A))
