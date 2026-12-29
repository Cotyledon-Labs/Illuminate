"""Finding `.local` names with multicast DNS, against a fake device on this computer."""
import socket
import struct
import threading
import unittest
import urllib.request
from unittest.mock import patch

from illuminate import adapter, keepalive, mdns
from illuminate.meters import MeterError
from tests.test_meters import DeviceTest

NAME = b'\x04plug\x05local\x00'
POINTER = b'\xc0\x0c'  # to the name in the question


def record(name=POINTER, kind=1, data=bytes([127, 0, 0, 1]), ttl=120, cls=0x8001):
    return name + struct.pack('!HHIH', kind, cls, ttl, len(data)) + data


def reply(*records, ident=7, flags=0x8400, question=NAME + b'\x00\x01\x00\x01'):
    return struct.pack('!6H', ident, flags, 1 if question else 0, len(records), 0, 0) + question + b''.join(records)


class ParseTests(unittest.TestCase):
    def test_takes_the_address_and_its_lifetime(self):
        text = record(kind=16, data=b'\x01x')
        self.assertEqual(mdns.answer(reply(text, record()), 7, 'plug.local'), ('127.0.0.1', 120))
        self.assertEqual(mdns.answer(reply(record(b'\x04PLUG\x05Local\x00'), question=b''), 7, 'plug.local'), ('127.0.0.1', 120))

    def test_ignores_what_does_not_answer_the_question(self):
        good = reply(record())
        cases = {'other id': reply(record(), ident=8), 'a question': reply(record(), flags=0), 'no records': reply(),
                 'other name': reply(record(b'\x05other\x05local\x00')), 'IPv6': reply(record(kind=28, data=bytes(16))),
                 'bad length': reply(record(data=b'\x01')), 'other class': reply(record(cls=3)), 'empty': b'',
                 'pointer loop': reply(record(b'\xc0\x1c'))}
        for name, packet in cases.items():
            self.assertIsNone(mdns.answer(packet, 7, 'plug.local'), name)
        for length in range(len(good)):
            self.assertIsNone(mdns.answer(good[:length], 7, 'plug.local'), length)


class ResolveTests(DeviceTest):
    def setUp(self):
        mdns.CACHE.clear()
        self.addCleanup(mdns.CACHE.clear)
        self.questions = []

    def responder(self, ignore=0):
        """A device that answers each question after the first `ignore`. The questions go to it, not to the network."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('127.0.0.1', 0))
        sock.settimeout(5)

        def serve():
            while True:
                try:
                    packet, sender = sock.recvfrom(9000)
                except OSError:
                    return
                if packet == b'stop':
                    return
                self.questions.append(packet)
                if len(self.questions) > ignore:
                    sock.sendto(b'noise', sender)
                    sock.sendto(reply(record(), ident=struct.unpack('!H', packet[:2])[0]), sender)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()

        def stop():
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.sendto(b'stop', sock.getsockname())
            thread.join(5)
            sock.close()
        self.addCleanup(stop)
        for target, value in (('GROUP', sock.getsockname()), ('WAIT_S', .1)):
            change = patch.object(mdns, target, value)
            change.start()
            self.addCleanup(change.stop)
        loopback = [i for i in socket.if_nameindex() if i[1].startswith('lo')][:1]
        change = patch('socket.if_nameindex', return_value=loopback)
        change.start()
        self.addCleanup(change.stop)

    def test_asks_again_when_a_packet_is_lost_and_remembers_the_answer(self):
        self.responder(ignore=1)
        self.assertEqual(mdns.resolve('Plug.local.', clock=lambda: 100), '127.0.0.1')
        self.assertEqual(len(self.questions), 2)
        self.assertEqual(self.questions[0][12:], b'\x04plug\x05local\x00\x00\x01\x00\x01')
        self.assertEqual(mdns.resolve('plug.local', clock=lambda: 159), '127.0.0.1')
        self.assertEqual(len(self.questions), 2)
        mdns.resolve('plug.local', clock=lambda: 161)
        self.assertEqual(len(self.questions), 3)

    def test_other_names_go_to_the_system(self):
        with patch.object(mdns, 'query') as query:
            for host in ('192.168.1.5', 'plug.lan', 'plug', 'local', '::1', 'gpu.corp.local'):
                self.assertEqual(mdns.resolve(host), host)
            query.assert_not_called()

    def test_a_name_without_an_answer_goes_to_the_dns_server(self):
        self.responder(ignore=99)
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.9', 0))]
        with patch('socket.getaddrinfo', return_value=found) as lookup:
            self.assertEqual(mdns.resolve('plug.local'), '10.0.0.9')
            self.assertEqual(mdns.resolve('plug.local'), '10.0.0.9')
            lookup.assert_called_once()

    def test_a_name_that_mdns_cannot_carry_is_not_asked(self):
        for name in ('a..local', 'x' * 64 + '.local'):
            self.assertIsNone(mdns.query(name))

    def test_a_network_that_refuses_the_question_gives_no_answer(self):
        self.responder()
        with patch('socket.if_nameindex', return_value=[(999999, 'gone')]):
            self.assertIsNone(mdns.query('plug.local'))

    def test_a_meter_answers_at_its_local_name(self):
        self.responder()
        device = self.device()
        meter = self.meter(device, url=device.address.replace('127.0.0.1', 'plug.local'))
        self.assertEqual(meter.read().watts, 81.5)

    def test_a_server_answers_at_its_local_name(self):
        self.responder()
        self.addCleanup(urllib.request.install_opener, None)
        mdns.install()
        device = self.device({'data': []})
        url = 'http://' + device.address.replace('127.0.0.1', 'plug.local')
        with patch.dict('os.environ', {'no_proxy': '*'}):
            self.assertEqual(adapter.fetch_json(adapter.ServerEntry('a', 'ollama', url), '/v1/models'), {'data': []})
            client = keepalive.Client()
            self.addCleanup(client.close)
            with client.open(urllib.request.Request(url + '/history'), 5) as r:
                self.assertEqual(r.read(), b'{"data": []}')
            with self.assertRaises(OSError):  # the device speaks no TLS
                adapter.fetch(adapter.ServerEntry('a', 'ollama', url.replace('http:', 'https:')), '/v1/models')
        self.assertEqual([p for p, _ in device.requests], ['/v1/models', '/history'])
        self.assertEqual(len(self.questions), 1)

    def test_an_unknown_name_says_what_to_do(self):
        with patch('socket.getaddrinfo', side_effect=socket.gaierror(-3, 'Temporary failure in name resolution')), \
                self.assertRaises(MeterError) as e:
            self.meter(self.device(), url='http://plug.lan').read()
        self.assertEqual(str(e.exception), 'Cannot find plug.lan on the network. Check the name, or enter the IP address of the meter.')
