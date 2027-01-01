"""Startup must finish without waiting for DTU network responses."""

import asyncio
from contextlib import ExitStack
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.hoymiles_wifi import async_setup_entry, async_unload_entry
from custom_components.hoymiles_wifi.const import (
    CONF_DTU_SERIAL_NUMBER,
    CONF_HYBRID_INVERTERS,
    CONF_INVERTERS,
    CONF_THREE_PHASE_INVERTERS,
    CONF_UPDATE_INTERVAL,
    DEFAULT_APP_INFO_UPDATE_INTERVAL_SECONDS,
    DOMAIN,
    HASS_APP_INFO_COORDINATOR,
    HASS_CONFIG_COORDINATOR,
    HASS_DATA_COORDINATOR,
    HASS_ENERGY_STORAGE_DATA_COORDINATOR,
)
from custom_components.hoymiles_wifi.coordinator import (
    HoymilesAppInfoUpdateCoordinator,
    HoymilesConfigUpdateCoordinator,
    HoymilesEnergyStorageUpdateCoordinator,
)


@pytest.mark.parametrize("hybrid", [False, True])
async def test_pending_dtu_reads_do_not_block_startup_and_cancel_on_unload(hass, hybrid):
    """Exercise setup and HA task tracking with network reads that never return."""
    started = set()
    cancelled = set()
    all_started = asyncio.Event()
    expected = {"real", "config", "app"} | ({"storage"} if hybrid else set())

    def read(name):
        async def pending(*args, **kwargs):
            started.add(name)
            if started == expected:
                all_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.add(name)
        return pending

    dtu = SimpleNamespace(
        async_send_request=read("real"),
        async_get_config=read("config"),
        async_app_information_data=read("app"),
        async_get_energy_storage_data=read("storage"),
    )
    entry = MockConfigEntry(domain=DOMAIN, data={
        "host": "192.0.2.1",
        CONF_DTU_SERIAL_NUMBER: "412100195308",
        CONF_INVERTERS: ["1421a01a4a58"],
        CONF_THREE_PHASE_INVERTERS: [],
        CONF_HYBRID_INVERTERS: [{"inverter_serial_number": 123}] if hybrid else [],
        CONF_UPDATE_INTERVAL: 300,
    })
    entry.add_to_hass(hass)
    coordinators = []
    remove_listeners = []

    async def forward(config_entry, platforms):
        data = hass.data[DOMAIN][entry.entry_id]
        for key in (
            HASS_DATA_COORDINATOR, HASS_CONFIG_COORDINATOR,
            HASS_APP_INFO_COORDINATOR, HASS_ENERGY_STORAGE_DATA_COORDINATOR,
        ):
            if coordinator := data.get(key):
                coordinators.append(coordinator)
                remove_listeners.append(coordinator.async_add_listener(lambda: None))

    async def unload(config_entry, platforms):
        for remove in remove_listeners:
            remove()
        return True

    with ExitStack() as stack:
        stack.enter_context(patch(
            "custom_components.hoymiles_wifi._async_register_frontend", new=AsyncMock()
        ))
        for name in (
            "_ensure_dtu_device_registry_entry", "migrate_meter_entity_registry_entries",
            "transfer_inverter_entity_registry_entries", "_repair_metadata_entity_ids",
            "remove_obsolete_link_status_entities",
        ):
            stack.enter_context(patch(f"custom_components.hoymiles_wifi.{name}"))
        stack.enter_context(patch("custom_components.hoymiles_wifi.DTU", return_value=dtu))
        stack.enter_context(patch.object(
            hass.config_entries, "async_forward_entry_setups", side_effect=forward
        ))
        stack.enter_context(patch.object(
            hass.config_entries, "async_unload_platforms", side_effect=unload
        ))
        try:
            assert await asyncio.wait_for(async_setup_entry(hass, entry), 1) is True
            await asyncio.wait_for(all_started.wait(), 1)
            # This is HA's actual startup task barrier, not a mocked no-op.
            await asyncio.wait_for(hass.async_block_till_done(), 1)
            assert cancelled == set()
            assert len(entry._background_tasks) == len(expected)
        finally:
            assert await async_unload_entry(hass, entry) is True
            await entry._async_process_on_unload(hass)

    assert cancelled == expected
    assert not entry._background_tasks
    assert all(c._shutdown_requested and c._unsub_refresh is None for c in coordinators)


async def test_app_info_retry_schedule_and_recovery(hass):
    """Exercise actual HA timers, the retry cap and recovery via Force Update."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "192.0.2.1"})
    entry.add_to_hass(hass)
    response = SimpleNamespace(
        dtu_info=SimpleNamespace(dfs=0), dtu_serial_number="412100195308",
        current_package=0, package_number=1, pv_info=[],
    )
    read = AsyncMock(side_effect=[None, TimeoutError(), None, None, None, response, None])
    normal = timedelta(seconds=DEFAULT_APP_INFO_UPDATE_INTERVAL_SECONDS)
    coordinator = HoymilesAppInfoUpdateCoordinator(
        hass, SimpleNamespace(async_app_information_data=read), entry, normal
    )
    remove = coordinator.async_add_listener(lambda: None)

    async def fire_after(seconds):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done(wait_background_tasks=True)

    try:
        await coordinator.async_refresh()
        for attempt, minutes in enumerate((5, 10, 20, 30, 30), start=1):
            assert not coordinator.last_update_success
            assert coordinator.update_interval == timedelta(minutes=minutes)
            await fire_after(minutes * 60 - 2)
            assert read.await_count == attempt
            if attempt < 5:
                await fire_after(minutes * 60 + 2)

        await coordinator.async_request_refresh()
        assert coordinator.last_update_success
        assert coordinator.data is response
        assert coordinator.update_interval == normal == timedelta(hours=2)
        await fire_after(7198)
        assert read.await_count == 6
        await fire_after(7202)
        assert read.await_count == 7
        assert not coordinator.last_update_success
        assert coordinator.update_interval == timedelta(minutes=5)
    finally:
        remove()
        await entry._async_process_on_unload(hass)
    await fire_after(302)
    assert read.await_count == 7


async def test_app_info_retry_does_not_enable_polling(hass):
    """Manually refreshing a coordinator without a poll interval stays manual."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "192.0.2.1"})
    entry.add_to_hass(hass)
    coordinator = HoymilesAppInfoUpdateCoordinator(
        hass, SimpleNamespace(async_app_information_data=AsyncMock(return_value=None)),
        entry, None,
    )
    remove = coordinator.async_add_listener(lambda: None)
    try:
        await coordinator.async_refresh()
        assert not coordinator.last_update_success
        assert coordinator.update_interval is None
        assert coordinator._unsub_refresh is None
    finally:
        remove()
        await entry._async_process_on_unload(hass)


@pytest.mark.parametrize("kind", ["config", "app", "storage"])
async def test_failed_initial_background_read_can_recover(hass, kind):
    """A missing response marks failure and leaves periodic retry scheduled."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "192.0.2.1"})
    entry.add_to_hass(hass)
    response = SimpleNamespace(
        dtu_info=SimpleNamespace(dfs=0), dtu_serial_number="412100195308",
        current_package=0, package_number=1, pv_info=[],
    )
    method = AsyncMock(side_effect=[None, response])
    cls, method_name = {
        "config": (HoymilesConfigUpdateCoordinator, "async_get_config"),
        "app": (HoymilesAppInfoUpdateCoordinator, "async_app_information_data"),
        "storage": (HoymilesEnergyStorageUpdateCoordinator, "async_get_energy_storage_data"),
    }[kind]
    kwargs = {"dtu_serial_number": 123, "inverters": [{"inverter_serial_number": 456}]} if kind == "storage" else {}
    coordinator = cls(
        hass, SimpleNamespace(**{method_name: method}), entry, timedelta(seconds=300),
        **kwargs,
    )
    remove = coordinator.async_add_listener(lambda: None)
    try:
        task = entry.async_create_background_task(hass, coordinator.async_refresh(), "test initial read")
        await task
        assert coordinator.last_update_success is False
        assert coordinator._unsub_refresh is not None
        await coordinator.async_refresh()
        assert coordinator.last_update_success is True
        assert coordinator.data == ([response] if kind == "storage" else response)
        assert coordinator._unsub_refresh is not None
    finally:
        remove()
        await entry._async_process_on_unload(hass)
