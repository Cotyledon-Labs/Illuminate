import http.server
import json
import socket
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from illuminate import keepalive


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.server.connections += 1

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get('Authorization')))
        if self.path == '/moved':
            self.send_response(302)
            self.send_header('Location', '/target')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if self.path == '/slow':
            self.server.release.wait(5)
        body = json.dumps({'path': self.path}).encode()
        self.send_response(503 if self.path == '/busy' else 200)
        self.send_header('Content-Length', str(len(body) + (5 if self.path == '/short' else 0)))
        if self.path == '/close':
            self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        if self.path in ('/drop', '/short'):  # hang up without notice, as an idle timeout or a restart does
            self.close_connection = True


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.connections, self.server.seen, self.server.release = 0, [], threading.Event()
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
        self.client = keepalive.Client()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)
        self.addCleanup(self.client.close)
        no_proxy = patch.object(urllib.request, 'getproxies', return_value={})
        no_proxy.start()
        self.addCleanup(no_proxy.stop)

    def get(self, path, timeout=5):
        url = f'http://127.0.0.1:{self.server.server_address[1]}{path}'
        with self.client.open(urllib.request.Request(url, headers={'Authorization': 'Bearer k'}), timeout) as reply:
            return json.load(reply)['path']

    def test_requests_share_one_connection_and_carry_the_headers_and_the_query(self):
        for path in ('/a?since=1', '/b', '/c'):
            self.assertEqual(self.get(path), path)
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.server.seen, [('/a?since=1', 'Bearer k'), ('/b', 'Bearer k'), ('/c', 'Bearer k')])

    def test_a_server_that_closes_the_connection_gets_a_new_one_without_an_error(self):
        for path in ('/close', '/drop', '/a'):
            self.assertEqual(self.get(path), path)
        self.assertEqual(self.server.connections, 3)

    def test_a_new_connection_that_fails_is_not_tried_again(self):
        with patch.object(keepalive.http.client.HTTPConnection, 'connect', side_effect=ConnectionRefusedError('no')) as call, \
                self.assertRaises(ConnectionRefusedError):
            self.get('/a')
        self.assertEqual(call.call_count, 1)

    def test_an_error_status_raises_like_urlopen_and_keeps_the_connection(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get('/busy')
        self.assertEqual((caught.exception.code, str(caught.exception)), (503, 'HTTP Error 503: Service Unavailable'))
        caught.exception.close()
        self.assertEqual(self.get('/a'), '/a')
        self.assertEqual(self.server.connections, 1)

    def test_each_request_has_its_own_timeout_and_a_late_reply_never_answers_the_next_request(self):
        self.assertEqual(self.get('/a'), '/a')
        with self.assertRaises(socket.timeout):  # TimeoutError since Python 3.10
            self.get('/slow', timeout=.05)
        self.assertEqual([path for path, _ in self.server.seen], ['/a', '/slow'])  # a slow server is not asked twice
        self.server.release.set()
        self.assertEqual(self.get('/b'), '/b')

    def test_a_cut_reply_is_an_error_and_the_next_request_works(self):
        with self.assertRaises(keepalive.http.client.IncompleteRead):
            self.get('/short')
        self.assertEqual(self.get('/a'), '/a')

    def test_a_redirect_is_followed(self):
        self.assertEqual(self.get('/moved'), '/target')

    def test_a_proxy_and_its_exceptions_are_honoured(self):
        with patch.object(urllib.request, 'getproxies', return_value={'http': 'http://proxy:3128'}):
            with patch.object(urllib.request, 'proxy_bypass', return_value=False), \
                    patch.object(urllib.request, 'urlopen', return_value='through the proxy') as urlopen:
                request = urllib.request.Request('http://engine:8000/history')
                self.assertEqual(self.client.open(request, 2), 'through the proxy')
            urlopen.assert_called_once_with(request, timeout=2)
            with patch.object(urllib.request, 'proxy_bypass', return_value=True):
                self.assertEqual(self.get('/a'), '/a')

    def test_https_uses_a_tls_connection(self):
        with patch.object(keepalive.http.client, 'HTTPSConnection', side_effect=OSError('tls')) as https, \
                self.assertRaises(OSError):
            self.client.open(urllib.request.Request('https://engine/history'), 2)
        https.assert_called_once_with('engine', None, timeout=2)


if __name__ == '__main__':
    unittest.main()
