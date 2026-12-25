"""One reading of every GPU's sensors, for AMD, Intel and NVIDIA cards.

AMD (amdgpu) and Intel (i915, xe) cards come from sysfs: the driver's hwmon files and device files.
NVIDIA's driver has no such files, so one `nvidia-smi` call reads them.
Values: power W, temperatures °C, clocks MHz, voltage mV, fan RPM (`fanpct`: percent for NVIDIA),
busy %, VRAM MiB. A value that a driver does not report is left out.
"""
from __future__ import annotations

import glob
import math
import os
import subprocess

from . import gpus, gpupower, normalize_pci, read_text
from ..stats import is_number

SEARCH_AGAIN_S = 60  # while no card is found: the driver can load after Illuminate starts
# hwmon temperature label -> metric. Values are in milli-degrees C. `pkg` and `vram` are the Intel names
# (not checked on a real Intel card).
TEMPERATURE_LABELS = {'edge': 'edge', 'junction': 'junction', 'mem': 'tmem', 'pkg': 'edge', 'vram': 'tmem'}
# Charts list a card's metrics in this order. Units are in web/js/format.js.
METRICS = ('power', 'edge', 'junction', 'tmem', 'sclk', 'mclk', 'volt', 'fan', 'fanpct', 'busy', 'membusy', 'vram')
NVIDIA_FIELDS = (('power.draw', 'power', 1), ('temperature.gpu', 'edge', 1), ('temperature.memory', 'tmem', 1),
                 ('clocks.sm', 'sclk', 1), ('clocks.mem', 'mclk', 1), ('fan.speed', 'fanpct', 1),
                 ('utilization.gpu', 'busy', 1), ('utilization.memory', 'membusy', 1), ('memory.used', 'vram', 1))
NVIDIA_QUERY = ['nvidia-smi', '--query-gpu=pci.bus_id,' + ','.join(f for f, _, _ in NVIDIA_FIELDS),
                '--format=csv,noheader,nounits']


def _number(path: str) -> float:
    with open(path, 'rb', buffering=0) as f:  # unbuffered: one read call per value
        return float(f.read(64))


def _hwmon(device: str) -> list:
    """The card's hwmon values as (metric, divisor, files). The first file that gives a value counts."""
    found = []
    for root in sorted(glob.glob(os.path.join(device, 'hwmon/hwmon*'))):
        for path in sorted(glob.glob(os.path.join(root, 'temp*_input'))):
            label_path = path.replace('_input', '_label')
            label = read_text(label_path) if os.path.exists(label_path) else ''
            if label in TEMPERATURE_LABELS:
                found.append((TEMPERATURE_LABELS[label], 1000, [path]))
        # `average` is smoothed by the driver; `input` is the instant value on cards without it.
        for metric, divisor, names in (('power', 1e6, ('power1_average', 'power1_input')),
                                       ('sclk', 1e6, ('freq1_input',)), ('mclk', 1e6, ('freq2_input',)),
                                       ('volt', 1, ('in0_input',)), ('fan', 1, ('fan1_input',))):
            found.append((metric, divisor, [os.path.join(root, name) for name in names]))
    return found


def _search(sys_root: str) -> tuple:
    """({PCI address: its values as in _hwmon}, is there an Intel card), for the AMD and Intel cards."""
    cards, intel = {}, False
    for device in sorted(glob.glob(os.path.join(sys_root, 'bus/pci/devices/*'))):
        address = normalize_pci(os.path.basename(device))
        link = os.path.join(device, 'driver')
        driver = os.path.basename(os.path.realpath(link)) if address and os.path.exists(link) else None
        if driver != 'amdgpu' and driver not in gpus.INTEL_DRIVERS:
            continue
        intel = intel or driver in gpus.INTEL_DRIVERS
        values = _hwmon(device) + [
            (metric, divisor, [os.path.join(device, name)])
            for name, metric, divisor in (('gpu_busy_percent', 'busy', 1), ('mem_busy_percent', 'membusy', 1),
                                          ('mem_info_vram_used', 'vram', 1048576))]
        present = [(metric, divisor, [f for f in files if os.path.exists(f)]) for metric, divisor, files in values]
        cards[address] = [value for value in present if value[2]]
    return cards, intel


def parse_nvidia_smi(output: str) -> dict:
    cards = {}
    for line in output.splitlines():
        bus, *values = [v.strip() for v in line.split(',')]
        address = normalize_pci(bus)
        found = {}
        for (_, metric, scale), value in zip(NVIDIA_FIELDS, values):
            try:
                number = float(value) / scale
            except ValueError:
                continue  # "[N/A]": the card does not report it
            if is_number(number) and number >= 0:
                found[metric] = number
        if address and found:
            cards[address] = found
    return cards


class Reader:
    """Reads all GPUs. Keeps the last Intel energy counters, which give watts only as a change."""

    def __init__(self, sys_root: str = '/sys'):
        self.sys_root = sys_root
        self.previous: dict = {}  # PCI address -> (time, µJ)
        self.error: str | None = None
        self.files: dict = {}  # what _search found
        self.intel = False
        self.searched = -math.inf
        self.moved = False  # a file is gone

    def _values(self, files: list) -> dict:
        """{metric: value} of one card. A value that cannot be read is left out this time."""
        found = {}
        for metric, divisor, paths in files:
            for path in paths:
                try:
                    found[metric] = _number(path) / divisor
                    break
                except FileNotFoundError:
                    self.moved = True  # the driver was loaded again: search at the next read
                except (OSError, ValueError):
                    pass
        return found

    def read(self, now: float) -> dict:
        """{PCI address: {metric: value}}. `self.error` says why NVIDIA values are missing, or is None."""
        if self.moved or not self.files and not 0 <= now - self.searched < SEARCH_AGAIN_S:
            self.moved = False
            self.files, self.intel = _search(self.sys_root)
            self.searched = now
        cards = {}
        for address, files in self.files.items():
            values = self._values(files)
            if values:
                cards[address] = values
        for address, energy in (gpupower.intel_energy(self.sys_root) if self.intel else {}).items():
            before = self.previous.get(address)
            self.previous[address] = (now, energy)
            # A counter that went backwards (wrapped or reset) gives no reading this time.
            if before and now > before[0] and energy >= before[1] and address in cards:
                cards[address]['power'] = (energy - before[1]) / 1e6 / (now - before[0])
        self.error = None
        if os.path.isdir(os.path.join(self.sys_root, 'bus/pci/drivers/nvidia')):
            try:
                out = subprocess.run(NVIDIA_QUERY, capture_output=True, text=True, timeout=3, check=True).stdout
                cards.update(parse_nvidia_smi(out))
            except (OSError, subprocess.SubprocessError) as e:
                self.error = f'NVIDIA GPU sensors unavailable: {e}'
        return cards
