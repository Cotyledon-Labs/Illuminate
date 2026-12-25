"""Runtime configuration from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    db_path: str
    bind: str
    port: int
    lan_only: bool = True  # answer only clients on a private network (server.is_lan)
    # The Radiance server's own values. Illuminate fills them from its servers.json entry (servers.build).
    engine_url: str = 'http://127.0.0.1:8000'
    model: str = ''  # empty: the collector takes the model that owns the plain tables, else the first resident one
    api_key: str = ''
    server_id: str = ''  # the servers.json id of this server: what its collector's state is filed under
    live_interval_s: float = 0.2  # the engine takes about 5 readings a second
    engine_config_path: str | None = None  # host path of the engine's YAML file; replaces the discovery
    servers_path: str = ''  # servers.json, in the folder of the database
    https: bool = False  # serve HTTPS; without tls_cert and tls_key, with a self-signed certificate
    tls_cert: str = ''
    tls_key: str = ''
    auth_user: str = ''  # with auth_password: the dashboard asks for a login
    auth_password: str = ''


def load(env=os.environ) -> Config:
    db_path = env.get('DB', '/var/lib/illuminate/history.db')
    data = os.path.dirname(db_path)
    cert, key = (os.path.join(data, path) if path else '' for path in
                 (env.get('TLS_CERT', '').strip(), env.get('TLS_KEY', '').strip()))
    if bool(cert) != bool(key):
        raise ValueError('Set both TLS_CERT and TLS_KEY for HTTPS, or neither')
    https = env.get('HTTPS', '').strip().lower()
    user, password = env.get('AUTH_USER', ''), env.get('AUTH_PASSWORD', '')
    if bool(user) != bool(password):
        raise ValueError('Set both AUTH_USER and AUTH_PASSWORD for a login, or neither')
    return Config(
        db_path=db_path,
        bind=env.get('BIND', '0.0.0.0'),
        port=int(env.get('PORT', '8001')),
        lan_only=env.get('LAN_ONLY', '1').strip().lower() not in ('0', 'false', 'no', 'off'),
        servers_path=os.path.join(data, 'servers.json'),
        https=https not in ('0', 'false', 'no', 'off') if https else bool(cert),
        auth_user=user,
        auth_password=password,
        tls_cert=cert,
        tls_key=key,
    )
