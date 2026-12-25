"""Adapter for the Radiance inference engine.

Radiance keeps its own history, so it has its own collector (collector.py) in place of polling.py, and it reads
its settings and configuration file on the host itself (host_settings.py, host.py). Its readings go to history.db
with the host tables. Its collectors take the process-wide `Config`, with the servers.json entry's values in it.
"""
from __future__ import annotations

import dataclasses
import threading
import time

from ... import db, state
from ...adapter import Adapter
from ...config import Config
from . import collector, host, host_settings


class RadianceAdapter(Adapter):
    type = 'radiance'
    keeps_history = True
    # What Illuminate reads from the engine: the live and request fields that the collector keeps.
    READS = {
        '/history': sorted({'t', 'c', 'requests', 'live', *state.LIVE, *collector.ACTIVE, *db.FIELDS}),
        '/v1/models': ['id', 'state', 'root', 'max_model_len'],
    }

    def __init__(self, cfg: Config):
        self.cfg = cfg

    @staticmethod
    def check_options(options: dict):
        interval = options.get('interval_s', 0.2)
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not 0.05 <= interval <= 10:
            return 'options.interval_s must be a number of seconds from 0.05 to 10'
        config_file = options.get('config_file')
        if config_file is not None and not (isinstance(config_file, str) and config_file.startswith('/')):
            return 'options.config_file must be an absolute path on the host'
        return None

    @classmethod
    def build(cls, entry, cfg: Config):
        return cls(dataclasses.replace(
            cfg, engine_url=entry.url, api_key=entry.api_key, model=entry.options.get('model') or cfg.model,
            live_interval_s=float(entry.options.get('interval_s', cfg.live_interval_s)), server_id=entry.id,
            engine_config_path=entry.options.get('config_file') or None))

    def probe(self) -> frozenset:
        found = set()
        resident = collector.resident_models(self.cfg)  # raises OSError when the engine is unreachable
        found.add('models')
        model = self.cfg.model or (sorted(resident)[0] if resident else '')
        if not model:
            return frozenset(found)  # no model is loaded, so /history has nothing to show yet
        history = collector.fetch_history(self.cfg, model, time.time(), collector.LIVE_TIMEOUT_S)
        live = history.get('live') or {}
        if 't' in history and 'c' in history:
            found.add('samples')
        if 'requests' in history:
            found.add('requests')
        if 'requests' in live:
            found.add('live_slots')
        if any(key.startswith('kv_') for key in live):
            found.add('kv')
        found.update(name for name in ('experts', 'link', 'cards') if name in live)
        if 'waiting' in live:
            found.add('queue')
        if 'draft_accept' in live:
            found.add('speculation')
        if self.cfg.engine_config_path or host.find_engine() is not None:
            found.add('config_log')
        return frozenset(found)

    def start(self) -> list:
        threads = [threading.Thread(target=target, args=(self.cfg,), daemon=True, name=name)
                   for name, target in (('radiance engine', collector.collect_forever),
                                        ('radiance settings log', host_settings.collect_forever))]
        for thread in threads:
            thread.start()
        return threads
