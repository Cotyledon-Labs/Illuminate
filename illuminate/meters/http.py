"""A power meter with a JSON API. The user picks the fields that hold the power and the energy counter."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from .base import Meter, MeterError, Reading

AUTHS = ('none', 'basic', 'digest', 'bearer')
POWER_UNITS = {'W': 1, 'kW': 1000, 'mW': .001}  # to watts
ENERGY_UNITS = {'kWh': 1, 'Wh': .001, 'Wmin': 1 / 60000}  # to kWh
TIMEOUT_S = 3
MAX_BODY = 65536
MAX_FIELDS = 300
HASHES = {'MD5': hashlib.md5, 'SHA-256': hashlib.sha256}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the login to another device, so it is an error."""

    def redirect_request(self, *args):
        return None


def number(value) -> float | None:
    """The number in a JSON value. Some APIs send it as text."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def pick(value, path: list):
    """The value at `path`, a list of object keys and array positions. None when it is not there."""
    for key in path:
        if isinstance(value, dict) and isinstance(key, str):
            value = value.get(key)
        elif isinstance(value, list) and isinstance(key, int) and key < len(value):
            value = value[key]
        else:
            return None
    return value


def fields(value, path: tuple = ()) -> list:
    """Every number in a reply, as {path, value}: the choices for the power and energy fields."""
    if isinstance(value, dict):
        children = value.items()
    elif isinstance(value, list):
        children = enumerate(value)
    else:
        n = number(value)
        return [] if n is None or not path else [{'path': list(path), 'value': n}]
    found: list = []
    for key, child in children:
        if len(found) >= MAX_FIELDS or len(path) >= 20:
            break
        found += fields(child, (*path, key))
    return found[:MAX_FIELDS]


class Digest:
    """HTTP digest access (RFC 7616) with qop=auth. One challenge serves many requests, each with the next count."""

    def __init__(self, user: str, password: str):
        self.user, self.password = user, password
        self.challenge: dict | None = None
        self.count = 0

    def accept(self, header: str) -> bool:
        """Take the challenge of a 401 reply. False when it is not one that this class can answer."""
        scheme, _, rest = header.partition(' ')
        found = {k.lower(): quoted or plain for k, quoted, plain in re.findall(r'(\w+)\s*=\s*(?:"([^"]*)"|([^\s,"]+))', rest)}
        found['algorithm'] = found.get('algorithm', 'MD5').upper()
        if (scheme.lower() != 'digest' or found['algorithm'] not in HASHES or not found.get('nonce')
                or 'auth' not in [q.strip() for q in found.get('qop', '').split(',')]):
            return False
        self.challenge, self.count = found, 0
        return True

    def header(self, method: str, uri: str, cnonce: str | None = None) -> str | None:
        c = self.challenge
        if c is None:
            return None
        self.count += 1
        count, cnonce = f'{self.count:08x}', cnonce or os.urandom(8).hex()
        digest = lambda text: HASHES[c['algorithm']](text.encode()).hexdigest()  # noqa: E731
        realm = c.get('realm', '')
        response = digest(':'.join((digest(f'{self.user}:{realm}:{self.password}'), c['nonce'], count, cnonce, 'auth',
                                    digest(f'{method}:{uri}'))))
        user = self.user.replace('\\', '\\\\').replace('"', '\\"')
        opaque = f', opaque="{c["opaque"]}"' if 'opaque' in c else ''
        return (f'Digest username="{user}", realm="{realm}", nonce="{c["nonce"]}", uri="{uri}", '
                f'algorithm={c["algorithm"]}, response="{response}", qop=auth, nc={count}, cnonce="{cnonce}"{opaque}')


class HttpMeter(Meter):
    type = 'http'
    label = 'Other meter with a JSON API'

    def __init__(self, config: dict):
        super().__init__(config)
        self.digest = Digest(config['user'], config['secret'])
        # No proxy: the meter is on the local network.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def _authorization(self) -> str | None:
        auth, secret = self.config['auth'], self.config['secret']
        if auth == 'basic':
            return 'Basic ' + base64.b64encode(f'{self.config["user"]}:{secret}'.encode()).decode()
        if auth == 'bearer':
            return 'Bearer ' + secret
        if auth == 'digest':
            parts = urllib.parse.urlsplit(self.config['url'])
            return self.digest.header('GET', parts.path + ('?' + parts.query if parts.query else ''))
        return None

    def _get(self) -> bytes:
        headers = {'Accept': 'application/json'}
        if authorization := self._authorization():
            headers['Authorization'] = authorization
        with self.opener.open(urllib.request.Request(self.config['url'], headers=headers), timeout=TIMEOUT_S) as reply:
            body = reply.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise MeterError(f'The reply of the meter is larger than {MAX_BODY // 1024} kB')
        return body

    def fetch(self):
        """The decoded reply of the meter."""
        try:
            try:
                body = self._get()
            except urllib.error.HTTPError as e:
                # The first digest request gets the challenge. A later one can find that its challenge expired.
                e.close()
                if e.code != 401 or self.config['auth'] != 'digest' or not self.digest.accept(e.headers.get('WWW-Authenticate', '')):
                    raise
                body = self._get()
            return json.loads(body)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401, 403):
                raise MeterError(f'The meter refused the login (HTTP {e.code})', refused=True) from None
            if 300 <= e.code < 400:
                raise MeterError('The meter sent a redirect. Enter the final address.') from None
            raise MeterError(f'The meter answered with HTTP {e.code}') from None
        except urllib.error.URLError as e:
            raise MeterError(f'Cannot reach the meter: {e.reason}') from None
        except (OSError, http.client.HTTPException) as e:
            raise MeterError(f'Cannot reach the meter: {e or type(e).__name__}') from None
        except (ValueError, RecursionError):
            raise MeterError('The reply of the meter is not JSON') from None

    def read(self) -> Reading:
        reply = self.fetch()
        watts = number(pick(reply, self.config['power_path']))
        if watts is None or watts < 0:
            raise MeterError('The power field of the meter holds no usable number')
        kwh = number(pick(reply, self.config['energy_path'])) if self.config['energy_path'] else None
        return Reading(watts * POWER_UNITS[self.config['power_unit']],
                       kwh * ENERGY_UNITS[self.config['energy_unit']] if kwh is not None and kwh >= 0 else None)
