"""Network power meters: settings, the HTTP client, the reader loop and the check of the energy counter."""
import hashlib
import json
import re
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from illuminate import db, meters, power, query, settings, state
from illuminate.meters import http, reader
from illuminate.meters.base import Meter, MeterError, Reading
from tests.helpers import DbTest, FakeSys, Stop

STATUS = {'id': 0, 'output': True, 'apower': 81.5, 'voltage': 121.2, 'aenergy': {'total': 11679.5, 'by_minute': [1.5, 0, 0]}}


class FakeMeter(BaseHTTPRequestHandler):
    """A device that answers STATUS. With `password`, it asks for digest access and tracks the request count of a nonce."""

    def do_GET(self):
        d = self.server
        d.requests.append((self.path, self.headers.get('Authorization')))
        if d.password and not self.allowed():
            d.count = 0
            self.send_response(401)
            self.send_header('WWW-Authenticate', f'Digest qop="auth", realm="shellyplug", nonce="{d.nonce}", algorithm=SHA-256')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_response(d.code)
        for header in d.headers:
            self.send_header(*header)
        self.send_header('Content-Length', str(len(d.body)))
        self.end_headers()
        self.wfile.write(d.body)

    def allowed(self):
        found = dict(re.findall(r'(\w+)="?([^",]+)"?', self.headers.get('Authorization') or ''))
        sha = lambda text: hashlib.sha256(text.encode()).hexdigest()  # noqa: E731
        if found.get('nonce') != self.server.nonce or int(found['nc'], 16) != self.server.count + 1:
            return False
        self.server.count += 1
        return found['uri'] == self.path and found['response'] == sha(':'.join((
            sha(f'admin:shellyplug:{self.server.password}'), found['nonce'], found['nc'], found['cnonce'], 'auth',
            sha(f'GET:{self.path}'))))

    def log_message(self, *args):
        pass


class DeviceTest(unittest.TestCase):
    def device(self, body=STATUS, code=200, password=None, headers=()):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), FakeMeter)
        httpd.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        httpd.code, httpd.password, httpd.headers, httpd.nonce, httpd.count, httpd.requests = code, password, headers, 'n1', 0, []
        threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        httpd.address = f'127.0.0.1:{httpd.server_address[1]}'
        return httpd

    def meter(self, device, **values):
        data = {'type': 'shelly', 'url': device.address, 'power_path': ['apower'], 'energy_path': ['aenergy', 'total'],
                'energy_unit': 'Wh', **values}
        return meters.create(meters.clean(data, None))


class HttpTests(DeviceTest):
    def error(self, meter):
        with self.assertRaises(MeterError) as e:
            meter.read()
        return e.exception

    def test_a_shelly_plug_needs_only_its_address(self):
        device = self.device()
        reading = self.meter(device).read()
        self.assertEqual(reading.watts, 81.5)
        self.assertAlmostEqual(reading.kwh, 11.6795)
        self.assertEqual(device.requests, [('/rpc/Switch.GetStatus?id=0', None)])

    def test_digest_login_reuses_a_challenge_and_survives_a_new_one(self):
        device = self.device(password='s3cret')
        meter = self.meter(device, auth='digest', secret='s3cret')
        for _ in range(3):
            self.assertEqual(meter.read().watts, 81.5)
        self.assertEqual(len(device.requests), 4)  # one challenge, then one request for each reading
        device.nonce, device.count = 'n2', 0
        self.assertEqual(meter.read().watts, 81.5)
        wrong = self.error(self.meter(device, auth='digest', secret='nope'))
        self.assertTrue(wrong.refused)
        self.assertNotIn('nope', str(wrong))

    def test_digest_matches_the_example_of_rfc_7616(self):
        for algorithm, expected in (('MD5', '8ca523f5e9506fed4657c9700eebdbec'),
                                    ('SHA-256', '753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1')):
            digest = http.Digest('Mufasa', 'Circle of Life')
            self.assertIsNone(digest.header('GET', '/'))
            self.assertTrue(digest.accept(
                f'Digest realm="http-auth@example.org", qop="auth, auth-int", algorithm={algorithm}, '
                'nonce="7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v", opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"'))
            header = digest.header('GET', '/dir/index.html', 'f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ')
            self.assertIn(f'response="{expected}"', header)
            self.assertIn('nc=00000001', header)
            self.assertIn('opaque="FQhe', header)
        for bad in ('Basic realm="x"', 'Digest qop="auth", algorithm=SHA-256', 'Digest nonce="a", algorithm=SHA-999, qop="auth"',
                    'Digest nonce="a"', ''):
            self.assertFalse(http.Digest('a', 'b').accept(bad), bad)

    def test_basic_and_token_logins(self):
        device = self.device()
        self.meter(device, auth='basic', user='u', secret='p').read()
        self.meter(device, auth='bearer', secret='tok').read()
        self.assertEqual([a for _, a in device.requests], ['Basic dTpw', 'Bearer tok'])

    def test_other_apis_use_their_own_fields_and_units(self):
        device = self.device({'data': [{'power.now': '0.25', 'minutes': 120000}]})
        meter = self.meter(device, type='http', url=device.address + '/meter?id=1', power_path=['data', 0, 'power.now'], power_unit='kW',
                           energy_path=['data', 0, 'minutes'], energy_unit='Wmin')
        reading = meter.read()
        self.assertEqual(reading.watts, 250)
        self.assertAlmostEqual(reading.kwh, 2)
        self.assertEqual(device.requests[0][0], '/meter?id=1')
        self.assertIsNone(self.meter(device, power_path=['data', 0, 'power.now'], energy_path=[]).read().kwh)

    def test_unusable_replies_name_the_problem(self):
        cases = [(self.device(b'<html>'), 'not JSON'), (self.device(code=404), 'HTTP 404'), (self.device(code=403), 'refused the login'),
                 (self.device({'apower': None}), 'no usable number'), (self.device({'apower': -4}), 'no usable number'),
                 (self.device(b'1' * 70000), 'larger than 64 kB')]
        for device, text in cases:
            self.assertIn(text, str(self.error(self.meter(device))))
        gone = self.device()
        gone.shutdown()
        gone.server_close()
        self.assertIn('Cannot reach', str(self.error(self.meter(gone))))
        secure = self.device()  # speaks no TLS
        self.assertIn('Cannot reach', str(self.error(self.meter(secure, url='https://' + secure.address))))

    def test_a_slow_reply_ends_at_the_deadline(self):
        """The socket timeout restarts with each byte, so a device that drips could hold the loop for hours."""
        def drip(listener, head):
            while True:
                try:
                    with listener.accept()[0] as client:
                        client.sendall(head)
                        while True:
                            client.sendall(b' ')
                            time.sleep(.02)
                except OSError:
                    if listener.fileno() < 0:
                        return
        for head in (b'HTTP/1.1 200 OK\r\nX: ', b'HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n', b'HTTP/1.0 200 OK\r\n\r\n{}'):
            listener = socket.create_server(('127.0.0.1', 0))
            self.addCleanup(listener.close)
            threading.Thread(target=drip, args=(listener, head), daemon=True).start()
            meter = meters.create(meters.clean({**CleanTests.BASE, 'url': f'127.0.0.1:{listener.getsockname()[1]}'}, None))
            started = time.monotonic()
            with patch.object(http, 'TIMEOUT_S', .3):
                self.assertIn('no full reply', str(self.error(meter)))
            self.assertLess(time.monotonic() - started, 2)

    def test_a_redirect_never_carries_the_login_away(self):
        other = self.device()
        device = self.device(code=302, headers=[('Location', f'http://{other.address}/')])
        self.assertIn('redirect', str(self.error(self.meter(device, auth='bearer', secret='tok'))))
        self.assertEqual(other.requests, [])

    def test_numbers_and_fields_of_a_reply(self):
        self.assertEqual([http.number(v) for v in (1, '2.5', True, 'on', None, 'nan', 10 ** 400)], [1, 2.5, None, None, None, None, None])
        self.assertEqual([f['path'] for f in http.fields(STATUS)],
                         [['id'], ['apower'], ['voltage'], ['aenergy', 'total'], ['aenergy', 'by_minute', 0],
                          ['aenergy', 'by_minute', 1], ['aenergy', 'by_minute', 2]])
        self.assertEqual(http.fields(5), [])
        self.assertEqual(len(http.fields(list(range(1000)))), http.MAX_FIELDS)
        self.assertIsNone(http.pick({'a': [1]}, ['a', 3]))
        with self.assertRaises(NotImplementedError):
            Meter({}).read()


class CleanTests(unittest.TestCase):
    BASE = {'type': 'shelly', 'url': '10.0.0.5', 'power_path': ['apower']}

    def test_addresses(self):
        url = lambda **v: meters.clean({**self.BASE, **v}, None)['url']  # noqa: E731
        self.assertEqual(url(), 'http://10.0.0.5/rpc/Switch.GetStatus?id=0')
        self.assertEqual(url(url='https://plug.lan/rpc/Switch.GetStatus?id=1#x'), 'https://plug.lan/rpc/Switch.GetStatus?id=1')
        self.assertEqual(url(type='http'), 'http://10.0.0.5/')
        for bad in ('', 'ftp://a', 'http://', 'http://u:p@a/', 'http://a b', 'http://a\r\nX: 1', 'http://a:99999', 'http://é'):
            with self.assertRaises(ValueError, msg=bad):
                url(url=bad)

    def test_bad_values(self):
        for bad in ({'type': 'x'}, {'type': []}, {'extra': 1}, {'url': 5}, {'auth': 'magic'}, {'power_unit': 'hp'}, {'energy_unit': 'J'},
                    {'power_path': []}, {'power_path': 'apower'}, {'power_path': [-1]}, {'energy_path': [True]},
                    {'auth': 'bearer', 'secret': 'a\r\nb'}, {'auth': 'digest', 'user': 'é'}):
            with self.assertRaises(ValueError, msg=bad):
                meters.clean({**self.BASE, **bad}, None)
        with self.assertRaises(ValueError):
            meters.clean([], None)

    def test_a_saved_password_stays_with_its_device(self):
        stored = meters.clean({**self.BASE, 'auth': 'digest', 'secret': 'pw'}, None)
        self.assertEqual(stored['user'], 'admin')  # a Shelly has no other
        again = meters.clean({**self.BASE, 'auth': 'digest', 'power_path': ['x']}, stored)
        self.assertEqual(again['secret'], 'pw')
        for change in ({'url': '10.0.0.6'}, {'user': 'other'}, {'url': 'https://10.0.0.5'}, {'auth': 'basic'}):
            with self.assertRaisesRegex(ValueError, 'again'):
                meters.clean({**self.BASE, 'auth': 'digest', **change}, stored)
        self.assertEqual(meters.clean(self.BASE, stored)['secret'], '')
        self.assertEqual(meters.public(stored), {**{k: v for k, v in stored.items() if k != 'secret'}, 'secret_set': True})
        self.assertIsNone(meters.public(None))


class StoredSettingsTests(DbTest):
    def test_the_meter_is_a_power_source_only_once_it_is_set_up(self):
        with self.assertRaisesRegex(ValueError, 'Set up'):
            settings.validate({'power_sensor': meters.METER_ID}, db.settings())
        meter = {**CleanTests.BASE, 'auth': 'digest', 'secret': 'pw'}
        db.save_settings(settings.validate({'power_sensor': meters.METER_ID, 'power_meter': meter}, db.settings()))
        self.assertEqual(db.setting('power_meter')['secret'], 'pw')
        with self.assertRaisesRegex(ValueError, 'Set up'):
            settings.validate({'power_meter': None}, db.settings())
        page = query.dashboard({'tab': 'Settings'})
        self.assertNotIn('pw', json.dumps(page))
        self.assertTrue(page['settings']['power_meter']['secret_set'])
        self.assertEqual([k['type'] for k in page['meter_kinds']], ['shelly', 'http'])


CONFIG = {**CleanTests.BASE}


class Scripted(Meter):
    def __init__(self, config, results):
        super().__init__(config)
        self.results = results

    def read(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def chosen(**values):
    return {**db.SETTING_DEFAULTS, 'power_sensor': meters.METER_ID, 'power_meter': {**CONFIG, **values}}


class ReaderTests(DbTest):
    def reader(self, *results):
        p = patch.object(reader, 'create', side_effect=lambda config: Scripted(config, list(results)))
        p.start()
        self.addCleanup(p.stop)
        return reader.Reader()

    def test_the_hardware_loop_gets_the_mean_since_its_last_look(self):
        r = self.reader(Reading(100, 1.0), Reading(200, 1.1), Reading(400, 1.2))
        r.tick(chosen(), lambda: 101)
        r.tick(chosen(), lambda: 102)
        got = r.take(103)
        self.assertEqual((got['ts'], got['watts'], got['kwh']), (102, 150, 1.1))
        self.assertIsNone(r.take(104))
        r.tick(chosen(), lambda: 105)
        self.assertIsNone(r.take(120))  # older than STALE_S

    def test_errors_slow_the_loop_down_until_the_settings_change(self):
        r = self.reader(MeterError('gone'), MeterError('refused', refused=True), Reading(5, None))
        now = 100
        def left():
            return len(r.meter.results)
        r.tick(chosen(), lambda: now)
        self.assertEqual((left(), state.status['meter_error']), (2, 'gone'))
        now += reader.RETRY_S - 1
        r.tick(chosen(), lambda: now)
        self.assertEqual(left(), 2)
        now += 1
        r.tick(chosen(), lambda: now)
        self.assertEqual((left(), state.status['meter_error']), (1, 'refused'))
        now += reader.REFUSED_RETRY_S - 1
        r.tick(chosen(), lambda: now)
        self.assertEqual(left(), 1)
        r.tick(chosen(secret='corrected'), lambda: now)  # a new password is tried at once
        self.assertEqual(left(), 2)

    def test_another_source_or_meter_drops_the_old_readings(self):
        r = self.reader(Reading(1, None))
        r.tick(chosen(), lambda: 100)
        first = r.meter
        r.tick(chosen(url='http://b/'), lambda: 101)
        self.assertIsNot(r.meter, first)
        self.assertEqual(len(r.readings), 1)
        r.tick(dict(db.SETTING_DEFAULTS))
        self.assertIsNone(r.take(102))

    def test_the_loop_survives_every_error(self):
        for error, status in ((reader.sqlite3.OperationalError('locked'), None), (KeyError('x'), 'KeyError')):
            r = reader.Reader()
            with patch.object(r, 'tick', side_effect=error), patch.object(reader.time, 'sleep', side_effect=Stop), \
                    self.assertLogs(reader.log), self.assertRaises(Stop):
                reader.collect_forever(r)
            if status:
                self.assertIn(status, state.status['meter_error'])
        with patch.object(reader.READER, 'tick'), patch.object(reader.time, 'sleep', side_effect=Stop) as sleep, \
                self.assertRaises(Stop):
            reader.collect_forever()
        self.assertLessEqual(sleep.call_args[0][0], 1)


class EnergyCheckTests(DbTest):
    def run_check(self, *ticks):
        """Ticks are (time, watts, counter kWh, estimate[, meter]). Returns the stored rows."""
        check = reader.EnergyCheck()
        with db.connect() as c:
            for ts, watts, kwh, estimate, *meter in ticks:
                check.add(c, ts and {'ts': ts, 'watts': watts, 'kwh': kwh, 'meter': meter[0] if meter else 'a'}, estimate)
        return self.sql('SELECT * FROM meter_checks ORDER BY ts')

    def test_counter_readings_and_estimate_cover_the_same_time(self):
        rows = self.run_check(*((603 + 5 * i, 360, 5 + i * .0005, 288) for i in range(25)))
        self.assertEqual([r[0] for r in rows], [600, 660])
        self.assertEqual(sum(r[1] for r in rows), 120)
        for column, kwh in ((2, .012), (3, .012), (4, .0096)):
            self.assertAlmostEqual(sum(r[column] for r in rows), kwh)

    def test_a_gap_a_reset_a_missing_reading_or_another_meter_is_not_compared(self):
        self.assertEqual(self.run_check((600, 1, 5, 1), (640, 1, 6, 1)), [])
        self.assertEqual(self.run_check((600, 1, 5, 1), (605, 1, 0, 1)), [])
        self.assertEqual(self.run_check((600, 1, 5, 1), (None, 0, 0, 1), (610, 1, 6, 1)), [])
        self.assertEqual(self.run_check((600, 1, 5, 1, 'a'), (605, 1, 6, 1, 'b')), [])
        self.assertEqual(self.run_check((600, 1, None, 1), (605, 1, None, 1)), [])

    def test_a_missing_estimate_keeps_the_rest_of_the_row(self):
        rows = self.run_check((600, 360, 5, 100), (605, 360, 5.5, None), (610, 360, 6, 100), (615, 360, 6.5, 100))
        self.assertEqual([(r[2], r[4]) for r in rows], [(1.5, None)])
        self.run_check((720, 360, 5, 100), (725, 360, 6, 100))
        with db.connect() as c:
            result = query.power.meter_check(c, 0, 1000)
            self.assertIsNone(query.power.meter_check(c, 5000, 6000))
        self.assertEqual((result['since'], result['counter_kwh'], result['estimate_counter_kwh']), (600, 2.5, 1))


class SamplerTests(DbTest):
    def test_the_network_meter_is_the_wall_power_and_the_estimate_is_checked(self):
        fake = FakeSys()
        self.addCleanup(fake.cleanup)
        package = fake.rapl('intel-rapl:0', 'package-0', 0)
        meter = reader.Reader()
        sampler = power.HardwareSampler(fake.root, meter)
        values = {**chosen(), 'estimate_efficiency_mode': 'fixed', 'estimate_efficiency_pct': 100}
        # Without activity the modeled parts have fixed watts, whatever computer runs the test.
        with patch.object(power.gpus_mod, 'cached', return_value=[]), \
                patch.object(power.activity_mod, 'component_activity', return_value=({}, {})):
            waiting = sampler.sample(95, values)
            self.assertIsNone(waiting['ac_w'])
            self.assertIn('Waiting', state.status['power_error'])
            for i in range(3):
                now = 100 + 5 * i
                with open(package + '/energy_uj', 'w') as f:
                    f.write(str((i + 1) * 250_000_000))  # 50 W
                meter.readings = [(now - 1, Reading(140, 1)), (now, Reading(160, 1 + i * .001))]
                result = sampler.sample(now, values)
            self.assertEqual((result['ac_w'], result['components']), (150, {'source': 'meter', 'issues': []}))
            self.assertIsNone(state.status['power_error'])
            state.status['meter_error'] = 'Cannot reach the meter'
            self.assertIsNone(sampler.sample(115, values)['ac_w'])  # no guess in place of a measurement
            self.assertEqual(state.status['power_error'], 'Cannot reach the meter')
        self.assertEqual(self.sql('SELECT watts FROM power_readings WHERE sensor=?', meters.METER_ID), [(150,)] * 3)
        ts, seconds, counter, measured, estimated = self.sql('SELECT * FROM meter_checks')[0]
        self.assertEqual((ts, seconds), (60, 10))
        self.assertAlmostEqual(counter, .002)
        self.assertAlmostEqual(measured, 150 * 10 / 3600000)
        self.assertAlmostEqual(estimated, (50 + 20 + 12.5) * 10 / 3600000)


if __name__ == '__main__':
    unittest.main()
