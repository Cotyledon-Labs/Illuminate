#!/usr/bin/env python3
"""The version of the project.

    scripts/release.py version                   print the version; fail if the files that hold it differ
    scripts/release.py bump major|minor|patch    raise the version in those files, and print the new one
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# file -> the line that holds the version, as (before, after)
VERSION_LINES = {'illuminate/__init__.py': ("VERSION = '", "'"), 'pyproject.toml': ('version = "', '"'),
                 'compose.yaml': ('    image: illuminate:', '')}
PARTS = ('major', 'minor', 'patch')


def read(root: str, name: str) -> str:
    with open(os.path.join(root, name), encoding='utf-8') as f:
        return f.read()


def write(root: str, name: str, text: str) -> None:
    with open(os.path.join(root, name), 'w', encoding='utf-8') as f:
        f.write(text)


def replace_once(text: str, pattern: str, new: str, name: str) -> str:
    text, n = re.subn(pattern, lambda m: new, text, flags=re.M)
    if n != 1:
        sys.exit(f'{name}: expected one line like {pattern}, found {n}')
    return text


def line_pattern(name: str) -> str:
    before, after = VERSION_LINES[name]
    return f'^{re.escape(before)}([^\\s\'"]+){re.escape(after)}$'


def version(root: str) -> str:
    found = {}
    for name in VERSION_LINES:
        values = re.findall(line_pattern(name), read(root, name), re.M)
        if len(values) != 1:
            sys.exit(f'{name}: expected one version line, found {len(values)}')
        found[name] = values[0]
    if len(set(found.values())) != 1:
        sys.exit(f'the versions differ: {found}')
    return found[name]


def bump(root: str, part: str) -> str:
    old = version(root)
    if not re.fullmatch(r'\d+\.\d+\.\d+', old):
        sys.exit(f'not a version like 1.2.3: {old!r}')
    numbers = [int(n) for n in old.split('.')]
    i = PARTS.index(part)
    new = '.'.join(map(str, numbers[:i] + [numbers[i] + 1] + [0] * (2 - i)))
    for name, (before, after) in VERSION_LINES.items():
        write(root, name, replace_once(read(root, name), line_pattern(name), before + new + after, name))
    return new


def main(argv: list) -> None:
    if argv == ['version']:
        print(version(ROOT))
    elif len(argv) == 2 and argv[0] == 'bump' and argv[1] in PARTS:
        print(bump(ROOT, argv[1]))
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
