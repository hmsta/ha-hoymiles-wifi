"""Share one read-only grid profile sample per code and version across DTUs."""

import asyncio
import logging

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from hoymiles_wifi.const import CMD_DEV_CONFIG_FETCH_RES_DTO
from hoymiles_wifi.dtu import DTU
import voluptuous as vol

from .const import CONF_INVERTERS, CONF_THREE_PHASE_INVERTERS, DOMAIN
from .grid_profile import decode_settings, profile_identity, profile_key

_LOGGER = logging.getLogger(__name__)
PROFILE_STORE = "grid_profiles"


class _InventoryReader(DTU):
    """Use 0.7.4's validated read with all inventory pages and the shared transport."""

    def __init__(self, dtu: DTU, inventory):
        super().__init__(dtu.host, dtu_time_offset=dtu.dtu_time_offset)
        self._transport = dtu
        self._inventory = inventory

    async def async_app_information_data(self):
        # The upstream membership check otherwise only sees page zero.
        return self._inventory

    async def async_send_request(self, command, request, response_type, **kwargs):
        # Preserve the entry's lock, pacing, encryption and connection state.
        response = await self._transport.async_send_request(
            command, request, response_type, **kwargs
        )
        if (
            command == CMD_DEV_CONFIG_FETCH_RES_DTO
            and request.current_package == 0
            and response is not None
            and not response.total_packages
            and not response.data
        ):
            # Some DTU-Pro units acknowledge before the first page is ready.
            # Use the library's bounded first-page retry, without repeating action 41.
            return None
        return response


class GridProfileStore:
    """Persist validated samples, serializing cache misses across config entries."""

    def __init__(self, hass: HomeAssistant):
        self._store = Store(hass, 1, f"{DOMAIN}.{PROFILE_STORE}")
        self.profiles: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._next_source: dict[tuple[str, str], int] = {}

    async def async_load(self):
        """Restore cached profiles without contacting a device."""
        saved = await self._store.async_load()
        if saved:
            self.profiles = saved.get("profiles", {})

    def schedule_missing(self, hass, entry, dtu, inventory):
        """Queue only configured microinverters that report a valid profile."""
        if entry.pref_disable_polling:
            return
        configured = {
            str(sn).upper()
            for key in (CONF_INVERTERS, CONF_THREE_PHASE_INVERTERS)
            for sn in entry.data.get(key, [])
        }
        candidates = {}
        for item in inventory.pv_info:
            serial = f"{item.pv_serial_number:012X}"
            identity = profile_identity(item)
            if serial not in configured or not identity:
                continue
            if profile_key(*identity) not in self.profiles:
                candidates.setdefault(identity, []).append(serial)
        if candidates:
            entry.async_create_background_task(
                hass,
                self._async_collect(entry, dtu, inventory, candidates),
                f"{DOMAIN} missing grid profiles {entry.entry_id}",
            )

    async def _async_collect(self, entry, dtu, inventory, candidates):
        """Try one source per profile per entry, rotating on the next poll."""
        reader = _InventoryReader(dtu, inventory)
        for identity, serials in candidates.items():
            key = profile_key(*identity)
            async with self._lock:
                if entry.pref_disable_polling or key in self.profiles:
                    continue
                cursor = (entry.entry_id, key)
                index = self._next_source.get(cursor, 0) % len(serials)
                serial = serials[index]
                self._next_source[cursor] = index + 1
                try:
                    response = await reader.async_get_grid_profile(serial)
                    if response is None:
                        _LOGGER.debug("Grid profile %s not yet available from %s", key, serial)
                        continue
                    name, sections = decode_settings(response.data, *identity)
                    self.profiles[key] = {
                        "code": identity[0],
                        "version": identity[1],
                        "name": name,
                        "source": serial,
                        "retrieved": dt_util.utcnow().isoformat(),
                        "rule_id": response.rule_id,
                        "crc": response.crc,
                        "raw_hex": response.data.hex(),
                        "configuration_hex": response.cfg_data.hex(),
                        "sections": sections,
                    }
                    self._next_source.pop(cursor, None)
                    self._store.async_delay_save(lambda: {"profiles": self.profiles}, 2)
                except Exception:
                    # A profile read must never interrupt production or inventory updates.
                    _LOGGER.exception("Could not cache grid profile %s from %s", key, serial)


async def async_setup_profiles(hass: HomeAssistant):
    """Initialize once for all DTUs."""
    library = GridProfileStore(hass)
    await library.async_load()
    hass.data.setdefault(DOMAIN, {})[PROFILE_STORE] = library
    websocket_api.async_register_command(hass, websocket_grid_profile)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/grid_profile",
    vol.Required("entity_id"): cv.entity_id,
})
@callback
def websocket_grid_profile(hass, connection, msg):
    """Resolve the current profile through an authorized sensor, without device I/O."""
    entity_id = msg["entity_id"]
    allowed = connection.user.permissions.check_entity
    if not allowed(entity_id, POLICY_READ):
        connection.send_error(msg["id"], "unauthorized", "Grid profile access denied")
        return
    entity = er.async_get(hass).async_get(entity_id)
    state = hass.states.get(entity_id)
    if (
        not entity or entity.platform != DOMAIN or entity.translation_key != "grid_profile"
        or state is None or state.state in ("unknown", "unavailable")
    ):
        connection.send_error(msg["id"], "not_found", "Grid profile sensor unavailable")
        return
    code = state.attributes.get("profile_code")
    version = state.attributes.get("profile_version_raw")
    if not isinstance(code, int) or not isinstance(version, int):
        connection.send_result(msg["id"], None)
        return
    library = hass.data[DOMAIN][PROFILE_STORE]
    sample = library.profiles.get(profile_key(code, version))
    if sample:
        source_entity = f"sensor.inverter_{sample['source'].lower()}_grid_profile"
        if not allowed(source_entity, POLICY_READ):
            sample = {**sample, "source": None}
    connection.send_result(msg["id"], sample)
