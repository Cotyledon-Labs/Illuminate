"""The llama.cpp, Ollama, Strata and Basalt adapters, the HTTP helper and the Prometheus reader.

The fake replies are shaped from the handler code of each server,
not from a live server. Nothing here opens a socket.
"""
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from illuminate import adapter, prometheus
from illuminate.adapter import NotServed, ServerEntry, fetch, fetch_json, number, slot_state


class Reply(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.headers = type('H', (), {'items': lambda s: (headers or {}).items()})()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Server:
    """A fake server: `routes` maps 'path' or 'path?query' to a body, a (body, headers) pair or an HTTP status."""

    def __init__(self, routes):
        self.routes, self.requests = routes, []

    def __call__(self, request, timeout=None):
        url = request.full_url.split('//', 1)[1].split('/', 1)[1]
        path = '/' + url
        self.requests.append((request.get_method(), path, dict(request.header_items())))
        route = self.routes.get(path, self.routes.get(path.split('?')[0]))
        if route is None:
            route = 404
        if isinstance(route, int):
            raise urllib.error.HTTPError(request.full_url, route, 'x', {}, None)
        body, headers = route if isinstance(route, tuple) else (route, {})
        return Reply(body, headers)

    def use(self):
        return patch('urllib.request.urlopen', self)


def entry(kind, **kw):
    return ServerEntry(id=kind, type=kind, url='http://srv:1', **kw)


def make(kind, routes, **kw):
    server = Server(routes)
    return adapter.create(kind, entry(kind, **kw)), server


# ------------------------------------------------------------------ helpers

class HelperTests(unittest.TestCase):
    def test_number_accepts_finite_numbers_only(self):
        self.assertEqual(number(3), 3)
        self.assertEqual(number(2.5), 2.5)
        for bad in (None, True, 'x', float('nan'), float('inf')):
            self.assertIsNone(number(bad))

    def test_slot_state_names(self):
        self.assertEqual([slot_state(s) for s in ('idle', 'reading', 'prefill', 'decoding', 'generating', 'preempted')],
                         ['idle', 'prefill', 'prefill', 'decode', 'decode', 'preempted'])
        self.assertEqual(slot_state('anything else'), 'busy')
        self.assertEqual(slot_state(None), 'busy')

    def test_fetch_sends_get_with_the_key_and_lowercase_headers(self):
        server = Server({'/x': ({'a': 1}, {'Process-Start-Time-Unix': '5'})})
        with server.use():
            body, headers = fetch(entry('x', api_key='k'), '/x')
        self.assertEqual(json.loads(body), {'a': 1})
        self.assertEqual(headers, {'process-start-time-unix': '5'})
        method, path, sent = server.requests[0]
        self.assertEqual((method, path), ('GET', '/x'))
        self.assertEqual(sent['Authorization'], 'Bearer k')

    def test_fetch_sends_no_authorization_without_a_key(self):
        server = Server({'/x': {}})
        with server.use():
            fetch(entry('x'), '/x')
        self.assertNotIn('Authorization', server.requests[0][2])

    def test_optional_endpoint_that_is_missing_or_closed_is_not_served(self):
        for status in (401, 403, 404, 405, 501):
            with Server({'/x': status}).use():
                with self.assertRaises(NotServed):
                    fetch(entry('x'), '/x', optional=True)

    def test_required_endpoint_errors_are_raised(self):
        with Server({'/x': 404}).use():
            with self.assertRaises(urllib.error.HTTPError):
                fetch(entry('x'), '/x')
        with Server({'/x': 500}).use():
            with self.assertRaises(urllib.error.HTTPError):
                fetch(entry('x'), '/x', optional=True)  # a server error is not "not served"

    def test_a_huge_reply_is_refused(self):
        with patch.object(adapter, 'MAX_BODY', 10), Server({'/x': b'x' * 11}).use():
            with self.assertRaisesRegex(OSError, 'larger than 10 bytes'):
                fetch(entry('x'), '/x')

    def test_fetch_json_decodes(self):
        with Server({'/x': {'a': [1]}}).use():
            self.assertEqual(fetch_json(entry('x'), '/x'), {'a': [1]})

    def test_prometheus_reader(self):
        text = '''# HELP a x
# TYPE a counter
a{model_name="m1"} 3
a{model_name="m2"} 4 1700000000
b 2.5
c NaN
d +Inf
bad line here
e{x="has \\"quote\\""} 1
'''
        samples = prometheus.parse(text)
        self.assertEqual([(n, v) for n, _, v in samples], [('a', 3.0), ('a', 4.0), ('b', 2.5), ('e', 1.0)])
        self.assertEqual(prometheus.gauge(samples, 'a', model_name='m2'), 4.0)
        self.assertEqual(prometheus.gauge(samples, 'b'), 2.5)
        self.assertIsNone(prometheus.gauge(samples, 'a', model_name='zz'))
        self.assertEqual(prometheus.total(samples, 'a'), 7.0)
        self.assertIsNone(prometheus.total(samples, 'zz'))
        self.assertEqual(prometheus.parse('x notanumber'), [])


# ------------------------------------------------------------------ llama.cpp

PROPS = {'default_generation_settings': {'id': 0, 'n_ctx': 4096, 'params': {'temperature': 0.8, 'samplers': ['top_k']}},
         'total_slots': 2, 'model_alias': 'qwen', 'model_path': '/m/qwen.gguf', 'model_ftype': 'MOSTLY_Q4_K_M',
         'modalities': {'vision': False, 'audio': False}, 'endpoint_slots': True, 'endpoint_props': False,
         'endpoint_metrics': True, 'chat_template': 'SECRET TEMPLATE', 'build_info': 'b1-abc', 'is_sleeping': False}
LLAMA_MODELS = {'data': [{'id': 'qwen', 'meta': {'n_ctx': 4096, 'n_ctx_train': 32768}}, {'meta': {}}, 'junk']}
SLOTS = [{'id': 0, 'n_ctx': 4096, 'speculative': False, 'is_processing': True, 'id_task': 7, 'n_prompt_tokens': 120,
          'n_prompt_tokens_processed': 20, 'n_prompt_tokens_cache': 100, 'params': {},
          'next_token': [{'has_next_token': True, 'n_remain': -1, 'n_decoded': 15}],
          'prompt': 'PRIVATE PROMPT', 'generated': 'PRIVATE ANSWER'},
         {'id': 1, 'n_ctx': 4096, 'speculative': False, 'is_processing': False}, 'junk']
LLAMA_METRICS = '''# TYPE llamacpp:prompt_tokens_total counter
llamacpp:prompt_tokens_total 1000
llamacpp:prompt_tokens_cached_total 400
llamacpp:prompt_seconds_total 2.5
llamacpp:tokens_predicted_total 5000
llamacpp:tokens_predicted_seconds_total 50
llamacpp:requests_processing 1
llamacpp:requests_deferred 3
llamacpp:spec_decode_num_draft_tokens_total 80
llamacpp:spec_decode_num_accepted_tokens_total 60
'''


def llama_routes(**changes):
    routes = {'/health': {'status': 'ok'}, '/props': PROPS, '/v1/models': LLAMA_MODELS, '/slots': SLOTS,
              '/metrics': (LLAMA_METRICS.encode(), {'Process-Start-Time-Unix': '1700000000'})}
    routes.update(changes)
    return routes


def paths(server):
    """The paths a fake server was asked for, in order."""
    return [path.split('?')[0] for _, path, _ in server.requests]


class SlowReadTests(unittest.TestCase):
    """A repeat poll asks only for what changes fast: the slots, the counters and the live state."""

    def second_poll(self, kind, routes):
        a, server = make(kind, routes)
        clock = [100.0]
        with patch.object(a, 'now', side_effect=lambda: clock[0]), server.use():
            a.poll()
            first = len(server.requests)
            clock[0] += 1
            a.poll()
            second = paths(server)[first:]
            clock[0] += adapter.SLOW_S
            a.poll()
            third = paths(server)[first + len(second):]
        return paths(server)[:first], second, third

    def test_slow_reads_at_most_once_per_ttl_and_says_when_it_read(self):
        a = adapter.Adapter(entry('x'))
        reads, clock = [], [0.0]
        a.now = lambda: clock[0]
        self.assertEqual(a.slow('v', lambda: reads.append(1) or 'one'), ('one', True))
        clock[0] = adapter.SLOW_S - 1
        self.assertEqual(a.slow('v', lambda: reads.append(1) or 'two'), ('one', False))
        clock[0] = adapter.SLOW_S
        self.assertEqual(a.slow('v', lambda: reads.append(1) or 'two'), ('two', True))
        self.assertEqual(a.slow('v', lambda: reads.append(1) or 'three', ttl=0), ('three', True))
        self.assertEqual(len(reads), 3)

    def test_llamacpp_reads_props_and_models_only_now_and_then(self):
        first, second, third = self.second_poll('llamacpp', llama_routes())
        self.assertEqual(sorted(first), ['/metrics', '/props', '/slots', '/v1/models'])
        self.assertEqual(sorted(second), ['/metrics', '/slots'])
        self.assertEqual(sorted(third), ['/metrics', '/props', '/slots', '/v1/models'])

    def test_basalt_reads_health_status_and_drafts_only_now_and_then(self):
        first, second, third = self.second_poll('basalt', basalt_routes())
        self.assertEqual(sorted(second), ['/metrics', '/slots'])
        self.assertEqual({'/health', '/v1/status'} <= set(first), True)
        self.assertEqual(sorted(third), ['/health', '/metrics', '/metrics', '/slots', '/v1/status'])

    def test_strata_reads_the_big_metrics_reply_only_now_and_then(self):
        first, second, third = self.second_poll('strata', strata_routes())
        self.assertEqual(second, ['/v1/telemetry'])
        self.assertIn('/metrics', third)
        self.assertEqual(sorted(set(first)), ['/health', '/metrics', '/v1/status', '/v1/telemetry'])

    def test_strata_without_telemetry_reads_metrics_every_poll(self):
        _, second, _ = self.second_poll('strata', strata_routes(**{'/v1/telemetry': 404}))
        self.assertEqual(second, ['/v1/telemetry', '/metrics'])

    def test_ollama_reads_its_version_and_tags_only_now_and_then(self):
        first, second, third = self.second_poll('ollama', OLLAMA)
        self.assertEqual(second, ['/api/ps'])
        self.assertEqual(sorted(third), ['/api/ps', '/api/tags', '/api/version'])

    def test_each_server_type_has_a_poll_interval(self):
        kinds = adapter.available()
        self.assertEqual({k: c.interval_s for k, c in kinds.items() if k != 'radiance'},
                         {'basalt': .5, 'llamacpp': .5, 'ollama': 2.0, 'strata': .5})


class LlamaCppTests(unittest.TestCase):
    def test_probe_with_everything_on(self):
        a, server = make('llamacpp', llama_routes())
        with server.use():
            self.assertEqual(a.probe(), frozenset({'models', 'config_log', 'live_slots', 'samples', 'queue',
                                                   'speculation'}))

    def test_probe_follows_the_props_flags(self):
        props = {**PROPS, 'endpoint_slots': False, 'endpoint_metrics': False}
        a, server = make('llamacpp', llama_routes(**{'/props': props}))
        with server.use():
            self.assertEqual(a.probe(), frozenset({'models', 'config_log'}))

    def test_probe_fails_while_the_model_loads(self):
        a, server = make('llamacpp', llama_routes(**{'/health': 503}))
        with server.use():
            with self.assertRaises(OSError):
                a.probe()

    def test_poll(self):
        a, server = make('llamacpp', llama_routes())
        with patch.object(a, 'now', return_value=99.0), server.use():
            snap = a.poll()
        self.assertEqual(snap['time'], 99.0)
        self.assertEqual(snap['server'], {'version': 'b1-abc', 'started_at': 1700000000.0, 'state': 'ok'})
        self.assertEqual(snap['models'], [{'id': 'qwen', 'state': 'loaded', 'context': 4096, 'memory_bytes': None}])
        self.assertEqual(snap['slots'], [
            {'slot': 0, 'state': 'busy', 'prompt': 120, 'cached': 100, 'generated': 15, 'tps': None, 'context': 4096},
            {'slot': 1, 'state': 'idle', 'prompt': None, 'cached': None, 'generated': None, 'tps': None,
             'context': 4096}])
        self.assertEqual(snap['queue'], {'running': 1, 'waiting': 3})
        self.assertEqual(snap['counters'], {'prompt_tokens': 1000, 'cached_tokens': 400, 'output_tokens': 5000,
                                            'prompt_seconds': 2.5, 'decode_seconds': 50, 'drafts_offered': 80,
                                            'drafts_accepted': 60})
        self.assertEqual(snap['config']['props.total_slots'], 2)
        self.assertEqual(snap['config']['props.model_path'], '/m/qwen.gguf')
        self.assertEqual(snap['config']['props.modalities.vision'], False)
        self.assertEqual(snap['config']['props.n_ctx'], 4096)
        self.assertEqual(snap['config']['props.params.temperature'], 0.8)

    def test_no_prompt_or_answer_text_reaches_the_snapshot(self):
        a, server = make('llamacpp', llama_routes())
        with server.use():
            text = json.dumps(a.poll())
        for secret in ('PRIVATE PROMPT', 'PRIVATE ANSWER', 'SECRET TEMPLATE'):
            self.assertNotIn(secret, text)

    def test_next_token_may_be_an_object_and_a_slot_may_lack_it(self):
        rows = [{'id': 0, 'is_processing': True, 'next_token': {'n_decoded': 4}},
                {'id': 1, 'is_processing': True}]
        a, server = make('llamacpp', llama_routes(**{'/slots': rows}))
        with server.use():
            slots = a.poll()['slots']
        self.assertEqual([s['generated'] for s in slots], [4, None])

    def test_slots_and_metrics_that_disappear_are_left_out(self):
        a, server = make('llamacpp', llama_routes(**{'/slots': 501, '/metrics': 501}))
        with server.use():
            snap = a.poll()
        self.assertNotIn('slots', snap)
        self.assertNotIn('counters', snap)
        self.assertIsNone(snap['server']['started_at'])

    def test_flags_off_skip_the_requests_and_sleep_is_reported(self):
        props = {**PROPS, 'endpoint_slots': False, 'endpoint_metrics': False, 'is_sleeping': True}
        a, server = make('llamacpp', llama_routes(**{'/props': props}))
        with server.use():
            snap = a.poll()
        self.assertEqual(snap['server']['state'], 'asleep')
        self.assertEqual({p for _, p, _ in server.requests}, {'/props', '/v1/models'})

    def test_bad_start_time_header_is_ignored(self):
        a, server = make('llamacpp', llama_routes(**{'/metrics': (LLAMA_METRICS.encode(),
                                                                   {'Process-Start-Time-Unix': 'x'})}))
        with server.use():
            self.assertIsNone(a.poll()['server']['started_at'])


# ------------------------------------------------------------------ Ollama

OLLAMA = {'/api/version': {'version': '0.13.0'},
          '/api/tags': {'models': [{'name': 'a:latest', 'model': 'a:latest', 'size': 1000},
                                   {'name': 'b:7b', 'model': 'b:7b', 'size': 5}, {'name': 'no-model-key'}, 'junk']},
          '/api/ps': {'models': [{'name': 'a:latest', 'model': 'a:latest', 'size': 999, 'size_vram': 900,
                                  'context_length': 8192}, {'model': 'speech', 'size_vram': 5, 'context_length': 0},
                                 {'name': 'no-model-key'}, 'junk']}}


class OllamaTests(unittest.TestCase):
    def test_probe_serves_models_only(self):
        a, server = make('ollama', OLLAMA)
        with server.use():
            self.assertEqual(a.probe(), frozenset({'models'}))

    def test_poll_merges_installed_and_loaded(self):
        a, server = make('ollama', OLLAMA)
        with patch.object(a, 'now', return_value=1.0), server.use():
            snap = a.poll()
        self.assertEqual(snap['server'], {'version': '0.13.0', 'started_at': None, 'state': 'ok'})
        self.assertEqual(snap['models'], [
            {'id': 'a:latest', 'state': 'loaded', 'context': 8192, 'memory_bytes': 900},
            {'id': 'b:7b', 'state': 'installed', 'context': None, 'memory_bytes': None},
            {'id': 'speech', 'state': 'loaded', 'context': None, 'memory_bytes': 5}])
        self.assertEqual(set(snap), {'time', 'server', 'models'})

    def test_empty_server(self):
        a, server = make('ollama', {'/api/version': {'version': 'x'}, '/api/tags': {}, '/api/ps': {'models': None}})
        with server.use():
            self.assertEqual(a.poll()['models'], [])

    def test_down_server_raises(self):
        a, server = make('ollama', {'/api/version': 500})
        with server.use():
            with self.assertRaises(OSError):
                a.probe()


# ------------------------------------------------------------------ Strata

S_HEALTH = {'status': 'ok', 'max_context': 65536, 'model': 'qwen', 'family': 'qwen3', 'loaded': True,
            'service': 'strata', 'api_key': True}
S_SLOT = {'slot': 0, 'group': 0, 'replica': None, 'request_id': 'q1', 'state': 'decoding', 'held_tokens': 900,
          'prompt_tokens': 800, 'prompt_read': None, 'generated': 100, 'elapsed_s': 5.0, 'tok_s': 21.5}
S_TELEMETRY = {
    'schema_version': 1, 'source': 'server-v1', 'model': {'id': 'qwen', 'loaded': True, 'context': 65536},
    'work': {'active': 1, 'queued': 2, 'waiting': 9, 'slots': [S_SLOT, {'slot': 1, 'state': 'idle', 'held_tokens': 0}]},
    'rates': {'answer_tok_s': 21.5}, 'totals': {'since': 1, 'requests': 10, 'prompt_tokens': 5000, 'output_tokens': 700},
    'devices': [{'index': 0, 'name': 'GPU0', 'mem_used': 10, 'mem_total': 24, 'util': 80, 'temp': 60, 'power': 200},
                'junk'],
    'recent': [{'id': 'a', 'time': 100.0, 'duration_s': 2.0, 'finish': 'stop', 'prompt_tokens': 50, 'reused': 20,
                'output_tokens': 40, 'prompt_ms': 100, 'decode_ms': 2000, 'first_engine_token_s': 0.3}]}
S_METRICS = {
    'live': {'state': 'generating', 'queued': 2, 'running': 1, 'slots': [S_SLOT]},
    'requests': [{'id': 'a', 'time': 100.0, 'duration_s': 2.0, 'finish': 'stop', 'prompt_tokens': 50, 'reused': 20,
                  'output_tokens': 40, 'prompt_ms': 100, 'decode_ms': 2000, 'decode_tok_s': 20.0,
                  'first_engine_token_s': 0.3},
                 {'id': 'b', 'time': 90.0, 'duration_s': 1.0, 'finish': 'length', 'prompt_tokens': 10, 'reused': 0,
                  'output_tokens': 30, 'prompt_ms': 10, 'decode_ms': 1000}, 'junk'],
    'totals': {'since': 1, 'requests': 10, 'prompt_tokens': 5000, 'reused': 1000, 'output_tokens': 700,
               'prompt_ms': 5000.0, 'decode_ms': 40000.0, 'drafts_offered': 90, 'drafts_accepted': 70},
    'hardware': {'gpus': [{'index': 0, 'name': 'GPU0', 'mem_used': 10, 'mem_total': 24}]}}
S_STATUS = {'service': 'strata', 'engine': '1.2.3', 'started': 1700000000, 'cache_max_tokens': 65536,
            'concurrency': {'serving': 4, 'requested': 4}, 'vision': {'enabled': True}}


def strata_routes(**changes):
    routes = {'/health': S_HEALTH, '/v1/telemetry': S_TELEMETRY, '/metrics?requests=all': S_METRICS,
              '/v1/status': S_STATUS}
    routes.update(changes)
    return routes


class StrataTests(unittest.TestCase):
    def test_probe_with_full_access(self):
        a, server = make('strata', strata_routes())
        with server.use():
            self.assertEqual(a.probe(), frozenset({'models', 'config_log', 'queue', 'samples', 'requests', 'live_slots',
                                                   'cards', 'speculation'}))

    def test_probe_with_a_read_only_key_has_no_speculation(self):
        a, server = make('strata', strata_routes(**{'/metrics?requests=all': 401}))
        with server.use():
            found = a.probe()
        self.assertNotIn('speculation', found)
        self.assertIn('live_slots', found)
        self.assertIn('cards', found)

    def test_probe_from_metrics_alone(self):
        a, server = make('strata', strata_routes(**{'/v1/telemetry': 404}))
        with server.use():
            self.assertIn('live_slots', a.probe())

    def test_probe_without_slots_or_devices(self):
        telemetry = {'work': {}, 'devices': []}
        a, server = make('strata', strata_routes(**{'/v1/telemetry': telemetry, '/metrics?requests=all': 401}))
        with server.use():
            found = a.probe()
        self.assertNotIn('live_slots', found)
        self.assertNotIn('cards', found)

    def test_probe_rejects_another_service_and_a_closed_server(self):
        a, server = make('strata', strata_routes(**{'/health': {'service': 'basalt'}}))
        with server.use():
            with self.assertRaisesRegex(ValueError, "says it is 'basalt', not 'strata'"):
                a.probe()
        a, server = make('strata', strata_routes(**{'/v1/telemetry': 401, '/metrics?requests=all': 401}))
        with server.use():
            with self.assertRaisesRegex(ValueError, 'neither /v1/telemetry nor /metrics'):
                a.probe()
            with self.assertRaisesRegex(ValueError, 'neither /v1/telemetry nor /metrics'):
                a.poll()

    def test_poll_with_full_access(self):
        a, server = make('strata', strata_routes())
        with patch.object(a, 'now', return_value=5.0), server.use():
            snap = a.poll()
        self.assertEqual(snap['server'], {'version': '1.2.3', 'started_at': 1700000000, 'state': 'ok'})
        self.assertEqual(snap['models'], [{'id': 'qwen', 'state': 'loaded', 'context': 65536, 'memory_bytes': None}])
        self.assertEqual(snap['queue'], {'running': 1, 'waiting': 2})
        self.assertEqual(snap['slots'][0], {'slot': 0, 'state': 'decode', 'prompt': 800, 'cached': None,
                                            'generated': 100, 'tps': 21.5, 'context': 900})
        self.assertEqual(snap['slots'][1]['state'], 'idle')
        self.assertEqual([r['id'] for r in snap['requests']], ['a', 'b'])  # the 500-request list, not the 50
        self.assertEqual(snap['requests'][0], {'id': 'a', 'at': 100.0, 'duration': 2.0, 'finish': 'stop', 'prompt': 50,
                                               'cached': 20, 'out': 40, 'ttft': 0.3, 'tps': 20.0})
        self.assertEqual(snap['requests'][1]['tps'], 30.0)  # 30 tokens in 1000 ms
        self.assertEqual(snap['cards'], [{'index': 0, 'name': 'GPU0', 'mem_used': 10, 'mem_total': 24, 'util': 80,
                                          'temp': 60, 'power': 200}])
        self.assertEqual(snap['counters'], {'requests': 10, 'prompt_tokens': 4000, 'cached_tokens': 1000,
                                            'output_tokens': 700, 'prompt_seconds': 5.0, 'decode_seconds': 40.0,
                                            'drafts_offered': 90, 'drafts_accepted': 70})
        self.assertEqual(snap['config'], {'status.engine': '1.2.3', 'status.cache_max_tokens': 65536,
                                          'status.concurrency.serving': 4, 'status.concurrency.requested': 4,
                                          'status.vision.enabled': True, 'health.family': 'qwen3'})

    def test_poll_with_a_read_only_key_uses_telemetry_only(self):
        a, server = make('strata', strata_routes(**{'/metrics?requests=all': 403, '/v1/status': 401}))
        with server.use():
            snap = a.poll()
        self.assertEqual(snap['server']['version'], None)
        self.assertEqual([r['id'] for r in snap['requests']], ['a'])
        self.assertEqual(snap['requests'][0]['tps'], 20.0)  # worked out from 40 tokens in 2000 ms
        self.assertEqual(snap['counters']['prompt_tokens'], 5000)  # no `reused` figure: nothing to subtract
        self.assertIsNone(snap['counters']['drafts_offered'])
        self.assertEqual(snap['config']['health.family'], 'qwen3')

    def test_poll_from_metrics_alone_and_an_unloaded_model(self):
        health = {**S_HEALTH, 'loaded': False}
        a, server = make('strata', strata_routes(**{'/v1/telemetry': 404, '/health': health}))
        with server.use():
            snap = a.poll()
        self.assertEqual(snap['server']['state'], 'unloaded')
        self.assertEqual(snap['models'][0]['state'], 'unloaded')
        self.assertEqual(snap['queue'], {'running': 1, 'waiting': 2})
        self.assertEqual(snap['slots'][0]['slot'], 0)
        self.assertEqual(snap['cards'][0]['name'], 'GPU0')

    def test_a_row_without_figures_gives_none(self):
        a, server = make('strata', strata_routes(**{'/v1/telemetry': 404,
                                                  '/metrics?requests=all': {'requests': [{'id': 'x'}], 'totals': {}}}))
        with server.use():
            snap = a.poll()
        self.assertEqual(snap['requests'][0]['tps'], None)
        self.assertIsNone(snap['counters']['prompt_tokens'])
        self.assertIsNone(snap['counters']['prompt_seconds'])


# ------------------------------------------------------------------ Basalt

B_HEALTH = {'status': 'ok', 'max_context': 131072, 'model': 'flash', 'loaded': True, 'loading': False,
            'service': 'basalt'}
B_METRICS = {
    'live': {'state': 'generating', 'queued': 2, 'slots': {'total': 4, 'active': 3, 'queue_depth': 2},
             'kv': {'used_tokens': 5000, 'capacity_tokens': 90000}},
    'requests': [{'id': 'r_0002', 'time': 200.0, 'duration_s': 3.0, 'finish': 'stop', 'prompt_tokens': 60,
                  'reused': 40, 'output_tokens': 90, 'decode_tok_s': 31.0, 'ttft_s': 0.4}, 'junk'],
    'totals': {'since': 1, 'requests': 8, 'prompt': 3000, 'reused': 1200, 'written': 900, 'prompt_ms': 4000.0,
               'decode_ms': 30000.0},
    'started': 1700000500,
    'hardware': {'gpus': [{'index': 0, 'mem_used': 12, 'mem_total': 24, 'util': 50, 'temp': 55, 'power': 150},
                          {'index': 1, 'name': 'Named', 'mem_used': 1}, 'junk']},
    'hardware_static': {'gpus': [{'name': 'Static0'}]}}
B_STATUS = {'service': 'basalt', 'engine': '9.9', 'concurrency': {'serving': 4, 'requested': 6},
            'cache_max_tokens': 131072}
B_SLOTS = [{'id': 0, 'n_ctx': 131072, 'is_processing': True, 'state': 'decoding', 'tok_s': 30.0, 'generated': 12,
            'prompt_tokens': 70, 'ctx_used': 82, 'reused': 50}, {'id': 1, 'state': 'preempted'}, 'junk']
B_PROM = '''basalt_draft_tokens_total{model_name="flash"} 100
basalt_draft_tokens_accepted_total{model_name="flash"} 80
'''


def basalt_routes(**changes):
    routes = {'/health': B_HEALTH, '/metrics': B_METRICS, '/v1/status': B_STATUS, '/slots': B_SLOTS,
              '/metrics?format=prometheus': B_PROM.encode()}
    routes.update(changes)
    return routes


class BasaltTests(unittest.TestCase):
    def test_probe_with_everything(self):
        a, server = make('basalt', basalt_routes())
        with server.use():
            self.assertEqual(a.probe(), frozenset({'models', 'requests', 'queue', 'samples', 'kv', 'cards',
                                                   'live_slots', 'config_log', 'speculation'}))

    def test_probe_without_optional_endpoints(self):
        metrics = {**B_METRICS, 'hardware': {}}
        a, server = make('basalt', basalt_routes(**{'/metrics': metrics, '/slots': 404, '/v1/status': 404,
                                                    '/metrics?format=prometheus': 404}))
        with server.use():
            self.assertEqual(a.probe(), frozenset({'models', 'requests', 'queue', 'samples', 'kv'}))

    def test_probe_rejects_another_service(self):
        a, server = make('basalt', basalt_routes(**{'/health': {'service': 'strata'}}))
        with server.use():
            with self.assertRaisesRegex(ValueError, "not 'basalt'"):
                a.probe()

    def test_poll(self):
        a, server = make('basalt', basalt_routes())
        with patch.object(a, 'now', return_value=7.0), server.use():
            snap = a.poll()
        self.assertEqual(snap['server'], {'version': '9.9', 'started_at': 1700000500, 'state': 'ok'})
        self.assertEqual(snap['models'], [{'id': 'flash', 'state': 'loaded', 'context': 131072, 'memory_bytes': None}])
        self.assertEqual(snap['queue'], {'running': 3, 'waiting': 2})
        self.assertEqual(snap['kv'], {'used_tokens': 5000, 'capacity_tokens': 90000})
        self.assertEqual(snap['requests'], [{'id': 'r_0002', 'at': 200.0, 'duration': 3.0, 'finish': 'stop',
                                             'prompt': 60, 'cached': 40, 'out': 90, 'ttft': 0.4, 'tps': 31.0}])
        self.assertEqual(snap['slots'][0], {'slot': 0, 'state': 'decode', 'prompt': 70, 'cached': 50, 'generated': 12,
                                            'tps': 30.0, 'context': 82})
        self.assertEqual(snap['slots'][1]['state'], 'preempted')
        self.assertEqual(snap['counters'], {'requests': 8, 'prompt_tokens': 1800, 'cached_tokens': 1200,
                                            'output_tokens': 900, 'prompt_seconds': 4.0, 'decode_seconds': 30.0,
                                            'drafts_offered': 100, 'drafts_accepted': 80})
        self.assertEqual([c['name'] for c in snap['cards']], ['Static0', 'Named'])
        self.assertEqual(snap['cards'][0]['mem_total'], 24)
        self.assertEqual(snap['config']['status.concurrency.requested'], 6)

    def test_poll_without_optional_endpoints(self):
        a, server = make('basalt', basalt_routes(**{'/slots': 404, '/v1/status': 404, '/metrics?format=prometheus': 404,
                                                    '/health': {**B_HEALTH, 'loaded': False, 'loading': True}}))
        with server.use():
            snap = a.poll()
        self.assertNotIn('slots', snap)
        self.assertEqual(snap['server']['state'], 'loading')
        self.assertEqual(snap['config'], {})
        self.assertEqual(snap['counters']['drafts_offered'], None)

    def test_an_unloaded_model(self):
        a, server = make('basalt', basalt_routes(**{'/health': {**B_HEALTH, 'loaded': False}}))
        with server.use():
            snap = a.poll()
        self.assertEqual(snap['server']['state'], 'unloaded')
        self.assertEqual(snap['models'][0]['state'], 'unloaded')

    def test_options_model_is_sent_as_a_query(self):
        a, server = make('basalt', basalt_routes(**{'/metrics?model=a%20b': B_METRICS,
                                                    '/slots?model=a%20b': B_SLOTS,
                                                    '/metrics?format=prometheus&model=a%20b': B_PROM.encode()}),
                         options={'model': 'a b'})
        with server.use():
            a.poll()
        paths = [p for _, p, _ in server.requests]
        self.assertIn('/metrics?model=a%20b', paths)
        self.assertIn('/slots?model=a%20b', paths)
        self.assertIn('/metrics?format=prometheus&model=a%20b', paths)
        self.assertNotIn('/metrics', paths)

    def test_a_card_without_details(self):
        a, server = make('basalt', basalt_routes(**{'/metrics': {**B_METRICS, 'hardware_static': {}}}))
        with server.use():
            self.assertEqual(a.poll()['cards'][0]['name'], None)


class HostProcessTests(unittest.TestCase):
    """Which command line starts which kind of server (the host reading of settings_log.collect_server)."""

    def test_each_adapter_knows_its_own_process_and_nothing_else(self):
        cases = {
            'llamacpp': (['/app/llama-server', '-m', 'x.gguf'], ['llama-cli'], ['ollama', 'serve']),
            'ollama': (['/usr/bin/ollama', 'serve'], ['ollama', 'runner'], ['llama-server']),
            'basalt': (['basalt', 'serve', '--config', 'c.json'], ['basalt', 'doctor'], ['strata']),
            'strata': (['python3', 'terminal/serve/server.py', '--engine', 'strata', '--config', 'a.json'],
                       ['python3', 'server.py', '--engine', 'other'], ['basalt', 'serve']),
        }
        for kind, (yes, *no) in cases.items():
            match = adapter.available()[kind].match_process
            self.assertTrue(match(yes), kind)
            self.assertFalse(any(match(args) for args in no), kind)
        self.assertEqual(adapter.available()['strata'].companions('/c/strata-q.json'), ['/c/strata-q.shared-settings.json'])
        self.assertFalse(adapter.Adapter.match_process(['anything']))
        self.assertEqual(adapter.Adapter.companions('/c.json'), [])

