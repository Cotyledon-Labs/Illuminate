"""Moves the history that older versions stored under a GPU's PCI address to the card's own ID (hardware/gpus.py).

Runs once. It takes the card that is in a slot now as the one that was always there: nothing recorded says otherwise.
"""
from __future__ import annotations

import json
import os

from . import db, tiers
from .hardware import gpus, tuning
from .sensors import column

DONE = '_gpu_ids'  # the setting that holds {PCI address: ID}, as moved


def _move_settings_log(c, prefixes: dict) -> None:
    for old, new in prefixes.items():
        c.execute('UPDATE OR IGNORE settings_log SET key=? || substr(key, ?) WHERE substr(key, 1, ?)=?',
                  (new, len(old) + 1, len(old), old))


def _move_columns(c, address: str, gpu_id: str) -> None:
    old = column('', address)
    for _, table, _ in tiers.TIERS:
        table += db.SENSOR_SUFFIX
        have = tiers.columns(c, table)
        for name in sorted(have):
            new = name.replace(old, column('', gpu_id))
            if new != name and new not in have:
                c.execute(f'ALTER TABLE {table} RENAME COLUMN "{name}" TO "{new}"')


def adopt(cards: list, server_paths: list) -> None:
    """`server_paths` are the databases of the servers. Each holds a settings log. Without a card, the next start tries again."""
    with db.connect() as c:
        done = c.execute('SELECT 1 FROM settings WHERE key=?', (DONE,)).fetchone()
    if done or not cards:
        return
    moved = {address: gpu_id for address, gpu_id in gpus.ids(cards).items() if gpu_id != address}
    prefixes = {tuning.setting_prefix(address): tuning.setting_prefix(address, gpu_id) for address, gpu_id in moved.items()}
    for path in server_paths:
        if os.path.exists(path):
            db.init_server(path)
            with db.use('', path), db.connect() as c:
                _move_settings_log(c, prefixes)
    # history.db comes last, with the mark, all or nothing: after a crash the next start does the rest.
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        _move_settings_log(c, prefixes)
        for address, gpu_id in moved.items():
            _move_columns(c, address, gpu_id)
            c.execute('UPDATE OR IGNORE gpu_sources SET device=? WHERE device=?', (gpu_id, address))
        row = c.execute("SELECT value FROM settings WHERE key='hidden_setting_keys'").fetchone()
        if row:
            hidden = json.loads(row[0])
            for old, new in prefixes.items():
                hidden = [new + k[len(old):] if k.startswith(old) else k for k in hidden]
            c.execute("UPDATE settings SET value=? WHERE key='hidden_setting_keys'", (json.dumps(hidden),))
        c.execute('INSERT INTO settings VALUES (?,?)', (DONE, json.dumps(moved)))
