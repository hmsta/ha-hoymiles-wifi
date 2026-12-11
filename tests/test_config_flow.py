"""Unit tests for the Hoymiles config flow."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import pytest

from homeassistant import config_entries
from custom_components.hoymiles_wifi.const import (
    DOMAIN,
    CONF_UPDATE_INTERVAL,
    CONF_INVERTERS,
    CONF_THREE_PHASE_INVERTERS,
    CONF_PORTS,
    CONF_METERS,
    CONF_METER_ENERGY_CONSISTENCY_TOLERANCE,
    CONF_METER_TYPE,
    CONF_HYBRID_INVERTERS,
    CONF_DTU_SERIAL_NUMBER,
    CONF_IS_ENCRYPTED,
    CONF_ENC_RAND,
    CONF_TIMEOUT,
    CONF_DTU_LOCATION,
    CONF_INVERTER_LOCATIONS,
    CONF_INVERTER_LOCATION_MAP,
    CONF_INVERTER_PHASE_MAP,
    CONF_INVERTER_PHASES,
    DEFAULT_METER_ENERGY_CONSISTENCY_TOLERANCE,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_UPDATE_INTERVAL_SECONDS,
    HASS_DATA_COORDINATOR,
    METER_TYPE_AUTO,
    METER_TYPE_THREE_PHASE,
)
from custom_components.hoymiles_wifi.config_flow import (
    _claimed_inverter_metadata,
    _detected_inverter_serials,
    _filter_duplicate_meters,
    _metadata_entity_unique_ids,
    _metadata_map_to_text,
    _remove_claimed_inverters_from_data,
)
from custom_components.hoymiles_wifi.error import CannotConnect

from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from hoymiles_wifi.protobuf import (
    RealDataNew_pb2,
)

from tests import device_owner_ids, get_device

DTU_TEST_HOST = "DTUBI-123456789101.lan"

DTU_TEST_SERIAL_NUMBER = "414312345678"
DTU_SECOND_TEST_SERIAL_NUMBER = "414312345679"
METER_RAW_SERIAL_NUMBER = 12345678
METER_SERIAL_NUMBER = "bc614e"
INVERTER_A_SERIAL_NUMBER = "1421a01a4525"
INVERTER_B_SERIAL_NUMBER = "1421a01a4526"
INVERTER_KEEP_SERIAL_NUMBER = "1421a01a4527"
THREE_PHASE_INVERTER_SERIAL_NUMBER = "1121a01b9999"
HYBRID_INVERTER_SERIAL_NUMBER = "1161a01b1111"

MOCK_DATA_STEP = {
    CONF_HOST: DTU_TEST_HOST,
    CONF_UPDATE_INTERVAL: DEFAULT_UPDATE_INTERVAL_SECONDS,
}

MOCK_DATA_RESULT = {
    CONF_HOST: DTU_TEST_HOST,
    CONF_DTU_SERIAL_NUMBER: DTU_TEST_SERIAL_NUMBER,
    CONF_UPDATE_INTERVAL: DEFAULT_UPDATE_INTERVAL_SECONDS,
    CONF_INVERTERS: [],
    CONF_THREE_PHASE_INVERTERS: [],
    CONF_PORTS: [],
    CONF_METERS: [],
    CONF_METER_TYPE: METER_TYPE_AUTO,
    CONF_HYBRID_INVERTERS: [],
    CONF_IS_ENCRYPTED: False,
    CONF_ENC_RAND: "",
    CONF_TIMEOUT: DEFAULT_TIMEOUT_SECONDS,
    CONF_DTU_LOCATION: "",
    CONF_INVERTER_LOCATIONS: {},
    CONF_INVERTER_PHASES: {},
    CONF_METER_ENERGY_CONSISTENCY_TOLERANCE: (
        DEFAULT_METER_ENERGY_CONSISTENCY_TOLERANCE
    ),
}


MOCK_DATA_REAL_DATA_NEW = RealDataNew_pb2.RealDataNewReqDTO()
MOCK_DATA_REAL_DATA_NEW.device_serial_number = DTU_TEST_SERIAL_NUMBER


def _real_data_with_meter(
    dtu_serial_number: str = DTU_TEST_SERIAL_NUMBER, device_type: int = 1
):
    """Build real data response with one meter."""
    data = RealDataNew_pb2.RealDataNewReqDTO()
    data.device_serial_number = dtu_serial_number
    meter_data = data.meter_data.add()
    meter_data.serial_number = METER_RAW_SERIAL_NUMBER
    meter_data.device_type = device_type
    return data


def _add_config_entry_with_meter(
    hass: HomeAssistant,
    entry_id: str = "existing-entry",
    dtu_serial_number: str = DTU_TEST_SERIAL_NUMBER,
    meter_type: int = 1,
    meter_serial_number: str = METER_SERIAL_NUMBER,
) -> MockConfigEntry:
    """Add a Hoymiles config entry with one stored meter."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=dtu_serial_number,
        data={
            **MOCK_DATA_RESULT,
            CONF_DTU_SERIAL_NUMBER: dtu_serial_number,
            CONF_METERS: [
                {
                    "meter_serial_number": meter_serial_number,
                    "device_type": meter_type,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    return entry


def _add_config_entry(
    hass: HomeAssistant,
    *,
    entry_id: str,
    dtu_serial_number: str,
    single_phase_inverters: list | None = None,
    three_phase_inverters: list | None = None,
    ports: list[dict] | None = None,
    meters: list[dict] | None = None,
    hybrid_inverters: list[dict] | None = None,
    inverter_locations: dict[str, str] | None = None,
    inverter_phases: dict[str, str] | None = None,
) -> MockConfigEntry:
    """Add a Hoymiles config entry with custom device lists."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=dtu_serial_number,
        data={
            **MOCK_DATA_RESULT,
            CONF_DTU_SERIAL_NUMBER: dtu_serial_number,
            CONF_INVERTERS: single_phase_inverters or [],
            CONF_THREE_PHASE_INVERTERS: three_phase_inverters or [],
            CONF_PORTS: ports or [],
            CONF_METERS: meters or [],
            CONF_HYBRID_INVERTERS: hybrid_inverters or [],
            CONF_INVERTER_LOCATIONS: inverter_locations or {},
            CONF_INVERTER_PHASES: inverter_phases or {},
        },
    )
    entry.add_to_hass(hass)
    return entry


def _schema_default(schema, key_name: str):
    """Return a voluptuous schema marker default for a config-flow field."""
    for marker in schema.schema:
        if getattr(marker, "schema", marker) == key_name:
            default = marker.default
            return default() if callable(default) else default
    raise AssertionError(f"{key_name} is not in the schema")


def _discovered_config_data(
    *,
    dtu_serial_number: str,
    single_phase_inverters: list | None = None,
    three_phase_inverters: list | None = None,
    ports: list[dict] | None = None,
    meters: list[dict] | None = None,
    hybrid_inverters: list[dict] | None = None,
):
    """Build the config discovery tuple returned by util."""
    return (
        dtu_serial_number,
        single_phase_inverters or [],
        three_phase_inverters or [],
        ports or [],
        meters or [],
        hybrid_inverters or [],
        False,
        "",
    )


def test_detected_inverter_serials_collects_all_device_shapes() -> None:
    """Test inverter serial detection includes ports and hybrid inverters."""
    assert _detected_inverter_serials(
        [INVERTER_A_SERIAL_NUMBER.upper()],
        [THREE_PHASE_INVERTER_SERIAL_NUMBER],
        [{"inverter_serial_number": INVERTER_B_SERIAL_NUMBER, "port_number": 1}],
        [
            {
                "inverter_serial_number": HYBRID_INVERTER_SERIAL_NUMBER,
                "model_name": "HYS",
            }
        ],
    ) == {
        INVERTER_A_SERIAL_NUMBER,
        INVERTER_B_SERIAL_NUMBER,
        THREE_PHASE_INVERTER_SERIAL_NUMBER,
        HYBRID_INVERTER_SERIAL_NUMBER,
    }


def test_metadata_entity_unique_ids_follow_generated_sensor_shape() -> None:
    """Test metadata entity unique IDs are derived from stored metadata."""
    data = {
        **MOCK_DATA_RESULT,
        CONF_DTU_LOCATION: "garage",
        CONF_INVERTER_LOCATIONS: {INVERTER_A_SERIAL_NUMBER: "53"},
        CONF_INVERTER_PHASES: {INVERTER_A_SERIAL_NUMBER: "2"},
        CONF_INVERTERS: [INVERTER_A_SERIAL_NUMBER.upper()],
    }

    assert _metadata_entity_unique_ids("entry-a", data) == {
        f"hoymiles_entry-a_{DTU_TEST_SERIAL_NUMBER}_metadata.location",
        f"hoymiles_entry-a_{INVERTER_A_SERIAL_NUMBER}_metadata.location",
        f"hoymiles_entry-a_{INVERTER_A_SERIAL_NUMBER}_metadata.phase",
    }


def test_metadata_map_to_text_renders_sorted_lines() -> None:
    """Test stored metadata dictionaries are rendered as text maps."""
    assert _metadata_map_to_text(
        {
            INVERTER_B_SERIAL_NUMBER.upper(): "77",
            INVERTER_A_SERIAL_NUMBER: "53",
        }
    ) == f"{INVERTER_A_SERIAL_NUMBER}=53\n{INVERTER_B_SERIAL_NUMBER}=77"


async def test_reconfigure_form_renders_stored_metadata_maps(
    hass: HomeAssistant,
) -> None:
    """Test stored metadata dictionaries are rendered back into text boxes."""
    entry = _add_config_entry(
        hass,
        entry_id="dtu-a",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_A_SERIAL_NUMBER, INVERTER_B_SERIAL_NUMBER],
    )
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_INVERTER_LOCATIONS: {
                INVERTER_B_SERIAL_NUMBER: "77",
                INVERTER_A_SERIAL_NUMBER: "53",
            },
            CONF_INVERTER_PHASES: {
                INVERTER_B_SERIAL_NUMBER: "2",
                INVERTER_A_SERIAL_NUMBER: "1",
            },
        },
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )

    assert result["type"] == FlowResultType.FORM
    assert _schema_default(
        result["data_schema"], CONF_INVERTER_LOCATION_MAP
    ) == f"{INVERTER_A_SERIAL_NUMBER}=53\n{INVERTER_B_SERIAL_NUMBER}=77"
    assert _schema_default(
        result["data_schema"], CONF_INVERTER_PHASE_MAP
    ) == f"{INVERTER_A_SERIAL_NUMBER}=1\n{INVERTER_B_SERIAL_NUMBER}=2"


def test_remove_claimed_inverters_from_data_preserves_meters() -> None:
    """Test claimed inverters are removed without changing meter ownership."""
    meter = {"meter_serial_number": METER_SERIAL_NUMBER, "device_type": 3}
    data = {
        **MOCK_DATA_RESULT,
        CONF_INVERTERS: [INVERTER_A_SERIAL_NUMBER.upper(), INVERTER_KEEP_SERIAL_NUMBER],
        CONF_THREE_PHASE_INVERTERS: [THREE_PHASE_INVERTER_SERIAL_NUMBER],
        CONF_PORTS: [
            {"inverter_serial_number": INVERTER_A_SERIAL_NUMBER, "port_number": 1},
            {"inverter_serial_number": INVERTER_KEEP_SERIAL_NUMBER, "port_number": 1},
            {
                "inverter_serial_number": THREE_PHASE_INVERTER_SERIAL_NUMBER.upper(),
                "port_number": 1,
            },
        ],
        CONF_METERS: [meter],
        CONF_HYBRID_INVERTERS: [
            {
                "inverter_serial_number": HYBRID_INVERTER_SERIAL_NUMBER,
                "model_name": "HYS",
            }
        ],
        CONF_INVERTER_LOCATIONS: {
            INVERTER_A_SERIAL_NUMBER: "Moved roof",
            INVERTER_KEEP_SERIAL_NUMBER: "Kept roof",
        },
        CONF_INVERTER_PHASES: {
            INVERTER_A_SERIAL_NUMBER: "L1",
            INVERTER_KEEP_SERIAL_NUMBER: "L2",
        },
    }

    updated_data, changed = _remove_claimed_inverters_from_data(
        data,
        {
            INVERTER_A_SERIAL_NUMBER,
            THREE_PHASE_INVERTER_SERIAL_NUMBER,
            HYBRID_INVERTER_SERIAL_NUMBER.upper(),
        },
    )

    assert changed is True
    assert updated_data[CONF_INVERTERS] == [INVERTER_KEEP_SERIAL_NUMBER]
    assert updated_data[CONF_THREE_PHASE_INVERTERS] == []
    assert updated_data[CONF_PORTS] == [
        {"inverter_serial_number": INVERTER_KEEP_SERIAL_NUMBER, "port_number": 1}
    ]
    assert updated_data[CONF_HYBRID_INVERTERS] == []
    assert updated_data[CONF_METERS] == [meter]
    assert updated_data[CONF_INVERTER_LOCATIONS] == {
        INVERTER_KEEP_SERIAL_NUMBER: "Kept roof"
    }
    assert updated_data[CONF_INVERTER_PHASES] == {
        INVERTER_KEEP_SERIAL_NUMBER: "L2"
    }


def test_claimed_inverter_metadata_moves_to_new_owner() -> None:
    """Test location and phase metadata follow a claimed inverter."""
    source_entry = SimpleNamespace(
        data={
            CONF_INVERTER_LOCATIONS: {
                INVERTER_A_SERIAL_NUMBER.upper(): "Moved roof",
                INVERTER_KEEP_SERIAL_NUMBER: "Kept roof",
            },
            CONF_INVERTER_PHASES: {
                INVERTER_A_SERIAL_NUMBER: "L1",
                INVERTER_KEEP_SERIAL_NUMBER: "L2",
            },
        }
    )

    locations, phases = _claimed_inverter_metadata(
        [(source_entry, {})], {INVERTER_A_SERIAL_NUMBER}
    )

    assert locations == {INVERTER_A_SERIAL_NUMBER: "Moved roof"}
    assert phases == {INVERTER_A_SERIAL_NUMBER: "L1"}


async def test_form_valid_input(hass: HomeAssistant) -> None:
    """Test handling valid user input."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {}

    with (
        patch(
            "custom_components.hoymiles_wifi.async_setup_entry",
            return_value=True,
        ) as mock_setup_entry,
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=MOCK_DATA_REAL_DATA_NEW,
        ) as mock_async_get_real_data_new,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["title"] == MOCK_DATA_STEP[CONF_HOST]
    assert result2["data"] == MOCK_DATA_RESULT
    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_async_get_real_data_new.mock_calls) == 1


async def test_form_overrides_meter_type(hass: HomeAssistant) -> None:
    """Test overriding the detected meter type."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {}

    user_input = {**MOCK_DATA_STEP, CONF_METER_TYPE: METER_TYPE_THREE_PHASE}
    data_with_meter = RealDataNew_pb2.RealDataNewReqDTO()
    data_with_meter.device_serial_number = DTU_TEST_SERIAL_NUMBER
    meter_data = data_with_meter.meter_data.add()
    meter_data.serial_number = 12345678
    meter_data.device_type = 1

    with (
        patch(
            "custom_components.hoymiles_wifi.async_setup_entry",
            return_value=True,
        ),
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=data_with_meter,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input,
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_METER_TYPE] == METER_TYPE_THREE_PHASE
    assert result2["data"][CONF_METERS][0]["device_type"] == 3


async def test_form_keeps_new_meter(hass: HomeAssistant) -> None:
    """Test first DTU keeps a newly detected meter."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "custom_components.hoymiles_wifi.async_setup_entry",
            return_value=True,
        ),
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=_real_data_with_meter(),
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_METERS] == [
        {"meter_serial_number": METER_SERIAL_NUMBER, "device_type": 1}
    ]


async def test_form_skips_meter_known_by_another_dtu(hass: HomeAssistant) -> None:
    """Test second DTU skips a meter already configured by another DTU."""

    _add_config_entry_with_meter(hass, meter_serial_number=METER_SERIAL_NUMBER.upper())

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "custom_components.hoymiles_wifi.async_setup_entry",
            return_value=True,
        ),
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=_real_data_with_meter(DTU_SECOND_TEST_SERIAL_NUMBER),
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_DTU_SERIAL_NUMBER] == DTU_SECOND_TEST_SERIAL_NUMBER
    assert result2["data"][CONF_METERS] == []


@pytest.mark.parametrize("meter_present", [True, False])
async def test_reconfigure_keeps_own_meter(
    hass: HomeAssistant, meter_present: bool
) -> None:
    """A missing discovery sample must not release the existing meter owner."""

    entry = _add_config_entry_with_meter(hass)
    real_data = _real_data_with_meter()
    if not meter_present:
        real_data.ClearField("meter_data")

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )

    with (
        patch.object(hass.config_entries, "async_reload", return_value=True),
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=real_data,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert entry.data[CONF_METERS] == [
        {"meter_serial_number": METER_SERIAL_NUMBER, "device_type": 1}
    ]
    assert _filter_duplicate_meters(
        hass,
        [{"meter_serial_number": METER_SERIAL_NUMBER, "device_type": 1}],
        "another-dtu",
    ) == []


async def test_reconfigure_stores_filtered_metadata_dicts(
    hass: HomeAssistant,
) -> None:
    """Test valid metadata maps are filtered and stored as dictionaries."""

    entry = _add_config_entry(
        hass,
        entry_id="dtu-a",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )

    with (
        patch.object(hass.config_entries, "async_reload", return_value=True),
        patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_TEST_SERIAL_NUMBER
                )
            ),
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                **MOCK_DATA_STEP,
                CONF_DTU_LOCATION: "53",
                CONF_INVERTER_LOCATION_MAP: (
                    f"{INVERTER_A_SERIAL_NUMBER.upper()}=53\n"
                    f"{INVERTER_B_SERIAL_NUMBER}=77"
                ),
                CONF_INVERTER_PHASE_MAP: (
                    f"{INVERTER_A_SERIAL_NUMBER.upper()}=L1\n"
                    f"{INVERTER_B_SERIAL_NUMBER}=2"
                ),
            },
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert entry.data[CONF_DTU_LOCATION] == "53"
    assert entry.data[CONF_INVERTER_LOCATIONS] == {
        INVERTER_A_SERIAL_NUMBER: "53"
    }
    assert entry.data[CONF_INVERTER_PHASES] == {INVERTER_A_SERIAL_NUMBER: "1"}


async def test_reconfigure_rejects_invalid_metadata_without_connecting(
    hass: HomeAssistant,
) -> None:
    """Test invalid metadata returns field errors before DTU discovery."""

    entry = _add_config_entry(
        hass,
        entry_id="dtu-a",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )

    with patch(
        "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
        new=AsyncMock(),
    ) as mock_discovery:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                **MOCK_DATA_STEP,
                CONF_INVERTER_LOCATION_MAP: "1421a01a4ff5",
                CONF_INVERTER_PHASE_MAP: "1421a01a4ff5=4",
            },
        )

    assert result2["type"] == FlowResultType.FORM
    assert result2["errors"] == {
        CONF_INVERTER_LOCATION_MAP: "invalid_location_map",
        CONF_INVERTER_PHASE_MAP: "invalid_phase_map",
    }
    mock_discovery.assert_not_awaited()


async def test_meter_type_override_applies_before_duplicate_filter(
    hass: HomeAssistant,
) -> None:
    """Test meter type override runs before duplicate meter filtering."""

    _add_config_entry_with_meter(hass, meter_type=1)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "custom_components.hoymiles_wifi.async_setup_entry",
            return_value=True,
        ),
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=_real_data_with_meter(DTU_SECOND_TEST_SERIAL_NUMBER),
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**MOCK_DATA_STEP, CONF_METER_TYPE: METER_TYPE_THREE_PHASE},
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_METER_TYPE] == METER_TYPE_THREE_PHASE
    assert result2["data"][CONF_METERS] == []


async def test_form_claims_detected_inverters_from_other_dtu(
    hass: HomeAssistant,
) -> None:
    """Test newly added DTU moves detected inverters from another DTU entry."""
    existing_meter = {"meter_serial_number": METER_SERIAL_NUMBER, "device_type": 3}
    existing_entry = _add_config_entry(
        hass,
        entry_id="dtu-a",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[
            INVERTER_A_SERIAL_NUMBER.upper(),
            INVERTER_KEEP_SERIAL_NUMBER,
        ],
        three_phase_inverters=[THREE_PHASE_INVERTER_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                "port_number": 1,
            },
            {
                "inverter_serial_number": INVERTER_KEEP_SERIAL_NUMBER,
                "port_number": 1,
            },
            {
                "inverter_serial_number": THREE_PHASE_INVERTER_SERIAL_NUMBER,
                "port_number": 1,
            },
        ],
        meters=[existing_meter],
        hybrid_inverters=[
            {
                "inverter_serial_number": HYBRID_INVERTER_SERIAL_NUMBER,
                "model_name": "HYS",
            }
        ],
        inverter_locations={
            INVERTER_A_SERIAL_NUMBER: "Moved roof",
            INVERTER_KEEP_SERIAL_NUMBER: "Kept roof",
        },
        inverter_phases={
            INVERTER_A_SERIAL_NUMBER: "L1",
            INVERTER_KEEP_SERIAL_NUMBER: "L2",
        },
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    discovered_ports = [
        {"inverter_serial_number": INVERTER_A_SERIAL_NUMBER, "port_number": 1},
        {
            "inverter_serial_number": THREE_PHASE_INVERTER_SERIAL_NUMBER.upper(),
            "port_number": 1,
        },
    ]
    discovered_hybrid_inverters = [
        {
            "inverter_serial_number": HYBRID_INVERTER_SERIAL_NUMBER.upper(),
            "model_name": "HYS",
        }
    ]

    with (
        patch("custom_components.hoymiles_wifi.async_setup_entry", return_value=True),
        patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
                    single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
                    three_phase_inverters=[
                        THREE_PHASE_INVERTER_SERIAL_NUMBER.upper()
                    ],
                    ports=discovered_ports,
                    hybrid_inverters=discovered_hybrid_inverters,
                )
            ),
        ),
        patch.object(
            hass.config_entries,
            "async_reload",
            new=AsyncMock(return_value=True),
        ) as mock_reload,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )
    await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_INVERTERS] == [INVERTER_A_SERIAL_NUMBER]
    assert result2["data"][CONF_THREE_PHASE_INVERTERS] == [
        THREE_PHASE_INVERTER_SERIAL_NUMBER.upper()
    ]
    assert result2["data"][CONF_PORTS] == discovered_ports
    assert result2["data"][CONF_HYBRID_INVERTERS] == discovered_hybrid_inverters
    assert result2["data"][CONF_INVERTER_LOCATIONS] == {
        INVERTER_A_SERIAL_NUMBER: "Moved roof"
    }
    assert result2["data"][CONF_INVERTER_PHASES] == {
        INVERTER_A_SERIAL_NUMBER: "L1"
    }

    assert existing_entry.data[CONF_INVERTERS] == [INVERTER_KEEP_SERIAL_NUMBER]
    assert existing_entry.data[CONF_THREE_PHASE_INVERTERS] == []
    assert existing_entry.data[CONF_PORTS] == [
        {
            "inverter_serial_number": INVERTER_KEEP_SERIAL_NUMBER,
            "port_number": 1,
        }
    ]
    assert existing_entry.data[CONF_HYBRID_INVERTERS] == []
    assert existing_entry.data[CONF_METERS] == [existing_meter]
    assert existing_entry.data[CONF_INVERTER_LOCATIONS] == {
        INVERTER_KEEP_SERIAL_NUMBER: "Kept roof"
    }
    assert existing_entry.data[CONF_INVERTER_PHASES] == {
        INVERTER_KEEP_SERIAL_NUMBER: "L2"
    }
    mock_reload.assert_awaited_once_with(existing_entry.entry_id)


async def test_reconfigure_moves_swapped_inverters_between_dtus(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring either side can move inverters between DTUs."""
    entry_a = _add_config_entry(
        hass,
        entry_id="dtu-a",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                "port_number": 1,
            }
        ],
    )
    entry_b = _add_config_entry(
        hass,
        entry_id="dtu-b",
        dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_B_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_B_SERIAL_NUMBER,
                "port_number": 1,
            }
        ],
    )

    with patch.object(
        hass.config_entries,
        "async_reload",
        new=AsyncMock(return_value=True),
    ) as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry_b.entry_id,
            },
        )
        with patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
                    single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
                    ports=[
                        {
                            "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                            "port_number": 1,
                        }
                    ],
                )
            ),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                MOCK_DATA_STEP,
            )

        assert result2["type"] == FlowResultType.ABORT
        assert result2["reason"] == "reconfigure_successful"
        assert entry_a.data[CONF_INVERTERS] == []
        assert entry_a.data[CONF_PORTS] == []
        assert entry_b.data[CONF_INVERTERS] == [
            INVERTER_B_SERIAL_NUMBER,
            INVERTER_A_SERIAL_NUMBER,
        ]

        result3 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry_a.entry_id,
            },
        )
        with patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
                    single_phase_inverters=[INVERTER_B_SERIAL_NUMBER.upper()],
                    ports=[
                        {
                            "inverter_serial_number": INVERTER_B_SERIAL_NUMBER.upper(),
                            "port_number": 1,
                        }
                    ],
                )
            ),
        ):
            result4 = await hass.config_entries.flow.async_configure(
                result3["flow_id"],
                MOCK_DATA_STEP,
            )

    assert result4["type"] == FlowResultType.ABORT
    assert result4["reason"] == "reconfigure_successful"
    assert entry_a.data[CONF_INVERTERS] == [INVERTER_B_SERIAL_NUMBER.upper()]
    assert entry_b.data[CONF_INVERTERS] == [INVERTER_A_SERIAL_NUMBER]
    assert entry_b.data[CONF_PORTS] == [
        {
            "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
            "port_number": 1,
        }
    ]
    assert mock_reload.await_count == 4


async def test_reconfigure_cross_swap_preserves_both_registry_entities(
    hass: HomeAssistant,
) -> None:
    """Test sequential reconfigure swaps two inverters without duplicate entities."""
    entry_x = _add_config_entry(
        hass,
        entry_id="dtu-x",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                "port_number": 1,
            }
        ],
    )
    entry_y = _add_config_entry(
        hass,
        entry_id="dtu-y",
        dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_B_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_B_SERIAL_NUMBER,
                "port_number": 1,
            }
        ],
    )
    device_registry = dr.async_get(hass)
    dtu_x_device = device_registry.async_get_or_create(
        config_entry_id=entry_x.entry_id,
        identifiers={(DOMAIN, DTU_TEST_SERIAL_NUMBER)},
    )
    dtu_y_device = device_registry.async_get_or_create(
        config_entry_id=entry_y.entry_id,
        identifiers={(DOMAIN, DTU_SECOND_TEST_SERIAL_NUMBER)},
    )
    device_a = device_registry.async_get_or_create(
        config_entry_id=entry_x.entry_id,
        identifiers={(DOMAIN, INVERTER_A_SERIAL_NUMBER)},
    )
    device_b = device_registry.async_get_or_create(
        config_entry_id=entry_y.entry_id,
        identifiers={(DOMAIN, INVERTER_B_SERIAL_NUMBER)},
    )
    device_registry.async_update_device(device_a.id, via_device_id=dtu_x_device.id)
    device_registry.async_update_device(device_b.id, via_device_id=dtu_y_device.id)
    registry = er.async_get(hass)
    entity_a = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"hoymiles_{entry_x.entry_id}_{INVERTER_A_SERIAL_NUMBER}_ac_active_power",
        suggested_object_id=f"inverter_{INVERTER_A_SERIAL_NUMBER}_ac_power",
        config_entry=entry_x,
    )
    entity_b = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"hoymiles_{entry_y.entry_id}_{INVERTER_B_SERIAL_NUMBER}_ac_active_power",
        suggested_object_id=f"inverter_{INVERTER_B_SERIAL_NUMBER}_ac_power",
        config_entry=entry_y,
    )
    button_specs = (
        ("turn_off_inverter", "turn_off"),
        ("turn_on_inverter", "turn_on"),
        ("reboot_inverter", "restart"),
    )
    button_entities = []
    for serial_number, config_entry in (
        (INVERTER_A_SERIAL_NUMBER, entry_x),
        (INVERTER_B_SERIAL_NUMBER, entry_y),
    ):
        for button_key, entity_suffix in button_specs:
            button_entities.append(
                registry.async_get_or_create(
                    "button",
                    DOMAIN,
                    f"hoymiles_{config_entry.entry_id}_{button_key}_{serial_number}",
                    suggested_object_id=(
                        f"inverter_{serial_number}_{entity_suffix}"
                    ),
                    config_entry=config_entry,
                )
            )
    original_entity_ids = {
        entity_a.entity_id,
        entity_b.entity_id,
        *(entity.entity_id for entity in button_entities),
    }

    with patch.object(
        hass.config_entries,
        "async_reload",
        new=AsyncMock(return_value=True),
    ) as mock_reload:
        flow_y = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry_y.entry_id,
            },
        )
        with patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
                    single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
                    ports=[
                        {
                            "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                            "port_number": 1,
                        }
                    ],
                )
            ),
        ):
            result_y = await hass.config_entries.flow.async_configure(
                flow_y["flow_id"], MOCK_DATA_STEP
            )

        flow_x = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry_x.entry_id,
            },
        )
        with patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
                    single_phase_inverters=[INVERTER_B_SERIAL_NUMBER],
                    ports=[
                        {
                            "inverter_serial_number": INVERTER_B_SERIAL_NUMBER,
                            "port_number": 1,
                        }
                    ],
                )
            ),
        ):
            result_x = await hass.config_entries.flow.async_configure(
                flow_x["flow_id"], MOCK_DATA_STEP
            )

    assert result_y["reason"] == "reconfigure_successful"
    assert result_x["reason"] == "reconfigure_successful"
    assert entry_x.data[CONF_INVERTERS] == [INVERTER_B_SERIAL_NUMBER]
    assert entry_y.data[CONF_INVERTERS] == [INVERTER_A_SERIAL_NUMBER]
    assert mock_reload.await_args_list == [
        call(entry_x.entry_id),
        call(entry_y.entry_id),
        call(entry_y.entry_id),
        call(entry_x.entry_id),
    ]

    inverter_entities = {
        entity_entry.entity_id: entity_entry
        for entity_entry in registry.entities.values()
        if entity_entry.platform == DOMAIN
        and (
            INVERTER_A_SERIAL_NUMBER in entity_entry.unique_id
            or INVERTER_B_SERIAL_NUMBER in entity_entry.unique_id
        )
    }
    assert set(inverter_entities) == original_entity_ids
    assert registry.async_get(entity_a.entity_id).config_entry_id == entry_y.entry_id
    assert registry.async_get(entity_b.entity_id).config_entry_id == entry_x.entry_id
    assert registry.async_get(entity_a.entity_id).unique_id == (
        f"hoymiles_{entry_y.entry_id}_{INVERTER_A_SERIAL_NUMBER}_ac_active_power"
    )
    assert registry.async_get(entity_b.entity_id).unique_id == (
        f"hoymiles_{entry_x.entry_id}_{INVERTER_B_SERIAL_NUMBER}_ac_active_power"
    )
    assert device_owner_ids(device_registry.async_get(device_a.id)) == {entry_y.entry_id}
    assert device_owner_ids(device_registry.async_get(device_b.id)) == {entry_x.entry_id}
    assert device_registry.async_get(device_a.id).via_device_id == dtu_y_device.id
    assert device_registry.async_get(device_b.id).via_device_id == dtu_x_device.id
    for button_entity in button_entities:
        serial_number = (
            INVERTER_A_SERIAL_NUMBER
            if INVERTER_A_SERIAL_NUMBER in button_entity.entity_id
            else INVERTER_B_SERIAL_NUMBER
        )
        target_entry = entry_y if serial_number == INVERTER_A_SERIAL_NUMBER else entry_x
        current_entry = registry.async_get(button_entity.entity_id)
        assert current_entry.config_entry_id == target_entry.entry_id
        assert current_entry.unique_id.startswith(f"hoymiles_{target_entry.entry_id}_")
        assert current_entry.unique_id.endswith(serial_number)
    assert not any(entity_id.endswith("_2") for entity_id in inverter_entities)


async def test_reconfigure_move_reactivates_transferred_entities(
    hass: HomeAssistant,
) -> None:
    """Test a moved inverter is provided by the destination after reconfigure."""
    old_entry = _add_config_entry(
        hass,
        entry_id="old-dtu",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                "port_number": port_number,
            }
            for port_number in range(1, 5)
        ],
    )
    target_entry = _add_config_entry(
        hass,
        entry_id="target-dtu",
        dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_B_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_B_SERIAL_NUMBER,
                "port_number": port_number,
            }
            for port_number in range(1, 5)
        ],
    )
    real_data = RealDataNew_pb2.RealDataNewReqDTO()
    for serial in (INVERTER_A_SERIAL_NUMBER, INVERTER_B_SERIAL_NUMBER):
        inverter = real_data.sgs_data.add(serial_number=int(serial, 16))
        inverter.active_power = 1000
        inverter.link_status = 1

    with (
        patch(
            "custom_components.hoymiles_wifi._async_register_frontend",
            new=AsyncMock(),
        ),
        patch(
            "custom_components.hoymiles_wifi.HoymilesRealDataUpdateCoordinator.schedule_startup_refresh"
        ),
        patch(
            "custom_components.hoymiles_wifi.coordinator._async_get_complete_real_data_new",
            new=AsyncMock(return_value=real_data),
        ),
        patch(
            "custom_components.hoymiles_wifi.HoymilesConfigUpdateCoordinator.async_refresh",
            new=AsyncMock(),
        ),
        patch(
            "custom_components.hoymiles_wifi.HoymilesAppInfoUpdateCoordinator.async_refresh",
            new=AsyncMock(),
        ),
        patch(
            "custom_components.hoymiles_wifi.sensor.HoymilesEnergySensorEntity.schedule_midnight_reset"
        ),
    ):
        assert await hass.config_entries.async_setup(old_entry.entry_id)
        if target_entry.state is config_entries.ConfigEntryState.NOT_LOADED:
            assert await hass.config_entries.async_setup(target_entry.entry_id)
        await hass.data[DOMAIN][old_entry.entry_id][HASS_DATA_COORDINATOR].async_refresh()
        await hass.async_block_till_done()

        moved_entity_id = f"sensor.inverter_{INVERTER_A_SERIAL_NUMBER}_ac_power"
        moved_state = hass.states.get(moved_entity_id)
        assert moved_state is not None
        assert moved_state.state != STATE_UNAVAILABLE
        device_registry = dr.async_get(hass)
        original_device = get_device(
            device_registry, (DOMAIN, INVERTER_A_SERIAL_NUMBER), old_entry.entry_id
        )
        old_dtu_device = get_device(
            device_registry, (DOMAIN, DTU_TEST_SERIAL_NUMBER), old_entry.entry_id
        )
        assert original_device.via_device_id == old_dtu_device.id

        flow = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": target_entry.entry_id,
            },
        )
        with (
            patch(
                "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
                new=AsyncMock(
                    return_value=_discovered_config_data(
                        dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
                        single_phase_inverters=[
                            INVERTER_B_SERIAL_NUMBER,
                            INVERTER_A_SERIAL_NUMBER,
                        ],
                        ports=[
                            {
                                "inverter_serial_number": serial_number,
                                "port_number": port_number,
                            }
                            for serial_number in (
                                INVERTER_B_SERIAL_NUMBER,
                                INVERTER_A_SERIAL_NUMBER,
                            )
                            for port_number in range(1, 5)
                        ],
                    )
                ),
            ),
            patch.object(
                hass.config_entries,
                "async_unload",
                wraps=hass.config_entries.async_unload,
            ) as mock_unload,
        ):
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], MOCK_DATA_STEP
            )
        await hass.data[DOMAIN][target_entry.entry_id][HASS_DATA_COORDINATOR].async_refresh()
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert mock_unload.await_args_list[0] == call(target_entry.entry_id)
    moved_state = hass.states.get(moved_entity_id)
    assert moved_state is not None
    assert moved_state.state != STATE_UNAVAILABLE
    registry_entry = er.async_get(hass).async_get(moved_entity_id)
    assert registry_entry.config_entry_id == target_entry.entry_id
    assert registry_entry.unique_id == (
        f"hoymiles_{target_entry.entry_id}_{INVERTER_A_SERIAL_NUMBER}_"
        "sgs_data.active_power"
    )
    moved_registry_entries = [
        entity_entry
        for entity_entry in er.async_get(hass).entities.values()
        if INVERTER_A_SERIAL_NUMBER in entity_entry.unique_id
    ]
    assert moved_registry_entries
    assert all(
        entity_entry.config_entry_id == target_entry.entry_id
        for entity_entry in moved_registry_entries
    )
    for entity_entry in moved_registry_entries:
        if entity_entry.disabled_by is not None:
            continue
        state = hass.states.get(entity_entry.entity_id)
        assert state is not None
        assert state.state != STATE_UNAVAILABLE
    assert not any(
        entity_entry.entity_id.endswith("_2")
        for entity_entry in moved_registry_entries
    )

    moved_device = get_device(
        device_registry, (DOMAIN, INVERTER_A_SERIAL_NUMBER), target_entry.entry_id
    )
    target_dtu_device = get_device(
        device_registry, (DOMAIN, DTU_SECOND_TEST_SERIAL_NUMBER), target_entry.entry_id
    )
    assert device_owner_ids(moved_device) == {target_entry.entry_id}
    assert moved_device.id == original_device.id
    assert moved_device.via_device_id == target_dtu_device.id
    assert {"sensor", "button"} <= {
        entry.domain
        for entry in moved_registry_entries
        if entry.device_id == moved_device.id
    }


async def test_reconfigure_does_not_move_when_previous_owner_reload_fails(
    hass: HomeAssistant,
) -> None:
    """Test old DTU keeps its inverter if removing its entities fails."""
    entry_a = _add_config_entry(
        hass,
        entry_id="dtu-a",
        dtu_serial_number=DTU_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
        ports=[
            {
                "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                "port_number": 1,
            }
        ],
    )
    entry_b = _add_config_entry(
        hass,
        entry_id="dtu-b",
        dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
        single_phase_inverters=[INVERTER_B_SERIAL_NUMBER],
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry_b.entry_id,
        },
    )
    with (
        patch(
            "custom_components.hoymiles_wifi.config_flow.async_get_config_entry_data_for_host",
            new=AsyncMock(
                return_value=_discovered_config_data(
                    dtu_serial_number=DTU_SECOND_TEST_SERIAL_NUMBER,
                    single_phase_inverters=[INVERTER_A_SERIAL_NUMBER],
                    ports=[
                        {
                            "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
                            "port_number": 1,
                        }
                    ],
                )
            ),
        ),
        patch.object(
            hass.config_entries,
            "async_reload",
            new=AsyncMock(return_value=False),
        ) as mock_reload,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )

    assert result2["type"] == FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}
    assert entry_a.data[CONF_INVERTERS] == [INVERTER_A_SERIAL_NUMBER]
    assert entry_a.data[CONF_PORTS] == [
        {
            "inverter_serial_number": INVERTER_A_SERIAL_NUMBER,
            "port_number": 1,
        }
    ]
    assert mock_reload.await_count == 1
    mock_reload.assert_awaited_once_with(entry_a.entry_id)


@pytest.mark.parametrize(
    ("raise_error", "text_error"),
    [
        (CannotConnect("Test hoymiles exception"), "cannot_connect"),
    ],
)
async def test_flow_user_init_data_error_and_recover(
    hass: HomeAssistant, raise_error, text_error
) -> None:
    """Test exceptions and recovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {}

    with patch(
        "custom_components.hoymiles_wifi.util.DTU.async_get_real_data_new",
        side_effect=raise_error,
    ) as mock_async_get_config_entry_data_for_host:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )
        await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.FORM
    assert result2["errors"] == {"base": text_error}

    assert len(mock_async_get_config_entry_data_for_host.mock_calls) == 1

    # Recover
    with (
        patch(
            "custom_components.hoymiles_wifi.async_setup_entry",
            return_value=True,
        ) as mock_setup_entry,
        patch(
            "hoymiles_wifi.dtu.DTU.async_get_real_data_new",
            return_value=MOCK_DATA_REAL_DATA_NEW,
        ) as mock_async_get_real_data_new,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            MOCK_DATA_STEP,
        )

    await hass.async_block_till_done()

    assert result3["type"] == FlowResultType.CREATE_ENTRY
    assert result3["title"] == MOCK_DATA_STEP[CONF_HOST]
    assert result3["data"] == MOCK_DATA_RESULT
    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_async_get_real_data_new.mock_calls) == 1
