"""HTTP GET over a connection that stays open, for a poll that asks the same server several times a second."""
from __future__ import annotations

import http.client
import io
import urllib.error
import urllib.parse
import urllib.request


class Client:
    """`open` works like urllib.request.urlopen for a GET. One thread uses it, for one server."""

    def __init__(self):
        self._connection: http.client.HTTPConnection | None = None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def open(self, request: urllib.request.Request, timeout: float):
        url = urllib.parse.urlsplit(request.full_url)
        if self._connection is None:
            if url.scheme in urllib.request.getproxies() and not urllib.request.proxy_bypass(url.netloc):
                return urllib.request.urlopen(request, timeout=timeout)
            kind = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            self._connection = kind(url.hostname, url.port, timeout=timeout)
        reused = self._connection.sock is not None  # None: new, or the server said that it closes the connection
        try:
            try:
                reply, body = self._get(request, timeout)
            except ConnectionError:
                # The server may close an idle connection at any time. A new one that fails is a real error.
                if not reused:
                    raise
                self._connection.close()
                reply, body = self._get(request, timeout)
        except BaseException:
            self.close()  # the rest of a late or cut reply must not answer the next request
            raise
        if 300 <= reply.status < 400:
            return urllib.request.urlopen(request, timeout=timeout)  # it follows redirects
        if reply.status >= 400:
            raise urllib.error.HTTPError(request.full_url, reply.status, reply.reason, reply.headers, io.BytesIO(body))
        return io.BytesIO(body)

    def _get(self, request: urllib.request.Request, timeout: float) -> tuple:
        connection = self._connection
        connection.timeout = timeout  # for a new socket
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        connection.request('GET', request.selector, headers=dict(request.header_items()))
        reply = connection.getresponse()
        return reply, reply.read()
