"""Adapter for Basalt.

Reads only (source: serve/handler.py, serve/service_status.py, serve/prometheus.py in the Basalt repository):

- GET /health: public. It names the service, the model and the load state.
- GET /v1/status: the engine version, the start time and the slot settings.
- GET /metrics: JSON. The live state, the queue, the KV cells in use, the newest 12 finished requests, the
  lifetime totals and the GPU readings. It lists only 12 requests, so poll at least once a second.
- GET /slots: one row per slot.
- GET /metrics?format=prometheus: only for the speculative-decoding counts, which the JSON lacks.

It never reads /api/monitor, which carries prompt and answer text. With `--web-port`, /v1/status and the
console routes answer only on the web port, and /metrics and /slots only on the API port: this adapter
needs the API port, and /v1/status is optional.

`options.model` picks a model for /metrics when the server holds several (`?model=`).
"""
from __future__ import annotations

import os
from urllib.parse import quote

from .. import prometheus
from ..adapter import Adapter, NotServed, fetch, fetch_json, number, slot_state


class BasaltAdapter(Adapter):
    type = 'basalt'
    # Host reading: `basalt serve --config basalt_config.json`. The environment variables are in
    # docs/configuration/diagnostics.md of the Basalt repository.
    config_option = '--config'
    config_kind = 'json'
    env_prefixes = ('BASALT_', 'CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES')

    @staticmethod
    def match_process(args: list) -> bool:
        return os.path.basename(args[0]) in ('basalt', 'basalt.exe') and 'serve' in args[1:]

    READS = {
        '/health': ['status', 'service', 'model', 'loaded', 'loading', 'max_context'],
        '/v1/status': ['engine', 'started', 'cache_max_tokens', 'concurrency', 'serving', 'requested', 'uptime_s'],
        '/metrics': ['live', 'state', 'queued', 'kv', 'used_tokens', 'capacity_tokens', 'requests', 'totals',
                     'prompt', 'reused', 'written', 'prompt_ms', 'decode_ms', 'hardware', 'gpus', 'hardware_static',
                     'id', 'time', 'duration_s', 'finish', 'prompt_tokens', 'output_tokens', 'decode_tok_s', 'ttft_s',
                     'basalt_draft_tokens_total', 'basalt_draft_tokens_accepted_total'],
        '/slots': ['id', 'n_ctx', 'is_processing', 'state', 'tok_s', 'generated', 'prompt_tokens', 'ctx_used',
                   'reused'],
    }

    def _path(self, path: str, **query) -> str:
        model = self.entry.options.get('model')
        if model:
            query['model'] = model
        return path + ('?' + '&'.join(f'{k}={quote(str(v))}' for k, v in query.items()) if query else '')

    def probe(self) -> frozenset:
        health = fetch_json(self.entry, '/health')
        if health.get('service') != self.type:
            raise ValueError(f"{self.entry.url} says it is {health.get('service')!r}, not {self.type!r}")
        metrics = fetch_json(self.entry, self._path('/metrics'))
        found = {'models', 'requests', 'queue', 'samples', 'kv'}
        if (metrics.get('hardware') or {}).get('gpus'):
            found.add('cards')
        try:
            fetch_json(self.entry, self._path('/slots'), optional=True)
            found.add('live_slots')
        except NotServed:
            pass
        try:
            fetch_json(self.entry, '/v1/status', optional=True)
            found.add('config_log')
        except NotServed:
            pass
        if self._drafts() != (None, None):
            found.add('speculation')
        return frozenset(found)

    def _status(self) -> dict:
        try:
            return fetch_json(self.entry, '/v1/status', optional=True)
        except NotServed:
            return {}

    def _drafts(self) -> tuple:
        """(offered, accepted) draft tokens from the Prometheus text, or (None, None)."""
        try:
            body, _ = fetch(self.entry, self._path('/metrics', format='prometheus'), optional=True, accept='text/plain')
        except NotServed:
            return None, None
        samples = prometheus.parse(body.decode('utf-8', 'replace'))
        return (prometheus.total(samples, 'basalt_draft_tokens_total'),
                prometheus.total(samples, 'basalt_draft_tokens_accepted_total'))

    def poll(self) -> dict:
        # The model state, the settings and the draft counters change slowly. A poll asks every time only for
        # /metrics (counters, live state, the newest finished requests) and /slots.
        health, _ = self.slow('health', lambda: fetch_json(self.entry, '/health'))
        status, _ = self.slow('status', self._status)
        (offered, accepted), _ = self.slow('drafts', self._drafts)
        metrics = fetch_json(self.entry, self._path('/metrics'))
        try:
            rows = fetch_json(self.entry, self._path('/slots'), optional=True)
        except NotServed:
            rows = None
        live = metrics.get('live') or {}
        loaded = bool(health.get('loaded'))
        state = 'loading' if health.get('loading') else 'ok' if loaded else 'unloaded'
        slots = live.get('slots') or {}
        snapshot = {
            'time': self.now(),
            'server': {'version': status.get('engine'), 'started_at': number(metrics.get('started')), 'state': state},
            'models': [{'id': health.get('model'), 'state': 'loaded' if loaded else 'unloaded',
                        'context': number(health.get('max_context')), 'memory_bytes': None}],
            'queue': {'running': number(slots.get('active')), 'waiting': number(live.get('queued'))},
            'kv': {'used_tokens': number((live.get('kv') or {}).get('used_tokens')),
                   'capacity_tokens': number((live.get('kv') or {}).get('capacity_tokens'))},
            'requests': [self._request(row) for row in metrics.get('requests') or [] if isinstance(row, dict)],
            'counters': self._counters(metrics.get('totals') or {}, offered, accepted),
            'cards': self._cards(metrics),
            'config': self._config(status),
        }
        if rows is not None:
            snapshot['slots'] = [self._slot(row) for row in rows if isinstance(row, dict)]
        return snapshot

    @staticmethod
    def _slot(row: dict) -> dict:
        return {'slot': row.get('id'), 'state': slot_state(row.get('state')), 'prompt': number(row.get('prompt_tokens')),
                'cached': number(row.get('reused')), 'generated': number(row.get('generated')),
                'tps': number(row.get('tok_s')), 'context': number(row.get('ctx_used'))}

    @staticmethod
    def _request(row: dict) -> dict:
        return {'id': row.get('id'), 'at': number(row.get('time')), 'duration': number(row.get('duration_s')),
                'finish': row.get('finish'), 'prompt': number(row.get('prompt_tokens')),
                'cached': number(row.get('reused')), 'out': number(row.get('output_tokens')),
                'ttft': number(row.get('ttft_s')), 'tps': number(row.get('decode_tok_s'))}

    @staticmethod
    def _counters(totals: dict, offered, accepted) -> dict:
        prompt, reused = number(totals.get('prompt')), number(totals.get('reused'))
        prompt_ms, decode_ms = number(totals.get('prompt_ms')), number(totals.get('decode_ms'))
        return {'requests': number(totals.get('requests')),
                'prompt_tokens': prompt - (reused or 0) if prompt is not None else None,  # tokens read, as llama.cpp counts
                'cached_tokens': reused, 'output_tokens': number(totals.get('written')),
                'prompt_seconds': prompt_ms / 1000 if prompt_ms is not None else None,
                'decode_seconds': decode_ms / 1000 if decode_ms is not None else None,
                'drafts_offered': offered, 'drafts_accepted': accepted}

    @staticmethod
    def _cards(metrics: dict) -> list:
        names = (metrics.get('hardware_static') or {}).get('gpus') or []
        cards = []
        for position, row in enumerate((metrics.get('hardware') or {}).get('gpus') or []):
            if not isinstance(row, dict):
                continue
            static = names[position] if position < len(names) and isinstance(names[position], dict) else {}
            cards.append({'index': row.get('index'), 'name': row.get('name') or static.get('name'), 'mem_used': number(row.get('mem_used')),
                          'mem_total': number(row.get('mem_total')), 'util': number(row.get('util')),
                          'temp': number(row.get('temp')), 'power': number(row.get('power'))})
        return cards

    @staticmethod
    def _config(status: dict) -> dict:
        concurrency = status.get('concurrency') or {}
        config = {'status.engine': status.get('engine'), 'status.cache_max_tokens': status.get('cache_max_tokens'),
                  'status.concurrency.serving': concurrency.get('serving'),
                  'status.concurrency.requested': concurrency.get('requested')}
        return {key: value for key, value in config.items() if value is not None}
