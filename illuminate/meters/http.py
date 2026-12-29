"""A power meter with a JSON API. The user picks the fields that hold the power and the energy counter."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import math
import os
import re
import socket
import threading
import urllib.parse

from .base import Meter, MeterError, Reading
from .. import mdns

AUTHS = ('none', 'basic', 'digest', 'bearer')
POWER_UNITS = {'W': 1, 'kW': 1000, 'mW': .001}  # to watts
ENERGY_UNITS = {'kWh': 1, 'Wh': .001, 'Wmin': 1 / 60000}  # to kWh
TIMEOUT_S = 3  # for a whole request
MAX_BODY = 65536
MAX_FIELDS = 300
HASHES = {'MD5': hashlib.md5, 'SHA-256': hashlib.sha256}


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
        self.address = urllib.parse.urlsplit(config['url'])
        self.target = self.address.path + ('?' + self.address.query if self.address.query else '')

    def _authorization(self) -> str | None:
        auth, secret = self.config['auth'], self.config['secret']
        if auth == 'basic':
            return 'Basic ' + base64.b64encode(f'{self.config["user"]}:{secret}'.encode()).decode()
        if auth == 'bearer':
            return 'Bearer ' + secret
        if auth == 'digest':
            return self.digest.header('GET', self.target)
        return None

    def _get(self) -> tuple:
        """(status, WWW-Authenticate header, body) of one request, within TIMEOUT_S.

        http.client follows no redirect, which could carry the login to another device, and uses no proxy. Its own
        timeout restarts with each byte, so a timer ends the connection of a device that answers too slowly."""
        connection = mdns.connection(self.address.scheme, self.address.hostname, self.address.port, timeout=TIMEOUT_S)
        late = threading.Event()
        held: list = []

        def cut():
            late.set()
            for sock in held or [connection.sock]:
                if sock is not None:
                    with contextlib.suppress(OSError):
                        socket.socket.shutdown(sock, socket.SHUT_RDWR)
        timer = threading.Timer(TIMEOUT_S, cut)
        timer.daemon = True
        timer.start()
        headers = {'Accept': 'application/json'}
        if authorization := self._authorization():
            headers['Authorization'] = authorization
        try:
            connection.connect()
            held.append(connection.sock)  # the reply takes the socket from the connection
            connection.request('GET', self.target, headers=headers)
            with connection.getresponse() as reply:
                result = reply.status, reply.headers.get('WWW-Authenticate', ''), reply.read(MAX_BODY + 1)
        except socket.gaierror:
            raise MeterError(f'Cannot find {self.address.hostname} on the network. '
                             'Check the name, or enter the IP address of the meter.') from None
        except (OSError, http.client.HTTPException) as e:
            reason = f'no full reply in {TIMEOUT_S} s' if late.is_set() else e or type(e).__name__
            raise MeterError(f'Cannot reach the meter: {reason}') from None
        finally:
            timer.cancel()
            connection.close()
        if late.is_set():  # a reply without a length looks complete when it is cut
            raise MeterError(f'Cannot reach the meter: no full reply in {TIMEOUT_S} s')
        return result

    def fetch(self):
        """The decoded reply of the meter."""
        status, challenge, body = self._get()
        # The first digest request gets the challenge. A later one can find that its challenge expired.
        if status == 401 and self.config['auth'] == 'digest' and self.digest.accept(challenge):
            status, challenge, body = self._get()
        if status in (401, 403):
            raise MeterError(f'The meter refused the login (HTTP {status})', refused=True)
        if 300 <= status < 400:
            raise MeterError('The meter sent a redirect. Enter the final address.')
        if status != 200:
            raise MeterError(f'The meter answered with HTTP {status}')
        if len(body) > MAX_BODY:
            raise MeterError(f'The reply of the meter is larger than {MAX_BODY // 1024} kB')
        try:
            return json.loads(body)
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
