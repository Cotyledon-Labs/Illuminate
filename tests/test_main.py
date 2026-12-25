"""The start and the end of the process, and the container's health check."""
import json
import os
import re
import signal
import subprocess
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

from illuminate import __main__ as entry

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ServeTests(unittest.TestCase):
    def test_docker_stop_writes_the_held_readings_before_the_process_ends(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        class Httpd:
            def serve_forever(self):
                os.kill(os.getpid(), signal.SIGTERM)
                signal.pause()
        with patch.object(entry.state, 'finish') as finish, self.assertRaises(SystemExit) as end:
            entry.serve(Httpd())
        self.assertEqual(end.exception.code, 0)
        finish.assert_called_once_with()


class HealthCheckTests(unittest.TestCase):
    def check(self, status):
        """The exit code of the Dockerfile's health check against a server that answers `status`."""
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status if self.path == '/healthz' else 404)
                self.end_headers()

            def log_message(self, *args):
                pass
        with open(os.path.join(ROOT, 'Dockerfile')) as f:
            command = json.loads(re.search(r'HEALTHCHECK.*\\\n\s+CMD (\[.*\])', f.read()).group(1))
        server = HTTPServer(('127.0.0.1', 0), Handler)
        Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
        env = {**os.environ, 'PORT': str(server.server_address[1])}
        try:
            up = subprocess.run(command, env=env, capture_output=True, timeout=10).returncode
        finally:
            server.shutdown()
            server.server_close()
        down = subprocess.run(command, env=env, capture_output=True, timeout=10).returncode
        return up, down

    def test_it_passes_only_when_the_server_answers_200(self):
        up, down = self.check(200)
        self.assertEqual(up, 0)
        self.assertNotEqual(down, 0)
        self.assertNotEqual(self.check(500)[0], 0)


if __name__ == '__main__':
    unittest.main()
