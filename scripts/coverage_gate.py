"""Fail unless every Python source file has at least 90% line and 90% branch coverage.

Usage: python scripts/coverage_gate.py coverage.json
"""
import json
import sys

FLOOR = 90.0


def main(path: str) -> int:
    with open(path) as f:
        files = json.load(f)['files']
    failures = []
    for name, data in sorted(files.items()):
        s = data['summary']
        # From the counts: the coverage release for Python 3.9 does not report these percentages.
        lines = 100 * s['covered_lines'] / s['num_statements'] if s['num_statements'] else 100.0
        branches = 100 * s['covered_branches'] / s['num_branches'] if s['num_branches'] else 100.0
        flag = '' if lines >= FLOOR and branches >= FLOOR else '  <-- below floor'
        print(f'{name:55} lines {lines:6.1f}%  branches {branches:6.1f}%{flag}')
        if flag:
            failures.append(name)
    if failures:
        print(f'\n{len(failures)} file(s) below {FLOOR}%')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
