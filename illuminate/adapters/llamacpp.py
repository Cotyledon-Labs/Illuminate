"""Adapter for llama.cpp's `llama-server`.

Reads only: GET /v1/models, /props, /slots and /metrics (source: tools/server in the llama.cpp repository).
/props says which of /slots and /metrics are switched on (`endpoint_slots`, `endpoint_metrics`), so the
adapter asks only for those. /metrics needs `--metrics`.

Each /metrics scrape resets the server's windowed gauges (`prompt_tokens_seconds`, `predicted_tokens_seconds`).
Illuminate reads only the counters, but a Prometheus server that scrapes the same endpoint sees shorter windows.
/slots can carry prompt and answer text when the server runs with `LLAMA_SERVER_SLOTS_DEBUG`: the adapter
never copies it.
"""
from __future__ import annotations

import os

from .. import prometheus
from ..adapter import Adapter, NotServed, fetch, fetch_json, number

_PREFIX = 'llamacpp:'


class LlamaCppAdapter(Adapter):
    type = 'llamacpp'
    # Host reading. llama-server keeps its settings in its command line and LLAMA_ARG_* variables. Only the
    # router mode has a file: the INI of `--models-preset`.
    config_option = '--models-preset'
    config_kind = 'ini'
    env_prefixes = ('LLAMA_', 'GGML_', 'CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES')

    @staticmethod
    def match_process(args: list) -> bool:
        return os.path.basename(args[0]) in ('llama-server', 'llama-server.exe')

    READS = {
        '/health': ['status'],
        '/v1/models': ['id', 'meta', 'n_ctx'],
        '/props': ['total_slots', 'model_alias', 'model_path', 'model_ftype', 'modalities', 'endpoint_slots',
                   'endpoint_metrics', 'build_info', 'is_sleeping', 'default_generation_settings', 'n_ctx', 'params'],
        '/slots': ['id', 'n_ctx', 'is_processing', 'n_prompt_tokens', 'n_prompt_tokens_cache', 'next_token',
                   'n_decoded'],
        '/metrics': ['prompt_tokens_total', 'prompt_tokens_cached_total', 'prompt_seconds_total',
                     'tokens_predicted_total', 'tokens_predicted_seconds_total', 'requests_processing',
                     'requests_deferred', 'spec_decode_num_draft_tokens_total',
                     'spec_decode_num_accepted_tokens_total', 'Process-Start-Time-Unix'],
    }

    def probe(self) -> frozenset:
        fetch_json(self.entry, '/health')  # raises OSError while the server is down or loading (HTTP 503)
        props = fetch_json(self.entry, '/props')
        found = {'models', 'config_log'}
        if props.get('endpoint_slots'):
            found.add('live_slots')
        if props.get('endpoint_metrics'):
            found.update({'samples', 'queue', 'speculation'})
        return frozenset(found)

    def poll(self) -> dict:
        # The settings and the model list change rarely. A poll asks every time only for the slots and the counters.
        props, _ = self.slow('props', lambda: fetch_json(self.entry, '/props'))
        models, _ = self.slow('models', self._models)
        snapshot = {'time': self.now(), 'models': models, 'config': self._config(props)}
        snapshot['server'] = {'version': props.get('build_info'), 'started_at': None,
                              'state': 'asleep' if props.get('is_sleeping') else 'ok'}
        if props.get('endpoint_slots'):
            try:
                snapshot['slots'] = [self._slot(row) for row in fetch_json(self.entry, '/slots', optional=True)
                                     if isinstance(row, dict)]
            except NotServed:
                pass
        if props.get('endpoint_metrics'):
            try:
                self._metrics(snapshot)
            except NotServed:
                pass
        return snapshot

    def _models(self) -> list:
        data = fetch_json(self.entry, '/v1/models').get('data') or []
        return [{'id': m['id'], 'state': 'loaded', 'context': number((m.get('meta') or {}).get('n_ctx')),
                 'memory_bytes': None} for m in data if isinstance(m, dict) and m.get('id') is not None]

    @staticmethod
    def _config(props: dict) -> dict:
        """Settings that can change speed, as {dotted key: value}. The chat template and tokens are left out."""
        settings = props.get('default_generation_settings') or {}
        config = {f'props.{k}': props[k] for k in ('total_slots', 'model_alias', 'model_path', 'model_ftype',
                                                   'build_info') if props.get(k) is not None}
        config.update({f'props.modalities.{k}': v for k, v in (props.get('modalities') or {}).items()})
        if number(settings.get('n_ctx')) is not None:
            config['props.n_ctx'] = settings['n_ctx']
        config.update({f'props.params.{k}': v for k, v in (settings.get('params') or {}).items()})
        return config

    @staticmethod
    def _slot(row: dict) -> dict:
        task = row.get('next_token')
        task = task[0] if isinstance(task, list) and task else task  # the server sends a one-item list
        task = task if isinstance(task, dict) else {}
        processing = bool(row.get('is_processing'))
        return {'slot': row.get('id'), 'state': 'busy' if processing else 'idle',
                'prompt': number(row.get('n_prompt_tokens')) if processing else None,
                'cached': number(row.get('n_prompt_tokens_cache')) if processing else None,
                'generated': number(task.get('n_decoded')) if processing else None,
                'tps': None, 'context': number(row.get('n_ctx'))}

    def _metrics(self, snapshot: dict) -> None:
        body, headers = fetch(self.entry, '/metrics', optional=True, accept='text/plain')
        samples = prometheus.parse(body.decode('utf-8', 'replace'))

        def value(name):
            return prometheus.gauge(samples, _PREFIX + name)

        snapshot['queue'] = {'running': number(value('requests_processing')), 'waiting': number(value('requests_deferred'))}
        snapshot['counters'] = {'prompt_tokens': value('prompt_tokens_total'),
                                'cached_tokens': value('prompt_tokens_cached_total'),
                                'output_tokens': value('tokens_predicted_total'),
                                'prompt_seconds': value('prompt_seconds_total'),
                                'decode_seconds': value('tokens_predicted_seconds_total'),
                                'drafts_offered': value('spec_decode_num_draft_tokens_total'),
                                'drafts_accepted': value('spec_decode_num_accepted_tokens_total')}
        started = headers.get('process-start-time-unix')
        try:
            snapshot['server']['started_at'] = float(started) if started is not None else None
        except ValueError:
            pass
