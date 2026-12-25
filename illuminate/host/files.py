"""Files that a server process sees: through its /proc root, or through its mounts on the host. A server in Docker sees
`/etc/...` paths that are bind mounts of host files; /proc/<pid>/mountinfo maps them back."""
from __future__ import annotations

import os
import re

MAX_FILE_BYTES = 1 << 20  # configuration and template files are a few kB; anything this big is not one


# ---------------------------------------------------------------- mounts

def _unescape(field: str) -> str:
    """mountinfo writes space, tab, newline and backslash as octal escapes, for example \\040."""
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), field)


def parse_mountinfo(text: str) -> list[tuple[str, str, str]]:
    """(device, root inside the device's file system, mount point) for each mount."""
    mounts = []
    for line in text.splitlines():
        fields = line.split(' - ')[0].split()
        if len(fields) >= 5:
            mounts.append((fields[2], _unescape(fields[3]), _unescape(fields[4])))
    return mounts


def _under(path: str, prefix: str) -> bool:
    return prefix == '/' or path == prefix or path.startswith(prefix.rstrip('/') + '/')


def host_path(path: str, engine_mounts: list, host_mounts: list):
    """The host path of a file the engine sees at `path`, or None when no bind mount holds it (the file
    is in the container image) or the host does not mount its device."""
    inside = [m for m in engine_mounts if m[2] != '/' and _under(path, m[2])]
    if not inside:
        return None
    device, root, point = max(inside, key=lambda m: len(m[2]))
    source = root.rstrip('/') + path[len(point.rstrip('/')):] if path != point else root
    outside = [m for m in host_mounts if m[0] == device and _under(source, m[1])]
    if not outside:
        return None
    _, host_root, host_point = max(outside, key=lambda m: len(m[1]))
    rest = source[len(host_root.rstrip('/')):]
    return (host_point.rstrip('/') + rest) or '/'


# ---------------------------------------------------------------- files

def read_file(path: str) -> str:
    with open(path, 'rb') as f:
        data = f.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f'{path} is larger than {MAX_FILE_BYTES} bytes')
    return data.decode(errors='replace')


def read_mounts(proc_root: str, pid: int):
    with open(os.path.join(proc_root, str(pid), 'mountinfo')) as f:
        engine = parse_mountinfo(f.read())
    with open(os.path.join(proc_root, 'self', 'mountinfo')) as f:
        return engine, parse_mountinfo(f.read())


def find_file(proc_root: str, pid, inside: str, mounts):
    """(path to show, path to open) of the file that a process sees at `inside`, or None.

    The host path comes first when this process can open it: the log keeps host paths. Without a mount, the
    process's own file system (`/proc/<pid>/root`) gives the file, and the log keeps the path the process knows."""
    if not os.path.isabs(inside):
        return None
    mapped = host_path(inside, *mounts) if mounts else None
    if mapped is not None and os.path.isfile(mapped):
        return mapped, mapped
    through = os.path.join(proc_root, str(pid), 'root') + inside if pid is not None else None
    if through is not None and os.path.isfile(through):
        return inside, through
    return None


def locate(proc_root: str, process, inside: str, warnings: list):
    """(path to show, prefix to open it with) for a file that the server sees at `inside`, or None.

    The first choice is the server's own view of its file system, `/proc/<pid>/root`. It needs no mount
    and no host path, and works for a server in Docker and for one outside it. The other choices are the
    host path found through the mounts, and the path as it is (a folder that `SETTINGS_LOG_DIR` mounts)."""
    pid = str(process[0])
    if not os.path.isabs(inside):
        try:
            inside = os.path.join(os.readlink(os.path.join(proc_root, pid, 'cwd')), inside)
        except OSError:
            pass
    if os.path.isabs(inside):
        root = os.path.join(proc_root, pid, 'root')
        if os.path.isfile(root + inside):
            return inside, root
        try:
            mapped = host_path(inside, *read_mounts(proc_root, process[0]))
        except OSError:
            mapped = None
        if mapped is not None and os.path.isfile(mapped):
            return mapped, ''
    if os.path.isfile(inside):
        return inside, ''
    warnings.append(f'{inside} is not a file that Illuminate can open. Set options.config_file to its host path '
                    'and mount its folder (SETTINGS_LOG_DIR)')
    return None
