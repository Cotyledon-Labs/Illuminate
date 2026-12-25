"""What the host can read about the Radiance engine process: its configuration file, the chat templates that file
names, and the Docker image of its compose file. No file name is assumed, so any compose setup works."""
from __future__ import annotations

import os
import re

from ...host.files import find_file, host_path, read_file, read_mounts
from ...host.miniyaml import parse_yaml
from ...host.process import container_image, find_process, option_value
from ...host.redact import digest, flatten, redact_text

def config_arg(args: list):
    return option_value(args, '--config')


def find_engine(proc_root: str = '/proc'):
    """(pid, args) of the Radiance engine: a process with a --config option that mentions radiance."""
    return find_process(lambda args: config_arg(args) is not None and 'radiance' in ' '.join(args).lower(),
                        None, proc_root)


def env_value(path: str, name: str):
    """The value of one `NAME=value` line of a .env file. The file also holds the API key, so every
    other line is read past and dropped, never kept."""
    try:
        with open(path) as f:
            for line in f:
                key, sep, value = line.strip().partition('=')
                if sep and key.strip() == name:
                    return value.strip().strip('"\'')
    except OSError:
        pass
    return None
_VARIABLE = re.compile(r'\$\{(\w+)(?::?-([^}]*))?\}')


def compose_image(config_path: str):
    """(compose file, image) for the compose file beside `config_path` that mounts it, or (None, None).

    `${RADIANCE_IMAGE:-default}` takes RADIANCE_IMAGE from .env beside the compose file, else the
    default. A variable set in the shell that ran `docker compose` cannot be seen and is not used."""
    folder = os.path.dirname(config_path)
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if path == config_path or not name.endswith(('.yaml', '.yml')):
            continue
        try:
            doc = parse_yaml(read_file(path))
        except (OSError, ValueError):
            continue
        configs = doc.get('configs') if isinstance(doc.get('configs'), dict) else {}
        mine = {key for key, c in configs.items() if isinstance(c, dict) and isinstance(c.get('file'), str)
                and os.path.normpath(os.path.join(folder, c['file'])) == config_path}
        services = doc.get('services') if isinstance(doc.get('services'), dict) else {}
        for service in services.values():
            uses = service.get('configs') if isinstance(service, dict) else None
            sources = {u.get('source') if isinstance(u, dict) else u for u in uses or []}
            if mine & sources and isinstance(service.get('image'), str):
                env = os.path.join(folder, '.env')
                image = _VARIABLE.sub(lambda m: env_value(env, m.group(1)) or m.group(2) or '', service['image'])
                return path, image
    return None, None


def engine_config(proc_root: str, engine, override: str | None = None) -> tuple[dict, list, list]:
    """Read the engine's configuration file and the files it names.

    Returns (settings log values, [(host path, text)] to keep, warnings). `override` is a host path
    that replaces the discovery. Without an engine process and without `override`, nothing is read."""
    warnings, files = [], []
    mounts = None
    if engine is not None:
        try:
            mounts = read_mounts(proc_root, engine[0])
        except OSError as e:
            warnings.append(f'engine mounts: {e}')
    pid = engine[0] if engine is not None else None
    path, opened = override, override
    if path is None and engine is not None:
        inside = config_arg(engine[1])
        found = find_file(proc_root, pid, inside, mounts)
        if found is not None:
            path, opened = found
        elif mounts is not None:
            if host_path(inside, *mounts) is None:
                warnings.append(f'{inside} is not a bind mount of a host file')
            else:
                read_file(host_path(inside, *mounts))  # the file is gone: the error says so
    if path is None:
        return {}, files, warnings
    text = read_file(opened)
    kept = redact_text(text)
    files.append((path, kept))
    try:
        doc = parse_yaml(text)
    except ValueError as e:
        # Perhaps a half-saved file: no reading, so the log does not mark every key as gone.
        warnings.append(f'{path}: {e}; only its text is kept')
        return {}, files, warnings
    values = {'config.file': path, 'config.sha256': digest(kept), **flatten(doc, 'config')}
    for key, setting in list(values.items()):
        # A setting that names a file the engine reads: an edit to the file keeps the setting the same.
        if not isinstance(setting, str):
            continue
        if key.endswith('.override-chat-template'):
            inside = setting
        elif key.endswith('.chat-template-kwargs') and setting.startswith('@'):
            inside = setting[1:]  # without "@" the setting is inline JSON
        else:
            continue
        found = find_file(proc_root, pid, inside, mounts)
        if found is None:
            warnings.append(f'{key}: cannot find {inside} on the host')
            continue
        try:
            body = read_file(found[1])
        except (OSError, ValueError) as e:
            warnings.append(f'{key}: {e}')
            continue
        values[key + '_sha256'] = digest(body)
        files.append((found[0], body))
    compose, image = compose_image(path) if path == opened else (None, None)  # it needs the host folder
    if compose:
        values.update({'engine.compose_file': compose, 'engine.image': image})
    elif engine is not None:
        values.update(container_image(proc_root, engine))
    return values, files, warnings
