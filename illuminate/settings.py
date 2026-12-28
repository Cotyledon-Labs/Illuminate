"""Validation for settings posted from the dashboard."""
from __future__ import annotations

from . import db, meters
from .hardware import hwmon
from .power import valid_estimate_settings
from .stats import is_number

ALLOWED = frozenset(db.SETTING_DEFAULTS)
CHART_LIMIT_KEYS = frozenset(('decode', 'prefillRate'))
REQUEST_PLOT_CHOICES = (500, 1000, 2000, 5000, 10000, 20000)


def _valid_limits(limits) -> bool:
    if not isinstance(limits, dict) or not set(limits) <= CHART_LIMIT_KEYS:
        return False
    for pair in limits.values():
        if not isinstance(pair, list) or len(pair) != 2 or not all(is_number(n) and 0 <= n <= 1e8 for n in pair):
            return False
        if pair[1] <= pair[0]:
            return False
    return True


def _valid_labels(labels) -> bool:
    """{text up to 200 characters: name up to 100 characters}, at most 1000 entries."""
    return isinstance(labels, dict) and len(labels) <= 1000 and all(
        isinstance(k, str) and isinstance(v, str) and len(k) <= 200 and len(v) <= 100 for k, v in labels.items())


def _valid_keys(keys) -> bool:
    """A list of at most 200 distinct texts of up to 200 characters."""
    return isinstance(keys, list) and len(keys) <= 200 and len(set(keys)) == len(keys) and all(
        isinstance(k, str) and 0 < len(k) <= 200 for k in keys)


def _valid_prices(prices) -> bool:
    return isinstance(prices, dict) and all(
        isinstance(model, str) and model and isinstance(rates, dict)
        and set(rates) == {'input', 'cached', 'output'}
        and all(is_number(v) and 0 <= v <= 1e9 for v in rates.values())
        for model, rates in prices.items())


def validate_change(data) -> tuple[float, str, str]:
    """(ts, key, value) of a change that a user adds to the settings log. Raises ValueError with a user-facing message."""
    if not isinstance(data, dict) or set(data) != {'ts', 'key', 'value'}:
        raise ValueError('A change needs a time, a key and a value')
    ts, key, value = data['ts'], data['key'], data['value']
    if not (is_number(ts) and 0 < ts < 1e10):
        raise ValueError('Invalid time')
    if not (isinstance(key, str) and 0 < len(key.strip()) <= 200):
        raise ValueError('The key needs 1 to 200 characters')
    if not (isinstance(value, str) and 0 < len(value.strip()) <= 4000):
        raise ValueError('The value needs 1 to 4000 characters')
    return float(ts), key.strip(), value.strip()


def validate_row(data) -> tuple[float, str]:
    """(ts, key) that name one logged change."""
    if not (isinstance(data, dict) and set(data) == {'ts', 'key'} and is_number(data['ts']) and isinstance(data['key'], str)):
        raise ValueError('Invalid change')
    return float(data['ts']), data['key']


def public(saved: dict) -> dict:
    """The settings as the page may see them: without the password of the power meter."""
    return {**saved, 'power_meter': meters.public(saved['power_meter'])}


def validate(data, current: dict) -> dict:
    """Returns the values to store. Raises ValueError with a user-facing message."""
    if not isinstance(data, dict) or not data or set(data) - ALLOWED:
        raise ValueError('Unknown or empty settings')
    clean = dict(data)
    if 'token_prices' in data and not _valid_prices(data['token_prices']):
        raise ValueError('Each model needs nonnegative input, cached input and output prices')
    if data.get('power_meter') is not None:
        clean['power_meter'] = meters.clean(data['power_meter'], current['power_meter'])
    sensor = data.get('power_sensor')
    if (data.get('power_sensor', current['power_sensor']) == meters.METER_ID
            and not clean.get('power_meter', current['power_meter'])):
        raise ValueError('Set up the network power meter first')
    if sensor and sensor != meters.METER_ID and sum(s['id'] == sensor for s in hwmon.power_sensors()) != 1:
        raise ValueError('Sensor unavailable or ambiguous')
    if 'power_sensor' in data and not isinstance(sensor, str):
        raise ValueError('Invalid sensor')
    rate = data.get('cents_per_kwh')
    if rate is not None and not (is_number(rate) and 0 <= rate <= 10000):
        raise ValueError('Electricity price must be between 0 and 10000 cents/kWh')
    if 'chart_limits' in data and not _valid_limits(data['chart_limits']):
        raise ValueError('Each chart range needs a minimum below its maximum')
    if 'historical_labels' in data and not _valid_labels(data['historical_labels']):
        raise ValueError('Invalid historical labels')
    if 'request_plot_max' in data and data['request_plot_max'] not in REQUEST_PLOT_CHOICES:
        raise ValueError('Invalid plot size')
    if 'hidden_setting_keys' in data and not _valid_keys(data['hidden_setting_keys']):
        raise ValueError('Invalid hidden settings')
    proposed = {k: current[k] for k in current if k.startswith('estimate_')}
    proposed.update({k: v for k, v in data.items() if k.startswith('estimate_')})
    if not valid_estimate_settings(proposed):
        raise ValueError('Invalid power estimate settings')
    return clean
