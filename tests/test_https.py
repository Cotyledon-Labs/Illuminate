"""Connection reuse (HTTP/1.1) and the optional HTTPS setting."""
import contextlib
import http.client
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from illuminate import config, server, state
from tests.helpers import DbTest


def serve(case, **kwargs):
    httpd = server.make_server('127.0.0.1', 0, **kwargs)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    case.addCleanup(httpd.server_close)
    case.addCleanup(httpd.shutdown)
    return httpd.server_address[1]


class KeepAliveTests(DbTest):
    def setUp(self):
        super().setUp()
        self.port = serve(self)
        self.conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(self.conn.close)

    def request(self, method, path, body=None, headers={}):
        self.conn.request(method, path, body, headers)
        response = self.conn.getresponse()
        response.read()
        return response

    def test_one_connection_serves_several_requests(self):
        first = self.request('GET', '/')
        sock = self.conn.sock
        second = self.request('GET', '/static/css/style.css')
        self.assertEqual((first.version, first.status, second.status), (11, 200, 200))
        self.assertIs(self.conn.sock, sock)
        self.assertIsNotNone(sock)

    def test_an_error_closes_the_connection_so_an_unread_body_is_not_read_as_a_request(self):
        response = self.request('POST', '/api/nothing', b'GET / HTTP/1.1\r\n\r\n')
        self.assertEqual((response.status, response.headers['Connection']), (404, 'close'))

    def test_a_stream_closes_its_connection_when_it_ends(self):
        with patch.object(server, 'STREAM_KEEPALIVE_S', 0.05):
            self.conn.request('GET', '/api/stream')
            response = self.conn.getresponse()
            self.assertEqual(response.headers['Connection'], 'close')
            self.assertTrue(response.readline())
            response.close()
            state.stream.notify()

    def test_the_favicon_is_served_as_svg(self):
        self.conn.request('GET', '/static/favicon.svg')
        response = self.conn.getresponse()
        self.assertEqual((response.status, response.headers['Content-Type']), (200, 'image/svg+xml'))
        self.assertIn(b'<svg', response.read())


class TlsConfigTests(unittest.TestCase):
    def test_https_is_off_by_default(self):
        c = config.load({})
        self.assertEqual((c.tls_cert, c.tls_key), ('', ''))

    def test_relative_paths_count_from_the_data_folder_and_absolute_paths_stay(self):
        c = config.load({'DB': '/data/history.db', 'TLS_CERT': 'tls/cert.pem', 'TLS_KEY': '/etc/key.pem'})
        self.assertEqual((c.tls_cert, c.tls_key), (os.path.join('/data', 'tls/cert.pem'), '/etc/key.pem'))

    def test_one_of_the_two_alone_is_refused(self):
        for env in ({'TLS_CERT': 'c'}, {'TLS_KEY': 'k'}):
            with self.assertRaisesRegex(ValueError, 'TLS_CERT and TLS_KEY'):
                config.load(env)


@unittest.skipUnless(shutil.which('openssl'), 'openssl makes the test certificate')
class HttpsTests(DbTest):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cert = os.path.join(folder.name, 'cert.pem')
        key = os.path.join(folder.name, 'key.pem')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=DNS:localhost', '-keyout', key, '-out', self.cert],
                       check=True, capture_output=True)
        self.port = serve(self, tls=(self.cert, key))

    def get(self):
        context = ssl.create_default_context(cafile=self.cert)
        conn = http.client.HTTPSConnection('localhost', self.port, context=context, timeout=5)
        self.addCleanup(conn.close)
        conn.request('GET', '/api/servers')
        return conn.getresponse().status

    def test_the_dashboard_answers_over_https(self):
        self.assertEqual(self.get(), 200)

    def plain(self, request):
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
            sock.sendall(request)
            reply = b''
            with contextlib.suppress(ConnectionResetError):
                while chunk := sock.recv(1000):
                    reply += chunk
        return reply.decode()

    def test_plain_http_is_redirected_to_the_same_address_over_https(self):
        for method in ('GET', 'POST', 'HEAD'):
            reply = self.plain(f'{method} /api/servers?a=1 HTTP/1.1\r\nHost: box.lan:8001\r\n\r\n'.encode())
            self.assertTrue(reply.startswith('HTTP/1.1 307'), reply)
            self.assertIn('Location: https://box.lan:8001/api/servers?a=1\r\n', reply)

    def test_a_strange_host_header_redirects_to_the_address_that_was_reached(self):
        reply = self.plain(b'GET /x HTTP/1.1\r\nHost: evil.example/@\r\n\r\n')
        self.assertIn(f'Location: https://127.0.0.1:{self.port}/x\r\n', reply)

    def test_the_health_check_answers_over_plain_http(self):
        reply = self.plain(b'GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
        self.assertTrue(reply.startswith('HTTP/1.1 200'), reply)

    def test_a_silent_or_broken_client_does_not_block_or_log_for_the_others(self):
        silent = socket.create_connection(('127.0.0.1', self.port), timeout=5)
        self.addCleanup(silent.close)
        self.assertEqual(self.get(), 200)
        with patch('socketserver.BaseServer.handle_error') as failed:
            self.plain(b'\x16\x03\x01\x00\x04junk')
            socket.create_connection(('127.0.0.1', self.port), timeout=5).close()
            self.assertEqual(self.get(), 200)
        failed.assert_not_called()


if __name__ == '__main__':
    unittest.main()
