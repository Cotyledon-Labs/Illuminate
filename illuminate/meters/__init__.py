"""Power meters that Illuminate asks over the network, such as a smart plug, and the check of their energy counter.

A meter kind is a subclass of `Meter` in this package, listed in KINDS. See README.md.
"""
from __future__ import annotations

import re
import urllib.parse

from .base import Meter, MeterError, Reading
from .http import AUTHS, ENERGY_UNITS, POWER_UNITS, HttpMeter, fields
from .shelly import ShellyMeter

METER_ID = 'meter:network'  # the `power_sensor` setting when the meter of the `power_meter` setting is chosen
KINDS = {kind.type: kind for kind in (ShellyMeter, HttpMeter)}
_TEXTS = ('type', 'url', 'auth', 'user', 'secret', 'power_unit', 'energy_unit')
_PATHS = ('power_path', 'energy_path')

__all__ = ['KINDS', 'METER_ID', 'Meter', 'MeterError', 'Reading', 'clean', 'create', 'fields', 'kinds', 'public']


def kinds() -> list:
    """What the Settings form needs to know of each kind."""
    return [{'type': k.type, 'label': k.label, 'defaults': k.defaults} for k in KINDS.values()]


def _address(url: str, default_path: str) -> str:
    url = url.strip()
    if '://' not in url:
        url = 'http://' + url
    if re.search(r'[\s\x00-\x1f\x7f]', url) or not url.isascii():
        raise ValueError('The meter address must not hold spaces or special characters')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ValueError('The meter address must be an IP address, a host name or an http(s) URL')
    if '@' in parts.netloc:
        raise ValueError('Put the user name and password of the meter in their own fields')
    parts.port  # noqa: B018 - raises ValueError for a bad port
    if parts.path in ('', '/') and not parts.query and default_path:
        parts = parts._replace(path=default_path.partition('?')[0], query=default_path.partition('?')[2])
    return urllib.parse.urlunsplit(parts._replace(path=parts.path or '/', fragment=''))


def _path(value) -> list:
    if not (isinstance(value, list) and len(value) <= 20 and all(
            (isinstance(k, str) and len(k) <= 200) or (isinstance(k, int) and not isinstance(k, bool) and 0 <= k < 10000)
            for k in value)):
        raise ValueError('Invalid meter field')
    return value


def _same_device(a: dict, b: dict) -> bool:
    first, second = urllib.parse.urlsplit(a['url']), urllib.parse.urlsplit(b['url'])
    return (first.scheme, first.netloc, a['user'], a['auth']) == (second.scheme, second.netloc, b['user'], b['auth'])


def clean(data, stored: dict | None, need_power: bool = True) -> dict:
    """The meter settings to store or to try. Raises ValueError with a user-facing message.

    Without `secret`, the stored one is used, but only for the same address, user and login type: a saved password never
    goes to another device, or in a form that is easier to read. `need_power` is False for a test, which comes before the choice of the fields."""
    if not isinstance(data, dict) or set(data) - {*_TEXTS, *_PATHS}:
        raise ValueError('Invalid power meter settings')
    if not isinstance(data.get('type'), str) or data['type'] not in KINDS:
        raise ValueError('Unknown kind of power meter')
    kind = KINDS[data['type']]
    config = {**{k: '' for k in _TEXTS}, 'auth': 'none', 'power_unit': 'W', 'energy_unit': 'kWh', **{k: [] for k in _PATHS},
              **data}
    if not all(isinstance(config[k], str) and len(config[k]) <= 500 for k in _TEXTS):
        raise ValueError('Invalid power meter settings')
    if config['auth'] not in AUTHS or config['power_unit'] not in POWER_UNITS or config['energy_unit'] not in ENERGY_UNITS:
        raise ValueError('Invalid power meter settings')
    config['url'] = _address(config['url'], kind.default_path)
    for key in _PATHS:
        config[key] = _path(config[key])
    if need_power and not config['power_path']:
        raise ValueError('Choose the field that holds the current power. Test the connection to list the fields.')
    if config['auth'] == 'none':
        config['user'] = config['secret'] = ''
    else:
        config['user'] = config['user'] or kind.defaults.get('user', '')
    if config['auth'] != 'none' and 'secret' not in data and stored and stored.get('secret'):
        if not _same_device(config, stored):
            raise ValueError('Enter the password or token of the meter again: its address, user or login type changed')
        config['secret'] = stored['secret']
    if config['auth'] == 'digest' and not (config['user'].isascii() and config['user'].isprintable()):
        raise ValueError('The user name of the meter must not hold special characters')
    if config['auth'] == 'bearer' and re.search(r'[^\x21-\x7e]', config['secret']):
        raise ValueError('The token must not hold spaces or special characters')
    return config


def public(config: dict | None) -> dict | None:
    """The settings of a meter for the page: whether a password is stored, never the password."""
    if not config:
        return None
    return {**{k: v for k, v in config.items() if k != 'secret'}, 'secret_set': bool(config.get('secret'))}


def create(config: dict) -> Meter:
    return KINDS[config['type']](config)
