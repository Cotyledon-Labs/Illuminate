"""servers.json, the per-server store and the poll loop for servers other than Radiance."""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from illuminate import adapter, config, db, polling, query, server, servers, state
from illuminate.adapter import Adapter, ServerEntry


def cfg_in(folder, **env):
    values = {'DB': os.path.join(folder, 'history.db'), **env}
    return config.load(values)


class Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        state.servers.clear()
        state.paths.clear()

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rows, name='servers.json'):
        with open(os.path.join(self.dir, name), 'w') as f:
            f.write(rows if isinstance(rows, str) else json.dumps(rows))


class ConfigTests(Tmp):
    def test_servers_file_sits_beside_the_database(self):
        self.assertEqual(cfg_in(self.dir).servers_path, os.path.join(self.dir, 'servers.json'))



class LoadTests(Tmp):
    def load(self, rows, **env):
        self.write(rows)
        return servers.load(cfg_in(self.dir), env)

    def good(self, **change):
        return {'id': 'llama', 'type': 'llamacpp', 'url': 'http://h:8080/', **change}

    def test_without_the_file_the_start_is_refused_with_a_way_out(self):
        with self.assertRaisesRegex(ValueError, 'servers.json not found. Run ./setup.sh'):
            servers.load(cfg_in(self.dir))

    def test_an_entry_with_a_key_from_the_environment(self):
        [entry] = self.load([self.good(api_key_env='K', local=False, options={'interval_s': 1})], K='secret')
        self.assertEqual((entry.id, entry.type, entry.url, entry.api_key, entry.local, entry.options),
                         ('llama', 'llamacpp', 'http://h:8080', 'secret', False, {'interval_s': 1}))

    def test_a_server_is_local_unless_the_entry_says_otherwise(self):
        self.assertTrue(self.load([self.good()])[0].local)

    def test_bad_files_name_the_problem(self):
        cases = [
            ('{', 'servers.json'),
            ('{}', 'must hold a list'),
            ([], 'at least one server'),
            (['x'], 'entry 1: must be an object'),
            ([self.good(extra=1)], "unknown field 'extra'"),
            ([self.good(id='Bad Id')], 'id must be'),
            ([self.good(), self.good()], 'used twice'),
            ([self.good(type='nope')], 'type must be one of'),
            ([self.good(url='ftp://h')], 'url must start with http'),
            ([self.good(url='http://')], 'url must start with http'),
            ([self.good(url=5)], 'url must start with http'),
            ([self.good(options=[])], 'options must be an object'),
            ([self.good(local='yes')], 'local must be true or false'),
            ([self.good(type='radiance', options={'interval_s': 0.01})], 'interval_s must be a number of seconds from 0.05 to 10'),
            ([self.good(type='radiance', options={'interval_s': 11})], 'interval_s must be a number'),
            ([self.good(type='radiance', options={'interval_s': True})], 'interval_s must be a number'),
            ([self.good(type='radiance', options={'config_file': 'rel/engine.yaml'})], 'config_file must be an absolute path'),
            ([self.good(api_key_env='MISSING')], 'MISSING is not set'),
            ([self.good(id='a', type='radiance'), self.good(id='b', type='radiance')], 'only one radiance'),
        ]
        for rows, message in cases:
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                self.load(rows)

    def test_the_example_file_in_the_repository_loads(self):
        example = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'servers.example.json')
        with open(example) as f:
            self.write(f.read())
        entries = servers.load(cfg_in(self.dir), {'RADIANCE_API_KEY': 'k', 'STRATA_API_KEY': 's', 'BASALT_API_KEY': 'b'})
        self.assertEqual(sorted(e.type for e in entries), sorted(adapter.available()))

    def test_a_missing_file_is_not_an_error_but_an_unreadable_one_is(self):
        os.mkdir(os.path.join(self.dir, 'servers.json'))
        with self.assertRaisesRegex(ValueError, 'servers.json'):
            servers.load(cfg_in(self.dir))


class BuildTests(Tmp):
    def test_other_types_get_their_entry(self):
        entry = ServerEntry('o', 'ollama', 'http://h:1')
        built = servers.build(entry, cfg_in(self.dir))
        self.assertEqual((built.type, built.entry), ('ollama', entry))

    def test_radiance_gets_the_entry_values_in_its_config(self):
        entry = ServerEntry('r', 'radiance', 'http://r:9', 'k2', True, {'model': 'm2'})
        built = servers.build(entry, cfg_in(self.dir))
        self.assertEqual((built.cfg.engine_url, built.cfg.api_key, built.cfg.model), ('http://r:9', 'k2', 'm2'))

    def test_radiance_takes_its_polling_and_config_file_from_the_options(self):
        entry = ServerEntry('r', 'radiance', 'http://r:9', options={'interval_s': 0.5, 'config_file': '/etc/e.yaml'})
        built = servers.build(entry, cfg_in(self.dir))
        self.assertEqual((built.cfg.live_interval_s, built.cfg.engine_config_path), (0.5, '/etc/e.yaml'))
        plain = servers.build(ServerEntry('r', 'radiance', 'http://r:9'), cfg_in(self.dir))
        self.assertEqual((plain.cfg.live_interval_s, plain.cfg.engine_config_path), (0.2, None))

    def test_radiance_without_a_key_or_model_gets_no_key_and_finds_the_model_itself(self):
        entry = ServerEntry('r', 'radiance', 'http://r:9')
        built = servers.build(entry, cfg_in(self.dir))
        self.assertEqual((built.cfg.api_key, built.cfg.model), ('', ''))

    def test_public_url_drops_the_password(self):
        self.assertEqual(servers.public_url('http://u:p@h:1/x'), 'http://h:1/x')
        self.assertEqual(servers.public_url('http://h:1'), 'http://h:1')


class FakeServer(Adapter):
    type = 'fake'

    def __init__(self, snaps=(), caps=('models',)):
        self.snaps, self.caps = list(snaps), caps

    def poll(self):
        item = self.snaps.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def probe(self):
        if isinstance(self.caps, Exception):
            raise self.caps
        return frozenset(self.caps)


def counters(out=0, decode_s=0, prompt=0, prompt_s=0, offered=0, accepted=0):
    return {'output_tokens': out, 'decode_seconds': decode_s, 'prompt_tokens': prompt, 'prompt_seconds': prompt_s,
            'drafts_offered': offered, 'drafts_accepted': accepted}


def snap(ts, **more):
    return {'time': ts, 'server': {'version': 'v1', 'started_at': 1000.0}, **more}


def slot(i, state='idle', prompt=None, cached=None, generated=None):
    return {'slot': i, 'state': state, 'prompt': prompt, 'cached': cached, 'generated': generated, 'tps': None,
            'context': 4096}


def stopping(stop, polls):
    """Make stop.wait record the wait and end the loop after `polls` of them. Returns the list of waits."""
    waits = []

    def wait(seconds):
        waits.append(seconds)
        if len(waits) >= polls:
            stop.set()

    stop.wait = wait
    return waits


class ReadingTests(unittest.TestCase):
    def test_rates_come_from_the_change_of_the_counters(self):
        before = snap(10, counters=counters(100, 2, 1000, 4, 10, 5))
        now = snap(12, counters=counters(300, 4, 1600, 6, 30, 20), queue={'running': 2, 'waiting': 1},
                   kv={'used_tokens': 50, 'capacity_tokens': 200})
        self.assertEqual(polling.make_reading(now, before),
                         {'decode': 100, 'prefillRate': 300, 'accept': .75, 'running': 2, 'waiting': 1,
                          'kvTokUsed': 50, 'kvTokCap': 200})

    def test_idle_counters_give_a_zero_decode_and_no_prefill_rate(self):
        before = snap(10, counters=counters(100, 2, 1000, 4))
        self.assertEqual(polling.make_reading(snap(12, counters=counters(100, 2, 1000, 4)), before), {'decode': 0.0})

    def test_a_restarted_or_first_counter_gives_no_rate(self):
        self.assertEqual(polling.make_reading(snap(10, counters=counters(5, 1)), None), {})
        self.assertEqual(polling.make_reading(snap(12, counters=counters(5, 1)),
                                                snap(10, counters=counters(900, 50))), {})

    def test_running_comes_from_the_slots_when_the_queue_is_missing(self):
        reading = polling.make_reading(snap(10, slots=[slot(0, 'busy'), slot(1), slot(2, 'decode')]), None)
        self.assertEqual(reading, {'running': 2})

    def test_cards_become_numbered_gpu_columns(self):
        cards = [{'index': 0, 'power': 200, 'temp': 60, 'util': 90}, {'index': '1', 'power': 150},
                 {'index': None, 'power': 1}, {'index': True, 'power': 1}]
        self.assertEqual(polling.make_reading(snap(10, cards=cards), None),
                         {'power0': 200, 'temp0': 60, 'busy0': 90, 'power1': 150})


class SlotTests(unittest.TestCase):
    def test_unreported_cache_is_unknown(self):
        slots = polling.Slots()
        slots.update([slot(0, 'decode', 10, None, 1)], 1)
        _, finished = slots.update([slot(0)], 2)
        self.assertIsNone(finished[0]['cached'])

    def test_a_request_runs_then_finishes_when_its_slot_turns_idle(self):
        slots = polling.Slots()
        running, finished = slots.update([slot(0, 'busy', 100, 20, 0), slot(1)], 10)
        self.assertEqual((len(running), finished), (1, []))
        self.assertEqual((running[0]['id'], running[0]['state'], running[0]['age_s'], running[0]['computed']), ('0-1', 'prefill', 0, 20))
        running, _ = slots.update([slot(0, 'busy', 100, 20, 8), slot(1)], 12)
        self.assertEqual((running[0]['state'], running[0]['computed'], running[0]['ttft_s']), ('decode', 100, 2))
        slots.update([slot(0, 'busy', 100, 20, 20), slot(1)], 14)
        running, finished = slots.update([slot(0), slot(1)], 16)
        self.assertEqual(running, [])
        self.assertEqual(finished, [{'id': '0-1', 'at': 16, 'duration': 6, 'finish': None, 'prompt': 100, 'cached': 20,
                                     'out': 20, 'tps': 6.0, 'ttft': 2}])

    def test_a_request_first_seen_decoding_has_no_time_to_first_token(self):
        slots = polling.Slots()
        running, _ = slots.update([slot(0, 'decode', 100, 0, 5)], 10)
        self.assertNotIn('ttft_s', running[0])
        slots.update([slot(0, 'decode', 100, 0, 15)], 12)
        _, finished = slots.update([slot(0)], 14)
        self.assertEqual((finished[0]['ttft'], finished[0]['tps']), (None, 5.0))

    def test_a_request_seen_once_has_no_speed(self):
        slots = polling.Slots()
        slots.update([slot(0, 'decode', 100, 0, 5)], 10)
        _, finished = slots.update([slot(0)], 12)
        self.assertEqual((finished[0]['tps'], finished[0]['out']), (None, 5))

    def test_a_slot_that_starts_over_between_polls_ends_the_old_request(self):
        slots = polling.Slots()
        slots.update([slot(0, 'decode', 100, 0, 50)], 10)
        running, finished = slots.update([slot(0, 'decode', 300, 0, 3)], 12)
        self.assertEqual([f['id'] for f in finished], ['0-1'])
        self.assertEqual(running[0]['id'], '0-2')

    def test_a_server_without_slots_has_no_requests(self):
        self.assertEqual(polling.Slots().update(None, 1), ([], []))

    def test_the_reported_phase_and_speed_are_kept(self):
        slots = polling.Slots()
        row = {**slot(0, 'preempted', 10, 0, 0), 'tps': 3}
        running, _ = slots.update([row], 5)
        self.assertEqual((running[0]['state'], running[0]['tps']), ('preempted', 3))


class RowTests(unittest.TestCase):
    def test_finished_requests_become_rows_with_number_columns_and_a_start(self):
        rows, starts = polling.request_rows([
            {'id': 'a', 'at': 100.0, 'duration': 4, 'prompt': 10, 'out': 5, 'ttft': .5, 'tps': 20},
            {'id': 'b', 'at': 100_000_000_000_000, 'prompt': 1},  # milliseconds
            {'at': 1.0}, {'id': 'c'}, 'junk'], 'e')
        self.assertEqual([r[:3] for r in rows], [('e', 'a', 100.0), ('e', 'b', 100_000_000_000.0)])
        self.assertEqual(rows[0][3:], (.5, 20, None, 15, 5, 10, None))  # ttft, tps, pf, ctx, out, prompt, cached
        self.assertEqual(starts, [('e', 'a', 100.0, 96.0)])


class LiveTests(unittest.TestCase):
    def test_the_live_state_has_the_names_of_radiances_live_response(self):
        s = snap(2000.0, kv={'used_tokens': 50, 'capacity_tokens': 200}, slots=[slot(0), slot(1)],
                 models=[{'id': 'm', 'context': 4096}])
        s['server']['started_at'] = 1_700_000_000.0
        live = polling.live_state({**s, 'time': 1_700_000_100.0}, {'running': 1, 'decode': 7.0}, [{'id': 'x'}])
        self.assertEqual((live['running'], live['decode_tps'], live['max_num_seqs'], live['kv_util'], live['uptime_s'],
                          live['version'], live['requests']), (1, 7.0, 2, .25, 100, 'v1', [{'id': 'x'}]))
        self.assertNotIn('waiting', live)


class CollectorTests(Tmp):
    def setUp(self):
        super().setUp()
        db.init(os.path.join(self.dir, 'history.db'))
        state.reset_views()
        self.path = os.path.join(self.dir, 'srv.db')
        db.init_server(self.path)
        self.entry = ServerEntry('srv', 'fake', 'http://x:1')
        self.info = {'id': 'srv', 'capabilities': []}
        self.clock = [1_800_000_000.0]

    def collector(self, snaps, entry=None, host=lambda server, entry, now: []):
        collector = polling.Collector(FakeServer(snaps), entry or self.entry, self.info, self.path,
                                      clock=lambda: self.clock[0], host=host)
        self.addCleanup(collector.db.close)
        return collector

    def test_host_settings_are_read_every_30_seconds_and_a_failure_does_not_stop_the_poll(self):
        t = 1_800_000_000
        calls, results = [], [[], ['config: gone'], RuntimeError('boom'), []]

        def host(server, entry, now):
            calls.append((now, db.current_server()))
            result = results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        c = self.collector([], host=host)
        with patch.object(polling.log, 'exception'):
            for offset in (0, 1, 31, 62, 93):
                c.server.snaps = [snap(t + offset)]
                self.clock[0] = t + offset
                c.poll()
                if offset == 31:
                    self.assertEqual(state.view('srv').status['settings_error'], 'config: gone')
        self.assertEqual(calls, [(t, 'srv'), (t + 31, 'srv'), (t + 62, 'srv'), (t + 93, 'srv')])
        self.assertEqual(state.view('srv').status['settings_error'], None)
        remote = self.collector([snap(t + 200)], ServerEntry('srv', 'fake', 'http://x:1', local=False), host=host)
        self.clock[0] = t + 200
        remote.poll()
        self.assertEqual(len(calls), 4)  # a remote server has no host files

    def sql(self, statement, *args):
        with db.use('srv', self.path), db.connect() as c:
            return c.execute(statement, args).fetchall()

    def polls(self, collector, *snaps):
        collector.server.snaps = list(snaps)
        for item in snaps:
            self.clock[0] = item['time']
            collector.poll()

    def test_polls_fill_the_tier_tables_the_requests_the_meta_and_the_settings_log(self):
        t = 1_800_000_000
        c = self.collector([])
        c.server.snaps = [
            snap(t, counters=counters(0, 0), slots=[slot(0, 'decode', 50, 0, 3)], queue={'running': 1, 'waiting': 0},
                 config={'props.n_ctx': 4096}),
            snap(t + 1, counters=counters(100, 1), slots=[slot(0, 'decode', 50, 0, 9)], queue={'running': 1, 'waiting': 0}),
            snap(t + 2, counters=counters(300, 3), slots=[slot(0)], queue={'running': 0, 'waiting': 0}),
            snap(t + 3, counters=counters(300, 3), slots=[slot(0)], queue={'running': 0, 'waiting': 0}),
        ]
        self.polls(c, *[dict(s) for s in c.server.snaps])
        c.held.write(t + 3)
        self.assertEqual(self.sql('SELECT ts, decode FROM engine_1s ORDER BY ts'), [(t, None), (t + 1, 100), (t + 2, 100)])
        self.assertEqual(self.sql('SELECT id, out, cached FROM requests'), [('0-1', 9, 0)])
        self.assertEqual(self.sql('SELECT epoch, version FROM engine_meta'), [(1000, 'v1')])
        self.assertEqual(self.sql('SELECT source, key, value FROM settings_log'), [('server', 'props.n_ctx', '4096')])
        self.assertEqual(self.sql('SELECT model, suffix FROM models'), [('srv', '')])
        view = state.view('srv')
        self.assertEqual((view.latest['running'], view.status['ok'], self.info['ok']), (0, True, True))
        self.assertEqual(sorted(view.live.value['models']), ['srv'])
        self.assertEqual(view.latest_by_model['srv'][0], t + 3)

    def test_the_dashboard_reads_a_server_from_its_own_file_and_the_host_settings_from_history_db(self):
        t = 1_800_000_000
        c = self.collector([])
        rows = [snap(t + i, counters=counters(100 * i, i), queue={'running': 1, 'waiting': 0}) for i in range(8)]
        self.polls(c, *rows)
        c.held.save()  # the server does this before a chart request
        db.save_settings({'cents_per_kwh': 31})
        with db.use('srv', self.path):
            result = query.dashboard({'tab': 'Performance', 'end': str(t + 8), 'hours': '0.1'}, now=t + 8)
            self.assertEqual(db.setting('cents_per_kwh'), 31)
        self.assertEqual(result['charts']['decode']['stats']['mean'], 100)
        with db.connect() as host:
            self.assertEqual(host.execute('SELECT count(*) FROM engine_1s').fetchone(), (0,))

    def test_the_server_restart_keeps_the_counters_of_the_old_run_out_of_the_rates(self):
        t = 1_800_000_000
        c = self.collector([])
        a = snap(t, counters=counters(900, 50))
        b = snap(t + 1, counters=counters(5, 1))
        b['server'] = {'version': 'v1', 'started_at': 2000.0}
        d = snap(t + 2, counters=counters(105, 2))
        d['server'] = {'version': 'v1', 'started_at': 2000.0}
        c.server.snaps = [a, b, d]
        self.polls(c, a, b, d)
        self.assertEqual(c.epoch, '2000.0')
        self.assertEqual(c.before, d)

    def test_a_listed_request_beats_the_slot_guess(self):
        t = 1_800_000_000
        c = self.collector([])
        rows = [snap(t, slots=[slot(0, 'decode', 5, 0, 1)], requests=[{'id': 'r1', 'at': t, 'out': 1}]),
                snap(t + 1, slots=[slot(0)], requests=[])]
        self.polls(c, *rows)
        self.assertEqual(self.sql('SELECT id FROM requests'), [('r1',)])

    def test_finished_requests_keep_cache_and_only_unambiguous_model_names(self):
        t = 1_800_000_000
        first = {'id': 1, 'at': t, 'prompt': 50, 'cached': 25}
        second = {'id': 2, 'at': t + 1, 'prompt': 50, 'cached': 51}
        self.polls(self.collector([]), snap(t, models=[{'id': 'one'}], requests=[first]),
                   snap(t + 1, models=[{'id': 'one'}, {'id': 'two'}], requests=[first, second]))
        self.assertEqual(self.sql('SELECT model, cached FROM requests ORDER BY at'), [('one', 25), (None, None)])

    def test_a_failed_poll_is_reported_and_the_running_rows_leave_after_a_while(self):
        t = 1_800_000_000
        c = self.collector([])
        self.polls(c, snap(t, slots=[slot(0, 'decode', 5, 0, 1)]))
        self.assertEqual(len(state.view('srv').latest['requests']), 1)
        self.clock[0] = t + 2
        c.failed('boom')
        self.assertEqual((self.info['ok'], self.info['error'], state.view('srv').status['error']), (False, 'boom', 'boom'))
        self.assertEqual(len(c.snapshot['requests']), 1)  # too soon to know
        self.clock[0] = t + polling.STALE_S
        c.failed('boom')
        self.assertEqual(c.snapshot['requests'], [])
        self.assertEqual(state.view('srv').latest, {'requests': [], 'cards': [], 'models': []})

    def test_complete_seconds_are_written_together_every_few_seconds_and_none_is_lost(self):
        t = 1_800_000_000
        c = self.collector([])
        with patch.object(polling.tiers, 'write', wraps=polling.tiers.write) as write:
            self.polls(c, *[snap(t + i, queue={'running': 1}) for i in range(2 * polling.tiers.WRITE_S + 1)])
        self.assertEqual(write.call_count, 2)
        self.assertEqual(self.sql('SELECT ts FROM engine_1s ORDER BY ts'), [(t + i,) for i in range(2 * polling.tiers.WRITE_S)])

    def test_a_save_writes_the_complete_seconds_to_the_servers_own_file(self):
        t = 1_800_000_000
        c = self.collector([])
        c.held.save()  # nothing held yet
        self.polls(c, *[snap(t + i, queue={'running': 1}) for i in range(3)])
        c.held.save()
        self.assertEqual(self.sql('SELECT ts FROM engine_1s ORDER BY ts'), [(t,), (t + 1,)])
        self.polls(c, snap(t + 60, queue={'running': 1}))
        self.assertEqual(self.sql('SELECT ts FROM engine_1s ORDER BY ts'), [(t,), (t + 1,), (t + 2,)])

    def test_a_clock_set_back_does_not_stop_the_writes(self):
        t = 1_800_000_000
        c = self.collector([])
        self.polls(c, *[snap(at, queue={'running': 1}) for at in (t, t + 1, t - 3600, t - 3540)])
        self.assertEqual(self.sql('SELECT ts FROM engine_1s ORDER BY ts'), [(t - 3600,)])  # t and t + 1 wait for their time

    def test_held_seconds_are_written_when_the_server_goes_down(self):
        t = 1_800_000_000
        c = self.collector([])
        self.polls(c, *[snap(t + i, queue={'running': 1}) for i in range(3)])
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1s'), [(0,)])
        self.clock[0] = t + 2 + polling.STALE_S
        with patch.object(polling.tiers, 'write', side_effect=sqlite3.OperationalError('database is locked')):
            c.failed('down')  # must not end the poll thread
        c.failed('down')
        self.assertEqual(self.sql('SELECT ts FROM engine_1s ORDER BY ts'), [(t,), (t + 1,), (t + 2,)])

    def test_the_model_context_limit_goes_to_the_live_card(self):
        c = self.collector([])
        self.polls(c, snap(1_800_000_000, models=[{'id': 'm', 'context': 8192}, {'id': 'n', 'context': 4096}]))
        self.assertEqual(state.view('srv').limits, {'srv': 8192})


class LoopTests(Tmp):
    def test_collect_polls_until_stopped_backs_off_and_reports_each_error_once(self):
        class Fake:
            id, interval = 'srv', 2.0
            polls = 0

            def poll(self):
                self.polls += 1
                raise OSError('down')

            def failed(self, error):
                self.error = error

        fake, stop = Fake(), threading.Event()
        waits = stopping(stop, 4)
        with self.assertLogs(polling.log) as logs:
            polling.collect(fake, stop)
        self.assertEqual((fake.polls, fake.error, waits), (4, 'down', [2.0, 4.0, 8.0, 16.0]))
        self.assertEqual(len(logs.records), 1)

    def test_a_good_poll_resets_the_wait(self):
        class Fake:
            id, interval = 'srv', 2.0
            plan = [OSError('x'), None]

            def poll(self):
                if (step := self.plan.pop(0)) is not None:
                    raise step

            def failed(self, error):
                pass

        stop = threading.Event()
        waits = stopping(stop, 3)
        Fake.plan.append(None)
        with self.assertLogs(polling.log):
            polling.collect(Fake(), stop)
        self.assertEqual(waits, [2.0, 2.0, 2.0])

    def test_bad_options_fall_back_to_the_defaults(self):
        for options in ({}, {'interval_s': 0}, {'interval_s': -1}, {'interval_s': True}, {'interval_s': 'x'}):
            self.assertEqual(polling._interval(options, .5), .5, options)
        self.assertEqual(polling._interval({'interval_s': .25}, .5), .25)

    def test_probe_records_capabilities_or_the_error(self):
        info = {'capabilities': []}
        polling.probe(FakeServer(caps=('models', 'live_slots')), info)
        self.assertEqual(info['capabilities'], ['live_slots', 'models', 'requests', 'samples'])  # the slots show requests
        self.assertIsNone(info['probe_error'])
        info = {'capabilities': []}
        polling.probe(FakeServer(caps=('models', 'queue')), info)
        self.assertEqual(info['capabilities'], ['models', 'queue', 'samples'])
        polling.probe(FakeServer(caps=OSError('refused')), info)
        self.assertEqual(info['probe_error'], 'refused')
        self.assertEqual(info['capabilities'], ['models', 'queue', 'samples'])  # the last answer stays

    def test_probe_loop_retries_fast_until_it_answers_then_refreshes_slowly(self):
        info = {'capabilities': [], 'id': 'x'}
        server_ = FakeServer(caps=OSError('down'))
        stop = threading.Event()
        waits = stopping(stop, 3)
        record = stop.wait

        def wait(seconds):
            record(seconds)
            server_.caps = ('models',)  # it answers from the second probe on

        stop.wait = wait
        polling.probe_loop(server_, info, stop, retry=1, refresh=60)
        self.assertEqual(waits, [1, 60, 60])

    def test_the_threads_start_and_are_daemons(self):
        info = {'id': 'srv', 'capabilities': [], 'probe_error': None}
        path = os.path.join(self.dir, 'srv.db')
        server_ = FakeServer([snap(1.0)] * 50, caps=('models',))
        db.init(os.path.join(self.dir, 'history.db'))

        class OneRound(threading.Event):
            def wait(self, timeout=None):
                self.set()
                return True

        # Only the module's own events: Thread.start() waits on an Event too.
        with patch.object(polling, 'threading', SimpleNamespace(Event=OneRound, Thread=threading.Thread)):
            collector = polling.start_collector(server_, ServerEntry('srv', 'fake', 'http://x:1'), info, path)
            probe = polling.start_probe(server_, info)
            collector.join(2)
            probe.join(2)
        self.assertTrue(collector.daemon and probe.daemon)
        self.assertIn(('srv', ''), state.held)
        self.assertTrue(os.path.exists(path))


class StartAllTests(Tmp):
    def test_each_server_gets_status_a_probe_and_the_right_collector(self):
        cfg = cfg_in(self.dir)
        entries = [ServerEntry('rad', 'radiance', 'http://r:1', local=True),
                   ServerEntry('ol', 'ollama', 'http://u:p@o:2')]
        with patch.object(polling, 'start_probe', return_value='probe') as probe, \
                patch.object(polling, 'start_collector', return_value='collector') as collector, \
                patch('illuminate.adapters.radiance.RadianceAdapter.start', return_value=['r1', 'r2']):
            threads = servers.start_all(cfg, entries)
        self.assertEqual(threads, ['probe', 'r1', 'r2', 'probe', 'collector'])
        self.assertEqual(list(state.servers), ['rad', 'ol'])
        self.assertEqual(state.servers['ol']['url'], 'http://o:2')
        self.assertEqual(state.servers['rad']['local'], True)
        self.assertEqual(collector.call_args.args[0].type, 'ollama')
        self.assertEqual(collector.call_args.args[1], entries[1])
        self.assertEqual(state.paths, {'rad': cfg.db_path, 'ol': os.path.join(self.dir, 'ol.db')})
        self.assertEqual(probe.call_count, 2)


class ScopeTests(Tmp):
    def setUp(self):
        super().setUp()
        db.init(os.path.join(self.dir, 'history.db'))
        db.init_server(os.path.join(self.dir, 'b.db'))
        state.servers.update({'a': {'id': 'a'}, 'b': {'id': 'b'}})
        state.paths.update({'a': os.path.join(self.dir, 'history.db'), 'b': os.path.join(self.dir, 'b.db')})
        state.reset_views()

    def test_the_first_configured_server_is_the_default_and_its_name_picks_another(self):
        with server._scoped({}):
            self.assertEqual(db.current_server(), 'a')
        with server._scoped({'server': 'b'}):
            self.assertEqual((db.current_server(), db.current_path()), ('b', os.path.join(self.dir, 'b.db')))
        self.assertEqual(db.current_server(), '')

    def test_an_unknown_server_is_a_404(self):
        with self.assertRaises(server.HttpError) as ctx, server._scoped({'server': 'zz'}):
            pass
        self.assertEqual((ctx.exception.status, str(ctx.exception)), (404, "no server 'zz'"))

    def test_a_server_file_finds_the_host_tables_in_history_db(self):
        with db.connect() as c:
            c.execute("INSERT INTO powercap VALUES (1,1,50)")
        with db.use('b', state.paths['b']), db.connect() as c:
            self.assertEqual(c.execute('SELECT watts FROM powercap').fetchall(), [(50,)])
            self.assertEqual(c.execute('SELECT count(*) FROM requests').fetchone(), (0,))  # its own, not history.db's
            c.execute("INSERT INTO settings VALUES ('x','1')")
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT value FROM settings WHERE key='x'").fetchone(), ('1',))

    def test_live_state_follows_the_server_of_the_request(self):
        state.view('b').latest_by_model['b'] = (5, {'version': 'bee'})
        with server._scoped({'server': 'b'}):
            with db.connect() as c:
                c.execute("INSERT INTO models VALUES ('b','')")
            self.assertEqual(server.api_get('live', {'server': 'b'}), {'ts': 5, 'data': {'version': 'bee'}})
        with server._scoped({}):
            self.assertEqual(server.api_get('live', {}), {'ts': None, 'data': {}})

    def test_the_servers_route_keeps_the_order_of_servers_json(self):
        self.assertEqual([s['id'] for s in server.api_get('servers', {})['servers']], ['a', 'b'])


if __name__ == '__main__':
    unittest.main()
