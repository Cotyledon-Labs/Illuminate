"""GPU and CPU power settings from sysfs, as flat {dotted key: value} maps for the settings log.

Every file read here is world-readable on Linux, unlike the RAPL energy counters.
"""
from __future__ import annotations

import collections
import glob
import os
import re

from . import normalize_pci, read_text

# A profile name followed by "*" is active, in both the one-row-per-profile and the column layouts.
_ACTIVE_PROFILE = re.compile(r'([A-Z0-9_]+)\s*\*')
_SECTION = re.compile(r'[A-Z][A-Z0-9_]*:')


def _number(text):
    """int(text), or None for a missing or malformed file."""
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def watts(microwatts):
    """Watts from a microwatt file's text, rounded to mW; None for a missing or malformed file."""
    value = _number(microwatts)
    if value is None:
        return None
    value = round(value / 1e6, 3)
    return int(value) if value.is_integer() else value


def parse_profiles(text: str):
    """Active power profile(s) from pp_power_profile_mode, e.g. 'COMPUTE'. Newer kernels can mark several."""
    names = _ACTIVE_PROFILE.findall(text)
    return '+'.join(names) if names else None


def parse_overdrive(text: str) -> dict:
    """pp_od_clk_voltage as {section.index: value}. The layout differs between GPU generations, so any
    section is accepted. OD_RANGE holds the allowed limits, not settings, and is skipped."""
    values: dict = {}
    section = None
    for raw in text.splitlines():
        line = ' '.join(raw.split())
        if not line:
            continue
        if _SECTION.fullmatch(line):
            section = line[:-1].lower().removeprefix('od_')
            continue
        if section is None or section == 'range':
            continue
        index, sep, rest = line.partition(':')
        if sep and index.isdigit():
            values[f'{section}.{index}'] = rest.strip()
        else:
            values[section] = f'{values[section]}; {line}' if section in values else line
    return values


def setting_prefix(address: str, gpu_id: str | None = None) -> str:
    """The start of a card's settings log keys: 'gpu.b767692a3e2d8901.', or 'gpu.2f:00.' without an ID of its own."""
    return f'gpu.{gpu_id if gpu_id and gpu_id != address else _short_address(address)}.'


def _short_address(address: str) -> str:
    """'2f:00' for 0000:2f:00.0; other PCI domains keep the domain."""
    domain, bus_device = address[:4], address[5:10]
    return bus_device if domain == '0000' else f'{domain}:{bus_device}'


def gpu_settings(sys_root: str = '/sys', ids: dict | None = None) -> tuple[dict, list]:
    """Power cap, performance level, power profile and overdrive table of each amdgpu card.

    `ids` is gpus.ids(): a key names the card by its own ID, or by its bus when it has none.
    Returns (values, errors). A missing or malformed file leaves its key out. Only permission
    errors are reported, because overdrive files are absent or empty when overdrive is off.
    """
    values, errors = {}, []
    for device in sorted(glob.glob(os.path.join(sys_root, 'bus/pci/devices/*'))):
        address = normalize_pci(os.path.basename(device))
        if not address or os.path.basename(os.path.realpath(os.path.join(device, 'driver'))) != 'amdgpu':
            continue
        short = _short_address(address)
        prefix = setting_prefix(address, (ids or {}).get(address))

        def read(path):
            try:
                return read_text(path)
            except PermissionError as e:
                errors.append(f'gpu {short}: {e}')
            except OSError:
                pass
            return None

        for hwmon in sorted(glob.glob(os.path.join(device, 'hwmon/hwmon*'))):
            values[prefix + 'power_cap_w'] = watts(read(os.path.join(hwmon, 'power1_cap')))
            values[prefix + 'power_cap_default_w'] = watts(read(os.path.join(hwmon, 'power1_cap_default')))
        values[prefix + 'perf_level'] = read(os.path.join(device, 'power_dpm_force_performance_level')) or None
        values[prefix + 'power_profile'] = parse_profiles(read(os.path.join(device, 'pp_power_profile_mode')) or '')
        for key, value in parse_overdrive(read(os.path.join(device, 'pp_od_clk_voltage')) or '').items():
            values[prefix + 'od.' + key] = value
    return {k: v for k, v in values.items() if v is not None}, errors


def _optional(path: str):
    try:
        return read_text(path)
    except OSError:
        return None


def summarize(texts: list):
    """One value when all CPUs agree, else 'value: count' pairs, e.g. 'performance: 30, powersave: 2'."""
    counts = collections.Counter(t for t in texts if t is not None)
    if len(counts) == 1:
        return next(iter(counts))
    return ', '.join(f'{k}: {n}' for k, n in sorted(counts.items())) or None


def c2_state(pattern: str = '/sys/devices/system/cpu/cpu*/cpuidle/state2/disable') -> tuple[int, int]:
    """(CPUs with C2 disabled, CPUs with a C2 state)."""
    paths = glob.glob(pattern)
    disabled = 0
    for path in paths:
        try:
            with open(path) as f:
                disabled += f.read().strip() == '1'
        except OSError:
            pass
    return disabled, len(paths)


def _rapl_limits(sys_root: str) -> dict:
    """Power limit of each RAPL constraint, e.g. cpu.rapl.package-0.long_term_w. A subzone key includes
    its parent's name ('package-1/core'), because both sockets have a zone named 'core'."""
    base = os.path.join(sys_root, 'class/powercap')
    values, seen, names = {}, set(), {}
    for path in sorted(set(glob.glob(base + '/intel-rapl:*') + glob.glob(base + '/amd-rapl:*'))):
        physical = os.path.realpath(path)
        name = _optional(os.path.join(path, 'name'))
        if physical in seen or not name:
            continue
        seen.add(physical)
        zone = os.path.basename(path)
        parent = names.get(zone.rsplit(':', 1)[0]) if zone.count(':') > 1 else None
        names[zone] = full = f'{parent}/{name}' if parent else name
        for name_file in sorted(glob.glob(os.path.join(path, 'constraint_*_name'))):
            limit = watts(_optional(name_file[:-len('name')] + 'power_limit_uw'))
            if limit is not None:
                values[f'cpu.rapl.{full}.{_optional(name_file)}_w'] = limit
    return values


def cpu_settings(sys_root: str = '/sys') -> dict:
    """RAPL power limits, cpufreq governor, driver and energy preference, boost, P-state mode and C2."""
    cpu = os.path.join(sys_root, 'devices/system/cpu')
    policies = sorted(glob.glob(os.path.join(cpu, 'cpufreq/policy*')))

    def per_policy(name):
        return summarize([_optional(os.path.join(p, name)) for p in policies])

    values = _rapl_limits(sys_root)
    values['cpu.governor'] = per_policy('scaling_governor')
    values['cpu.driver'] = per_policy('scaling_driver')
    values['cpu.epp'] = per_policy('energy_performance_preference')
    # Global boost switch (acpi-cpufreq, amd-pstate), else per-policy switches, else Intel's inverted one.
    boost = _number(_optional(os.path.join(cpu, 'cpufreq/boost')))
    no_turbo = _number(_optional(os.path.join(cpu, 'intel_pstate/no_turbo')))
    if boost is None:
        boost = per_policy('boost')
    if boost is None and no_turbo is not None:
        boost = 1 - no_turbo
    values['cpu.boost'] = boost
    values['cpu.pstate_status'] = (_optional(os.path.join(cpu, 'amd_pstate/status'))
                                   or _optional(os.path.join(cpu, 'intel_pstate/status')))
    disabled, total = c2_state(os.path.join(cpu, 'cpu*/cpuidle/state2/disable'))
    values['cpu.c2_disabled'] = f'{disabled}/{total}' if total else None
    return {k: v for k, v in values.items() if v is not None}
