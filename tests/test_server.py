import contextlib
import gzip
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

from illuminate import db, server, state, tiers
from tests.helpers import DbTest

GPU = {'pci_address': '0000:03:00.0', 'name': 'R9700', 'vendor': '0x1002', 'device': '0x7551',
       'subsystem_vendor': '0x1849', 'subsystem_device': '0x5300'}


class ServerTests(DbTest):
    def setUp(self):
        super().setUp()
        patches = [patch('illuminate.hardware.gpus.cached', return_value=[GPU]),
                   patch('illuminate.hardware.hwmon.power_sensors', return_value=[{'id': 's1', 'watts': 5}]),
                   patch.object(server, 'STREAM_KEEPALIVE_S', 0.05)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.httpd = server.make_server('127.0.0.1', 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                return r.status, r.headers.get('Content-Type'), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get('Content-Type'), e.read()

    def post(self, data, headers=None, raw=None, path='/api/settings'):
        body = raw if raw is not None else json.dumps(data).encode()
        req = urllib.request.Request(self.base + path, data=body, method='POST',
                                     headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_chart_request_first_saves_what_the_collectors_of_that_server_hold(self):
        calls = []

        def held(name, error=None):
            def save():
                calls.append((name, db.current_server()))
                if error:
                    raise error
            return SimpleNamespace(save=save)
        state.held.update({('a', ''): held('a', sqlite3.OperationalError('database is locked')),
                           ('b', ''): held('b'), (None, 'sensors'): held('sensors')})
        with patch.dict(state.servers, {'a': {}, 'b': {}}, clear=True):
            for path, saved in (('/api/dashboard?tab=Performance&server=a', ['a', 'sensors']),
                                ('/api/dashboard?tab=Hardware', ['a', 'sensors']),  # the first server is the default
                                ('/api/dashboard?tab=Hardware&server=b', ['b', 'sensors']),
                                ('/api/raw?table=engine_1s&server=b', ['b', 'sensors']),
                                ('/api/now?server=a', [])):  # asked every second, and it reads no stored readings
                calls.clear()
                with self.assertLogs(state.log, 'WARNING') if 'a' in saved else contextlib.nullcontext():
                    self.get(path)
                self.assertEqual(calls, [(name, '') for name in saved], path)  # outside the scope of any server

    def test_large_responses_are_gzipped_when_the_browser_accepts_it(self):
        def fetch(path, encoding):
            req = urllib.request.Request(self.base + path, headers={'Accept-Encoding': encoding} if encoding else {})
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.headers.get('Content-Encoding'), r.headers.get('Vary'), r.read()
        with patch.object(server, 'GZIP_MIN_BYTES', 100):
            encoding, vary, body = fetch('/api/dashboard?tab=Settings', 'gzip, deflate')
            self.assertEqual((encoding, vary), ('gzip', 'Accept-Encoding'))
            self.assertEqual(json.loads(gzip.decompress(body))['tab'], 'Settings')
            self.assertIsNone(fetch('/api/dashboard?tab=Settings', None)[0])
            self.assertIsNone(fetch('/api/dashboard?tab=Settings', 'br')[0])
        with patch.object(server, 'GZIP_MIN_BYTES', 10**9):  # small bodies are sent as they are
            self.assertIsNone(fetch('/api/dashboard?tab=Settings', 'gzip')[0])

    def test_a_client_outside_the_local_network_gets_403_on_every_method(self):
        with patch.object(server, 'is_lan', return_value=False):
            self.assertEqual(self.get('/api/servers')[0], 403)
            self.assertIn(b'local network', self.get('/')[2])
            self.assertEqual(self.post({'cents_per_kwh': 1})[0], 403)
        self.assertEqual(self.get('/api/servers')[0], 200)

    def test_lan_only_off_answers_any_address(self):
        self.httpd.lan_only = False
        with patch.object(server, 'is_lan', return_value=False):
            self.assertEqual(self.get('/api/servers')[0], 200)

    def test_which_addresses_are_on_the_local_network(self):
        for address in ('127.0.0.1', '10.1.2.3', '172.16.0.9', '172.31.255.1', '192.168.1.20', '169.254.3.4', '::1',
                        'fd12:3456::1', 'fe80::1%eth0', '::ffff:192.168.0.5'):
            self.assertTrue(server.is_lan(address), address)
        for address in ('8.8.8.8', '172.32.0.1', '100.64.1.1', '2606:4700::1111', '::ffff:8.8.8.8', 'not an address', ''):
            self.assertFalse(server.is_lan(address), address)

    def test_every_route_answers(self):
        now = time.time()
        self.sample(now - 5, decode=10, running=1)
        self.add_requests(('e', 'r1', now - 2, json.dumps({'id': 'r1', 'at': now - 2, 'tps': 50, 'extra': 1})))
        with server.db.connect() as c:
            tiers.model_suffix(c, 'm')
        server.state.view('').latest_by_model['m'] = (now - 1, {'experts': {'n': 1}, 'kv_util': .5, 'version': '1'})
        self.add_estimates((now - 3, 1, [], 2, 3, 2, 90, None, None))
        for path in ('/', '/static/js/main.js', '/static/css/style.css', '/api', '/api/dashboard?tab=Hardware',
                     '/api/now?tab=Memory', '/api/raw', '/api/requests', '/api/live',
                     '/api/experts', '/api/kv', '/api/events', '/api/schema', '/api/settings',
                     '/api/compare?a_start=1&a_end=2&b_start=2&b_end=3', '/api/estimate-history', '/export'):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertIn('text/javascript', self.get('/static/js/main.js')[1])
        self.assertEqual(json.loads(self.get('/api/experts')[2])['data'], {'n': 1})
        self.assertEqual(json.loads(self.get('/api/kv')[2])['data'], {'kv_util': .5})
        raw = json.loads(self.get('/api/raw?limit=1')[2])
        self.assertEqual(raw['next_offset'], None)
        # 1-second rows: field means and peaks, null columns left out.
        self.assertEqual(raw['rows'][0]['data'], {'n': 1, 'n_active': 1, 'n_idle': 0, 'decode': 10, 'decode__max': 10,
                                                  'decode__on': 10, 'decode__non': 1, 'running': 1, 'running__max': 1})
        self.assertEqual(raw['rows'][0]['ts'], int(now - 5))
        self.assertEqual(json.loads(self.get('/api/schema')[2])['history_fields'], ['decode', 'running'])
        csv = self.get('/export')[2].decode()
        self.assertTrue(csv.startswith('at,ctx,id'))
        self.assertIn('r1', csv)
        compare = json.loads(self.get(f'/api/compare?a_start={now - 10}&a_end={now}&b_start=1&b_end=2')[2])
        self.assertEqual(compare['a']['requests'], 1)
        self.assertRegex(csv, r',,r1,,,,50\.0,,\r\n')  # also missing the cached count
        listed = json.loads(self.get('/api/requests')[2])['rows'][0]
        self.assertEqual((listed['epoch'], listed['data']['id'], listed['data']['tps']), ('e', 'r1', 50))
        self.assertNotIn('extra', listed['data'])  # only the stored number columns

    def test_raw_routes_read_one_model(self):
        now = time.time()
        with server.db.connect() as c:
            tiers.model_suffix(c, 'flashnext')
            tiers.model_suffix(c, 'other')
        self.add_requests(('e', 'r1', now - 3, json.dumps({'id': 'r1', 'at': now - 3, 'out': 5})),
                          ('e@other', 'r1', now - 2, json.dumps({'id': 'r1', 'at': now - 2, 'out': 7})))
        server.state.view('').latest_by_model.update({'flashnext': (now - 2, {'version': 'plain'}), 'other': (now - 1, {'version': 'other'})})
        # Without `model`: the live routes cover every model, the stored ones the model that finished a request last.
        self.assertEqual(json.loads(self.get('/api/live')[2]),
                         {'ts': now - 1, 'data': {'version': 'plain'}})
        self.assertEqual(self.get('/export')[2].decode().count(',7,'), 1)
        self.assertEqual(json.loads(self.get('/api/live?model=flashnext')[2])['data']['version'], 'plain')
        self.assertEqual(json.loads(self.get('/api/live?model=other')[2])['data']['version'], 'other')
        self.assertEqual(self.get('/export?model=other')[2].decode().count('r1'), 1)
        compare = json.loads(self.get(f'/api/compare?a_start={now - 10}&a_end={now}&b_start=1&b_end=2&model=other')[2])
        self.assertEqual(compare['a']['output_tokens'], 7)
        self.assertEqual(self.get('/api/live?model=nope')[0], 400)

    def test_settings_log_route_gives_values_in_effect_and_changes(self):
        now = time.time()
        self.insert('settings_log', (now - 7200, 'gpu', 'gpu.2f:00.power_cap_w', '300'),
                    (now - 60, 'gpu', 'gpu.2f:00.power_cap_w', '250'))
        body = json.loads(self.get('/api/settings-log')[2])
        self.assertEqual([(r['key'], r['value']) for r in body['in_effect']], [('gpu.2f:00.power_cap_w', 300)])
        self.assertEqual([r['value'] for r in body['rows']], [250])
        self.assertIn('settings-log', json.loads(self.get('/api/schema')[2])['routes'])

    def test_config_versions_and_diff(self):
        self.insert('config_files', ('/c.yaml', 10.5, 'aa', 'tp: 1\n'), ('/c.yaml', 20.5, 'bb', 'tp: 2\n'))
        self.insert('settings_log', (1, 'engine', 'engine.version', '"2.8.0"'),
                    (2, 'config', 'engine.image', '"stilldeadcode/radiance:latest"'))
        analysis = json.loads(self.get('/api/dashboard?tab=Analysis')[2])
        self.assertEqual([v['ts'] for v in analysis['config_files']], [20.5, 10.5])
        self.assertEqual(analysis['config_diff']['lines'], ['@@ -1 +1 @@', '-tp: 1', '+tp: 2'])
        diff = json.loads(self.get('/api/config-diff?path=/c.yaml&after=10.5')[2])
        self.assertEqual((diff['before'], diff['lines']), (None, ['@@ -0,0 +1 @@', '+tp: 1']))
        self.assertEqual(json.loads(self.get('/api/config-diff?path=/c.yaml&after=10.5&before=20.5')[2])['before'], 20.5)
        for bad in ('/api/config-diff?path=/c.yaml', '/api/config-diff?after=1', '/api/config-diff?path=/c.yaml&after=3'):
            self.assertEqual(self.get(bad)[0], 400, bad)
        self.assertEqual(json.loads(self.get('/api/dashboard?tab=Analysis&hours=1')[2])['config_diff']['after'], 20.5)

    def test_no_config_versions_means_no_diff(self):
        analysis = json.loads(self.get('/api/dashboard?tab=Analysis')[2])
        self.assertEqual((analysis['config_files'], analysis.get('config_diff')), ([], None))

    def test_errors_are_json_with_status(self):
        for path, status in (('/missing', 404), ('/api/missing', 404), ('/static/../server.py', 404),
                             ('/api/dashboard?tab=Nope', 400), ('/api/raw?limit=x', 400), ('/api/raw?start=5&end=1', 400),
                             ('/api/compare?a_start=2&a_end=1', 400)):
            code, kind, body = self.get(path)
            self.assertEqual(code, status, path)
            self.assertIn('error', json.loads(body))
        with patch.object(server.query, 'dashboard', side_effect=RuntimeError('boom')), \
                patch.object(server.log, 'exception'):
            self.assertEqual(self.get('/api')[0], 500)
        with patch.object(server.query, 'dashboard', side_effect=BrokenPipeError()), \
                patch.object(server.log, 'exception') as logged:
            with self.assertRaises(Exception):
                self.get('/api')  # connection closed without a response
            self.assertFalse(logged.called)

    def test_estimate_history_paginates_with_components(self):
        self.add_estimates((100, 1, [{'device': 'a', 'watts': 1}], 2, 3, 2, 90, 10, 11, {'ram': 15.75}),
                    (101, 1, [], 2, 3, 2, 90, 10, 11))
        data = json.loads(self.get('/api/estimate-history?start=0&end=200&limit=1')[2])
        self.assertEqual((len(data['rows']), data['next_offset']), (1, 1))
        self.assertEqual(data['rows'][0]['components']['ram'], 15.75)
        self.assertEqual(data['rows'][0]['gpus'][0]['device'], 'a')

    def test_a_user_can_add_a_change_to_the_settings_log(self):
        change = {'ts': 100, 'key': 'harness', 'value': 'pi'}
        self.assertEqual(self.post(change, path='/api/settings-log'), (200, {'ok': True}))
        rows = json.loads(self.get('/api/settings-log?start=0&end=200')[2])['rows']
        self.assertEqual(rows, [{'ts': 100.0, 'source': 'user', 'key': 'harness', 'value': 'pi'}])
        self.assertEqual(self.post({'ts': 100}, path='/api/settings-log')[0], 400)
        old = {'ts': 100, 'key': 'harness'}
        self.assertEqual(self.post({**change, 'value': 'code', 'old': old}, path='/api/settings-log')[0], 200)
        self.assertEqual(json.loads(self.get('/api/settings-log?start=0&end=200')[2])['rows'][0]['value'], 'code')
        self.assertEqual(self.post({'delete': old}, path='/api/settings-log')[0], 200)
        status, body = self.post({'delete': old}, path='/api/settings-log')
        self.assertEqual((status, 'not there' in body['error']), (400, True))
        self.assertEqual(self.post([], path='/api/settings-log')[0], 400)
        self.assertEqual(self.post(change, {'Origin': 'http://evil.invalid'}, path='/api/settings-log')[0], 403)
        self.assertEqual(self.post(change, path='/api/settings-log?server=nope')[0], 404)

    def test_settings_validation(self):
        self.assertEqual(self.post({'cents_per_kwh': 12.5})[0], 200)
        self.assertEqual(db.setting('cents_per_kwh'), 12.5)
        self.assertEqual(self.post({}, {'Origin': 'http://evil.invalid'})[0], 403)
        self.assertEqual(self.post({'a': 1}, {'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.post(None, raw=b'')[0], 400)
        self.assertEqual(self.post(None, raw=b'{bad')[0], 400)
        self.assertEqual(self.post({}, path='/api/other')[0], 404)
        for bad in ({'bad': 1}, {}, [], {'power_sensor': 'missing'}, {'power_sensor': 5}, {'cents_per_kwh': -1},
                    {'historical_labels': []}, {'chart_limits': {'decode': [5, 1]}}, {'chart_limits': {'other': [0, 1]}},
                    {'chart_limits': {'decode': [0, None]}}, {'gpu_map': {}},
                    {'estimate_gpu_count': 0},
                    {'hidden_setting_keys': 'cpu'}, {'hidden_setting_keys': ['a', 'a']},
                    {'hidden_setting_keys': ['']}, {'hidden_setting_keys': [5]}, {'request_plot_max': 7},
                    {'request_plot_max': '500'}, {'request_plot_max': True}):
            status, body = self.post(bad)
            self.assertEqual(status, 400, bad)
            self.assertTrue(body['error'])
        for good in ({'power_sensor': 's1'}, {'power_sensor': ''}, {'historical_labels': {'old': '2.4.1'}},
                     {'chart_limits': {'decode': [0, 500]}}, {'chart_limits': {}}, {'estimate_efficiency_pct': None},
                     {'hidden_setting_keys': ['cpu.c2_disabled']}, {'hidden_setting_keys': []}, {'request_plot_max': 500},
                     {'request_plot_max': 20000}):
            self.assertEqual(self.post(good)[0], 200, good)

    def test_a_power_meter_can_be_tried_before_it_is_saved(self):
        meter = {'type': 'shelly', 'url': '10.0.0.5', 'auth': 'digest', 'secret': 'hunter2'}
        path = '/api/power-meter/test'
        with patch('illuminate.meters.HttpMeter.fetch', return_value={'apower': 5, 'output': True}):
            self.assertEqual(self.post(meter, path=path),
                             (200, {'reply': {'apower': 5, 'output': True}, 'fields': [{'path': ['apower'], 'value': 5}]}))
        with patch('illuminate.meters.HttpMeter.fetch', side_effect=server.meters.MeterError('Cannot reach the meter')):
            self.assertEqual(self.post(meter, path=path), (502, {'error': 'Cannot reach the meter'}))
        self.assertEqual(self.post({**meter, 'type': 'x'}, path=path)[0], 400)
        self.assertEqual(self.post(meter, {'Origin': 'http://evil.invalid'}, path=path)[0], 403)
        self.assertIsNone(db.setting('power_meter'))
        self.assertEqual(self.post({'power_sensor': 'meter:network', 'power_meter': {**meter, 'power_path': ['apower']}})[0], 200)
        self.assertNotIn(b'hunter2', self.get('/api/settings')[2] + self.get('/api/dashboard?tab=Settings')[2])

    def test_settings_database_error_returns_json_500(self):
        locked = server.sqlite3.OperationalError('database is locked')
        with patch.object(server.db, 'save_settings', side_effect=locked), self.assertLogs(server.log):
            status, body = self.post({'cents_per_kwh': 12.5})
        self.assertEqual((status, body['error']), (500, 'database is locked'))

    def test_stream_sends_data_and_keepalives(self):
        with urllib.request.urlopen(self.base + '/api/stream', timeout=5) as r:
            first = r.readline() + r.readline()
            state.stream.notify()
            lines = b''
            while b'keepalive' not in lines:
                lines += r.readline()
        self.assertTrue(first.startswith(b'data: '))
        self.assertIn(b': keepalive', lines)

    def test_live_stream_sends_each_published_state(self):
        with urllib.request.urlopen(self.base + '/api/live-stream', timeout=5) as r:
            first = r.readline()
            state.view('').live.publish({'running': 1, 'requests': [{'id': 7}]})
            second = b''
            while not second.startswith(b'data: {'):
                second = r.readline()
        self.assertTrue(first.startswith(b'data: '))
        self.assertEqual(json.loads(second[len(b'data: '):]), {'running': 1, 'requests': [{'id': 7}]})

    def test_stream_ends_quietly_when_client_disconnects(self):
        class Broken:
            def write(self, data):
                raise BrokenPipeError()

        handler = server.Handler.__new__(server.Handler)
        handler.wfile = Broken()
        handler.send_response = handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        self.assertIsNone(handler._stream())
        self.assertIsNone(handler._stream(state.view('').live))
