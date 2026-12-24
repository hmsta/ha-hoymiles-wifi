"""Read-only grid profile identity and decoding for verified binary layouts."""

from dataclasses import asdict
from struct import unpack_from

from hoymiles_wifi.grid_profile import (
    decode_grid_profile,
    get_grid_profile_name,
    get_grid_profile_version,
)


def profile_identity(item) -> tuple[int, int] | None:
    """Ignore missing protobuf scalars and values outside the two-word header."""
    code = item.pv_grid_profile_code
    version = item.pv_grid_profile
    if 0 < code <= 0xFFFF and 0 < version <= 0xFFFF:
        return code, version
    return None


def profile_attributes(item) -> dict | None:
    """Return both the human-readable and packed versions for automations."""
    if identity := profile_identity(item):
        code, version = identity
        return {
            "profile_code": code,
            "profile_version": get_grid_profile_version(version),
            "profile_version_raw": version,
        }
    return None


def profile_key(code: int, version: int) -> str:
    """Keep different revisions of one country standard separate."""
    return f"{code}_{get_grid_profile_version(version)}"


# TH_BE2559_PEA 2.0.0. The installer export specifies a byte offset for each
# section header followed by contiguous big-endian words and their divisors.
_PEA_LAYOUT = (
    (4, 0x0003, "Voltage protection", (
        ("Nominal voltage", 10, "V"),
        ("Low voltage 1", 10, "V"),
        ("LV1 maximum trip time", 10, "s"),
        ("High voltage 1", 10, "V"),
        ("HV1 maximum trip time", 10, "s"),
        ("Low voltage 2", 10, "V"),
        ("LV2 maximum trip time", 100, "s"),
        ("High voltage 2", 10, "V"),
        ("HV2 maximum trip time", 100, "s"),
    )),
    (24, 0x1000, "Frequency protection", (
        ("Nominal frequency", 100, "Hz"),
        ("Low frequency 1", 100, "Hz"),
        ("LF1 maximum trip time", 10, "s"),
        ("High frequency 1", 100, "Hz"),
        ("HF1 maximum trip time", 10, "s"),
    )),
    (36, 0x2000, "Islanding detection", (("Enabled", 1, ""),)),
    (40, 0x3003, "Reconnection", (
        ("Reconnect time", 10, "s"),
        ("High voltage", 10, "V"),
        ("Low voltage", 10, "V"),
        ("High frequency", 100, "Hz"),
        ("Low frequency", 100, "Hz"),
    )),
    (52, 0x4000, "Ramp rates", (
        ("Normal ramp rate", 100, "% rated/s"),
        ("Soft start ramp rate", 100, "% rated/s"),
    )),
    (58, 0x9000, "Specified power factor", (
        ("Enabled", 1, ""),
        ("Power factor", 100, ""),
    )),
    (64, 0x7000, "Active power control", (("Enabled", 1, ""),)),
    (68, 0xA002, "Reactive power control", (
        ("Enabled", 1, ""),
        ("Reactive power", 10, "% Sn"),
    )),
)


def _pea_sections(data: bytes) -> list[dict]:
    """Never apply a known set of offsets to an unfamiliar section layout."""
    if len(data) not in (74, 76):
        return []
    sections = []
    for offset, marker, title, fields in _PEA_LAYOUT:
        if unpack_from(">H", data, offset)[0] != marker:
            return []
        values = []
        for index, (label, divisor, unit) in enumerate(fields, start=1):
            raw = unpack_from(">H", data, offset + 2 * index)[0]
            value = bool(raw) if label == "Enabled" and raw in (0, 1) else raw / divisor
            values.append({"name": label, "value": value, "unit": unit})
        sections.append({"name": title, "values": values})
    return sections


def decode_settings(data: bytes, code: int, version: int) -> tuple[str | None, list]:
    """Reject stale responses and retain raw data for unrecognized profiles."""
    if len(data) < 4 or unpack_from(">HH", data) != (code, version):
        raise ValueError("Grid profile header differs from App Information")
    if (code, version) == (2816, 0x2000):
        return "TH_BE2559_PEA", _pea_sections(data)
    name = get_grid_profile_name(code)
    if name:
        decoded = decode_grid_profile(data, code, version)
        if decoded and not decoded.undecoded_hex.strip("0"):
            return name, [asdict(section) for section in decoded.sections]
    return name, []
