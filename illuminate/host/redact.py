"""What the settings log may keep of a secret, and how files are fingerprinted."""
from __future__ import annotations

import configparser
import hashlib
import json
import re

from .miniyaml import strip_comment

_SECRET_WORDS = ('apikey', 'password', 'passwd', 'passphrase', 'secret', 'credential', 'cookie', 'bearer',
                 'privatekey')
_AUTH = re.compile(r'auth(?!ors?$)')  # not "author"


def is_secret(name) -> bool:
    """True for a setting or option name whose value must never be stored (API keys, tokens, passwords).

    Case, '-' and '_' are ignored, so api-key, api_keys, apiKey and APIKEY all match. A name that ends
    in "tokens" is a count (max-num-batched-tokens) unless it is only "tokens"."""
    n = re.sub(r'[^a-z0-9]', '', str(name).lower())
    return (n.endswith(('key', 'keys', 'token', 'pass')) or n == 'tokens'
            or any(word in n for word in _SECRET_WORDS) or bool(_AUTH.search(n)))


def hidden(value) -> str:
    """What the log keeps of a secret: a short SHA-256, so a change shows and the value does not.

    A strong key cannot be recovered from it. A weak password can be guessed from it, so the dashboard
    shows a secret only in this form."""
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return '[sha256:' + hashlib.sha256(text.encode()).hexdigest()[:12] + ']'


def redact_args(args: list) -> list:
    """Replace the value of each secret-looking option: `--api-key X` and `--api-key=X`."""
    result, hide_next = [], False
    for arg in args:
        name, sep, secret = arg.partition('=')
        if hide_next:
            result.append(hidden(arg))
        elif arg.startswith('-') and sep and is_secret(name):
            result.append(name + '=' + hidden(secret))
        else:
            result.append(arg)
        hide_next = not hide_next and arg.startswith('-') and not sep and is_secret(arg)
    return result


def redact(value):
    """`value` with the value of every secret-looking mapping key replaced, at any depth."""
    if isinstance(value, dict):
        return {k: hidden(v) if is_secret(k) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def flatten(value, prefix: str) -> dict:
    """{dotted key: value} for the settings log. Mappings become dotted keys; lists stay values."""
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            name = f'{prefix}.{key}'
            result.update({name: hidden(child)} if is_secret(key) else flatten(child, name))
        return result
    return {prefix: redact(value)}
_KEY_LINE = re.compile(r'^(\s*(?:-\s+)?)([^\s:#][^:#]*?)(\s*:)(\s+\S.*)?$')


def redact_text(text: str) -> str:
    """The file text with every value under a secret-looking key replaced: the rest of its line, and
    the lines of its block (deeper lines, or list items at its own indentation)."""
    out, block = [], None  # block: indentation of the open secret key
    for raw in text.split('\n'):
        body = raw.lstrip(' ')
        indent = len(raw) - len(body)
        if block is not None and body and (indent > block or (indent == block and body.startswith('-'))):
            item = body.startswith('-') and indent == block
            out.append(raw[:indent] + ('- ' if item else '') + hidden(body[1:].strip() if item else body))
            continue
        if body:
            block = None
        m = _KEY_LINE.match(raw)
        if m and is_secret(m.group(2)):
            if m.group(4):
                raw = m.group(1) + m.group(2) + m.group(3) + ' ' + hidden(strip_comment(m.group(4)).strip())
            else:
                block = len(m.group(1))
        out.append(raw)
    return '\n'.join(out)


def digest(text: str) -> str:
    """16 hex characters of the SHA-256: enough to see every change."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]
_INI_LINE = re.compile(r'^(\s*)([^\s=:;#\[][^=:]*?)(\s*[=:]\s*)(.*)$')


def redact_ini(text: str) -> str:
    """The INI text with the value of every secret-looking key replaced."""
    out = []
    for raw in text.split('\n'):
        m = _INI_LINE.match(raw)
        out.append(m.group(1) + m.group(2) + m.group(3) + hidden(m.group(4).strip()) if m and is_secret(m.group(2)) else raw)
    return '\n'.join(out)


def parse_config(text: str, kind: str):
    """(document, redacted text to keep) of a JSON object or an INI file. Raises ValueError on anything else.

    JSON is kept in its indented form, so a difference between two versions is line by line."""
    if kind == 'json':
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError('not a JSON object')
        return doc, json.dumps(redact(doc), indent=2, ensure_ascii=False)
    parser = configparser.ConfigParser(interpolation=None, strict=False, allow_no_value=True)
    parser.optionxform = str  # keep the case of keys
    try:
        parser.read_string(text)
    except configparser.Error as e:
        raise ValueError(str(e).splitlines()[0]) from None
    doc = {name: dict(parser[name]) for name in (['DEFAULT'] if parser.defaults() else []) + parser.sections()}
    return doc, redact_ini(text)
