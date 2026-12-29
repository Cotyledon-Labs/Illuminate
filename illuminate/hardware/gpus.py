"""GPU discovery and naming, and matching engine GPU indices to physical cards.

Discovery walks PCI devices and keeps only those bound to a GPU compute driver. Walking
/sys/class/drm (as v2.4.x did) also picks up the BMC's ASPEED VGA adapter on server boards.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import threading
import time

from . import normalize_pci, read_text

GPU_DRIVERS = ('amdgpu', 'nvidia', 'i915', 'xe')
# Intel integrated GPUs share these drivers but have no hwmon; their power is part of the CPU package.
INTEL_DRIVERS = ('i915', 'xe')
ID_FIELDS = ('vendor', 'device', 'subsystem_vendor', 'subsystem_device')
NVIDIA_IDS = ['nvidia-smi', '--query-gpu=pci.bus_id,uuid', '--format=csv,noheader']
_HEX_ID = re.compile(r'0x[0-9a-f]+', re.I)


def parse_lspci(output: str) -> dict:
    values = {}
    for line in output.splitlines():
        key, sep, value = line.partition(':')
        if sep:
            values[key.strip()] = value.strip()
    return {'manufacturer': values.get('SVendor') or values.get('Vendor'),
            'board': values.get('SDevice'), 'gpu': values.get('Device')}


def parse_rocm_smi(output: str) -> dict:
    """Map PCI address -> ROCm fields from `rocm-smi --showproductname --showbus --json`."""
    result = {}
    for index, entry in json.loads(output).items():
        if not isinstance(entry, dict):
            continue
        fields = {str(k).lower(): v for k, v in entry.items()}
        address = normalize_pci(str(fields.get('pci bus', '')))
        if address:
            result[address] = {'rocm_index': index, 'rocm_series': fields.get('card series'),
                               'rocm_model': fields.get('card model'), 'rocm_vendor': fields.get('card vendor')}
    return result


# Board makers by PCI subsystem vendor ID, for when lspci is missing.
VENDOR_IDS = {'0x1002': 'AMD', '0x10de': 'NVIDIA', '0x8086': 'Intel', '0x1043': 'ASUS', '0x1849': 'ASRock',
              '0x1458': 'Gigabyte', '0x1462': 'MSI', '0x174b': 'PC Partner', '0x1da2': 'Sapphire', '0x1682': 'XFX',
              '0x148c': 'PowerColor', '0x19da': 'ZOTAC', '0x3842': 'EVGA', '0x1569': 'Palit', '0x196e': 'PNY',
              '0x1028': 'Dell', '0x103c': 'HP', '0x17aa': 'Lenovo', '0x15d9': 'Supermicro'}
# Short brand for words in PCI database vendor names.
BRANDS = (('asustek', 'ASUS'), ('asrock', 'ASRock'), ('micro-star', 'MSI'), ('gigabyte', 'Gigabyte'),
          ('sapphire', 'Sapphire'), ('pc partner', 'PC Partner'), ('xfx', 'XFX'), ('tul ', 'PowerColor'),
          ('powercolor', 'PowerColor'), ('zotac', 'ZOTAC'), ('evga', 'EVGA'), ('palit', 'Palit'), ('pny', 'PNY'),
          ('advanced micro devices', 'AMD'), ('ati technologies', 'AMD'), ('nvidia', 'NVIDIA'), ('intel', 'Intel'),
          ('dell', 'Dell'), ('hewlett', 'HP'), ('lenovo', 'Lenovo'), ('super micro', 'Supermicro'))
_SUFFIX = re.compile(r'\b(inc|incorporation|corp|corporation|co|ltd|limited|gmbh|technology|technologies|computer|'
                     r'international)\b\.?', re.I)
_PLACEHOLDER = re.compile(r'Device [0-9a-f]{4}', re.I)  # lspci's name for an ID missing from its database


def _text(card: dict, key: str):
    value = card.get(key)
    value = value.strip() if isinstance(value, str) else ''
    return value if value and not _HEX_ID.fullmatch(value) and not _PLACEHOLDER.fullmatch(value) else None


def brand(card: dict):
    """Short name of the board maker, e.g. 'ASUS' for 'ASUSTeK Computer Inc.'."""
    maker = _text(card, 'manufacturer')
    if maker:
        lowered = maker.lower() + ' '
        for word, short in BRANDS:
            if word in lowered:
                return short
        words = _SUFFIX.sub('', maker).replace(',', ' ').split()
        return words[0] if words else None
    return VENDOR_IDS.get(str(card.get('subsystem_vendor') or '').lower())


def display_name(card: dict) -> str:
    """Board maker plus marketing name, e.g. 'ASRock Radeon AI PRO R9700'.

    The marketing name is the bracketed part of the PCI database chip name ("Navi 48
    [Radeon AI PRO R9700]"), else ROCm's card series, else the board name. Recent ROCm
    reports the PCI device ID ("0x7551") as "Card Model", so hex values are skipped, and so
    are lspci placeholders such as "Device 0626".
    """
    chip = _text(card, 'gpu')
    bracket = re.findall(r'\[([^\]]+)\]', chip or '')
    model = (bracket[-1] if bracket else None) or _text(card, 'rocm_series') or _text(card, 'rocm_model') \
        or _text(card, 'product_name') or _text(card, 'board') or chip
    if not model:
        return card.get('pci_address') or 'GPU'
    maker = brand(card)
    if not maker or model.lower().startswith(maker.lower() + ' '):
        return model  # no maker known, or the name already starts with it (ROCm: "AMD Radeon ...")
    if model.lower().startswith('amd '):
        model = model[4:]  # a partner board: "ASRock Radeon ...", not "ASRock AMD Radeon ..."
    return f'{maker} {model}'


def _read_optional(path: str):
    try:
        return read_text(path)
    except OSError:
        return None


def _run(args, timeout):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True).stdout


def _id_file(driver: str) -> str | None:
    """The device file with the card's own ID. amdgpu has it for GFX9 and newer. The PCIe serial number needs Linux 6.18
    and a card that has one (not checked on a real Intel card). NVIDIA's ID comes from nvidia-smi."""
    return 'unique_id' if driver == 'amdgpu' else 'serial_number' if driver in INTEL_DRIVERS else None


def _nvidia_ids() -> dict:
    """{PCI address: UUID}. The first call after a boot can wait for the driver to start the cards."""
    try:
        lines = _run(NVIDIA_IDS, 15).splitlines()
    except (OSError, subprocess.SubprocessError):
        return {}
    return {normalize_pci(bus): uuid.strip() for bus, _, uuid in (line.partition(',') for line in lines)}


def _set_ids(cards: list) -> None:
    """`gpu_id` is what the history of a card is stored under: its own ID as 16 or 32 hex digits, so that the card keeps
    its history in another slot. Without one, or when two cards report the same one, it is the PCI address."""
    keys = [re.sub('[^0-9a-f]', '', (card['unique_id'] or '').lower()) for card in cards]
    for card, key in zip(cards, keys):
        usable = len(key) in (16, 32) and key.strip('0') and keys.count(key) == 1
        card['gpu_id'] = key if usable else card['pci_address']


def ids(cards: list | None = None) -> dict:
    """{PCI address: gpu_id} of `cards`, or of this host's cards."""
    return {c['pci_address']: c.get('gpu_id') or c['pci_address'] for c in (cached() if cards is None else cards)}


def by_id(cards: list) -> dict:
    return {c.get('gpu_id') or c.get('pci_address'): c for c in cards}


def short_id(gpu_id: str) -> str:
    """What tells two equal cards apart in a label: the start of the ID, or the bus and device ('2f:00')."""
    return gpu_id[5:10] if ':' in gpu_id else gpu_id[:8]


def discover(sys_root: str = '/sys') -> list[dict]:
    cards = []
    for path in sorted(glob.glob(os.path.join(sys_root, 'bus/pci/devices/*'))):
        address = normalize_pci(os.path.basename(path))
        driver_link = os.path.join(path, 'driver')
        if not address or not os.path.exists(driver_link):
            continue
        driver = os.path.basename(os.path.realpath(driver_link))
        if driver not in GPU_DRIVERS:
            continue
        if driver in INTEL_DRIVERS and not glob.glob(os.path.join(path, 'hwmon/hwmon*')):
            continue
        id_file = _id_file(driver)
        drm = sorted(os.path.basename(p) for p in glob.glob(os.path.join(path, 'drm/card[0-9]*')))
        card = {'pci_address': address, 'driver': driver, 'card': drm[0] if drm else None,
                **{k: _read_optional(os.path.join(path, k)) for k in ID_FIELDS},
                'unique_id': _read_optional(os.path.join(path, id_file)) or None if id_file else None,
                'vbios_version': _read_optional(os.path.join(path, 'vbios_version')),
                'product_name': _read_optional(os.path.join(path, 'product_name')) or None}
        try:
            card.update(parse_lspci(_run(['lspci', '-vmm', '-s', address], 2)))
            card['name_source'] = 'PCI database'
        except (OSError, subprocess.SubprocessError):
            card['name_source'] = 'sysfs identifiers'
        cards.append(card)
    if any(c['driver'] == 'amdgpu' for c in cards):
        try:
            rocm = parse_rocm_smi(_run(['rocm-smi', '--showproductname', '--showbus', '--json'], 4))
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            rocm = {}
        for card in cards:
            card.update(rocm.get(card['pci_address'], {}))
    if any(c['driver'] == 'nvidia' for c in cards):
        found = _nvidia_ids()
        for card in cards:
            card['unique_id'] = found.get(card['pci_address'], card['unique_id'])
    _set_ids(cards)
    for card in cards:
        card['name'] = display_name(card)
    return cards


_lock = threading.Lock()  # guards _cache and _refreshing; never held while discover() runs
_cache: tuple[float, list] = (0.0, [])
_refreshing = False
RETRY_S = 600


def _store(cards: list) -> list:
    global _cache
    with _lock:
        _cache = (time.monotonic(), cards)
    return cards


def _refresh() -> None:
    global _refreshing
    try:
        _store(discover())
    finally:
        with _lock:
            _refreshing = False


def cached(force: bool = False) -> list[dict]:
    """The cards of this host. They do not change while it runs, so discovery (lspci, rocm-smi) runs once.

    The first call and force=True wait for discovery. If it found no card, for example because the driver
    was not loaded yet, or no UUID for an NVIDIA card, one background thread tries again every RETRY_S.
    """
    global _refreshing
    with _lock:
        stamp, cards = _cache
        incomplete = not cards or any(c.get('driver') == 'nvidia' and not c.get('unique_id') for c in cards)
        stale = incomplete and time.monotonic() - stamp >= RETRY_S
        background = bool(stamp) and stale and not force and not _refreshing
        if background:
            _refreshing = True
    if force or not stamp:
        return _store(discover())
    if background:
        threading.Thread(target=_refresh, daemon=True).start()
    return cards
