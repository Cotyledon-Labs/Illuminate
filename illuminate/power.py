"""System power estimate and the hardware collector loops.

Measured: CPU packages (RAPL) and GPU board power (amdgpu and Intel hwmon, nvidia-smi).
Modeled: motherboard allowance, RAM/NVMe/network/fans from activity proxies, PSU losses.
"""
from __future__ import annotations

import logging
import sqlite3
import subprocess
import time

from . import db, meters, readings, state, tiers
from .hardware import activity as activity_mod
from .hardware import bmc, gpupower, gpus as gpus_mod, hwmon, powercap
from .meters import reader as meter_reader
from .sensors import RECENT_POWER, RecentPower
from .stats import is_number

log = logging.getLogger(__name__)

INTERVAL_S = 5
BMC_INTERVAL_S = 30
METER_LOW_S = 60  # a meter follows a change of load some seconds late, so it warns only after this long

# Watts at activity 0 and 1, and the value used when the activity input is missing. The RAM range and the motherboard default
# (db.SETTING_DEFAULTS) are set from one server with a wall meter: at idle, about 12 W were left for all of these parts.
COMPONENT_RANGES = {'ram': (1.5, 4, 2), 'nvme': (.5, 8, .75), 'network': (3.5, 4.8, 4.15), 'fans': (2.6, 10.08, 3.6)}
# Sum of the fallbacks. The "other components" setting is applied as an offset from this.
FALLBACK_OTHER_W = 10.5

# Cybenetics RM1000x ATX 3.1 report, 115 V: (DC output W, efficiency %).
RM1000X_115V = ((19.982, 73.993), (39.993, 79.286), (59.993, 82.17), (79.937, 84.221), (99.993, 86.265),
                (199.942, 90.006), (299.996, 91.444), (399.545, 91.504), (499.277, 91.237), (599.677, 90.776),
                (699.541, 90.204), (799.571, 89.492), (899.373, 88.775), (999.365, 88.011))
EFFICIENCY_MODES = ('rm1000x_115v', 'fixed', 'none')


def component_power_model(activity: dict, board: float) -> dict:
    """Activity proxies are not electrical measurements; they scale between idle and load watts."""
    result: dict = {'board': board, 'missing': []}
    for name, (low, high, fallback) in COMPONENT_RANGES.items():
        value = activity.get(name)
        if is_number(value) and 0 <= value <= 1:
            result[name] = low + (high - low) * value
        else:
            result[name] = fallback
            result['missing'].append(name)
    return result


def _watts_setting(value) -> bool:
    return is_number(value) and 0 <= value <= 1000


def valid_estimate_settings(data: dict) -> bool:
    d = db.SETTING_DEFAULTS
    board = data.get('estimate_board_w', d['estimate_board_w'])
    other = data.get('estimate_other_w', d['estimate_other_w'])
    efficiency = data.get('estimate_efficiency_pct', d['estimate_efficiency_pct'])
    mode = data.get('estimate_efficiency_mode', d['estimate_efficiency_mode'])
    return (mode in EFFICIENCY_MODES
            and _watts_setting(board) and _watts_setting(other) and board + other <= 1000
            and (efficiency is None or (is_number(efficiency) and 1 <= efficiency <= 100)))


def rm1000x_efficiency(watts):
    """Linear interpolation of the lab curve. None outside the measured range."""
    points = RM1000X_115V
    if not is_number(watts) or not points[0][0] <= watts <= points[-1][0]:
        return None
    for (x, y), (xx, yy) in zip(points, points[1:]):
        if watts <= xx:
            return y + (yy - y) * (watts - x) / (xx - x)
    return None  # pragma: no cover - unreachable: the range check above covers the last point


def system_estimate(cpu, gpus, other, efficiency):
    """DC and wall watts from the CPU and the GPUs that report, or None without a CPU reading."""
    if not valid_estimate_settings({'estimate_board_w': 0, 'estimate_other_w': other,
                                    'estimate_efficiency_pct': efficiency}):
        return None
    if not is_number(cpu) or cpu < 0:
        return None
    if any(not is_number(g.get('watts')) or g['watts'] < 0 for g in gpus):
        return None
    if len({g.get('device') for g in gpus}) != len(gpus):
        return None
    dc = cpu + sum(g['watts'] for g in gpus) + other
    if not is_number(dc):
        return None
    ac = dc / (efficiency / 100) if efficiency is not None else None
    if ac is not None and not is_number(ac):
        return None
    return {'dc_w': dc, 'ac_w': ac}


def silent_cards(cards, gpus) -> list[str]:
    """A warning for each discovered card that has no power reading."""
    reporting = {g.get('device') for g in gpus}
    names = [c.get('name') or c['pci_address'] for c in cards]
    warnings = []
    for card, name in zip(cards, names):
        if (card.get('gpu_id') or card['pci_address']) not in reporting:
            label = f'{name} ({card["pci_address"]})' if names.count(name) > 1 else name
            warnings.append(f'Card {label} is not reporting power usage, estimates may not be accurate.')
    return warnings


def estimate_issues(cpu, domains, powercap_errors, dc, mode, efficiency) -> list[str]:
    """Plain reasons why the wall estimate is missing, shown on the dashboard."""
    issues = []
    if cpu is None:
        if any('permission' in e.lower() for e in powercap_errors):
            issues.append('CPU power unavailable: permission denied reading RAPL energy counters.')
        elif not any(d['name'].startswith('package-') for d in domains):
            issues.append('CPU power unavailable: no RAPL package counters found.')
        else:
            issues.append('CPU power: waiting for a second counter reading.')
    if dc is not None and mode == 'rm1000x_115v' and efficiency is None:
        issues.append(f'DC load {dc:.0f} W is outside the PSU curve (20 to 999 W).')
    return issues


def meter_rest(meter, cpu, gpus):
    """(watts the CPU and GPUs do not explain, issues) for a whole-system meter reading. Below 0 when the meter reads less."""
    if meter is None:
        return None, ['The selected power meter has no reading.']
    known = system_estimate(cpu, gpus, 0, None)
    if not known:
        return None, []  # estimate_issues names the missing reading
    return meter - known['dc_w'], []


class HardwareSampler:
    """One 5-second hardware tick: CPU, GPUs, component activity, estimate, selected sensor."""

    def __init__(self, sys_root: str = '/sys', meter: meter_reader.Reader | None = None,
                 recent: RecentPower | None = None):
        self.sys_root = sys_root
        self.tracker = powercap.Tracker()
        self.counters: dict = {}
        self.meter = meter or meter_reader.READER
        self.check = meter_reader.EnergyCheck()
        self.gpu_power = gpupower.GpuPower(sys_root)
        self.recent = recent or RECENT_POWER
        self.low_since: float | None = None  # since when the meter reads less than the CPU and GPUs

    def _check_rest(self, now: float, meter, rest) -> tuple:
        """(rest, issues): no rest while the meter reads less than the CPU and GPUs, and a warning when that lasts."""
        if rest is None or rest >= 0:
            self.low_since = None
            return rest, []
        if self.low_since is None:
            self.low_since = now
        if now - self.low_since < METER_LOW_S:
            return None, []
        return None, [f'The power meter reads less than the CPU and GPUs together ({meter:.0f} W against {meter - rest:.0f} W).']

    def _estimate(self, now: float, settings: dict, cpu, gpus) -> tuple:
        """(other watts, PSU efficiency, DC watts, wall watts, components) from the model, for a host without a meter."""
        activity, self.counters = activity_mod.component_activity(self.counters, now, self.sys_root)
        board, mode = settings['estimate_board_w'], settings['estimate_efficiency_mode']
        components = component_power_model(activity, board)
        components['activity'] = activity
        components['adjustment_w'] = settings['estimate_other_w'] - FALLBACK_OTHER_W
        other = max(0, sum(components[k] for k in COMPONENT_RANGES) + components['adjustment_w'])
        estimate = system_estimate(cpu, gpus, board + other, None)
        dc = estimate['dc_w'] if estimate else None
        if mode == 'fixed':
            efficiency = settings['estimate_efficiency_pct']
        elif mode == 'rm1000x_115v' and dc is not None:
            efficiency = rm1000x_efficiency(dc)
        else:
            efficiency = None
        ac = dc / (efficiency / 100) if dc is not None and efficiency else None
        return other, efficiency, dc, ac, components

    def sample(self, now: float, settings: dict) -> dict:
        counters, errors = powercap.read_powercap(self.sys_root)
        domains = self.tracker.update(counters, now)
        sensors = hwmon.power_sensors(self.sys_root)
        found, gpu_errors = self.gpu_power.read(now, sensors)
        cards = gpus_mod.cached()
        ids = gpus_mod.ids(cards)
        gpus = sorted(({**g, 'device': ids.get(g['device'], g['device'])} for g in found), key=lambda g: g['device'])
        means = self.recent.take(now)
        gpus = [{**g, 'watts': means.get(g['device'], g['watts'])} for g in gpus]
        cpu = powercap.cpu_package_watts(domains)
        selected = settings['power_sensor']
        networked = selected == meters.METER_ID
        reading = self.meter.take(now) if networked else None
        metered = [reading['watts']] if reading else [s['watts'] for s in sensors if s['id'] == selected]
        if selected:
            # A whole-system meter replaces the model: nothing is assumed, and its reading is the wall power.
            watts = metered[0] if len(metered) == 1 else None
            ac = watts if is_number(watts) and watts >= 0 else None
            other, issues = meter_rest(ac, cpu, gpus)
            other, low = self._check_rest(now, ac, other)
            board = efficiency = dc = None
            # The meter includes every card, so a card without a reading needs no warning here.
            components = {'source': 'meter',
                          'issues': issues + low + estimate_issues(cpu, domains, errors, None, 'none', None)}
        else:
            board = settings['estimate_board_w']
            other, efficiency, dc, ac, components = self._estimate(now, settings, cpu, gpus)
            components['issues'] = (estimate_issues(cpu, domains, errors, dc, settings['estimate_efficiency_mode'], efficiency)
                                    + silent_cards(cards, gpus) + gpu_errors)
        with db.connect() as c:
            readings.write_powercap(c, now, domains)
            readings.write_estimate(c, now, cpu, gpus, board, other, len(cards), efficiency, dc, ac, components)
            readings.prune(c, now)
            if len(metered) == 1:
                c.execute('INSERT OR REPLACE INTO power_readings VALUES (?,?,?)', (now, selected, metered[0]))
            self.check.add(c, reading)
            # The previous minute too: its last energy segment ends with this reading.
            tiers.hw_refresh(c, now - 60, now + 1)

        state.status['powercap_error'] = '; '.join(errors) or None
        state.status['powercap_domains'] = [d['name'] for d in domains]
        if networked:
            state.status['power_error'] = state.status.get('meter_error') or (None if reading else 'Waiting for the first reading.')
        elif selected and len(metered) != 1:
            state.status['power_error'] = 'Selected sensor is unavailable or ambiguous; select it again.'
        else:
            state.status['power_error'] = None
        return {'cpu_w': cpu, 'gpus': gpus, 'dc_w': dc, 'ac_w': ac, 'components': components}


def _engine_quiet(now: float) -> bool:
    """A server collector already wakes clients every few seconds; only notify when none does."""
    return not any(v.status.get('ok') and now - v.status.get('last', 0) <= 10 for v in state.views())


def collect_hardware_forever(sampler: HardwareSampler | None = None):
    sampler = sampler or HardwareSampler()
    while True:
        try:
            now = time.time()
            sampler.sample(now, db.settings())
            if _engine_quiet(now):
                state.stream.notify()
        except (OSError, sqlite3.Error, ValueError) as e:
            state.status['powercap_error'] = str(e)
            log.warning('hardware collector: %s', e)
        except Exception as e:  # unexpected sensor or settings data must not stop the thread
            state.status['powercap_error'] = f'{type(e).__name__}: {e}'
            log.exception('hardware collector failed')
        time.sleep(INTERVAL_S)


def collect_bmc_forever():
    while True:
        try:
            sensors = bmc.read_sensors()
            now = time.time()
            with db.connect() as c:
                readings.write_bmc(c, now, sensors)
            state.status.update(bmc_error=None, bmc_last=now)
            if _engine_quiet(now):
                state.stream.notify()
        except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error) as e:
            state.status['bmc_error'] = str(e)
        time.sleep(BMC_INTERVAL_S)
