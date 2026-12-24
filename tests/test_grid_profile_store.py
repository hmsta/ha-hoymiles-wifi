"""Test the shared cache using real protobuf requests over an offline transport."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from hoymiles_wifi.dtu import DTU
from hoymiles_wifi.protobuf import CommandPB_pb2, DevConfig_pb2
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.hoymiles_wifi.const import CONF_DTU_SERIAL_NUMBER, CONF_INVERTERS, DOMAIN
from custom_components.hoymiles_wifi.coordinator import HoymilesAppInfoUpdateCoordinator
from custom_components.hoymiles_wifi.grid_profile import decode_settings, profile_attributes
from custom_components.hoymiles_wifi.grid_profile_store import (
    PROFILE_STORE,
    GridProfileStore,
    async_setup_profiles,
    websocket_grid_profile,
)
from tests.test_grid_profile import DTU_SN, MI, inventory

RAW = bytes.fromhex(
    "0b0020000003089807bc000f09740005044c00190a50000a1000138812520001"
    "145a00012000000130030514097407bc145a1252400007d003e8900000010064"
    "70000001a002000000000000"
)
KEY = "2816_2.0.0"


def test_pea_layout_and_unknown_data():
    name, sections = decode_settings(RAW, 2816, 8192)
    assert name == "TH_BE2559_PEA"
    assert [[row["value"] for row in s["values"]] for s in sections] == [
        [220, 198, 1.5, 242, 0.5, 110, 0.25, 264, 0.1],
        [50, 46.9, 0.1, 52.1, 0.1], [True],
        [130, 242, 198, 52.1, 46.9], [20, 10], [True, 1], [True], [False, 0],
    ]
    assert decode_settings(RAW[:40], 2816, 8192)[1] == []
    assert decode_settings(RAW[:4] + b"xx" + RAW[6:], 2816, 8192)[1] == []
    with pytest.raises(ValueError, match="header"):
        decode_settings(RAW, 2816, 8194)
    assert decode_settings(bytes.fromhex("0b002002") + RAW[4:], 2816, 8194) == (None, [])


def entry_for(hass, serial=MI):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_INVERTERS: [serial]})
    entry.add_to_hass(hass)
    return entry


class OfflineDTU(DTU):
    """Return the captured sample with a fresh transaction ID on each read."""

    def __init__(self):
        super().__init__("example.invalid")
        self.commands = []
        self.sources = []
        self.crc = 38918
        self.pending = False

    async def async_send_request(self, command, request, response_type, **kwargs):
        await asyncio.sleep(0)
        self.commands.append(command.hex())
        if command.hex() == "a305":
            assert request.action == 41 and len(request.mi_to_sn) == 1
            self.sources.append(request.mi_to_sn[0])
            return CommandPB_pb2.CommandReqDTO(
                tid=request.tid, action=41, dtu_sn=DTU_SN, err_code=0
            )
        assert command.hex() == "a307"
        if self.pending:
            self.pending = False
            return DevConfig_pb2.DevConfigFetchReqDTO()
        return DevConfig_pb2.DevConfigFetchReqDTO(
            transaction_id=request.transaction_id, dtu_sn=DTU_SN,
            dev_sn=request.dev_sn, rule_type=1, rule_id=21,
            total_packages=1, data=RAW, crc=self.crc,
        )


async def test_shared_sample_persists_and_uses_paginated_inventory(hass, hass_storage):
    dtu = OfflineDTU()
    dtu.pending = True
    first = inventory(0, 2, "1421a000aaaa")
    first.pv_info.extend(inventory(1, 2).pv_info)
    store = GridProfileStore(hass)
    a, b = entry_for(hass), entry_for(hass, "1421a000aaaa")
    with patch("hoymiles_wifi.dtu.GRID_PROFILE_RETRY_INTERVAL_SECONDS", 0):
        store.schedule_missing(hass, a, dtu, first)
        store.schedule_missing(hass, b, dtu, first)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert dtu.commands == ["a305", "a307", "a307"]
    assert dtu.sources == [int(MI, 16)]
    sample = store.profiles[KEY]
    assert sample["raw_hex"] == RAW.hex()
    assert sample["source"] == MI.upper()
    assert sample["sections"][0]["values"][0]["value"] == 220
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=4))
    await hass.async_block_till_done()
    restored = GridProfileStore(hass)
    await restored.async_load()
    assert restored.profiles == store.profiles
    restored.schedule_missing(hass, b, dtu, first)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(dtu.commands) == 3


async def test_coordinator_populates_from_second_page_without_repolling(hass, hass_storage):
    """One inventory scan suffices for the sensor and the profile cache."""
    await async_setup_profiles(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={
        "host": "example.invalid", CONF_DTU_SERIAL_NUMBER: DTU_SN, CONF_INVERTERS: [MI],
    })
    entry.add_to_hass(hass)
    dtu = OfflineDTU()
    dtu.async_app_information_data = AsyncMock(return_value=inventory(0, 2, "1421a000aaaa"))
    send = dtu.async_send_request

    async def send_page(command, request, response_type, **kwargs):
        if command.hex() == "a301":
            assert request.current_package == 1
            return inventory(1, 2)
        return await send(command, request, response_type, **kwargs)

    dtu.async_send_request = send_page
    coordinator = HoymilesAppInfoUpdateCoordinator(hass, dtu, entry, None)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert hass.data[DOMAIN][PROFILE_STORE].profiles[KEY]["source"] == MI.upper()
    dtu.async_app_information_data.assert_awaited_once()
    assert dtu.commands == ["a305", "a307"]


async def test_bad_crc_or_stale_revision_never_cached_and_retry_rotates(hass):
    store = GridProfileStore(hass)
    dtu = OfflineDTU()
    dtu.crc = 0
    info = inventory()
    other = "1421a000aaaa"
    info.pv_info.extend(inventory(serial=other).pv_info)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_INVERTERS: [MI, other]})
    entry.add_to_hass(hass)
    store.schedule_missing(hass, entry, dtu, info)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not store.profiles
    dtu.crc = 38918
    store.schedule_missing(hass, entry, dtu, info)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert store.profiles[KEY]["source"] == other.upper()
    info.pv_info[0].pv_grid_profile = 8194
    store.schedule_missing(hass, entry, dtu, info)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert list(store.profiles) == [KEY]
    assert dtu.sources == [int(MI, 16), int(other, 16), int(MI, 16)]


async def test_cache_skips_paused_unconfigured_and_missing(hass):
    dtu = OfflineDTU()
    store = GridProfileStore(hass)
    entry = entry_for(hass)
    info = inventory()
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    store.schedule_missing(hass, entry, dtu, info)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=False)
    store.schedule_missing(hass, entry, dtu, inventory(serial="1421a000aaaa"))
    info.pv_info[0].pv_grid_profile_code = 0
    store.schedule_missing(hass, entry, dtu, info)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert dtu.commands == []


async def test_websocket_reads_only_authorized_current_profile(hass, hass_storage):
    await async_setup_profiles(hass)
    library = hass.data[DOMAIN][PROFILE_STORE]
    entry = entry_for(hass)
    entity = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "test-profile", config_entry=entry, translation_key="grid_profile",
        suggested_object_id=f"inverter_{MI}_grid_profile",
    )
    hass.states.async_set(entity.entity_id, "2816 (2.0.0)", profile_attributes(inventory().pv_info[0]))
    conn = Mock()
    msg = {"id": 9, "entity_id": entity.entity_id, "type": "hoymiles_wifi/grid_profile"}
    conn.user.permissions.check_entity.return_value = False
    websocket_grid_profile(hass, conn, msg)
    conn.send_result.assert_not_called()
    conn.send_error.assert_called_once()
    conn.user.permissions.check_entity.return_value = True
    websocket_grid_profile(hass, conn, msg)
    conn.send_result.assert_called_with(9, None)
    library.profiles[KEY] = sample = {"source": MI.upper(), "raw_hex": RAW.hex()}
    websocket_grid_profile(hass, conn, msg)
    conn.send_result.assert_called_with(9, sample)
    hass.states.async_set(entity.entity_id, "unknown")
    websocket_grid_profile(hass, conn, msg)
    assert conn.send_error.call_count == 2
