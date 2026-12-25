"""The YAML subset that engine and compose files use. The standard library has no YAML reader."""
from __future__ import annotations

import re

# ---------------------------------------------------------------- YAML

_INT = re.compile(r'[-+]?\d+')
_FLOAT = re.compile(r'[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?')


def strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            quote = None if ch == quote else quote
        elif ch in '"\'':
            quote = ch
        elif ch == '#' and (i == 0 or line[i - 1] in ' \t'):
            return line[:i]
    return line


def _split_key(content: str):
    """(key, rest) for `key: value` or `key:`, else None. The colon must be outside quotes."""
    quote = None
    for i, ch in enumerate(content):
        if quote:
            quote = None if ch == quote else quote
        elif ch in '"\'':
            quote = ch
        elif ch == ':' and (i + 1 == len(content) or content[i + 1] == ' '):
            return _scalar(content[:i].strip()), content[i + 1:].strip()
    return None


def _scalar(text: str):
    if not text:
        return None
    if text[0] in "&*!|>@`":
        raise ValueError(f'unsupported YAML value: {text[:40]}')
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if text.startswith('[') and text.endswith(']') and not re.search(r'[\[\]{}]', text[1:-1]):
        inner = text[1:-1].strip()
        return [_scalar(part.strip()) for part in inner.split(',')] if inner else []
    if text.startswith(('[', '{')):
        return text  # nested flow collections are kept as their text
    if text in ('true', 'True', 'false', 'False'):
        return text.lower() == 'true'
    if text in ('null', 'Null', '~'):
        return None
    if _INT.fullmatch(text):
        return int(text)
    if _FLOAT.fullmatch(text):
        return float(text)
    return text


def parse_yaml(text: str) -> dict:
    """The block mappings, block lists and scalars of the simple YAML in engine and compose files.

    Raises ValueError on anything else (block scalars, anchors, tags, several documents), so a
    reading is either right or refused, never silently wrong."""
    lines = []
    for number, raw in enumerate(text.splitlines(), 1):
        content = strip_comment(raw).rstrip()
        if not content.strip():
            continue
        body = content.lstrip(' ')
        if body.startswith('\t'):
            raise ValueError(f'line {number}: tab in indentation')
        if body.startswith(('---', '...', '%', '?')):
            raise ValueError(f'line {number}: unsupported YAML: {body[:40]}')
        lines.append([len(content) - len(body), body, number])
    if not lines:
        return {}
    value, end = _block(lines, 0, lines[0][0])
    if end != len(lines):
        raise ValueError(f'line {lines[end][2]}: unexpected indentation')
    if not isinstance(value, dict):
        raise ValueError('the file is not a mapping')
    return value


def _is_item(body: str) -> bool:
    return body == '-' or body.startswith('- ')


def _block(lines: list, i: int, indent: int):
    if _is_item(lines[i][1]):
        return _list(lines, i, indent)
    return _mapping(lines, i, indent)


def _child(lines: list, i: int, indent: int):
    """The value of a key or list item that has nothing after it on its own line."""
    if i < len(lines) and lines[i][0] > indent:
        return _block(lines, i, lines[i][0])
    return None, i


def _mapping(lines: list, i: int, indent: int):
    result = {}
    while i < len(lines) and lines[i][0] == indent and not _is_item(lines[i][1]):
        pair = _split_key(lines[i][1])
        if pair is None:
            raise ValueError(f'line {lines[i][2]}: expected "key: value"')
        key, rest = pair
        if rest:
            result[str(key)] = _scalar(rest)
            i += 1
        elif i + 1 < len(lines) and lines[i + 1][0] == indent and _is_item(lines[i + 1][1]):
            result[str(key)], i = _list(lines, i + 1, indent)  # a list may sit at its key's indentation
        else:
            result[str(key)], i = _child(lines, i + 1, indent)
    return result, i


def _list(lines: list, i: int, indent: int):
    result = []
    while i < len(lines) and lines[i][0] == indent and _is_item(lines[i][1]):
        body = lines[i][1][1:].lstrip(' ')
        if not body:
            item, i = _child(lines, i + 1, indent)
        elif _split_key(body) is not None:
            # "- key: value" starts a mapping whose keys line up with "key".
            lines[i] = [indent + len(lines[i][1]) - len(body), body, lines[i][2]]
            item, i = _mapping(lines, i, lines[i][0])
        else:
            item, i = _scalar(body), i + 1
        result.append(item)
    return result, i
