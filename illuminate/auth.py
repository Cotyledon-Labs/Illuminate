"""The optional dashboard login: HTTP Basic for browsers, or the password as a bearer token for scripts.

It keeps honest people and the mildly curious out, no more."""
from __future__ import annotations

import base64
import hmac
import threading
import time

OK, ASK, LOCKED = 'ok', 'ask', 'locked'
TRIES = 3
LOCK_S = 300


class Guard:
    """One user name and password. TRIES wrong ones in a row lock out that address for LOCK_S seconds.

    The counts live in memory: a restart clears them."""

    def __init__(self, user: str, password: str, clock=time.monotonic):
        self._basic = f'{user}:{password}'.encode()
        self._token = password.encode()
        self._clock = clock
        self._lock = threading.Lock()
        self._wrong = {}  # address -> wrong tries in a row
        self._until = {}  # address -> end of its lockout

    def check(self, address: str, header: str | None) -> str:
        """OK, ASK (send the browser's login prompt) or LOCKED, for one request's Authorization header."""
        with self._lock:
            if address in self._until:
                if self._clock() < self._until[address]:
                    return LOCKED
                del self._until[address]
            scheme, _, value = (header or '').partition(' ')
            scheme = scheme.lower()
            if scheme == 'basic':
                expected = self._basic
                try:
                    given = base64.b64decode(value, validate=True)
                except ValueError:
                    given = b''
            elif scheme == 'bearer':
                expected = self._token
                given = value.encode('latin-1', errors='replace')  # http.server decodes headers as Latin-1
            else:
                return ASK  # the browser's first request carries none: not a wrong try
            if hmac.compare_digest(given, expected):
                self._wrong.pop(address, None)
                return OK
            self._wrong[address] = self._wrong.get(address, 0) + 1
            if self._wrong[address] < TRIES:
                return ASK
            del self._wrong[address]
            self._until[address] = self._clock() + LOCK_S
            return LOCKED
