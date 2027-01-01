"""Reporting thresholds on live Hoymiles measurements."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from hoymiles_wifi.protobuf import RealDataNew_pb2

from custom_components.hoymiles_wifi.const import CONF_DTU_SERIAL_NUMBER
from custom_components.hoymiles_wifi.sensor import (
    APP_INFO_SENSORS,
    HOYMILES_SENSORS,
    HoymilesDataSensorEntity,
)

SERIAL = "1421a01a4a58"


def _sensor(group, field, initial, *, grid_voltage=2300, panel_parent="sgs_data"):
    """Use the real description and wire units, including the parent telemetry."""
    data = RealDataNew_pb2.RealDataNewReqDTO()
    parent = panel_parent if group == "pv_data" else group
    inverter = getattr(data, parent).add(serial_number=int(SERIAL, 16), temperature=440)
    if parent == "sgs_data":
        inverter.voltage = grid_voltage
    else:
        inverter.voltage_phase_A = grid_voltage
    row = inverter
    port = None
    if group == "pv_data":
        port = 1
        row = data.pv_data.add(
            serial_number=int(SERIAL, 16), port_number=port, voltage=410, current=123
        )
    setattr(row, field, initial)
    description = next(
        d for d in HOYMILES_SENSORS
        if d.key.startswith(group + "[") and d.key.endswith("]." + field)
    )
    coordinator = SimpleNamespace(
        data=data, last_update_success=True, real_data_poll_successful=True
    )
    entity = HoymilesDataSensorEntity(
        SimpleNamespace(entry_id="test", data={CONF_DTU_SERIAL_NUMBER: "4121a01953c8"}),
        replace(description, key=f"{group}[0].{field}", serial_number=SERIAL, port_number=port),
        coordinator,
    )

    def report(raw):
        setattr(getattr(coordinator.data, group)[0], field, raw)
        entity.update_state_value()
        return entity.native_value

    return entity, report


@pytest.mark.parametrize(
    ("field", "initial", "step", "scale"),
    [("voltage", 432, 10, 0.1), ("current", 112, 25, 0.01), ("power", 1001, 100, 0.1)],
)
def test_panel_threshold_accumulates_and_accepts_exact_steps(field, initial, step, scale):
    entity, report = _sensor("pv_data", field, initial)
    assert entity.native_value == pytest.approx(initial * scale)
    assert report(initial + 1) == pytest.approx(initial * scale)
    assert report(initial + step - 1) == pytest.approx(initial * scale)
    assert report(initial + step) == pytest.approx((initial + step) * scale)
    assert report(initial + 1) == pytest.approx((initial + step) * scale)
    assert report(initial) == pytest.approx(initial * scale)


@pytest.mark.parametrize(
    ("parent", "ac_field"),
    [("sgs_data", "voltage"), ("tgs_data", "voltage_line_AB")],
)
def test_panel_voltage_adapts_to_its_own_grid_and_refreshes_on_recovery(parent, ac_field):
    entity, report = _sensor(
        "pv_data", "voltage", 450, grid_voltage=99, panel_parent=parent
    )
    inverter = getattr(entity.coordinator.data, parent)[0]
    assert entity.native_value == 45
    assert report(460) == 45
    assert report(499) == 45
    assert report(500) == 50
    assert report(451) == 50
    assert report(450) == 45

    setattr(inverter, ac_field, 100)
    assert report(452) == pytest.approx(45.2)
    assert report(461) == pytest.approx(45.2)
    assert report(462) == pytest.approx(46.2)
    setattr(inverter, ac_field, 0)
    assert report(480) == pytest.approx(46.2)
    setattr(inverter, ac_field, 2300)
    assert report(480) == 48


def test_panel_voltage_distinguishes_missing_telemetry_from_low_grid_voltage():
    entity, report = _sensor("pv_data", "voltage", 450, grid_voltage=6)
    data = entity.coordinator.data
    inverter = data.sgs_data[0]
    inverter.Clear()
    inverter.serial_number = int(SERIAL, 16)
    inverter.modulation_index_signal = -80
    assert report(455) is None
    inverter.temperature = 420
    assert report(457) == pytest.approx(45.7)
    assert report(475) == pytest.approx(45.7)


def test_panel_voltage_grid_check_matches_serial_after_reordering():
    entity, report = _sensor("pv_data", "voltage", 440)
    data = RealDataNew_pb2.RealDataNewReqDTO()
    data.sgs_data.add(serial_number=int(SERIAL, 16) + 1, voltage=2300)
    data.sgs_data.add(serial_number=int(SERIAL, 16), voltage=7)
    data.pv_data.add().CopyFrom(entity.coordinator.data.pv_data[0])
    entity.coordinator.data = data
    assert report(465) == 44
    data.sgs_data[1].voltage = 2300
    assert report(466) == pytest.approx(46.6)


@pytest.mark.parametrize(
    ("field", "start", "changed", "expected"),
    [("power", 110, 210, 21), ("current", 100, 125, 1.25)],
)
def test_no_grid_keeps_panel_current_and_power_thresholds(field, start, changed, expected):
    _, report = _sensor("pv_data", field, start, grid_voltage=6)
    assert report(changed) == expected


def test_panel_power_crosses_map_boundary_in_both_directions():
    """The map treats exactly 10 W as on, even for a 0.1 W change."""
    _, report = _sensor("pv_data", "power", 99)
    assert report(100) == 10
    assert report(101) == 10
    assert report(99) == pytest.approx(9.9)
    assert report(98) == pytest.approx(9.9)


def test_panel_power_drops_below_map_boundary_at_sunset():
    """Replay the fall from 11.1 W without keeping the panel lit until 0.5 W."""
    _, report = _sensor("pv_data", "power", 111)
    for raw in (91, 62, 44, 28, 12, 5):
        assert report(raw) == pytest.approx(9.1)


@pytest.mark.parametrize("group", ["sgs_data", "tgs_data"])
def test_frequency_threshold_and_excursions(group):
    """Hold small changes, but report entering and leaving either excursion."""
    entity, report = _sensor(group, "frequency", 5001)
    assert entity.native_value == pytest.approx(50.01)
    assert report(5010) == pytest.approx(50.01)
    assert report(5011) == pytest.approx(50.11)
    assert report(5001) == pytest.approx(50.01)
    for raw in (4950, 4949, 4950, 5050, 5051, 5050):
        assert report(raw) == pytest.approx(raw / 100)


@pytest.mark.parametrize(
    ("group", "voltage_field"),
    [
        ("sgs_data", "voltage"),
        ("tgs_data", "voltage_phase_C"),
        ("tgs_data", "voltage_line_BC"),
    ],
)
def test_frequency_requires_grid_and_recovers_at_ten_volts(group, voltage_field):
    """Use this inverter's raw grid reading even if its voltage sensor holds a zero."""
    entity, report = _sensor(group, "frequency", 4004, grid_voltage=6)
    inverter = getattr(entity.coordinator.data, group)[0]
    assert entity.native_value is None
    assert report(5000) is None
    setattr(inverter, voltage_field, 100)
    assert report(5000) == 50
    setattr(inverter, voltage_field, 99)
    assert report(5001) is None
    setattr(inverter, voltage_field, 0)
    assert report(0) is None
    assert not entity.assumed_state
    setattr(inverter, voltage_field, 2300)
    assert report(5002) == pytest.approx(50.02)
    assert report(5003) == pytest.approx(50.02)


@pytest.mark.parametrize("group", ["sgs_data", "tgs_data"])
def test_temperature_threshold_and_map_boundaries(group):
    entity, report = _sensor(group, "temperature", 670)
    assert entity.native_value == 67
    assert report(689) == 67
    assert report(690) == 69
    for boundary in (700, 800):
        assert report(boundary) == boundary / 10
        assert report(boundary - 1) == pytest.approx((boundary - 1) / 10)
        assert report(boundary + 1) == pytest.approx((boundary + 1) / 10)
    assert report(781) == pytest.approx(78.1)


@pytest.mark.parametrize("group", ["sgs_data", "tgs_data"])
def test_signal_threshold_map_boundaries_and_signal_loss(group):
    entity, report = _sensor(group, "modulation_index_signal", -85)
    assert entity.native_value == -85
    assert [report(v) for v in (-86, -87, -88, -86, -85)] == [-85, -85, -88, -88, -85]
    for value in (-76, -75, -76, -98, -99, -98):
        assert report(value) == value
    assert report(0) is None
    assert report(-97) == -97


def test_small_power_changes_preserve_zero_confirmation_and_recovery():
    entity, report = _sensor("pv_data", "power", 50)
    assert report(0) == 5
    assert entity.assumed_state
    assert report(45) == 4.5
    assert not entity.assumed_state
    assert report(0) == 4.5
    entity.coordinator.real_data_poll_successful = False
    assert report(0) == 4.5
    entity.coordinator.real_data_poll_successful = True
    assert report(0) == 0
    assert not entity.assumed_state
    assert report(10) == 1


def test_unchanged_value_still_reports_and_recovery_uses_latest_sample():
    entity, report = _sensor("pv_data", "power", 500)
    entity.async_write_ha_state = Mock()
    entity.coordinator.data.pv_data[0].power = 505
    entity._handle_coordinator_update()
    entity.async_write_ha_state.assert_called_once_with()
    assert entity.native_value == 50
    entity.coordinator.last_update_success = False
    entity._handle_coordinator_update()
    entity.coordinator.last_update_success = True
    assert report(510) == 51
    snapshot = entity.coordinator.data
    entity.coordinator.data = None
    entity.update_state_value()
    assert entity.native_value is None
    entity.coordinator.data = snapshot
    assert report(520) == 52


def test_thresholds_are_limited_to_selected_real_data_sensors():
    assert {d.key for d in (*HOYMILES_SENSORS, *APP_INFO_SENSORS) if d.minimum_change} == {
        f"pv_data[<pv_count>].{field}" for field in ("voltage", "current", "power")
    } | {
        f"{group}[<inverter_count>].{field}"
        for group in ("sgs_data", "tgs_data")
        for field in ("temperature", "modulation_index_signal", "frequency")
    }
