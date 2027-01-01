"""Coordinator for Hoymiles integration."""

from datetime import datetime, timedelta
from math import ceil
import logging
import time

import homeassistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from hoymiles_wifi.const import CMD_APP_INFO_DATA_RES_DTO, CMD_REAL_RES_DTO, OFFSET
from hoymiles_wifi.dtu import DTU
from hoymiles_wifi.protobuf import APPInfomationData_pb2, RealDataNew_pb2
from .const import (
    CONF_DTU_SERIAL_NUMBER,
    CONF_INVERTERS,
    CONF_METERS,
    CONF_THREE_PHASE_INVERTERS,
    DOMAIN,
    HASS_REAL_DATA_STAGGER_EPOCH,
)
from .grid_profile_store import PROFILE_STORE
from .util import async_check_and_update_enc_rand, is_encrypted_dtu

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.NUMBER, Platform.BINARY_SENSOR, Platform.BUTTON]
SCHEDULE_TOLERANCE_SECONDS = 1.0
REAL_DATA_PAGE_RETRIES = 3
APP_INFO_RETRY_INTERVALS = tuple(timedelta(minutes=m) for m in (5, 10, 20, 30))


class IncompleteRealDataError(Exception):
    """Raised when a DTU real-data snapshot is missing or internally inconsistent."""

    def __init__(self, message: str, partial_response) -> None:
        """Initialize the error with every page that was received successfully."""
        super().__init__(message)
        self.partial_response = partial_response


def _real_data_page_error(
    response,
    expected_page: int,
    expected_pages: int | None,
    expected_dtu_serial: str | None,
) -> str | None:
    """Return a validation error for one real-data page, if any."""
    if response is None:
        return "no response"

    returned_page = int(response.cp)
    if returned_page != expected_page:
        return f"requested cp={expected_page}, received cp={returned_page}"

    returned_pages = max(1, int(response.ap))
    if expected_pages is not None and returned_pages != expected_pages:
        return (
            f"expected ap={expected_pages}, received ap={returned_pages} "
            f"for cp={expected_page}"
        )

    returned_dtu_serial = str(response.device_serial_number or "").upper()
    if expected_dtu_serial and returned_dtu_serial != expected_dtu_serial.upper():
        return (
            f"expected DTU {expected_dtu_serial.upper()}, received "
            f"{returned_dtu_serial or '<empty>'} for cp={expected_page}"
        )

    return None


async def _async_get_complete_real_data_new(
    dtu: DTU,
    expected_dtu_serial: str | None = None,
    retries: int = REAL_DATA_PAGE_RETRIES,
    expected_pages_hint: int | None = None,
):
    """Fetch every real-data page and report any missing pages.

    The library silently skips a page when one of the follow-up
    requests returns ``None``. Fetch and validate every page here, retaining
    successful pages so they can be combined with the previous snapshot when
    another page remains unavailable after retries.
    """
    if retries < 1:
        raise ValueError("retries must be at least 1")

    combined_response = RealDataNew_pb2.RealDataNewReqDTO()
    expected_pages: int | None = None
    failed_pages: list[str] = []

    page = 0
    while expected_pages is None or page < expected_pages:
        failures: list[str] = []
        page_response = None

        for attempt in range(1, retries + 1):
            request = RealDataNew_pb2.RealDataNewResDTO()
            request.time_ymd_hms = datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"
            ).encode("utf-8")
            request.offset = OFFSET
            request.time = int(time.time())
            request.cp = page

            try:
                candidate = await dtu.async_send_request(
                    CMD_REAL_RES_DTO,
                    request,
                    RealDataNew_pb2.RealDataNewReqDTO,
                )
            except Exception as exc:  # Protocol/parse failures are retryable.
                failures.append(f"attempt {attempt}: {type(exc).__name__}: {exc}")
                continue

            validation_error = _real_data_page_error(
                candidate,
                page,
                expected_pages,
                expected_dtu_serial,
            )
            if validation_error is not None:
                failures.append(f"attempt {attempt}: {validation_error}")
                continue

            page_response = candidate
            break

        if page_response is None:
            detail = "; ".join(failures) or "unknown failure"
            failed_pages.append(
                f"cp={page} failed after {retries} attempts: {detail}"
            )
            if expected_pages is None:
                if expected_pages_hint is None:
                    raise IncompleteRealDataError(
                        f"real-data page {failed_pages[0]}", combined_response
                    )
                expected_pages = max(1, expected_pages_hint)
            page += 1
            continue

        if expected_pages is None:
            expected_pages = max(1, int(page_response.ap))

        combined_response.MergeFrom(page_response)
        page += 1

    if failed_pages:
        raise IncompleteRealDataError(
            "real-data pages incomplete: " + " | ".join(failed_pages),
            combined_response,
        )

    return combined_response


_REAL_DATA_RECORD_KEYS = {
    "meter_data": ("serial_number", "device_type"),
    "rp_data": ("serial_number",),
    "rsd_data": ("serial_number",),
    "sgs_data": ("serial_number",),
    "tgs_data": ("serial_number",),
    "pv_data": ("serial_number", "port_number"),
}


def _merge_partial_real_data(previous, partial):
    """Keep fresh records and fill only missing records from the last snapshot."""
    if partial.ByteSize() == 0:
        return previous

    merged = RealDataNew_pb2.RealDataNewReqDTO()
    merged.CopyFrom(partial)

    for field_name, key_fields in _REAL_DATA_RECORD_KEYS.items():
        merged_records = getattr(merged, field_name)
        fresh_keys = {
            tuple(getattr(record, key) for key in key_fields)
            for record in merged_records
        }
        for previous_record in getattr(previous, field_name):
            record_key = tuple(
                getattr(previous_record, key) for key in key_fields
            )
            if record_key in fresh_keys:
                continue
            # Inverter and PV rows may arrive on different pages. A received
            # inverter row cannot establish why a PV row is missing from an
            # incomplete snapshot. Sensors still check parent live telemetry.
            merged_records.add().CopyFrom(previous_record)
            fresh_keys.add(record_key)

    return merged


def _stagger_sort_key(config_entry: ConfigEntry) -> tuple[str, str]:
    """Return a stable sort key for DTU poll staggering."""
    return (
        str(
            config_entry.data.get(CONF_DTU_SERIAL_NUMBER)
            or config_entry.data.get(CONF_HOST)
            or config_entry.entry_id
        ).lower(),
        config_entry.entry_id,
    )


def _stagger_slot_for_entries(
    entries: list[ConfigEntry],
    config_entry: ConfigEntry,
    interval_seconds: float,
) -> tuple[int, int, float]:
    """Return this config entry's stagger slot in the update interval."""
    entries_by_id = {entry.entry_id: entry for entry in entries}
    entries_by_id[config_entry.entry_id] = config_entry
    sorted_entries = sorted(entries_by_id.values(), key=_stagger_sort_key)
    entry_count = max(1, len(sorted_entries))
    slot_index = next(
        index
        for index, entry in enumerate(sorted_entries)
        if entry.entry_id == config_entry.entry_id
    )

    if entry_count == 1 or interval_seconds <= 0:
        return slot_index, entry_count, 0.0

    return slot_index, entry_count, (interval_seconds * slot_index) / entry_count


def _next_staggered_refresh_time(
    earliest_refresh: float,
    epoch: float,
    interval_seconds: float,
    slot_offset_seconds: float,
) -> float:
    """Return the next staggered refresh time at or after earliest_refresh."""
    if interval_seconds <= 0:
        return earliest_refresh

    cycle = ceil(
        (
            earliest_refresh
            - epoch
            - slot_offset_seconds
            - SCHEDULE_TOLERANCE_SECONDS
        )
        / interval_seconds
    )
    next_refresh = epoch + slot_offset_seconds + (max(0, cycle) * interval_seconds)
    return max(earliest_refresh, next_refresh)


def _uses_real_data_coordinator(config_entry: ConfigEntry) -> bool:
    """Return whether an entry has entities fed by the real-data coordinator."""
    return bool(
        config_entry.data.get(CONF_INVERTERS)
        or config_entry.data.get(CONF_THREE_PHASE_INVERTERS)
        or config_entry.data.get(CONF_METERS)
    )


class HoymilesDataUpdateCoordinator(DataUpdateCoordinator):
    """Base data update coordinator for Hoymiles integration."""

    def __init__(
        self,
        hass: homeassistant,
        dtu: DTU,
        config_entry: ConfigEntry,
        update_interval: timedelta | None,
    ) -> None:
        """Initialize the HoymilesCoordinatorEntity."""
        self._dtu = dtu
        self._hass = hass
        self._config_entry = config_entry

        _LOGGER.debug(
            "Setup entry with update interval %s. IP: %s",
            update_interval,
            config_entry.data.get(CONF_HOST),
        )

        super().__init__(
            hass, _LOGGER, config_entry=config_entry,
            name=DOMAIN, update_interval=update_interval,
        )

    def get_dtu(self) -> DTU:
        """Get the DTU object."""
        return self._dtu


class HoymilesRealDataUpdateCoordinator(HoymilesDataUpdateCoordinator):
    """Data coordinator for Hoymiles integration."""

    def __init__(
        self,
        hass: homeassistant,
        dtu: DTU,
        config_entry: ConfigEntry,
        update_interval: timedelta | None,
        shared_meter_coordinator=None,
    ) -> None:
        """Initialize the real data coordinator."""
        self._startup_refresh_pending = True
        self._last_real_data_poll_monotonic: float | None = None
        self._real_data_poll_successful: bool | None = None
        self._shared_meter_coordinator = shared_meter_coordinator
        super().__init__(hass, dtu, config_entry, update_interval)

    @callback
    def _schedule_refresh(self) -> None:
        """Poll once immediately, then use the normal staggered DTU schedule."""
        if self._shutdown_requested or self.hass.is_stopping:
            return
        if self._update_interval_seconds is None:
            return

        if self.config_entry and self.config_entry.pref_disable_polling:
            return

        self._async_unsub_refresh()

        loop = self.hass.loop
        now = loop.time()
        interval_seconds = self._update_interval_seconds
        real_data_entries = [
            entry
            for entry in self._hass.config_entries.async_entries(DOMAIN)
            if _uses_real_data_coordinator(entry)
        ]
        slot_index, entry_count, slot_offset = _stagger_slot_for_entries(
            real_data_entries,
            self._config_entry,
            interval_seconds,
        )
        epoch = self._stagger_epoch()

        if self._startup_refresh_pending:
            # Every DTU needs a first snapshot before its sensors can contribute
            # to totals. Do not spread these first requests across the interval.
            next_refresh = now
        else:
            last_poll = self._last_real_data_poll_monotonic
            if last_poll is None:
                last_poll = now
            earliest_refresh = max(now, last_poll + interval_seconds)
            next_refresh = _next_staggered_refresh_time(
                earliest_refresh,
                epoch,
                interval_seconds,
                slot_offset,
            )
        _LOGGER.debug(
            "Scheduling Hoymiles real data refresh for %s in %.1f seconds "
            "(startup pending: %s, slot: %s/%s)",
            self._config_entry.data.get(CONF_HOST),
            max(0.0, next_refresh - now),
            self._startup_refresh_pending,
            slot_index + 1,
            entry_count,
        )
        self._unsub_refresh = loop.call_at(
            next_refresh,
            self._handle_staggered_refresh_interval,
        ).cancel

    @callback
    def _handle_staggered_refresh_interval(self) -> None:
        """Poll without holding up HA startup; cancel the task on entry unload."""
        self._unsub_refresh = None
        if self._shutdown_requested or self.hass.is_stopping:
            return
        if self._config_entry.pref_disable_polling:
            return
        self._config_entry.async_create_background_task(
            self.hass,
            # async_request_refresh's debouncer can spawn a startup-tracked
            # child task even when its caller is a background task. Our timer
            # already controls cadence; async_refresh serializes refreshes.
            self.async_refresh(),
            f"{DOMAIN} real data {self._config_entry.entry_id}",
        )

    @callback
    def schedule_startup_refresh(self) -> None:
        """Ensure the immediate first real-data refresh is scheduled once."""
        if self._unsub_refresh is None:
            self._schedule_refresh()

    @property
    def startup_refresh_pending(self) -> bool:
        """Return whether the first real-data refresh has not run yet."""
        return self._startup_refresh_pending

    @property
    def real_data_poll_successful(self) -> bool | None:
        """Return whether the latest complete real-data poll succeeded."""
        return self._real_data_poll_successful

    def _stagger_epoch(self) -> float:
        """Return the shared monotonic epoch used for all Hoymiles DTU slots."""
        domain_data = self._hass.data.setdefault(DOMAIN, {})
        return domain_data.setdefault(
            HASS_REAL_DATA_STAGGER_EPOCH,
            self._hass.loop.time(),
        )

    async def _async_update_data(self):
        """Update fresh records without dropping records behind a failed page."""
        _LOGGER.debug("Hoymiles data coordinator update")
        self._startup_refresh_pending = False
        self._last_real_data_poll_monotonic = self._hass.loop.time()

        expected_dtu_serial = self._config_entry.data.get(CONF_DTU_SERIAL_NUMBER)
        expected_pages_hint = (
            max(1, int(self.data.ap))
            if self.data is not None and getattr(self.data, "ap", 0)
            else None
        )
        try:
            response = await _async_get_complete_real_data_new(
                self._dtu,
                expected_dtu_serial=expected_dtu_serial,
                expected_pages_hint=expected_pages_hint,
            )
        except IncompleteRealDataError as exc:
            self._real_data_poll_successful = False
            if self.data is not None:
                response = _merge_partial_real_data(
                    self.data, exc.partial_response
                )
            else:
                raise UpdateFailed(str(exc)) from exc
        else:
            self._real_data_poll_successful = True

        if response and self._shared_meter_coordinator is not None:
            self._shared_meter_coordinator.update_from_real_data(
                response, self._config_entry
            )
        return response


class HoymilesConfigUpdateCoordinator(HoymilesDataUpdateCoordinator):
    """Config coordinator for Hoymiles integration."""

    async def _async_update_data(self):
        """Update data via library."""
        _LOGGER.debug("Hoymiles data coordinator update")

        response = await self._dtu.async_get_config()

        if not response:
            raise UpdateFailed("Unable to retrieve DTU configuration")

        return response


async def _async_complete_app_info(dtu: DTU, expected_serial: str | None):
    """Keep DTU metadata from page zero and collect a consistent PV inventory."""
    first = await dtu.async_app_information_data()
    if first is None:
        raise UpdateFailed("Unable to retrieve DTU app information")
    serial = first.dtu_serial_number.upper()
    if first.current_package or (expected_serial and serial != expected_serial.upper()):
        raise UpdateFailed("Unexpected DTU or initial app information page")
    pages = first.package_number or 1
    if not 1 <= pages <= 256:
        raise UpdateFailed(f"Invalid app information page count {pages}")

    for page in range(1, pages):
        request = APPInfomationData_pb2.APPInfoDataResDTO(
            time_ymd_hms=datetime.now().strftime("%Y-%m-%d %H:%M:%S").encode(),
            offset=OFFSET,
            time=int(time.time()),
            current_package=page,
        )
        part = await dtu.async_send_request(
            CMD_APP_INFO_DATA_RES_DTO, request, APPInfomationData_pb2.APPInfoDataReqDTO
        )
        if (
            part is None
            or part.dtu_serial_number.upper() != serial
            or part.current_package != page
            or part.package_number != pages
            or part.device_number != first.device_number
        ):
            raise UpdateFailed(f"Missing or inconsistent app information page {page}")
        first.pv_info.extend(part.pv_info)

    serials = {item.pv_serial_number for item in first.pv_info}
    if len(serials) != len(first.pv_info) or (
        pages > 1 and first.device_number and len(serials) != first.device_number
    ):
        raise UpdateFailed("Duplicate or missing inverters in DTU app information")
    return first


class HoymilesAppInfoUpdateCoordinator(HoymilesDataUpdateCoordinator):
    """App Info coordinator for Hoymiles integration."""

    def __init__(
        self,
        hass: homeassistant,
        dtu: DTU,
        config_entry: ConfigEntry,
        update_interval: timedelta | None,
    ) -> None:
        """Keep the normal polling interval separate from this DTU's retries."""
        super().__init__(hass, dtu, config_entry, update_interval)
        self._normal_interval = update_interval
        self._retry_index = 0

    async def _async_update_data(self):
        """Let Home Assistant schedule the next poll after each attempt."""
        try:
            response = await self._async_fetch_app_info()
        except Exception:
            if self._normal_interval is not None:
                self.update_interval = min(
                    self._normal_interval, APP_INFO_RETRY_INTERVALS[self._retry_index]
                )
                self._retry_index = min(
                    self._retry_index + 1, len(APP_INFO_RETRY_INTERVALS) - 1
                )
            raise

        self._retry_index = 0
        self.update_interval = self._normal_interval
        return response

    async def _async_fetch_app_info(self):
        """Read the complete inventory and process its diagnostics."""
        response = await _async_complete_app_info(
            self._dtu, self._config_entry.data.get(CONF_DTU_SERIAL_NUMBER)
        )

        if response and response.dtu_info.dfs:
            if is_encrypted_dtu(response.dtu_info.dfs):
                await async_check_and_update_enc_rand(
                    self._hass,
                    self._config_entry,
                    self._dtu,
                    response.dtu_info.enc_rand.hex(),
                )

        library = self._hass.data.get(DOMAIN, {}).get(PROFILE_STORE)
        if library is not None:
            library.schedule_missing(self._hass, self._config_entry, self._dtu, response)
        return response


class HoymilesGatewayInfoUpdateCoordinator(HoymilesDataUpdateCoordinator):
    """Gateway Info coordinator for Hoymiles integration."""

    async def _async_update_data(self):
        """Update data via library."""
        _LOGGER.debug("Hoymiles gateway info coordinator update")

        response = await self._dtu.async_get_gateway_info()

        if not response:
            _LOGGER.debug("Unable to retrieve gateway info. Inverter might be offline.")
        return response


class HoymilesGatewayNetworkInfoUpdateCoordinator(HoymilesDataUpdateCoordinator):
    """Gateway Network Info coordinator for Hoymiles integration."""

    async def _async_update_data(self):
        """Update data via library."""
        _LOGGER.debug("Hoymiles network info coordinator update")

        response = await self._dtu.async_get_gateway_network_info(
            dtu_serial_number=int(self._dtu_serial_number)
        )

        if not response:
            _LOGGER.debug(
                "Unable to retrieve network information. Inverter might be offline."
            )
        return response


class HoymilesEnergyStorageUpdateCoordinator(HoymilesDataUpdateCoordinator):
    """Energy Storage Update coordinator for Hoymiles integration."""

    def __init__(
        self,
        hass: homeassistant,
        dtu: DTU,
        config_entry: ConfigEntry,
        update_interval: timedelta,
        dtu_serial_number: int,
        inverters: list[int],
    ) -> None:
        self._dtu_serial_number = dtu_serial_number
        self._inverters = inverters
        super().__init__(hass, dtu, config_entry, update_interval)

    async def _async_update_data(self):
        """Update data via library."""
        _LOGGER.debug("Hoymiles energy storage coordinator update")

        responses = []

        for inverter in self._inverters:
            storage_data = await self._dtu.async_get_energy_storage_data(
                dtu_serial_number=int(self._dtu_serial_number),
                inverter_serial_number=inverter["inverter_serial_number"],
            )
            if storage_data is not None:
                responses.append(storage_data)

        if not responses:
            raise UpdateFailed("Unable to retrieve energy storage data")
        return responses
