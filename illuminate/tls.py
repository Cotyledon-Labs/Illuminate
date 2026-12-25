"""The self-signed certificate for HTTPS without a certificate of your own. Browsers warn once and let you continue."""
from __future__ import annotations

import os
import re
import socket
import subprocess


def self_signed(data: str) -> tuple:
    """(certificate, key) under `data`/tls, made with openssl on the first call and kept after that."""
    folder = os.path.join(data, 'tls')
    cert, key = os.path.join(folder, 'self-signed.pem'), os.path.join(folder, 'self-signed.key')
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    os.makedirs(folder, exist_ok=True)
    names = ['DNS:localhost', 'IP:127.0.0.1']
    host = socket.gethostname()
    if re.fullmatch(r'[A-Za-z0-9.-]+', host):
        names.append('DNS:' + host)
    try:
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '3650', '-subj', '/CN=illuminate',
                        '-addext', 'subjectAltName=' + ','.join(names), '-keyout', key, '-out', cert],
                       check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        raise OSError('openssl could not make a certificate: ' + e.stderr.decode(errors='replace').strip()) from None
    os.chmod(key, 0o600)
    return cert, key
