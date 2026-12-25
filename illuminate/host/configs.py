"""The configuration file of a server that runs on the host."""
from __future__ import annotations

import os

from .files import locate, read_file
from .process import option_value
from .redact import digest, flatten, parse_config

def server_config(proc_root: str, process, option, kind, override=None, companions=lambda path: []) -> tuple[dict, list, list]:
    """Read the configuration file of a server other than Radiance: the file that its command line names
    with `option`, or `override`, a host path. `kind` is `json` or `ini`. `companions(path)` lists files that
    sit beside it, in JSON.

    Returns (settings log values, [(path, text)] to keep, warnings), like `engine_config`."""
    warnings, files = [], []
    found = (override, '') if override else None
    if found is None and process is not None and option:
        inside = option_value(process[1], option)
        found = locate(proc_root, process, inside, warnings) if inside else None
    if found is None:
        return {}, files, warnings
    path, prefix = found
    try:
        doc, kept = parse_config(read_file(prefix + path), kind)
    except ValueError as e:
        warnings.append(f'{path}: {e}')  # perhaps half saved: no reading, so no key is marked as gone
        return {}, files, warnings
    files.append((path, kept))
    values = {'config.file': path, 'config.sha256': digest(kept), **flatten(doc, 'config')}
    for other in companions(path):
        if not os.path.isfile(prefix + other):
            continue
        try:
            doc, kept = parse_config(read_file(prefix + other), 'json')
        except (OSError, ValueError) as e:
            warnings.append(f'{other}: {e}')
            continue
        files.append((other, kept))
        values.update(flatten(doc, 'config.shared'))
    return values, files, warnings
