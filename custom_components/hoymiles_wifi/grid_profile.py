"""Grid profile identifiers from the per-inverter App Information records."""

from hoymiles_wifi.grid_profile import get_grid_profile_version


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
