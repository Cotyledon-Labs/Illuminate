"""In-memory state shared between collector threads and the HTTP server."""
from __future__ import annotations

import logging
import sqlite3
import threading

log = logging.getLogger(__name__)

# Host collector health: powercap_error, bmc_error, sensors_error, settings_error, ...
status: dict = {}
# One entry per configured server, in the order of servers.json: id, type, url, local, capabilities, ok, error,
# last (see servers.start_all). The first is the default server.
servers: dict = {}
# The database file of each server, by id.
paths: dict = {}
# (server id, or None for the host; name) -> the readings that a collector holds (tiers.Held).
held: dict = {}
SAVE_WAIT_S = .5  # a chart request waits this long at most for a collector that is writing
FINISH_WAIT_S = 3  # docker stop kills the process after 10 s


# The live response's shape is Radiance's; every other server's collector fills the same names.
# Live-response fields kept. Anything else (prompts, keys) is dropped.
LIVE = ('cards', 'checkpoints_written', 'ckpt_evictions', 'ckpt_refused', 'decode_tps', 'draft_accept',
        'draft_positions', 'experts', 'hit_cut_tokens', 'hit_cuts', 'in_flight', 'kv_dropped', 'kv_tokens_cached',
        'kv_tokens_max', 'kv_tokens_total', 'kv_tokens_used', 'kv_util', 'kv_bytes_used', 'kv_bytes_total', 'link',
        'linear_hit_rate', 'max_num_seqs', 'prefix_evictions', 'prefix_hit_rate', 'prefill_tps', 'preemptions',
        'running', 'waiting', 'snapshots_dropped', 'started_at', 'steps', 'steps_decode', 'steps_mixed',
        'steps_prefill', 'steps_held', 'step_open_phase', 'total_requests', 'uptime_s', 'version')
LIVE_KEYS = ('running', 'waiting', 'decode_tps', 'prefill_tps', 'max_num_seqs')


class Stream:
    """Revision counter that wakes server-sent-event clients when new data lands."""

    def __init__(self):
        self.condition = threading.Condition()
        self.revision = 0
        self.value: dict = {}

    def notify(self) -> None:
        with self.condition:
            self.revision += 1
            self.condition.notify_all()

    def publish(self, value: dict) -> None:
        with self.condition:
            self.value = value
            self.revision += 1
            self.condition.notify_all()

    def wait(self, seen: int, timeout: float) -> tuple[bool, int]:
        with self.condition:
            changed = self.condition.wait_for(lambda: self.revision != seen, timeout=timeout)
            return changed, self.revision


class View:
    """What one server's collector shares with the HTTP server."""

    def __init__(self):
        self.latest: dict = {}  # sanitized copy of the newest live response of the primary model (the tiles)
        self.latest_by_model: dict = {}  # model -> (time, newest sanitized live response)
        self.status: dict = {}  # collector health: ok, last, error, model_errors, config_source
        self.live = Stream()  # running requests several times a second; `value` holds the newest state
        self.snapshots: dict = {}  # model -> newest running requests and rates, as sent to `live`
        self.limits: dict = {}  # model -> context limit, sent with each live snapshot
        self.lock = threading.Lock()  # guards `snapshots`: each model polls in its own thread


_views: dict = {}


def view(server_id: str = '') -> View:
    """The View of a server. A server that has none yet gets an empty one."""
    return _views.setdefault(server_id, View())


def views() -> list:
    return list(_views.values())


def reset_views() -> None:
    _views.clear()
    held.clear()


def save(server_id: str) -> None:
    """Write the readings that the host's collectors and this server's hold, so that the charts show them.

    Call it outside db.use: each collector chooses its own file."""
    _write_held('before a chart request', [h.save for (owner, _), h in list(held.items()) if owner in (None, server_id)])


def finish() -> None:
    """Write every reading that is still held, at the end of the process."""
    _write_held('at the end', [h.finish for h in list(held.values())])


def _write_held(when: str, writes: list) -> None:
    for write in writes:
        try:
            write()
        except sqlite3.Error as e:  # one collector's error does not stop the others
            log.warning('write %s: %s', when, e)


def default_server() -> str:
    """The first configured server, or '' when none is configured."""
    return next(iter(servers), '')


def publish_live(view: View, model: str, snapshot: dict | None, interval: float) -> None:
    """Send every model's running requests and headline rates to /api/live-stream clients.

    Each snapshot has `t`, the engine time it was taken. A client can miss a message, so each one holds
    every model. `interval` is the poll interval, which tells the page how far behind to play the
    snapshots back. A None snapshot removes the model.
    """
    with view.lock:
        if snapshot is None:
            view.snapshots.pop(model, None)
        else:
            view.snapshots[model] = snapshot
        view.live.publish({'interval': interval, 'models': dict(view.snapshots), 'limits': dict(view.limits)})


stream = Stream()  # new stored data: dashboards reload or refresh their live parts
