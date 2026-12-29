"""HTTP connections that find `.local` names with multicast DNS (RFC 6762). The Docker image has no resolver for them.

The question goes out from a normal port, so the device answers straight to it (section 6.7).
"""
from __future__ import annotations

import contextlib
import http.client
import os
import socket
import struct
import time
import urllib.request

GROUP = ('224.0.0.251', 5353)
WAIT_S = .7  # for each of the two tries, within the timeout of a request
CACHE_S = 60  # at most, so that a device with a new address is found again soon
CACHE: dict = {}  # name: (address, when it expires)


def _name(packet: bytes, at: int) -> tuple:
    """(name in lower case, position after it). Follows the pointers of a compressed name."""
    labels: list = []
    end = None
    for _ in range(128):  # a pointer can lead back to itself
        size = packet[at]
        if size >= 0xc0:
            end = end or at + 2
            at = (size & 0x3f) << 8 | packet[at + 1]
        elif size:
            labels.append(packet[at + 1:at + 1 + size])
            at += 1 + size
        else:
            return b'.'.join(labels).lower().decode('utf-8', 'replace'), end or at + 1
    raise ValueError('endless name')


def answer(packet: bytes, ident: int, name: str) -> tuple | None:
    """(IPv4 address, seconds it stays valid) from a reply to our question, or None."""
    try:
        found, flags, questions, answers = struct.unpack_from('!4H', packet)
        if found != ident or not flags & 0x8000:
            return None
        at = 12
        for _ in range(questions):
            at = _name(packet, at)[1] + 4
        for _ in range(answers):
            owner, at = _name(packet, at)
            kind, cls, ttl, size = struct.unpack_from('!HHIH', packet, at)
            data = packet[at + 10:at + 10 + size]
            at += 10 + size
            if owner == name and kind == 1 and cls & 0x7fff == 1 and size == len(data) == 4:  # the top bit is a cache hint
                return socket.inet_ntoa(data), ttl
    except (IndexError, ValueError, struct.error):
        pass
    return None


def query(name: str) -> tuple | None:
    """Ask every network of this computer for `name`: (address, seconds it stays valid), or None without an answer."""
    labels = name.encode().split(b'.')
    if not all(0 < len(label) < 64 for label in labels):
        return None
    ident = int.from_bytes(os.urandom(2), 'big')
    question = (struct.pack('!6H', ident, 0, 1, 0, 0, 0) + b''.join(bytes([len(label)]) + label for label in labels)
                + b'\0' + struct.pack('!2H', 1, 1))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for _ in range(2):  # Wi-Fi loses multicast packets
            for index, _name_of_interface in socket.if_nameindex():
                with contextlib.suppress(OSError):  # an interface that is down or has no multicast
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, struct.pack('=4s4si', b'', b'', index))
                    sock.sendto(question, GROUP)
            until = time.monotonic() + WAIT_S
            while (left := until - time.monotonic()) > 0:
                sock.settimeout(left)
                try:
                    packet = sock.recv(9000)
                except OSError:
                    break
                if found := answer(packet, ident, name):
                    return found
    return None


def resolve(host: str, clock=time.monotonic) -> str:
    """The address of a `.local` name. Another host comes back as it is, for the system to look up: also a longer name
    such as gpu.corp.local, which belongs to a DNS server."""
    name = host.lower().rstrip('.')
    if not name.endswith('.local') or name.count('.') > 1:
        return host
    address, expires = CACHE.get(name, ('', 0))
    if address and clock() < expires:
        return address
    # Some networks serve .local names from their DNS server.
    address, ttl = query(name) or (socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)[0][4][0], CACHE_S)
    CACHE[name] = address, clock() + min(ttl, CACHE_S)
    return address


def connection(scheme: str, host: str, port: int | None = None, **options) -> http.client.HTTPConnection:
    """A connection of http.client that also finds `.local` names."""
    kind = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    result = kind(host, port, **options)
    # http.client has no public hook for the lookup. This keeps the name for the Host header and the TLS check.
    result._create_connection = lambda address, *args: socket.create_connection((resolve(address[0]), address[1]), *args)
    return result


class _Http(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(lambda host, **options: connection('http', host, **options), req)


class _Https(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(lambda host, **options: connection('https', host, **options), req)


def install() -> None:
    """Make every urllib.request.urlopen of this process find `.local` names."""
    urllib.request.install_opener(urllib.request.build_opener(_Http, _Https))
