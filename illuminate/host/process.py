"""A server process on the host: find it by its command line, and read what /proc says about it."""
from __future__ import annotations

import json
import os
import re

from .files import MAX_FILE_BYTES, read_file
from .redact import hidden, is_secret, redact_args

CONTAINER_ID = re.compile(r'[0-9a-f]{64}')


def option_value(args: list, name: str):
    """The value of `name VALUE` or `name=VALUE` in a command line, or None."""
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(name + '='):
            return arg.partition('=')[2]
    return None


def find_process(match, port=None, proc_root: str = '/proc'):
    """(pid, args) of a server: the first process (by PID) whose command line `match` accepts, or None.
    /proc/<pid>/cmdline is world-readable.

    An init wrapper (docker-init, tini) has a lower PID and a command line that ends with the server's,
    so a match whose command line ends with another match's is skipped. When several servers of one
    kind run, the one whose `--port` is `port` wins."""
    matches = []
    for pid in sorted(int(p) for p in os.listdir(proc_root) if p.isdigit()):
        try:
            with open(os.path.join(proc_root, str(pid), 'cmdline'), 'rb') as f:
                args = f.read().decode(errors='replace').split('\0')[:-1]
        except OSError:
            continue  # the process ended, or it is a kernel thread
        if args and match(args):
            matches.append((pid, args))
    found = [(pid, args) for pid, args in matches
             if not any(len(other) < len(args) and args[-len(other):] == other for _, other in matches)]
    if port is not None and len(found) > 1:
        found = [m for m in found if option_value(m[1], '--port') == str(port)] or found
    return found[0] if found else None


def build_values(proc_root: str, engine) -> dict:
    """The engine's command line (secret option values hashed) and its 12-character container ID."""
    if engine is None:
        return {}
    pid, args = engine
    values = {'engine.cmdline': ' '.join(redact_args(args))}
    try:
        with open(os.path.join(proc_root, str(pid), 'cgroup')) as f:
            container = CONTAINER_ID.search(f.read())
    except OSError:
        container = None  # the process ended between the two reads
    if container:
        values['engine.container'] = container.group()[:12]  # the short ID that `docker ps` shows
    return values


def env_values(proc_root: str, process, prefixes: tuple) -> dict:
    """The environment variables of the server process whose names start with one of `prefixes`, as
    `env.<NAME>`. A secret-looking name keeps only the hash of its value. Reading another process's environment needs root."""
    if process is None or not prefixes:
        return {}
    with open(os.path.join(proc_root, str(process[0]), 'environ'), 'rb') as f:
        raw = f.read(MAX_FILE_BYTES).decode(errors='replace')
    values = {}
    for item in raw.split('\0'):
        name, sep, value = item.partition('=')
        if sep and name.startswith(prefixes):
            values['env.' + name] = hidden(value) if is_secret(name) else value
    return values


def container_image(proc_root: str, engine) -> dict:
    """The image and the compose file of the engine's container, from Docker's own record of it
    (`/var/lib/docker/containers/<id>/config.v2.json`) on the host. The host's file system is
    `/proc/1/root` when this process shares the host's PIDs. Anything else gives no values."""
    try:
        with open(os.path.join(proc_root, str(engine[0]), 'cgroup')) as f:
            container = CONTAINER_ID.search(f.read())
        if container is None:
            return {}
        record = os.path.join(proc_root, '1', 'root/var/lib/docker/containers', container.group(), 'config.v2.json')
        config = json.loads(read_file(record)).get('Config') or {}
    except (OSError, ValueError, AttributeError):
        return {}
    values = {}
    if isinstance(config.get('Image'), str):
        values['engine.image'] = config['Image']
    files = (config.get('Labels') or {}).get('com.docker.compose.project.config_files')
    if isinstance(files, str) and files:
        values['engine.compose_file'] = files.split(',')[0]
    return values
