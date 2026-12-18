"""IntelliVibe sensor tests, including the upgrade cleanup."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from tests.conftest import (
    INTELLIVIBE_ID,
    PUMP_ID,
    FakePentair,
    intellivibe_device,
    pump_device,
    setup_integration,
)


def _unique_ids(hass: HomeAssistant, entry_id: str, domain: str = "sensor") -> set[str]:
    return {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(er.async_get(hass), entry_id)
        if entry.domain == domain
    }


def _native_unit(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the sensor's native unit, before any unit-system conversion."""
    return hass.data["sensor"].get_entity(entity_id).native_unit_of_measurement


def _entity_id(hass: HomeAssistant, unique_id: str, domain: str = "sensor") -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        domain, "pentair_cloud", unique_id
    )
    assert entity_id is not None
    return entity_id


async def test_intellivibe_sensors(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    entry = await setup_integration(
        hass, FakePentair([intellivibe_device(), pump_device()])
    )

    assert _unique_ids(hass, entry.entry_id) == {
        f"{INTELLIVIBE_ID}-last_report",
        f"{INTELLIVIBE_ID}-scs1",
        f"{INTELLIVIBE_ID}-sts1",
        f"{PUMP_ID}-last_report",
        f"{PUMP_ID}-s19",
    }
    current = hass.states.get(_entity_id(hass, f"{INTELLIVIBE_ID}-scs1"))
    assert current.state == "250"
    assert _native_unit(hass, current.entity_id) == "mA"
    temperature = hass.states.get(_entity_id(hass, f"{INTELLIVIBE_ID}-sts1"))
    assert _native_unit(hass, temperature.entity_id) == "°C"


async def test_upgrade_removes_old_intellivibe_field_sensors(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Generic field sensors from earlier versions are removed and purged."""
    old_fields = ["rsv11", "rsv12", "l1d8", "l2d2", "scs1", "sts1", "last_report"]
    registry_entries: list[dict[str, Any]] = [
        {
            "domain": "sensor",
            "unique_id": f"{INTELLIVIBE_ID}-{field}",
            "object_id": f"old_{field}",
        }
        for field in old_fields
    ]
    registry_entries += [
        {"domain": "sensor", "unique_id": f"{PUMP_ID}-s19", "object_id": "pump_s19"},
        {"domain": "sensor", "unique_id": f"{PUMP_ID}-s11", "object_id": "pump_s11"},
    ]
    purged: list[str] = []

    async def purge(call: Any) -> None:
        purged.extend(call.data["entity_id"])

    hass.services.async_register("recorder", "purge_entities", purge)

    entry = await setup_integration(
        hass,
        FakePentair([intellivibe_device(), pump_device()]),
        *registry_entries,
    )
    await hass.async_block_till_done()

    remaining = _unique_ids(hass, entry.entry_id)
    assert remaining == {
        f"{INTELLIVIBE_ID}-last_report",
        f"{INTELLIVIBE_ID}-scs1",
        f"{INTELLIVIBE_ID}-sts1",
        f"{PUMP_ID}-last_report",
        f"{PUMP_ID}-s19",
    }
    # The kept sensors keep their registry entries.
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id(
            "sensor", "pentair_cloud", f"{INTELLIVIBE_ID}-scs1"
        )
        == "sensor.old_scs1"
    )
    assert set(purged) == {
        f"sensor.old_{field}" for field in ("rsv11", "rsv12", "l1d8", "l2d2")
    } | {"sensor.pump_s11"}


async def test_sensor_unit_is_fixed_after_setup(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """A missing or different unit on a later poll doesn't change the unit."""
    device = intellivibe_device(
        sts1={"value": "70", "unit": "Fahrenheit"},
    )
    client = FakePentair([device])
    entry = await setup_integration(hass, client)
    temperature_id = _entity_id(hass, f"{INTELLIVIBE_ID}-sts1")
    current_id = _entity_id(hass, f"{INTELLIVIBE_ID}-scs1")
    assert _native_unit(hass, temperature_id) == "°F"

    coordinator = next(
        dc
        for dc in entry.runtime_data.device_coordinators
        if dc.device_id == INTELLIVIBE_ID
    )
    later = intellivibe_device(
        sts1={"value": "21", "unit": "Celsius"},
        scs1={"value": "200"},
    )
    coordinator.async_set_updated_data({"data": later})
    await hass.async_block_till_done()

    assert _native_unit(hass, temperature_id) == "°F"
    assert _native_unit(hass, current_id) == "mA"


async def test_upgrade_cleanup_uses_zone_lights_when_device_is_missing(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Old IntelliVibe sensors are removed even if the device isn't listed."""
    registry_entries: list[dict[str, Any]] = [
        {
            "domain": "sensor",
            "unique_id": f"{INTELLIVIBE_ID}-{field}",
            "object_id": f"old_{field}",
        }
        for field in ("rsv11", "l1d8", "scs1")
    ]
    registry_entries.append(
        {
            "domain": "light",
            "unique_id": f"{INTELLIVIBE_ID}-zone_1",
            "object_id": "old_zone_1",
        }
    )
    purged: list[str] = []

    async def purge(call: Any) -> None:
        purged.extend(call.data["entity_id"])

    hass.services.async_register("recorder", "purge_entities", purge)

    entry = await setup_integration(
        hass, FakePentair([pump_device()]), *registry_entries
    )
    await hass.async_block_till_done()

    remaining = _unique_ids(hass, entry.entry_id)
    assert f"{INTELLIVIBE_ID}-rsv11" not in remaining
    assert f"{INTELLIVIBE_ID}-l1d8" not in remaining
    assert f"{INTELLIVIBE_ID}-scs1" in remaining
    assert set(purged) == {"sensor.old_rsv11", "sensor.old_l1d8"}
