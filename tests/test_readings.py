"""Hardware readings in columns: what goes in comes out."""
import unittest

from illuminate import db, readings
from tests.helpers import DbTest

GPUS = [{'device': '0000:32:00.0', 'watts': 229.0, 'measurement': 'average'},
        {'device': '0000:2f:00.0', 'watts': 30.0, 'measurement': 'energy counter'}]
MODELED = {'board': 20.0, 'missing': ['fans'], 'ram': 15.5, 'nvme': 0.75, 'network': 3.5, 'fans': 3.6,
           'activity': {'ram': 0.75, 'nvme': 0.25, 'network': 0.0}, 'adjustment_w': 0.0, 'issues': []}
METER = {'source': 'meter', 'issues': ['one', 'two']}


def record(ts, gpus, components):
    return {'ts': ts, 'cpu_w': 50.0, 'gpus': gpus, 'board_w': 20.0, 'other_w': 23.5, 'gpu_count': len(gpus),
            'efficiency_pct': 91.0, 'dc_w': 550.0, 'ac_w': 605.0, 'components': components}


def write(c, r):
    readings.write_estimate(c, r['ts'], r['cpu_w'], r['gpus'], r['board_w'], r['other_w'], r['gpu_count'],
                            r['efficiency_pct'], r['dc_w'], r['ac_w'], r['components'])


class EstimateTests(DbTest):
    def test_an_estimate_comes_back_as_it_went_in(self):
        rows = [record(100, GPUS, MODELED), record(105, GPUS[:1], METER), record(110, [], None)]
        with db.connect() as c:
            for r in rows:
                write(c, r)
            self.assertEqual(readings.estimates(c, 'ORDER BY e.ts'), rows)
            self.assertEqual(readings.estimates(c, 'WHERE e.ts<=? ORDER BY e.ts DESC LIMIT 1', (107,)), rows[1:2])

    def test_a_second_write_at_the_same_time_is_ignored(self):
        with db.connect() as c:
            write(c, record(100, GPUS, MODELED))
            write(c, record(100, GPUS[:1], METER))
            self.assertEqual(readings.estimates(c, ''), [record(100, GPUS, MODELED)])

    def test_no_column_holds_json(self):
        with db.connect() as c:
            write(c, record(100, GPUS, MODELED))
            readings.write_bmc(c, 100, {'CPU Temp': {'value': 40.0, 'unit': 'degrees C', 'status': 'ok'}})
            for table in ('estimate', 'estimate_gpus', 'components', 'bmc'):
                for row in c.execute(f'SELECT * FROM {table}'):
                    self.assertFalse([v for v in row if isinstance(v, bytes) or str(v)[:1] in ('{', '[')], table)

    def test_components_expire_after_30_days_and_the_totals_stay(self):
        now = 40 * 86400
        with db.connect() as c:
            write(c, record(now - 30 * 86400 - 1, GPUS, MODELED))
            write(c, record(now - 30 * 86400 + 1, GPUS, MODELED))
            readings.prune(c, now)
            kept = readings.estimates(c, 'ORDER BY e.ts')
        self.assertEqual([r['components'] for r in kept], [None, MODELED])
        self.assertEqual([r['gpus'] for r in kept], [GPUS, GPUS])


class BmcTests(DbTest):
    def test_sensors_come_and_go_and_units_follow_the_newest(self):
        first = {'CPU Temp': {'value': 40.0, 'unit': 'degrees C', 'status': 'ok'},
                 'FAN "1"': {'value': None, 'unit': 'RPM', 'status': 'na'}}
        second = {'FAN "1"': {'value': 900.0, 'unit': 'percent', 'status': 'ok'},
                  'PSU': {'value': 12.0, 'unit': 'Volts', 'status': 'ok'}}
        with db.connect() as c:
            self.assertEqual(readings.latest_bmc(c, 500), {'ts': None, 'sensors': {}})
            readings.write_bmc(c, 100, first)
            readings.write_bmc(c, 130, second)
            self.assertEqual(readings.latest_bmc(c, 500), {'ts': 130, 'sensors': second})
            old = readings.latest_bmc(c, 120)
        self.assertEqual(old['ts'], 100)
        self.assertEqual(list(old['sensors']), ['CPU Temp', 'FAN "1"'])
        self.assertIsNone(old['sensors']['FAN "1"']['value'])


class CpuPowerTests(DbTest):
    ROWS = 'SELECT p.ts, d.name, p.watts FROM powercap p JOIN powercap_domains d ON d.id = p.domain ORDER BY 1, 2'

    def test_a_row_holds_a_domain_number_and_the_watts(self):
        self.add_cpu_power((1.0, 'package-0', 40.0), (1.0, 'core', None), (6.0, 'package-0', 41.0), (6.0, 'package-0', 99.0))
        self.assertEqual([r[1] for r in self.sql('PRAGMA table_info(powercap)')], ['ts', 'domain', 'watts'])
        self.assertEqual(self.sql(self.ROWS), [(1.0, 'core', None), (1.0, 'package-0', 40.0), (6.0, 'package-0', 41.0)])
        self.assertEqual(self.sql('SELECT count(*) FROM powercap_domains'), [(2,)])



if __name__ == '__main__':
    unittest.main()
