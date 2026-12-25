"""The configured servers: `servers.json` in the data folder.

servers.json is a list of entries:

    [{"id": "llama", "type": "llamacpp", "url": "http://127.0.0.1:8080", "api_key_env": "LLAMA_API_KEY",
      "options": {"interval_s": 2}}]

`id` becomes the name of the server's database (`<id>.db`) and the value of `?server=` in the API. Keys never go in
the file: `api_key_env` names the variable of .env that holds one. Name it <ID>_API_KEY (setup.sh asks for it).
`local` defaults to true: Illuminate is built to run beside the servers it reads. Set it to false for a server on
another machine, which gives up the host hardware tab.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse

from . import adapter, polling, state
from .adapter import ServerEntry
from .config import Config

ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
FIELDS = {'id', 'type', 'url', 'api_key_env', 'local', 'options'}


def load(cfg: Config, env=os.environ) -> list:
    """The configured ServerEntry list. Raises ValueError that names the entry and the problem."""
    try:
        with open(cfg.servers_path, encoding='utf-8') as f:
            rows = json.load(f)
    except FileNotFoundError:
        raise ValueError(f'{cfg.servers_path} not found. Run ./setup.sh, or copy servers.example.json there.') from None
    except (OSError, ValueError) as e:
        raise ValueError(f'{cfg.servers_path}: {e}') from None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'{cfg.servers_path} must hold a list with at least one server')
    kinds = adapter.available()
    entries, seen = [], set()
    for i, row in enumerate(rows, 1):
        where = f'{cfg.servers_path}, entry {i}'
        if not isinstance(row, dict):
            raise ValueError(f'{where}: must be an object')
        if extra := sorted(set(row) - FIELDS):
            raise ValueError(f'{where}: unknown field {extra[0]!r}')
        if not isinstance(row.get('id'), str) or not ID.match(row['id']):
            raise ValueError(f'{where}: id must be 1 to 40 characters: lower-case letters, digits and "-"')
        where = f'{cfg.servers_path}, server {row["id"]!r}'
        if row['id'] in seen:
            raise ValueError(f'{where}: the id is used twice')
        seen.add(row['id'])
        if row.get('type') not in kinds:
            raise ValueError(f'{where}: type must be one of {", ".join(kinds)}')
        url = row.get('url')
        if not isinstance(url, str) or urllib.parse.urlparse(url).scheme not in ('http', 'https') \
                or not urllib.parse.urlparse(url).netloc:
            raise ValueError(f'{where}: url must start with http:// or https://')
        options = row.get('options', {})
        if not isinstance(options, dict):
            raise ValueError(f'{where}: options must be an object')
        if problem := kinds[row['type']].check_options(options):
            raise ValueError(f'{where}: {problem}')
        local = row.get('local', True)
        if not isinstance(local, bool):
            raise ValueError(f'{where}: local must be true or false')
        key = ''
        if row.get('api_key_env'):
            key = env.get(row['api_key_env'], '')
            if not key:
                raise ValueError(f'{where}: the variable {row["api_key_env"]} is not set')
        entries.append(ServerEntry(id=row['id'], type=row['type'], url=url.rstrip('/'), api_key=key, local=local,
                                   options=options))
    for name, kind in kinds.items():
        if kind.keeps_history and sum(e.type == name for e in entries) > 1:
            raise ValueError(f'{cfg.servers_path}: only one {name} server can be configured')
    return entries


def build(entry: ServerEntry, cfg: Config) -> adapter.Adapter:
    """The adapter of one entry."""
    return adapter.available()[entry.type].build(entry, cfg)


def public_url(url: str) -> str:
    """The URL without a user name or password."""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rpartition('@')[2]))


def start_all(cfg: Config, entries: list) -> list:
    """Start every server's threads. Returns the threads.

    The servers keep the order of servers.json: the first is the one that the dashboard shows by default."""
    threads = []
    for entry in entries:
        server = build(entry, cfg)
        state.servers[entry.id] = {'id': entry.id, 'type': entry.type, 'url': public_url(entry.url),
                                   'local': entry.local, 'capabilities': [], 'probe_error': None, 'ok': None, 'error': None, 'last': None}
        threads.append(polling.start_probe(server, state.servers[entry.id]))
        if server.keeps_history:
            state.paths[entry.id] = cfg.db_path  # keeps its readings in history.db, with the host tables
            threads += server.start()
        else:
            state.paths[entry.id] = os.path.join(os.path.dirname(cfg.db_path), entry.id + '.db')
            threads.append(polling.start_collector(server, entry, state.servers[entry.id], state.paths[entry.id]))
    return threads
