"""HTTP server: dashboard page, static assets, JSON API, CSV export and the live event stream."""
from __future__ import annotations

import contextlib
import gzip
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import ssl
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import auth, db, meters, query, settings, settings_log, state
from .hardware import hwmon

log = logging.getLogger(__name__)

WEB_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')
CONTENT_TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
                 '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml'}
MAX_POST_BYTES = 16384
STREAM_KEEPALIVE_S = 15
GZIP_MIN_BYTES = 2048  # below this, compressing saves less time than it costs
HEALTH_PATH = '/healthz'  # for the container's health check: plain HTTP, no login, no data
LIVE_ROUTES = ('now', 'servers', 'settings')  # they read no stored readings
HOST_PATTERN = re.compile(r'([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:\d+)?')


def static_files() -> dict:
    """URL path -> file path, for everything under web/. Nothing outside it is served."""
    files = {}
    for root, _, names in os.walk(WEB_ROOT):
        for name in names:
            path = os.path.join(root, name)
            files['/static/' + os.path.relpath(path, WEB_ROOT).replace(os.sep, '/')] = path
    files['/'] = os.path.join(WEB_ROOT, 'index.html')
    return files


class HttpError(Exception):
    def __init__(self, status, message=''):
        super().__init__(message)
        self.status = status


@contextlib.contextmanager
def _scoped(q):
    """Run a request for the server that `server=` names, or for the first configured server."""
    server_id = q.get('server') or state.default_server()
    if server_id and server_id not in state.servers:
        raise HttpError(404, f'no server {server_id!r}')
    path = state.paths.get(server_id)
    if path is None:  # no server is configured: the database that db.init opened
        yield
        return
    with db.use(server_id, path):
        yield


def api_get(route: str, q: dict):
    if route == 'dashboard':
        return query.dashboard(q)
    if route == 'now':
        return query.now_view(q.get('tab') or 'Overview', q.get('model') or '')
    if route == 'servers':
        return {'servers': list(state.servers.values())}
    if route == 'settings':
        return {**settings.public(db.settings()), 'sensors': hwmon.power_sensors()}
    reply = query.answer(route, q)
    if reply is None:
        raise HttpError(404)
    return reply


def _change_log(c, data) -> None:
    """Add a change, replace the one that `old` names, or delete the one that `delete` names."""
    if isinstance(data, dict) and set(data) == {'delete'}:
        settings_log.delete_change(c, settings.validate_row(data['delete']))
    elif isinstance(data, dict) and 'old' in data:
        row = settings.validate_row(data['old'])
        settings_log.edit_change(c, row, *settings.validate_change({k: v for k, v in data.items() if k != 'old'}))
    else:
        settings_log.add_change(c, *settings.validate_change(data))


def _try_meter(data) -> dict:
    """Ask a power meter once with settings that are not saved yet: its reply and the numbers in it."""
    config = meters.clean(data, db.setting('power_meter'), need_power=False)
    try:
        reply = meters.create(config).fetch()
    except meters.MeterError as e:
        raise HttpError(502, str(e)) from None
    return {'reply': reply, 'fields': meters.fields(reply)}


class Handler(BaseHTTPRequestHandler):
    static = static_files()
    protocol_version = 'HTTP/1.1'  # the browser reuses connections for the page's many small files
    timeout = 60  # seconds: frees the thread of an idle or stalled connection

    def handle(self):
        try:
            super().handle()
        except (ssl.SSLError, ConnectionError):
            pass  # a refused certificate, or a browser that went away

    def parse_request(self):
        """With HTTPS on, answer a plain HTTP request of any method with a redirect to the same address."""
        if not super().parse_request():
            return False
        if not self.server.tls or isinstance(self.connection, ssl.SSLSocket) or self.path == HEALTH_PATH:
            return True
        host = self.headers.get('Host', '')
        if not HOST_PATTERN.fullmatch(host):
            host = '%s:%d' % self.connection.getsockname()[:2]
        self.send_response(307)  # not permanent, so that turning HTTPS off again works
        self.send_header('Location', 'https://' + host + (self.path if self.path.startswith('/') else '/'))
        self.send_header('Content-Length', '0')
        self.send_header('Connection', 'close')
        self.end_headers()
        return False

    def log_message(self, *args):
        pass

    def _send(self, status, body: bytes, content_type: str, extra=()):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        if len(body) >= GZIP_MIN_BYTES and 'gzip' in self.headers.get('Accept-Encoding', ''):
            # Level 1: a 500 kB chart response shrinks about 3x in about 3 ms.
            body = gzip.compress(body, 1)
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for header in extra:
            self.send_header(*header)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200, extra=()):
        self._send(status, json.dumps(value, allow_nan=False).encode(), 'application/json', extra)

    def _error(self, status, message='', extra=()):
        # Close: a refused POST leaves its body unread, which would be parsed as the next request.
        self._json({'error': message or self.responses.get(status, ('Error',))[0]}, status, [('Connection', 'close'), *extra])

    def _refused(self) -> bool:
        """Answer and return True when this client may not use the dashboard: outside the local network
        while it is LAN only, or without the login while one is set."""
        if self.server.lan_only and not is_lan(self.client_address[0]):
            self._error(403, 'This dashboard answers only computers on the local network (LAN_ONLY=0 turns this off)')
            return True
        if not self.server.login or self.path == HEALTH_PATH:
            return False
        verdict = self.server.login.check(self.client_address[0], self.headers.get('Authorization'))
        if verdict == auth.LOCKED:
            self._error(429, 'Too many wrong passwords. Try again in 5 minutes.', [('Retry-After', str(auth.LOCK_S))])
        elif verdict == auth.ASK:
            self._error(401, 'Log in to see this dashboard', [('WWW-Authenticate', 'Basic realm="Illuminate", charset="UTF-8"')])
        return verdict != auth.OK

    def do_GET(self):
        if self._refused():
            return
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        try:
            if url.path == HEALTH_PATH:
                return self._send(200, b'ok', 'text/plain')
            if url.path == '/api/stream':
                return self._stream()
            if url.path == '/api/live-stream':
                with _scoped(q):
                    live = state.view(db.current_server()).live
                return self._stream(live)
            if url.path in self.static:
                ext = os.path.splitext(self.static[url.path])[1]
                with open(self.static[url.path], 'rb') as f:
                    return self._send(200, f.read(), CONTENT_TYPES.get(ext, 'application/octet-stream'))
            if url.path == '/export':
                with _scoped(q):
                    body = query.export_csv(q)
                return self._send(200, body, 'text/csv',
                                  [('Content-Disposition', 'attachment; filename="illuminate-requests.csv"')])
            if url.path == '/api' or url.path.startswith('/api/'):
                route = url.path[5:] or 'dashboard'
                if route not in LIVE_ROUTES:
                    state.save(q.get('server') or state.default_server())
                with _scoped(q):
                    return self._json(api_get(route, q))
            raise HttpError(404)
        except HttpError as e:
            self._error(e.status, str(e))
        except ValueError as e:
            self._error(400, str(e))
        except ConnectionError:
            pass  # the browser navigated away mid-response
        except Exception as e:  # noqa: BLE001 - report, do not kill the server thread
            log.exception('GET %s failed', self.path)
            self._error(500, str(e))

    def do_POST(self):
        if self._refused():
            return
        try:
            url = urllib.parse.urlparse(self.path)
            if url.path not in ('/api/settings', '/api/settings-log', '/api/power-meter/test'):
                raise HttpError(404)
            origin = self.headers.get('Origin')
            if origin and urllib.parse.urlparse(origin).netloc != self.headers.get('Host'):
                raise HttpError(403, 'Cross-origin request refused')
            if self.headers.get_content_type() != 'application/json':
                raise HttpError(415, 'Expected application/json')
            length = int(self.headers.get('Content-Length') or 0)
            if not 0 < length <= MAX_POST_BYTES:
                raise HttpError(400, 'Missing or oversized body')
            data = json.loads(self.rfile.read(length))
            if url.path == '/api/power-meter/test':
                return self._json(_try_meter(data))
            if url.path == '/api/settings':
                db.save_settings(settings.validate(data, db.settings()))
            else:  # a change that the user types, in one server's settings log
                with _scoped({k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}), db.connect() as c:
                    _change_log(c, data)
            state.stream.notify()
            self._json({'ok': True})
        except HttpError as e:
            self._error(e.status, str(e))
        except (ValueError, TypeError) as e:
            self._error(400, str(e))
        except sqlite3.Error as e:
            log.exception('POST %s failed', self.path)
            self._error(500, str(e))

    def _stream(self, stream=None):
        """Server-sent events: the revision of `state.stream`, or the JSON value of another stream."""
        stream = stream or state.stream
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Accel-Buffering', 'no')
        self.send_header('Connection', 'close')  # a stream has no length, so it ends with its connection
        self.end_headers()
        seen = -1
        try:
            while True:
                changed, seen = stream.wait(seen, STREAM_KEEPALIVE_S)
                if not changed:
                    self.wfile.write(b': keepalive\n\n')
                elif stream is state.stream:
                    self.wfile.write(f'data: {seen}\n\n'.encode())
                else:
                    self.wfile.write(b'data: ' + json.dumps(stream.value, allow_nan=False).encode() + b'\n\n')
                self.wfile.flush()
        except OSError:
            return


class Server(ThreadingHTTPServer):
    daemon_threads = True
    lan_only = True
    tls = None  # ssl.SSLContext: serve HTTPS
    login = None  # auth.Guard

    def finish_request(self, request, client_address):
        """Runs in the request's thread. With HTTPS on, one port takes both: a TLS client gets the handshake
        here, where a silent one cannot block accept(); a plain one gets its redirect from the handler."""
        if not self.tls:
            return super().finish_request(request, client_address)
        try:
            request.settimeout(self.RequestHandlerClass.timeout)
            if request.recv(1, socket.MSG_PEEK) != b'\x16':  # not the start of a TLS handshake
                return super().finish_request(request, client_address)
            secure = self.tls.wrap_socket(request, server_side=True)
        except OSError:
            return None  # a silent or broken client, or one that refused the certificate
        with secure:
            super().finish_request(secure, client_address)


def make_server(bind: str, port: int, lan_only: bool = True, tls=None, login=None) -> Server:
    """`tls` is (certificate file, key file) for HTTPS. `login` is an auth.Guard."""
    context = None
    if tls:  # load before the port opens, so a bad file leaves nothing behind
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*tls)
    server = Server((bind, port), Handler)
    server.lan_only = lan_only
    server.tls = context
    server.login = login
    return server


def is_lan(address: str) -> bool:
    """Is `address` on this computer or on a private network (10/8, 172.16/12, 192.168/16, fc00::/7, link-local)?"""
    try:
        ip = ipaddress.ip_address(address.split('%')[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local
