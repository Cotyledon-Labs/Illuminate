"""Adapter for Strata.

Reads only (source: terminal/serve/server.py and terminal/strata_cli/client.py in the Strata repository):

- GET /health: public. It names the service and the model.
- GET /v1/telemetry: the documented read-only contract (schema v1). A read-only `telemetry_key` opens it.
  It has the slots, the queue, the rates, the GPUs and the last 50 finished requests, with no prompt or answer text.
- GET /metrics?requests=all: needs the full API key. It adds the last 500 finished requests, the lifetime
  totals and the speculative-decoding counts. Without access to it, the adapter uses /v1/telemetry only.
- GET /v1/status: the engine version, start time and slot settings.

It never reads /api/requests, which carries request bodies.
"""
from __future__ import annotations

import os

from ..adapter import SLOW_S, Adapter, NotServed, fetch_json, number, slot_state
from ..host.process import option_value


class StrataAdapter(Adapter):
    type = 'strata'
    # Host reading: `server.py --engine strata --config strata-<model>.json`. Settings that a user changes at
    # run time sit in strata-<model>.shared-settings.json beside it (terminal/serve/server.py, `shared_path`).
    config_option = '--config'
    config_kind = 'json'
    env_prefixes = ('STRATA_', 'CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES')

    @staticmethod
    def match_process(args: list) -> bool:
        return any(os.path.basename(a) == 'server.py' for a in args[:3]) and option_value(args, '--engine') == 'strata'

    @staticmethod
    def companions(path: str) -> list:
        return [os.path.splitext(path)[0] + '.shared-settings.json']

    READS = {
        '/health': ['status', 'service', 'model', 'loaded', 'max_context'],
        '/v1/telemetry': ['schema_version', 'model', 'work', 'slots', 'queued', 'active', 'rates', 'devices',
                          'mem_used', 'mem_total', 'util', 'temp', 'power', 'recent', 'totals', 'context', 'loaded'],
        '/metrics': ['requests', 'totals', 'live', 'slots', 'queued', 'running', 'hardware', 'gpus',
                     'drafts_offered', 'drafts_accepted', 'reused', 'prompt_ms', 'decode_ms', 'output_tokens',
                     'prompt_tokens', 'decode_tok_s', 'first_engine_token_s', 'duration_s', 'finish', 'time'],
        '/v1/status': ['engine', 'started', 'cache_max_tokens', 'concurrency', 'serving', 'requested', 'vision',
                       'enabled', 'uptime_s'],
    }

    def probe(self) -> frozenset:
        health = fetch_json(self.entry, '/health')
        if health.get('service') != self.type:
            raise ValueError(f"{self.entry.url} says it is {health.get('service')!r}, not {self.type!r}")
        found = {'models', 'config_log'}
        telemetry = self._optional('/v1/telemetry')
        metrics = self._optional('/metrics?requests=all')
        if telemetry is None and metrics is None:
            raise ValueError('neither /v1/telemetry nor /metrics answers with this key')
        found.update({'queue', 'samples', 'requests'})
        source = telemetry if telemetry is not None else {}
        if (source.get('work') or {}).get('slots') or (metrics or {}).get('live', {}).get('slots'):
            found.add('live_slots')
        if source.get('devices') or ((metrics or {}).get('hardware') or {}).get('gpus'):
            found.add('cards')
        if metrics is not None and 'drafts_offered' in (metrics.get('totals') or {}):
            found.add('speculation')
        return frozenset(found)

    def _optional(self, path):
        try:
            return fetch_json(self.entry, path, optional=True)
        except NotServed:
            return None

    def poll(self) -> dict:
        # The health, the settings and the full /metrics reply (up to 500 requests) are read every few seconds.
        # A poll asks every time only for /v1/telemetry: the slots, the queue, the counters and the newest requests.
        health, _ = self.slow('health', lambda: fetch_json(self.entry, '/health'))
        status, _ = self.slow('status', lambda: self._optional('/v1/status') or {})
        telemetry = self._optional('/v1/telemetry')
        # Without telemetry, /metrics carries everything, so it is read every time.
        metrics, _ = self.slow('metrics', lambda: self._optional('/metrics?requests=all'), 0 if telemetry is None else SLOW_S)
        if telemetry is None and metrics is None:
            raise ValueError('neither /v1/telemetry nor /metrics answers with this key')
        telemetry, live = telemetry or {}, (metrics or {}).get('live') or {}
        work = telemetry.get('work') or {}
        loaded = bool(health.get('loaded'))
        snapshot = {
            'time': self.now(),
            'server': {'version': status.get('engine'), 'started_at': number(status.get('started')),
                       'state': 'ok' if loaded else 'unloaded'},
            'models': [{'id': health.get('model'), 'state': 'loaded' if loaded else 'unloaded',
                        'context': number(health.get('max_context')), 'memory_bytes': None}],
            'queue': {'running': number(work.get('active', live.get('running'))),
                      'waiting': number(work.get('queued', live.get('queued')))},
            'slots': [self._slot(row) for row in (work.get('slots') or live.get('slots') or [])
                      if isinstance(row, dict)],
            'requests': [self._request(row) for row in
                         ((metrics or {}).get('requests') or telemetry.get('recent') or []) if isinstance(row, dict)],
            'cards': [self._card(row) for row in (telemetry.get('devices') or self._gpus(metrics))
                      if isinstance(row, dict)],
            'config': self._config(health, status),
        }
        totals = (metrics or {}).get('totals') or telemetry.get('totals') or {}
        snapshot['counters'] = self._counters(totals)
        return snapshot

    @staticmethod
    def _slot(row: dict) -> dict:
        return {'slot': row.get('slot'), 'state': slot_state(row.get('state')), 'prompt': number(row.get('prompt_tokens')),
                'cached': None, 'generated': number(row.get('generated')), 'tps': number(row.get('tok_s')),
                'context': number(row.get('held_tokens'))}

    @staticmethod
    def _request(row: dict) -> dict:
        out, decode_ms = number(row.get('output_tokens')), number(row.get('decode_ms'))
        tps = number(row.get('decode_tok_s'))
        if tps is None and out and decode_ms:
            tps = round(out / (decode_ms / 1000), 1)
        return {'id': row.get('id'), 'at': number(row.get('time')), 'duration': number(row.get('duration_s')),
                'finish': row.get('finish'), 'prompt': number(row.get('prompt_tokens')),
                'cached': number(row.get('reused')), 'out': out, 'ttft': number(row.get('first_engine_token_s')),
                'tps': tps}

    @staticmethod
    def _gpus(metrics) -> list:
        return ((metrics or {}).get('hardware') or {}).get('gpus') or []

    @staticmethod
    def _card(row: dict) -> dict:
        return {'index': row.get('index'), 'name': row.get('name'), 'mem_used': number(row.get('mem_used')),
                'mem_total': number(row.get('mem_total')), 'util': number(row.get('util')),
                'temp': number(row.get('temp')), 'power': number(row.get('power'))}

    @staticmethod
    def _counters(totals: dict) -> dict:
        prompt, reused = number(totals.get('prompt_tokens')), number(totals.get('reused'))
        prompt_ms, decode_ms = number(totals.get('prompt_ms')), number(totals.get('decode_ms'))
        return {'requests': number(totals.get('requests')),
                'prompt_tokens': prompt - (reused or 0) if prompt is not None else None,  # tokens read, as llama.cpp counts
                'cached_tokens': reused, 'output_tokens': number(totals.get('output_tokens')),
                'prompt_seconds': prompt_ms / 1000 if prompt_ms is not None else None,
                'decode_seconds': decode_ms / 1000 if decode_ms is not None else None,
                'drafts_offered': number(totals.get('drafts_offered')),
                'drafts_accepted': number(totals.get('drafts_accepted'))}

    @staticmethod
    def _config(health: dict, status: dict) -> dict:
        concurrency, vision = status.get('concurrency') or {}, status.get('vision') or {}
        config = {'status.engine': status.get('engine'), 'status.cache_max_tokens': status.get('cache_max_tokens'),
                  'status.concurrency.serving': concurrency.get('serving'),
                  'status.concurrency.requested': concurrency.get('requested'),
                  'status.vision.enabled': vision.get('enabled'), 'health.family': health.get('family')}
        return {key: value for key, value in config.items() if value is not None}
