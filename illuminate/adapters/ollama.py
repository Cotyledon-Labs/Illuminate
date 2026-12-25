"""Adapter for Ollama.

Reads only: GET /api/version, /api/tags and /api/ps (source: server/routes.go and api/types.go in the Ollama
repository). Ollama has no metrics endpoint, no slot view and no list of finished requests, so this adapter
serves the models: which are installed, which are loaded, and what each loaded model holds in memory.
"""
from __future__ import annotations

import os

from ..adapter import Adapter, fetch_json, number


class OllamaAdapter(Adapter):
    type = 'ollama'
    # Host reading. `ollama serve` has no configuration file: its settings are OLLAMA_* variables.
    env_prefixes = ('OLLAMA_', 'CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES')

    @staticmethod
    def match_process(args: list) -> bool:
        return os.path.basename(args[0]) in ('ollama', 'ollama.exe') and 'serve' in args[1:]

    interval_s = 2.0  # it reports only its models and their memory, which change slowly
    READS = {
        '/api/version': ['version'],
        '/api/tags': ['models', 'name', 'model', 'size'],
        '/api/ps': ['models', 'name', 'model', 'size', 'size_vram', 'context_length'],
    }

    def probe(self) -> frozenset:
        fetch_json(self.entry, '/api/version')  # raises OSError when the server is down
        return frozenset({'models'})

    def poll(self) -> dict:
        version, _ = self.slow('version', lambda: fetch_json(self.entry, '/api/version').get('version'))
        installed, _ = self.slow('tags', lambda: fetch_json(self.entry, '/api/tags').get('models') or [])
        loaded = fetch_json(self.entry, '/api/ps').get('models') or []
        models = {}
        for row in installed:
            if isinstance(row, dict) and row.get('model'):
                models[row['model']] = {'id': row['model'], 'state': 'installed', 'context': None,
                                        'memory_bytes': None}
        for row in loaded:  # a loaded model is also installed, so its row replaces the installed one
            if isinstance(row, dict) and row.get('model'):
                models[row['model']] = {'id': row['model'], 'state': 'loaded',
                                        'context': number(row.get('context_length')) or None,
                                        'memory_bytes': number(row.get('size_vram'))}
        return {'time': self.now(), 'server': {'version': version, 'started_at': None, 'state': 'ok'},
                'models': list(models.values())}
