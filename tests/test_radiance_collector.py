import dataclasses
import io
import json
import math
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from illuminate import config, db, keepalive, state, tiers
from illuminate.adapters.radiance import collector as engine
from tests.helpers import DbTest, Stop

KEY = b'k' * 32


def cfg(**values):
    """A Config. `values` are fields of the Radiance entry in servers.json, as servers.build sets them."""
    return dataclasses.replace(config.load({'DB': '/tmp/x.db'}), **{'api_key': 'secret', **values})


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeStop:
    """A stop event for poll_forever: set after `rounds` waits. Records each wait."""

    def __init__(self, rounds):
        self.rounds, self.waits = rounds, []

    def is_set(self):
        return len(self.waits) >= self.rounds

    def wait(self, seconds):
        self.waits.append(seconds)


class ConfigTests(unittest.TestCase):
    def test_the_dashboard_listens_on_every_interface_for_the_local_network_by_default(self):
        c = config.load({})
        self.assertEqual((c.bind, c.lan_only), ('0.0.0.0', True))
        for off in ('0', 'false', 'No', ' off '):
            self.assertFalse(config.load({'LAN_ONLY': off}).lan_only, off)
        self.assertTrue(config.load({'LAN_ONLY': '1'}).lan_only)
        self.assertEqual(config.load({'BIND': '127.0.0.1'}).bind, '127.0.0.1')

    def test_defaults_and_required_key(self):
        c = cfg()
        self.assertEqual((c.engine_url, c.port, c.engine_config_path), ('http://127.0.0.1:8000', 8001, None))
        self.assertEqual(c.live_interval_s, 0.2)
        self.assertEqual(cfg(live_interval_s=2).live_interval_s, 2)


class SanitizeTests(unittest.TestCase):
    def test_redacts_secret_keys_and_fingerprints_text(self):
        self.assertEqual(engine.sanitize_config({'token': 's', 'nested': {'threads': 2}}, KEY),
                         {'token': '[redacted]', 'nested': {'threads': 2}})
        self.assertEqual(engine.sanitize_config([1, True, None], KEY), [1, True, None])
        one = engine.sanitize_config({'model': 'model-one', 'password': 'p'}, KEY)
        two = engine.sanitize_config({'model': 'model-two', 'password': 'p'}, KEY)
        self.assertNotEqual(one['model'], two['model'])
        self.assertNotIn('model-one', str(one))
        self.assertEqual(one['password'], '[redacted]')
        self.assertEqual(engine.sanitize_config({'max_tokens': 5}, KEY), {'max_tokens': 5})

    def test_config_comes_from_the_engine_response_only(self):
        self.assertEqual(engine.config_snapshot({'config': {'threads': 4}}), ({'threads': 4}, 'engine live response'))
        self.assertEqual(engine.config_snapshot({}), (None, None))
        self.assertEqual(engine.config_snapshot({'config': 'text'}), (None, None))

    def test_c2_state_counts_disabled_cpus(self):
        with tempfile.TemporaryDirectory() as d:
            for i, value in enumerate(('1', '0', '1')):
                os.makedirs(f'{d}/cpu{i}')
                with open(f'{d}/cpu{i}/disable', 'w') as f:
                    f.write(value)
            os.makedirs(f'{d}/cpu9/disable')  # unreadable entry is skipped but counted
            self.assertEqual(engine.c2_state(d + '/cpu*/disable'), (2, 4))


class CollectorTests(DbTest):
    """The one engine poll, against scripted /history responses."""

    def setUp(self):
        super().setUp()
        self.now = 1797700000.0
        self.replies, self.calls = [], []
        state.reset_views()
        self.resident_patch = patch.object(engine, 'resident_models', return_value=set())
        self.resident = self.resident_patch.start()
        self.fleet = patch.object(engine, 'engine_status', return_value={}).start()
        self.addCleanup(patch.stopall)

    def live(self, model='flashnext'):
        """The newest live-stream snapshot of `model`."""
        return state.view('').live.value['models'][model]

    def payload(self, now):
        return {'t': [now - 20, now - 3, now - 2, 'bad'],
                'c': {'running': [1, 2, 3, 4], 'decode': [100, 120, 130, 140], 'short': [1], 'label': 'x'},
                'live': {'started_at': 'fixture', 'version': '2.8.0', 'running': 2, 'steps_decode': 7, 'prompt': 'x',
                         'requests': [{'id': 'active', 'age_s': 8, 'text': 'drop me'}, {'id': 'noage'}, 'bad'],
                         'config': {'threads': 4}},
                'requests': [{'id': 'done', 'at': (now - 3) * 1000, 'tps': 60, 'text': 'x'}, {'id': 'bad'}, 'junk']}

    def urlopen(self, req, timeout):
        self.calls.append((req, timeout))
        return Reply(json.dumps(self.replies.pop(0)).encode())

    def poll(self, collector, reply, at):
        """One poll that receives `reply` at client time `at`."""
        self.replies.append(reply)
        self.addCleanup(collector.db.close)
        with patch.object(keepalive.Client, 'open', self.urlopen), \
                patch.object(engine.time, 'time', return_value=at), \
                patch.object(engine, 'c2_state', return_value=(1, 2)):
            collector.poll()

    def since(self, call=-1):
        return float(self.calls[call][0].full_url.split('since=')[1])

    def test_first_poll_catches_up_and_stores_everything(self):
        now = self.now
        self.sample(now - 100, running=1)
        before = state.view('').live.revision
        self.poll(engine.Collector(cfg(), KEY, 'flashnext'), self.payload(now), now)
        req, timeout = self.calls[0]
        self.assertEqual(self.since(), math.floor(now - 100) + 1 - engine.OVERLAP_S)
        self.assertEqual((timeout, req.get_header('Authorization')), (engine.CATCH_UP_TIMEOUT_S, 'Bearer secret'))
        # Whole seconds before the newest reading's second; that second waits for the next reading.
        self.assertEqual(self.sql('SELECT ts, n, running, decode FROM engine_1s WHERE ts>?', now - 50),
                         [(math.floor(now - 20), 1, 1, 100), (math.floor(now - 3), 1, 2, 120)])
        self.assertEqual(self.sql("SELECT tps, ttft, pf FROM requests WHERE id='done'"), [(60, None, None)])
        self.assertNotIn('data', [r[1] for r in self.sql('PRAGMA table_info(requests)')])  # only number columns: no text kept
        # The start comes from the engine time of the snapshot (the newest reading), not the client clock.
        self.assertEqual(self.sql('SELECT * FROM observations'), [('fixture', 'active', now - 2, now - 10)])
        self.assertEqual(self.sql('SELECT ts, version, steps_decode FROM engine_meta'), [(now, '2.8.0', 7)])
        self.assertEqual(json.loads(self.sql("SELECT data FROM config WHERE epoch='fixture'")[0][0])['threads'], 4)
        self.assertEqual(self.sql('SELECT source FROM config_sources'), [('engine live response',)])
        self.assertEqual(state.view('').latest['requests'], [{'id': 'active', 'age_s': 8}, {'id': 'noage'}])
        self.assertNotIn('prompt', state.view('').latest)
        self.assertEqual((state.view('').latest['c2_disabled'], state.view('').status['ok'], state.view('').status['last']), (1, True, now))
        self.assertEqual(state.view('').live.revision, before + 1)
        self.assertEqual(self.live()['t'], now - 2)
        self.assertEqual(state.view('').live.value['interval'], 0.2)

    def test_cache_uses_the_finished_count_or_the_last_observation_of_that_request(self):
        now = self.now
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.reading(collector, 0, requests=[{'id': i, 'prompt': 80, 'cached': 40} for i in range(4)])
        self.poll(collector, {'t': [now + 1], 'live': {'started_at': 'e'}, 'requests': [
            {'id': 0, 'at': now + .5, 'prompt': 80},
            {'id': 1, 'at': now + .5, 'prompt': 80, 'cached': 0},
            {'id': 2, 'at': now - 1, 'prompt': 80},
            {'id': 3, 'at': now + .5, 'prompt': 10},
            {'id': 4, 'at': now + .5, 'prompt': 80, 'cached': -1},
        ]}, now + 1)
        self.assertEqual(self.sql('SELECT id, cached FROM requests ORDER BY id'),
                         [(0, 40), (1, 0), (2, None), (3, None), (4, None)])

    def test_later_polls_ask_only_for_newer_readings_and_skip_repeats(self):
        now = self.now
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.poll(collector, self.payload(now), now)
        live_before, rows_before = state.view('').live.revision, self.sql('SELECT count(*) FROM engine_meta')
        # Nothing new since the newest reading: the engine has not sampled again.
        self.poll(collector, {'t': [], 'c': {}, 'live': self.payload(now)['live'], 'requests': []}, now + .1)
        self.assertEqual(self.since(), now - 2)
        self.assertEqual(self.calls[-1][1], engine.LIVE_TIMEOUT_S)
        self.assertEqual((state.view('').live.revision, self.sql('SELECT count(*) FROM engine_meta')), (live_before, rows_before))
        # The next reading completes the pending second. It waits for the next write, but the live state does not.
        second = math.floor(now - 2)
        self.poll(collector, {'t': [second + 1.1], 'c': {'running': [9], 'decode': [10]},
                              'live': {'started_at': 'fixture', 'requests': []}}, now + .3)
        self.assertEqual(self.since(), now - 2)
        self.assertEqual(self.sql('SELECT n, running FROM engine_1s WHERE ts=?', second), [])
        self.assertEqual(self.live()['t'], second + 1.1)
        self.assertEqual(state.view('').live.revision, live_before + 1)
        self.assertEqual(self.sql('SELECT count(*) FROM engine_meta'), rows_before)  # run data waits for STORE_S

    def seconds(self):
        return [ts - math.floor(self.now) for ts, in self.sql('SELECT ts FROM engine_1s ORDER BY ts')]

    def reading(self, collector, offset, at=None, **live):
        reply = {'t': [self.now + offset], 'c': {'running': [1]}, 'live': {'started_at': 'e', 'requests': [], **live}}
        self.poll(collector, reply, self.now + (offset if at is None else at))

    def test_complete_seconds_are_written_together_every_few_seconds_and_none_is_lost(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        with patch.object(engine.tiers, 'write', wraps=tiers.write) as write:
            for i in range(2 * tiers.WRITE_S + 1):
                self.reading(collector, i)
        self.assertEqual(write.call_count, 2)
        self.assertEqual(self.seconds(), list(range(2 * tiers.WRITE_S)))

    def test_a_save_writes_the_complete_seconds_from_another_thread_and_the_poll_goes_on(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        collector.held.save()  # nothing held yet
        for i in range(3):
            self.reading(collector, i)
        thread = threading.Thread(target=collector.held.save)
        thread.start()
        thread.join(5)
        self.assertEqual(self.seconds(), [0, 1])  # second 2 can still get readings
        for i in range(3, tiers.WRITE_S + 1):
            self.reading(collector, i)
        self.assertEqual(self.seconds(), list(range(tiers.WRITE_S)))

    def test_a_save_does_not_wait_for_a_poll_that_holds_the_readings(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        for i in range(3):
            self.reading(collector, i)
        with collector.held.lock, patch.object(state, 'SAVE_WAIT_S', .01):
            thread = threading.Thread(target=collector.held.save)
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.seconds(), [])

    def test_the_next_poll_comes_just_after_the_next_reading(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.assertEqual(collector.wait(self.now), .2)  # no reading yet
        collector.cursor = self.now
        for age, wait in ((.01, .22), (.15, .08), (.22, engine.AGAIN_S), (.39, engine.AGAIN_S),  # late: ask again soon
                          (.5, .2), (-1, .2)):  # the engine takes fewer readings, or has another clock
            self.assertAlmostEqual(collector.wait(self.now + age), wait, 6, age)
        slow = engine.Collector(cfg(live_interval_s=1), KEY, 'flashnext')
        slow.cursor = self.now
        self.assertEqual(slow.wait(self.now + .01), 1)  # the user chose fewer polls

    def test_a_running_poll_offers_its_save_and_a_stopped_one_does_not(self):
        collector, offered = engine.Collector(cfg(server_id='rad'), KEY, 'flashnext'), []
        with patch.object(collector, 'poll', side_effect=lambda: offered.append(dict(state.held))):
            engine.poll_forever(collector, FakeStop(1))
        self.assertEqual(offered, [{('rad', 'flashnext'): collector.held}])
        self.assertEqual(state.held, {})

    def test_a_clock_set_back_does_not_stop_the_writes(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        for i in range(3):
            self.reading(collector, i)
        self.reading(collector, 3, at=-3600)
        self.assertEqual(self.seconds(), [0, 1, 2])

    def test_held_seconds_are_written_while_the_engine_adds_no_readings(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        for i in range(3):
            self.reading(collector, i)
        self.assertEqual(self.seconds(), [])
        self.poll(collector, {'t': [], 'live': None}, self.now + tiers.WRITE_S)
        self.assertEqual(self.seconds(), [0, 1])

    def test_held_seconds_are_written_when_the_engine_goes_down(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        for i in range(3):
            self.reading(collector, i)
        collector.failed(self.now + 2 + engine.STALE_S - .1)
        self.assertEqual(self.seconds(), [])
        with patch.object(engine.tiers, 'write', side_effect=sqlite3.OperationalError('database is locked')):
            collector.failed(self.now + 2 + engine.STALE_S)  # must not end the poll thread
        collector.failed(self.now + 3 + engine.STALE_S)
        self.assertEqual(self.seconds(), [0, 1])

    def test_a_failed_write_keeps_the_held_seconds_and_opens_a_new_connection(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        for i in range(3):
            self.reading(collector, i)
        with patch.object(engine.tiers, 'write', side_effect=sqlite3.OperationalError('disk I/O error')), \
                self.assertRaises(sqlite3.OperationalError):
            self.reading(collector, tiers.WRITE_S)
        self.reading(collector, tiers.WRITE_S + .2)
        self.assertEqual(self.seconds(), [0, 1, 2])

    def test_a_stopped_poll_writes_what_it_holds_and_closes_its_connections(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        for i in range(3):
            self.reading(collector, i)
        with patch.object(collector.db, 'close', wraps=collector.db.close) as closed, \
                patch.object(collector.http, 'close') as http_closed:
            engine.poll_forever(collector, FakeStop(0))
        self.assertEqual(self.seconds(), [0, 1, 2])
        self.assertTrue(closed.called and http_closed.called)

    def test_run_data_is_stored_every_few_seconds_and_dashboards_hear_at_most_once_a_second(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        notified = state.stream.revision
        for i, at in enumerate((0, .5, 1.2, engine.STORE_S + .1)):
            reply = {'t': [self.now + i], 'c': {'running': [1]}, 'live': {'started_at': 'e', 'requests': []}}
            self.poll(collector, reply, self.now + at)
        self.assertEqual(self.sql('SELECT ts FROM engine_meta'), [(self.now,), (self.now + engine.STORE_S + .1,)])
        self.assertEqual(state.stream.revision, notified + 3)

    def test_wait_is_recorded_once_the_first_token_gives_it(self):
        # Wait = ttft - prefill_s, both from the engine clock; the engine sends them only after the first token.
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        t = self.now
        snapshots = [{'id': 'r1', 'age_s': .5}, {'id': 'r1', 'age_s': 1.0, 'ttft_s': .75, 'prefill_s': .25},
                     {'id': 'r1', 'age_s': 1.2, 'ttft_s': .75, 'prefill_s': .25}]
        for i, r in enumerate(snapshots):
            self.poll(collector, {'t': [t + i * .2], 'live': {'started_at': 'fx', 'requests': [r]}}, t + i * .2 + .05)
        self.assertEqual(self.sql('SELECT * FROM observations'), [('fx', 'r1', t, t - .5)])
        self.assertEqual(self.sql('SELECT * FROM request_waits'), [('fx', 'r1', t + .2, .5)])

    def test_a_failed_write_fetches_the_same_response_again(self):
        now = self.now
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.poll(collector, self.payload(now), now)
        nxt = {'t': [now - 1.5, now - .5], 'c': {'running': [5, 6]},
               'live': {'started_at': 'fixture', 'requests': [{'id': 'r2', 'age_s': .3}]},
               'requests': [{'id': 'later', 'at': now - 1.5, 'tps': 50}]}
        with patch.object(engine, 'record_starts', side_effect=sqlite3.OperationalError('database is locked')), \
                self.assertRaises(sqlite3.OperationalError):
            self.poll(collector, nxt, now + .1)
        self.poll(collector, nxt, now + .2)
        self.assertEqual(self.since(-1), self.since(-2))  # the cursor did not move past the lost response
        self.assertEqual(self.calls[-1][1], engine.CATCH_UP_TIMEOUT_S)  # a failed poll may leave a gap to fetch
        self.assertEqual(self.sql("SELECT count(*) FROM requests WHERE id='later'"), [(1,)])
        self.assertEqual(self.sql("SELECT id FROM observations WHERE id='r2'"), [('r2',)])
        collector.held.write(math.floor(now - .5))
        self.assertEqual(self.sql('SELECT n FROM engine_1s WHERE ts=?', math.floor(now - 2)), [(2,)])

    def test_an_engine_restart_fetches_the_new_engine_history_from_the_start(self):
        now = self.now
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.poll(collector, self.payload(now), now)
        # The restarted engine's clock is behind the cursor, so `since` filtered out all of its readings.
        self.poll(collector, {'t': [], 'live': {'started_at': 'restarted', 'requests': []}}, now + .1)
        self.assertEqual(self.sql('SELECT n, running FROM engine_1s WHERE ts=?', math.floor(now - 2)), [(1, 3)])
        self.poll(collector, {'t': [100.5], 'c': {'running': [7]},
                              'live': {'started_at': 'restarted', 'requests': [{'id': 'active', 'age_s': .2}]}},
                  now + .2)
        self.assertEqual((self.since(), self.calls[-1][1]), (0, engine.CATCH_UP_TIMEOUT_S))
        self.assertEqual(self.sql("SELECT ts FROM observations WHERE epoch='restarted'"), [(100.5,)])
        self.poll(collector, {'t': [101.5], 'live': {'started_at': 'restarted', 'requests': []}}, now + .3)
        self.assertEqual((self.since(), self.calls[-1][1]), (100.5, engine.LIVE_TIMEOUT_S))

    def test_a_response_without_live_state_keeps_the_last_engine_epoch(self):
        now = self.now
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.poll(collector, self.payload(now), now)
        self.poll(collector, {'t': [now - 1], 'live': None,
                              'requests': [{'id': 'late', 'at': now - 1, 'tps': 1}]}, now + .1)
        self.assertEqual(self.sql("SELECT epoch FROM requests WHERE id='late'"), [('fixture',)])

    def test_a_down_engine_clears_the_running_requests_once_they_are_stale(self):
        now = self.now
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.poll(collector, self.payload(now), now)
        before = state.view('').live.revision
        collector.failed(now + engine.STALE_S - .1)  # a short blip keeps the rows
        self.assertEqual(state.view('').live.revision, before)
        for i in range(2):
            collector.failed(now + engine.STALE_S + i)
        self.assertEqual(state.view('').live.revision, before + 1)  # cleared once
        self.assertEqual(self.live()['requests'], [])
        # Engine time moves on from the last snapshot (now - 2) by the client time since the last good poll.
        self.assertEqual(self.live()['t'], now - 2 + engine.STALE_S)

    def test_a_second_model_has_its_own_tables_epochs_and_live_rows(self):
        now = self.now
        first = engine.Collector(cfg(), KEY, 'flashnext')
        other = engine.Collector(cfg(), KEY, 'other')
        self.poll(first, self.payload(now), now)
        self.poll(other, self.payload(now), now + .01)
        self.assertIn('model=other', self.calls[-1][0].full_url)
        self.assertEqual((first.m, other.m), ('', '_m2'))
        self.assertEqual(state.view('').latest['running'], 4)  # the tiles add up every model
        self.assertEqual(self.sql('SELECT count(*) FROM engine_1s_m2'), self.sql('SELECT count(*) FROM engine_1s'))
        self.assertEqual(self.sql("SELECT epoch FROM requests WHERE id='done' ORDER BY epoch"),
                         [('fixture',), ('fixture@other',)])
        self.assertEqual(self.sql("SELECT epoch FROM observations ORDER BY epoch"),
                         [('fixture',), ('fixture@other',)])
        self.assertEqual(self.sql('SELECT epoch FROM engine_meta ORDER BY epoch'), [('fixture',), ('fixture@other',)])
        self.assertEqual(self.sql('SELECT epoch FROM config ORDER BY epoch'), [('fixture',), ('fixture@other',)])
        self.assertEqual(self.sql("SELECT count(*) FROM settings_log WHERE source='engine'"), [(2,)])  # one engine: logged once
        self.assertEqual(set(state.view('').live.value['models']), {'flashnext', 'other'})
        self.assertEqual(self.live('other')['requests'], [{'id': 'active', 'age_s': 8}, {'id': 'noage'}])

    def test_resident_models_reads_the_engine_model_list(self):
        models = {'data': [{'id': 'a', 'state': 'resident'}, {'id': 'b', 'state': 'parked'}, {'state': 'resident'}, 'x']}
        self.resident_patch.stop()
        with patch.object(engine.urllib.request, 'urlopen', return_value=Reply(json.dumps(models).encode())) as call:
            self.assertEqual(engine.resident_models(cfg()), {'a'})
        self.assertTrue(call.call_args.args[0].full_url.endswith('/v1/models'))

    def test_resident_models_record_each_models_context_limit_for_the_page(self):
        models = {'data': [{'id': 'a', 'state': 'resident', 'max_model_len': 180000},
                           {'id': 'b', 'state': 'resident', 'max_model_len': 'x'}, {'id': 'c', 'state': 'resident'}]}
        self.resident_patch.stop()
        self.addCleanup(lambda: state.view('').limits.clear())
        with patch.object(engine.urllib.request, 'urlopen', return_value=Reply(json.dumps(models).encode())):
            engine.resident_models(cfg())
        self.assertEqual(state.view('').limits, {'a': 180000})
        state.publish_live(state.view(''), 'a', {'t': 1, 'requests': []}, .25)
        self.assertEqual(state.view('').live.value['limits'], {'a': 180000})

    def test_a_new_radiance_model_feeds_the_tiles_although_an_old_one_owns_the_plain_tables(self):
        with db.connect() as c:
            engine.tiers.model_suffix(c, 'flashnext')  # registered by an earlier model, now gone
        collector = engine.Collector(cfg(), KEY, 'other')
        self.poll(collector, self.payload(self.now), self.now)
        self.assertEqual((collector.m, collector.first), ('_m2', False))
        self.assertEqual(self.sql("SELECT epoch FROM requests WHERE id='done'"), [('fixture@other',)])
        self.assertEqual(state.view('').latest['requests'][0]['id'], 'active')
        self.assertEqual(state.view('').latest['running'], 2)
        self.assertTrue(state.view('').status['ok'])
        self.assertEqual(self.sql("SELECT count(*) FROM settings_log WHERE source='engine'"), [(2,)])

    def test_poll_forever_reports_each_new_failure_once_and_slows_down(self):
        errors = [OSError('connection refused'), OSError('connection refused'), OSError('timed out')]

        def urlopen(*args, **kwargs):
            raise errors.pop(0)
        collector = engine.Collector(cfg(live_interval_s=0.25), KEY, 'flashnext')
        state.publish_live(state.view(''), 'flashnext', {'t': 1, 'requests': []}, .25)
        notified, stop = state.stream.revision, FakeStop(3)
        with patch.object(keepalive.Client, 'open', urlopen), \
                patch.object(engine.Collector, 'failed') as failed, \
                self.assertLogs(engine.log, 'WARNING') as logs:
            engine.poll_forever(collector, stop)
        self.assertEqual(stop.waits, [0.25, 0.5, 1.0])
        self.assertEqual(failed.call_count, 3)
        self.assertFalse(state.view('').status['ok'])
        self.assertIn('timed out', state.view('').status['error'])
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(state.stream.revision, notified + 2)
        self.assertNotIn('flashnext', state.view('').live.value['models'])  # stopped: its rows leave the card

    def test_poll_forever_clears_the_error_after_a_good_poll(self):
        replies = [OSError('down'), {'t': [], 'live': None}, OSError('down')]

        def urlopen(*args, **kwargs):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return Reply(json.dumps(reply).encode())
        other = engine.Collector(cfg(), KEY, 'other')
        stop = FakeStop(3)
        with patch.object(keepalive.Client, 'open', urlopen), self.assertLogs(engine.log, 'WARNING') as logs:
            engine.poll_forever(other, stop)
        self.assertEqual(len(logs.output), 2)  # the same error again after a recovery is news
        self.assertEqual(stop.waits, [0.2, 0.2, 0.2])
        self.assertEqual(state.view('').status['model_errors'], {})
        stop = FakeStop(8)
        with patch.object(keepalive.Client, 'open', side_effect=OSError('down')):
            engine.poll_forever(engine.Collector(cfg(), KEY, 'flashnext'), stop)
        self.assertEqual(stop.waits[-1], engine.BACKOFF_MAX_S)

    def test_one_failing_model_does_not_mark_the_server_down_while_another_answers(self):
        view = state.view('')
        view.status.update(ok=True, last=engine.time.time(), error=None)
        with patch.object(keepalive.Client, 'open', side_effect=OSError('down')), \
                patch.object(engine, 'model_error') as recorded, self.assertLogs(engine.log, 'WARNING'):
            engine.poll_forever(engine.Collector(cfg(), KEY, 'flashnext'), FakeStop(1))
        self.assertTrue(view.status['ok'])
        self.assertEqual(recorded.call_args_list[0].args[1:], ('flashnext', 'down'))

    def test_collect_forever_starts_a_thread_per_served_model_and_stops_unloaded_ones(self):
        self.resident.side_effect = [{'a', 'b'}, OSError('models down'), {'a'}]
        threads = []

        class Thread:
            def __init__(self, target, args, daemon, name):
                threads.append((name, args[0], args[1]))

            def start(self):
                pass
        with patch.object(engine.threading, 'Thread', Thread), \
                patch.object(engine.time, 'sleep', side_effect=[None, None, Stop]), self.assertRaises(Stop), \
                self.assertLogs(engine.log, 'WARNING') as logs:
            engine.collect_forever(cfg())
        self.assertEqual([(name, c.m) for name, c, _ in threads], [('engine a', ''), ('engine b', '_m2')])
        self.assertEqual([stop.is_set() for _, _, stop in threads], [False, True])
        self.assertEqual(state.view('').status['model_errors'], {})
        self.assertIn('models down', logs.output[0])

    def run_collect_forever(self, passes=1):
        """The thread names that collect_forever starts in `passes` passes."""
        started = []

        class Thread:
            def __init__(self, target, args, daemon, name):
                started.append(name)

            def start(self):
                pass

            def is_alive(self):
                return False
        with patch.object(engine.threading, 'Thread', Thread), \
                patch.object(engine.time, 'sleep', side_effect=[None] * (passes - 1) + [Stop]), self.assertRaises(Stop):
            engine.collect_forever(cfg())
        return started

    def test_a_model_that_is_gone_is_not_polled_although_it_owns_the_plain_tables(self):
        with db.connect() as c:
            tiers.model_suffix(c, 'old')
        self.resident.return_value = {'a'}
        self.assertEqual(self.run_collect_forever(), ['engine a'])

    def test_an_alias_is_not_polled_as_a_model_of_its_own(self):
        self.resident.return_value = {'a', 'default'}
        self.fleet.return_value = {'models': [{'id': 'a', 'aliases': ['default']}, 'junk']}
        self.assertEqual(self.run_collect_forever(), ['engine a'])

    def test_old_samples_are_pruned_for_models_that_are_no_longer_loaded(self):
        now = engine.time.time()
        for resident in ({'a'}, set()):
            with db.connect() as c:
                m = tiers.model_suffix(c, 'gone')
                tiers.write(c, [(int(now) - 40 * tiers.DAY, {'decode': 1})], now, m=m)
            self.resident.return_value = resident
            self.run_collect_forever()
            self.assertEqual(self.sql(f'SELECT count(*) FROM engine_1s{m}'), [(0,)], resident)
            self.assertEqual(self.sql(f'SELECT count(*) FROM engine_5s{m}'), [(1,)], resident)

    def test_a_prune_that_fails_does_not_stop_the_polls(self):
        self.resident.return_value = {'a'}
        with patch.object(engine.tiers, 'prune', side_effect=sqlite3.OperationalError('database is locked')), \
                self.assertLogs(engine.log, 'WARNING') as logs:
            with db.connect() as c:
                tiers.model_suffix(c, 'gone')
            self.assertEqual(self.run_collect_forever(), ['engine a'])
        self.assertIn('database is locked', logs.output[0])

    def test_an_engine_with_nothing_loaded_still_shows_as_up(self):
        self.resident.return_value = set()
        self.fleet.return_value = {'version': '3.3.0', 'uptime_s': 9, 'models': []}
        self.assertEqual(self.run_collect_forever(), [])
        view = state.view('')
        self.assertEqual((view.latest, view.status['ok']), ({'version': '3.3.0', 'uptime_s': 9}, True))

    def test_an_unreachable_engine_with_nothing_loaded_shows_as_down(self):
        self.resident.side_effect = OSError('refused')
        with self.assertLogs(engine.log, 'WARNING'):
            self.run_collect_forever()
        view = state.view('')
        self.assertEqual((view.latest, view.status['ok'], view.status['error']), ({}, False, 'refused'))

    def test_collect_forever_retries_a_collector_it_could_not_create(self):
        self.resident.return_value = {'b', 'c'}
        with patch.object(engine.db, 'fingerprint_key', side_effect=[OSError('database is locked'), KEY, KEY]), \
                self.assertLogs(engine.log, 'WARNING') as logs:
            names = self.run_collect_forever(passes=2)
        self.assertEqual(names, ['engine c', 'engine b'])
        self.assertIn('database is locked', logs.output[0])

    def test_a_returning_model_waits_for_its_old_thread_to_end(self):
        self.resident.side_effect = [{'other'}, set(), {'other'}, {'other'}]
        started, alive = [], [True, False]

        class Thread:
            def __init__(self, target, args, daemon, name):
                self.name = name

            def start(self):
                started.append(self.name)

            def is_alive(self):
                return alive.pop(0)
        with patch.object(engine.threading, 'Thread', Thread), \
                patch.object(engine.time, 'sleep', side_effect=[None, None, None, Stop]), self.assertRaises(Stop):
            engine.collect_forever(cfg())
        # Loop 3 skips 'other' while its stopped thread still runs; loop 4 starts a new one.
        self.assertEqual(started, ['engine other', 'engine other'])

    def test_a_stopped_poll_takes_its_model_off_the_tiles(self):
        now = self.now
        first, other = (engine.Collector(cfg(), KEY, m) for m in ('flashnext', 'other'))
        self.poll(first, self.payload(now), now)
        self.poll(other, self.payload(now), now + .01)
        engine.poll_forever(other, FakeStop(0))
        self.assertEqual(state.view('').latest['running'], 2)
        self.assertEqual(set(state.view('').latest_by_model), {'flashnext'})
        engine.poll_forever(first, FakeStop(0))
        self.assertEqual(state.view('').latest, {})

    def test_several_models_add_up_their_load_and_keep_the_engine_figures(self):
        a = {'running': 1, 'decode_tps': 10, 'kv_tokens_used': 10, 'kv_tokens_total': 100, 'kv_util': .1,
             'draft_accept': .2, 'kv_dropped': {'host': {'ttl': 1}}, 'uptime_s': 50, 'version': '3',
             'requests': [{'id': '1'}]}
        b = {'running': 2, 'decode_tps': 5, 'kv_tokens_used': 70, 'kv_tokens_total': 100, 'kv_util': .7,
             'draft_accept': .4, 'kv_dropped': {'host': {'ttl': 2}}, 'uptime_s': 50, 'version': '3',
             'experts': {'n_layers': 1}, 'requests': [{'id': '2'}]}
        total = state.combined([a, b])
        self.assertEqual((total['running'], total['decode_tps'], total['kv_tokens_used'], total['kv_util']), (3, 7.5, 80, .4))
        self.assertAlmostEqual(total['draft_accept'], .3)
        # A speed averages the models that are working: an idle one does not halve it.
        self.assertEqual(state.combined([{'prefill_tps': 8}, {'prefill_tps': 0}])['prefill_tps'], 8)
        self.assertEqual(state.combined([{'prefill_tps': 0}, {'prefill_tps': 0}])['prefill_tps'], 0)
        self.assertEqual(total['kv_dropped'], {'host': {'ttl': 3}})
        self.assertEqual((total['uptime_s'], total['version'], total['experts']), (50, '3', {'n_layers': 1}))
        self.assertEqual(total['requests'], [{'id': '1'}, {'id': '2'}])
        self.assertEqual(a['kv_dropped'], {'host': {'ttl': 1}})  # the inputs are left as they were
        self.assertIs(state.combined([a]), a)
        self.assertEqual(state.combined([]), {})
        self.assertNotIn('kv_util', state.combined([{'running': 1}, {'running': 1}]))
        # A figure no model reports stays empty, and one of mixed kinds is taken from the first.
        self.assertEqual(state.combined([{'draft_accept': None, 'running': 'x'}, {'running': 2}]),
                         {'draft_accept': None, 'running': 'x'})

    def test_engine_status_reads_the_fleet_and_is_empty_when_it_cannot(self):
        patch.stopall()
        with patch.object(engine.urllib.request, 'urlopen', return_value=Reply(b'{"live": {"version": "3"}}')) as call:
            self.assertEqual(engine.engine_status(cfg()), {'version': '3'})
        self.assertIn('/history?since=', call.call_args.args[0].full_url)
        for reply in (OSError('403'), ValueError('not JSON')):
            with patch.object(engine.urllib.request, 'urlopen', side_effect=reply):
                self.assertEqual(engine.engine_status(cfg()), {})
        with patch.object(engine.urllib.request, 'urlopen', return_value=Reply(b'[1]')):
            self.assertEqual(engine.engine_status(cfg()), {})

    def test_model_errors_are_replaced_not_changed(self):
        engine.model_error(state.view(''), 'a', 'down')
        before = state.view('').status['model_errors']
        engine.model_error(state.view(''), 'b', 'down')
        engine.model_error(state.view(''), 'a', None)
        self.assertEqual(before, {'a': 'down'})  # a reader that holds the old dict never sees it change
        self.assertEqual(state.view('').status['model_errors'], {'b': 'down'})

    def test_wait_needs_consistent_engine_times(self):
        self.assertIsNone(engine.wait_s({'age_s': 1, 'ttft_s': .2, 'prefill_s': .5}))  # prefill longer than ttft
        self.assertIsNone(engine.wait_s({'age_s': 1, 'ttft_s': .2}))
        self.assertEqual(engine.wait_s({'age_s': 1, 'ttft_s': .2, 'prefill_s': .2}), 0)

    def test_a_closed_model_clears_the_running_requests_once(self):
        collector = engine.Collector(cfg(), KEY, 'flashnext')
        self.poll(collector, {'t': [self.now], 'live': {'started_at': 'e', 'requests': [{'id': 'r', 'age_s': 1}]}},
                  self.now)
        before = state.view('').live.revision
        for i in range(3):
            self.poll(collector, {'t': [], 'live': None}, self.now + 1 + i)
        self.assertEqual(state.view('').live.revision, before + 1)
        self.assertEqual((self.live()['requests'], self.live()['t']), ([], self.now + 1))
        self.poll(collector, {'t': [self.now + 5], 'live': {'started_at': 'e', 'requests': []}}, self.now + 5)
        self.assertFalse(collector.closed)

    def test_store_run_without_epoch_or_config(self):
        now = self.now
        with db.connect() as c:
            engine.store_run(c, {'config': {'threads': 4}}, {}, now, KEY, 'unknown')
            engine.store_run(c, {}, {}, now + 5, KEY, 'unknown')
        self.assertEqual(self.sql('SELECT count(*) FROM config'), [(0,)])


class DbTests(DbTest):
    def test_schema_and_settings_defaults(self):
        names = {r[0] for r in self.sql("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({'requests', 'markers', 'estimate', 'engine_1s', 'engine_5s', 'engine_1m'} <= names)
        self.assertEqual(db.setting('estimate_board_w'), 5)
        db.save_settings({'estimate_board_w': 30})
        self.assertEqual(db.settings()['estimate_board_w'], 30)
        self.assertEqual(len(db.fingerprint_key()), 32)

    def test_init_accepts_bare_filename_and_entry_point_imports(self):
        cwd = os.getcwd()
        os.chdir(self._tmp.name)
        try:
            db.init('bare.db')
            self.assertTrue(os.path.exists(os.path.join(self._tmp.name, 'bare.db')))
        finally:
            os.chdir(cwd)
        import illuminate.__main__ as entry
        self.assertTrue(callable(entry.main))

    def test_connect_requires_init(self):
        with patch.object(db, '_path', None):
            with self.assertRaises(RuntimeError):
                db.connect()


if __name__ == '__main__':
    unittest.main()
