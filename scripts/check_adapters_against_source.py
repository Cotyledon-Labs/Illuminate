#!/usr/bin/env python3
"""Check that each adapter reads endpoints and fields that its server's source code defines.

    scripts/check_adapters_against_source.py TYPE=PATH [TYPE=PATH ...]

TYPE is an adapter type (llamacpp, ollama, strata, basalt, radiance). PATH is a checkout of that server, or
the part of it that holds the HTTP handlers. For every route and field in the adapter's READS, the script
looks for the name as a quoted string in the server's code files (py, cpp, h, hpp, c, go, js, ts, rs).
Tests, docs and build folders do not count. It prints one line per name and exits 1 if any is missing.

It reads the checkout. It never runs or changes the server.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from illuminate import adapter  # noqa: E402

CODE = ('.py', '.cpp', '.cc', '.h', '.hpp', '.c', '.go', '.js', '.ts', '.rs')
SKIP_DIRS = {'.git', 'node_modules', 'build', 'dist', 'tests', 'test', 'testdata', 'docs', 'venv', '.venv'}
MAX_FILE = 4 << 20


def code_text(root: str) -> str:
    parts = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if not name.endswith(CODE) or name.endswith(('_test.go', '_test.cpp')) or name.startswith('test_'):
                continue
            path = os.path.join(folder, name)
            if os.path.getsize(path) > MAX_FILE:
                continue
            with open(path, encoding='utf-8', errors='replace') as f:
                parts.append(f.read())
    return '\n'.join(parts)


def quoted(text: str, name: str) -> bool:
    """True when `name` appears as a whole quoted string (single, double or backtick quotes)."""
    return re.search(r'''(["'`])''' + re.escape(name) + r'''\1''', text) is not None


def check(kind: str, root: str) -> list:
    """[(what, name, found)] for every route and field that the adapter of `kind` reads."""
    reads = adapter.available()[kind].READS
    text = code_text(root)
    results = []
    for path, names in reads.items():
        results.append(('route', path, quoted(text, path.split('?')[0])))
        results.extend(('field', f'{path} {name}', quoted(text, name)) for name in names)
    return results


def main(argv: list) -> int:
    if not argv or any('=' not in a for a in argv):
        print(__doc__)
        return 2
    missing = 0
    for argument in argv:
        kind, _, root = argument.partition('=')
        if kind not in adapter.available():
            print(f'unknown adapter type {kind!r}; known: {", ".join(adapter.available())}')
            return 2
        results = check(kind, root)
        bad = [r for r in results if not r[2]]
        print(f'== {kind}: {len(results) - len(bad)} of {len(results)} found in {root}')
        for what, name, found in results:
            if not found:
                print(f'   MISSING {what}: {name}')
        missing += len(bad)
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
