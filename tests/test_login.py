"""The optional login, the HTTPS settings and the self-signed certificate."""
import base64
import http.client
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from illuminate import auth, config, server, tls
from tests.helpers import DbTest


def basic(user, password):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.time = 0.0
        self.guard = auth.Guard('fam', 'pa:ss wörd', clock=lambda: self.time)
        self.good = basic('fam', 'pa:ss wörd')
        self.bad = basic('fam', 'guess')

    def test_the_right_name_and_password_pass(self):
        self.assertEqual(self.guard.check('a', self.good), auth.OK)
        for header in (None, '', 'Token x', 'Basic !!!', basic('other', 'pa:ss wörd')):
            self.assertEqual(self.guard.check('b' + str(header), header), auth.ASK, header)

    def test_three_wrong_tries_in_a_row_lock_that_address_only_for_five_minutes(self):
        self.assertEqual([self.guard.check('a', self.bad) for _ in range(3)], [auth.ASK, auth.ASK, auth.LOCKED])
        self.assertEqual(self.guard.check('a', self.good), auth.LOCKED)
        self.assertEqual(self.guard.check('other', self.good), auth.OK)
        self.time = 299
        self.assertEqual(self.guard.check('a', self.good), auth.LOCKED)
        self.time = 301
        self.assertEqual(self.guard.check('a', self.bad), auth.ASK)  # the count starts again
        self.assertEqual(self.guard.check('a', self.good), auth.OK)

    def test_a_right_password_or_a_request_without_one_does_not_add_to_the_count(self):
        for header in (self.bad, self.bad, None, self.good, self.bad, self.bad, None, None, None):
            self.assertNotEqual(self.guard.check('a', header), auth.LOCKED)


    def test_the_password_alone_works_as_an_api_token(self):
        self.assertEqual(self.guard.check('a', 'Bearer pa:ss wörd'.encode().decode('latin-1')), auth.OK)
        self.assertEqual([self.guard.check('b', 'bearer guess') for _ in range(3)], [auth.ASK, auth.ASK, auth.LOCKED])


class SettingsTests(unittest.TestCase):
    def test_https_turns_on_with_the_switch_or_with_a_certificate(self):
        self.assertFalse(config.load({}).https)
        self.assertTrue(config.load({'HTTPS': '1'}).https)
        self.assertTrue(config.load({'TLS_CERT': 'c', 'TLS_KEY': 'k'}).https)
        self.assertFalse(config.load({'TLS_CERT': 'c', 'TLS_KEY': 'k', 'HTTPS': '0'}).https)

    def test_the_login_needs_a_name_and_a_password(self):
        c = config.load({'AUTH_USER': 'fam', 'AUTH_PASSWORD': 'x'})
        self.assertEqual((c.auth_user, c.auth_password), ('fam', 'x'))
        for env in ({'AUTH_USER': 'fam'}, {'AUTH_PASSWORD': 'x'}):
            with self.assertRaisesRegex(ValueError, 'AUTH_USER and AUTH_PASSWORD'):
                config.load(env)


@unittest.skipUnless(shutil.which('openssl'), 'openssl makes the certificate')
class SelfSignedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_a_certificate_is_made_once_and_loads(self):
        cert, key = tls.self_signed(self.folder)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        with open(cert) as f:
            first = f.read()
        self.assertEqual(tls.self_signed(self.folder), (cert, key))
        with open(cert) as f:
            self.assertEqual(f.read(), first)

    def test_the_certificate_names_the_host_only_when_its_name_is_valid_in_one(self):
        for host, named in (('box.lan', True), ('my_box', False), ('box,DNS:evil.example', False)):
            with self.subTest(host=host), patch.object(tls.socket, 'gethostname', return_value=host):
                cert, _ = tls.self_signed(os.path.join(self.folder, host))
                text = subprocess.run(['openssl', 'x509', '-in', cert, '-noout', '-text'],
                                      check=True, capture_output=True, text=True).stdout
                self.assertIn('DNS:localhost, IP Address:127.0.0.1', text)
                self.assertEqual('DNS:' + host in text, named)
                self.assertNotIn('evil.example', text)

    def test_a_failure_of_openssl_says_why(self):
        error = subprocess.CalledProcessError(1, 'openssl', stderr=b'no entropy')
        with patch.object(tls.subprocess, 'run', side_effect=error), self.assertRaisesRegex(OSError, 'no entropy'):
            tls.self_signed(self.folder)


@unittest.skipUnless(shutil.which('openssl'), 'openssl makes the certificate')
class LoginServerTests(DbTest):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.files = tls.self_signed(folder.name)

    def serve(self, **kwargs):
        httpd = server.make_server('127.0.0.1', 0, login=auth.Guard('fam', 'x'), **kwargs)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1]

    def request(self, port, path, password=None, method='GET', secure=True):
        if secure:
            context = ssl._create_unverified_context()
            conn = http.client.HTTPSConnection('127.0.0.1', port, context=context, timeout=5)
        else:
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        self.addCleanup(conn.close)
        headers = {} if password is None else {'Authorization': basic('fam', password)}
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        response.read()
        return response

    def test_over_https_every_page_and_save_asks_for_the_login(self):
        port = self.serve(tls=self.files)
        for method, path in (('GET', '/'), ('GET', '/api/servers'), ('GET', '/api/stream'), ('POST', '/api/settings')):
            response = self.request(port, path, method=method)
            self.assertEqual(response.status, 401, path)
            self.assertIn('Basic realm="Illuminate"', response.headers['WWW-Authenticate'])
        self.assertEqual(self.request(port, '/api/servers', 'x').status, 200)
        self.assertEqual(self.request(port, '/healthz').status, 200)

    def test_a_locked_address_gets_429(self):
        port = self.serve(tls=self.files)
        statuses = [self.request(port, '/', 'no').status for _ in range(3)]
        self.assertEqual(statuses, [401, 401, 429])
        response = self.request(port, '/', 'x')
        self.assertEqual((response.status, response.headers['Retry-After']), (429, '300'))

    def test_the_login_also_works_over_plain_http(self):
        port = self.serve()
        self.assertEqual(self.request(port, '/api/servers', secure=False).status, 401)
        self.assertEqual(self.request(port, '/api/servers', 'x', secure=False).status, 200)


if __name__ == '__main__':
    unittest.main()
