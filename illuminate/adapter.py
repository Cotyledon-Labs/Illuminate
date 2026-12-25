"""What a server adapter is. One adapter per kind of LLM server.

An adapter connects to its configured server, says which readings it can serve (`probe`), and returns the
current readings in one common shape (`poll`). The dashboard shows only what the adapter serves.

`poll()` returns a dict. It holds only the keys that the server serves (the same names as CAPABILITIES where
one fits). All times are epoch seconds, all sizes are bytes or tokens as named:

    time         when the poll ran
    server       {'version', 'started_at', 'state'}   state: 'ok', 'loading', 'asleep' or 'unloaded'
    models       [{'id', 'state', 'context', 'memory_bytes'}]    state: 'loaded', 'installed' or 'unloaded'; memory_bytes: bytes held in GPU memory
    queue        {'running', 'waiting'}
    slots        [{'slot', 'state', 'prompt', 'cached', 'generated', 'tps', 'context'}]
                 state: 'idle', 'prefill', 'decode', 'busy' or 'preempted'
    requests     [{'id', 'at', 'duration', 'finish', 'prompt', 'cached', 'out', 'ttft', 'tps'}]  finished
    counters     monotonic totals: requests, prompt_tokens, cached_tokens, output_tokens,
                 prompt_seconds, decode_seconds, drafts_offered, drafts_accepted
    kv           {'used_tokens', 'capacity_tokens'}
    cards        [{'index', 'name', 'mem_used', 'mem_total', 'util', 'temp', 'power'}]
    config       {dotted key: value}

A value that the server does not report is None or left out. A reading never contains prompt or answer text.
"""
from __future__ import annotations

import importlib
import json
import pkgutil
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

# The readings an adapter can serve. The first nine come from Radiance's data. `queue` and `speculation`
# were added after reading llama.cpp, Ollama, Basalt and Strata.
CAPABILITIES = (
    'models',       # the models the server lists, with their state and context limit
    'requests',     # finished requests with token counts and speeds
    'live_slots',   # running requests right now
    'queue',        # how many requests run and how many wait
    'samples',      # counters and rates over time (rates, totals)
    'kv',           # KV cache use
    'experts',      # mixture-of-experts load
    'link',         # traffic between GPUs
    'cards',        # per-GPU readings that the server itself reports
    'speculation',  # speculative decoding: draft tokens offered and accepted
    'config_log',   # the server's settings, logged when they change
)

SLOW_S = 5.0  # what a server rarely changes is read this often (Adapter.slow)
MAX_BODY = 8 << 20  # no stats reply is this big; a larger one is not what the adapter expects
NOT_OFFERED = (404, 405, 501)  # the server has no such endpoint, or it is turned off
NOT_ALLOWED = (401, 403)  # the key in use does not open it


@dataclass(frozen=True)
class ServerEntry:
    """One configured server (an entry of servers.json)."""

    id: str
    type: str
    url: str
    api_key: str = ''
    local: bool = True  # the server runs on the host that Illuminate measures (the design); False hides host readings
    options: dict = field(default_factory=dict)


class NotServed(Exception):
    """An optional endpoint is missing, turned off, or closed to this key. The capability is absent."""


def fetch(entry: ServerEntry, path: str, *, timeout: float = 5, optional: bool = False,
          accept: str = 'application/json') -> tuple:
    """GET `path` on the server. Returns (body bytes, headers with lower-case names). Raises OSError when it is unreachable.

    With `optional`, a 404, 405, 501, 401 or 403 raises NotServed instead of an error. Only GET is used."""
    headers = {'Accept': accept}
    if entry.api_key:
        headers['Authorization'] = 'Bearer ' + entry.api_key
    request = urllib.request.Request(entry.url.rstrip('/') + path, headers=headers, method='GET')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            body = reply.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise OSError(f'{path}: reply is larger than {MAX_BODY} bytes')
            return body, {k.lower(): v for k, v in reply.headers.items()}
    except urllib.error.HTTPError as e:
        if optional and e.code in NOT_OFFERED + NOT_ALLOWED:
            raise NotServed(f'{path}: HTTP {e.code}') from None
        raise


def fetch_json(entry: ServerEntry, path: str, **kwargs):
    """GET `path` and decode it as JSON. Raises ValueError for text that is not JSON."""
    body, _ = fetch(entry, path, **kwargs)
    return json.loads(body)


class Adapter:
    """Base class. A subclass sets `type` and overrides `probe` and `poll`. Only an adapter with `keeps_history` overrides `start`."""

    type = ''
    interval_s = 0.5  # poll interval when servers.json gives none; a fast poll reads only counters and slots
    # {path: names that the adapter reads there}. scripts/check_adapters_against_source.py checks each
    # against the server's source code.
    READS: dict = {}
    # What Illuminate can read on the host about a server that runs there (settings_log.collect_server).
    # config_option is the command line option that names the configuration file, and config_kind its format
    # (`json` or `ini`). env_prefixes starts the names of the environment variables to log.
    config_option: str | None = None
    config_kind: str | None = None
    env_prefixes: tuple = ()

    # True for a server that has its own collector (`start`) and keeps its readings in history.db. Every other
    # server is polled by polling.py. Only one server of such a type can be configured.
    keeps_history = False

    @staticmethod
    def check_options(options: dict):
        """The problem with the `options` of a servers.json entry, as text, or None."""
        return None

    @classmethod
    def build(cls, entry: ServerEntry, cfg):
        """The adapter of one servers.json entry. `cfg` is the process Config."""
        return cls(entry)

    @staticmethod
    def match_process(args: list) -> bool:
        """True when `args`, a process's command line, starts this kind of server. False: no host reading."""
        return False

    @staticmethod
    def companions(path: str) -> list:
        """JSON files that sit beside the configuration file at `path` and hold more of the server's settings."""
        return []

    def __init__(self, entry: ServerEntry):
        self.entry = entry

    def probe(self) -> frozenset:
        """Connect to the server. Return the CAPABILITIES it serves. Raise OSError if it is unreachable."""
        raise NotImplementedError

    def poll(self) -> dict:
        """Read the server once. Return the common shape described at the top of this module."""
        raise NotImplementedError

    def start(self) -> list:
        """Start the collector threads and return them. The threads are daemons and run until the process ends."""
        raise NotImplementedError

    def now(self) -> float:
        return time.time()

    def slow(self, name: str, read, ttl: float = SLOW_S) -> tuple:
        """(value, fresh) of `read()`, asked at most every `ttl` seconds. Between two asks it returns the last value.

        For what a poll needs but a server rarely changes (version, settings, the model list), so that a fast poll
        asks the server only for its counters and slots. `fresh` is True when `read` ran this time."""
        now = self.now()
        held = self.__dict__.setdefault('_held', {}).get(name)
        if held is not None and now - held[0] < ttl:
            return held[1], False
        value = read()
        self._held[name] = (now, value)
        return value, True


def available() -> dict:
    """The adapter classes, as {type: class}. Each module in illuminate/adapters/ adds the Adapter
    subclasses that it defines, so a new server type needs only a new file."""
    from . import adapters  # here, not at the top: the modules in it import this one
    found = {}
    for info in pkgutil.iter_modules(adapters.__path__):
        module = importlib.import_module(f'{adapters.__name__}.{info.name}')
        for value in vars(module).values():
            if (isinstance(value, type) and issubclass(value, Adapter) and value is not Adapter
                    and value.__module__ == module.__name__ and value.type):
                if value.type in found:
                    raise ValueError(f'two adapters have the type {value.type!r}')
                found[value.type] = value
    return dict(sorted(found.items()))


def create(kind: str, config) -> Adapter:
    """The adapter for one configured server. Radiance takes the process `Config`. The others take a ServerEntry."""
    kinds = available()
    if kind not in kinds:
        raise ValueError(f'unknown server type {kind!r}; known types: {", ".join(kinds)}')
    return kinds[kind](config)


def number(value):
    """`value` when it is a finite number (not a bool), else None."""
    from .stats import is_number
    return value if is_number(value) else None


_SLOT_STATES = {'idle': 'idle', 'reading': 'prefill', 'prefill': 'prefill', 'decoding': 'decode',
                'generating': 'decode', 'preempted': 'preempted'}


def slot_state(raw) -> str:
    """The common name of a slot state that a server reported. Anything unknown is 'busy'."""
    return _SLOT_STATES.get(raw, 'busy')
