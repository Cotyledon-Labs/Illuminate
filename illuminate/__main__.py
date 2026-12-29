"""Entry point: `python -m illuminate`."""
from __future__ import annotations

import logging
import os
import signal
import threading

from . import auth, config, db, gpu_history, mdns, power, sensors, server, servers, state, tls
from .hardware import gpus
from .meters import reader as meter_reader


def serve(httpd) -> None:
    """Serve until the process is told to stop (docker stop sends SIGTERM), then write what is still in memory.

    The container's first process ignores SIGTERM unless it has a handler."""
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    try:
        httpd.serve_forever()
    finally:
        state.finish()


def main() -> None:  # pragma: no cover - process wiring; each part is tested on its own
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    try:
        cfg = config.load()
        db.init(cfg.db_path)
        entries = servers.load(cfg)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    login = auth.Guard(cfg.auth_user, cfg.auth_password) if cfg.auth_user else None
    try:
        files = None
        if cfg.https:
            files = (cfg.tls_cert, cfg.tls_key) if cfg.tls_cert else tls.self_signed(os.path.dirname(cfg.db_path))
        httpd = server.make_server(cfg.bind, cfg.port, cfg.lan_only, files, login)
    except OSError as e:
        raise SystemExit(f'cannot serve on {cfg.bind}:{cfg.port}: {e}') from None
    gpu_history.adopt(gpus.cached(), [os.path.join(os.path.dirname(cfg.db_path), e.id + '.db') for e in entries])
    mdns.install()
    servers.start_all(cfg, entries)
    for target, args in ((power.collect_hardware_forever, ()),
                         (meter_reader.collect_forever, ()),
                         (sensors.collect_forever, ()),
                         (power.collect_bmc_forever, ()), (gpus.cached, ())):
        threading.Thread(target=target, args=args, daemon=True).start()
    logging.info('serving on %s://%s:%d (%s)', 'https' if cfg.https else 'http', cfg.bind, cfg.port,
                 'local network only' if cfg.lan_only else 'any address')
    serve(httpd)


if __name__ == '__main__':  # pragma: no cover
    main()
