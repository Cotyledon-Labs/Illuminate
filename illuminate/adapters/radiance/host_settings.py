"""Radiance's settings log loop: the engine's models, command line and configuration file."""
from __future__ import annotations

import logging
import json
import time
import urllib.parse
import urllib.request

from ... import settings_log, state
from ...config import Config
from ...host.process import build_values
from .host import engine_config, find_engine

log = logging.getLogger(__name__)

def engine_models(cfg: Config, timeout: float = 5) -> dict:
    """State, model file and context limit of each model that /v1/models lists."""
    req = urllib.request.Request(cfg.engine_url + '/v1/models', headers={'Authorization': 'Bearer ' + cfg.api_key})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        models = json.load(r).get('data') or []
    values = {}
    for model in models:
        if isinstance(model, dict) and model.get('id') is not None:
            for field in ('state', 'root', 'max_model_len'):
                if model.get(field) is not None:
                    values[f'engine.models.{model["id"]}.{field}'] = model[field]
    return values


def collect_once(cfg: Config, now: float, proc_root: str = '/proc') -> None:
    """Read every source and log changes. One failing source does not stop the others."""
    errors, files = [], []
    try:
        engine = find_engine(proc_root)
    except OSError as e:
        engine = None
        errors.append(f'build: {e}')

    def config():
        values, kept, problems = engine_config(proc_root, engine, cfg.engine_config_path)
        files.extend(kept)
        errors.extend(f'config: {p}' for p in problems)
        return values

    readers = (('models', lambda: engine_models(cfg)), ('build', lambda: build_values(proc_root, engine)),
               ('config', config), *settings_log.host_readers(errors))
    settings_log.store(readers, errors, files, now)
    state.status.update(settings_error='; '.join(errors) or None, settings_last=now)


def collect_forever(cfg: Config):
    while True:
        try:
            collect_once(cfg, time.time())
        except Exception as e:  # noqa: BLE001 - unexpected data must not stop the thread
            state.status['settings_error'] = f'{type(e).__name__}: {e}'
            log.exception('settings collector failed')
        time.sleep(settings_log.INTERVAL_S)
