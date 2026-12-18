"""Support for Pentair sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfMass,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PentairConfigEntry
from .clw1 import (
    CURRENT_FIELD,
    DEVICE_TYPE as INTELLIVIBE,
    TEMPERATURE_FIELD,
    ZONES,
    reported_unit,
    sensor_number,
)
from .const import DOMAIN, SECRET_FIELDS
from .entity import PentairEntity
from .helpers import convert_timestamp, get_field_value

_LOGGER = logging.getLogger(__name__)

# Not imported from the recorder, which may not be loaded
RECORDER_DOMAIN = "recorder"

UNIT_MAP = {"kg": UnitOfMass.KILOGRAMS}


@dataclass(frozen=True, kw_only=True)
class PentairSensorEntityDescription(SensorEntityDescription):
    """Pentair sensor entity description."""

    value_fn: Callable[[dict], Any]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: PentairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Pentair sensors using config entry."""
    coordinator = config_entry.runtime_data
    await _async_remove_secret_entities(hass, config_entry)

    entities: list[PentairSensorEntity] = []
    for device_coordinator in coordinator.device_coordinators:
        if data := device_coordinator.get_device_data():
            entities.append(
                PentairSensorEntity(
                    coordinator=device_coordinator,
                    config_entry=config_entry,
                    description=PentairSensorEntityDescription(
                        key="last_report",
                        device_class=SensorDeviceClass.TIMESTAMP,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        translation_key="last_report",
                        value_fn=lambda data: (
                            convert_timestamp(ts)
                            if (ts := data.get("delivered"))
                            else None
                        ),
                    ),
                    device_id=data["deviceId"],
                )
            )
            if data.get("deviceType") == INTELLIVIBE:
                # Zone fields are lights. Skip the generic field dump so
                # reserved rsv* values (including location) are not recorded
                # as sensors. Current and temperature are added explicitly.
                entities.extend(
                    PentairSensorEntity(
                        coordinator=device_coordinator,
                        config_entry=config_entry,
                        description=description,
                        device_id=data["deviceId"],
                    )
                    for description in _intellivibe_sensors()
                )
                continue
            for field, field_data in data.get("fields", {}).items():
                if field in SECRET_FIELDS:
                    continue
                if not isinstance(field_data, dict):
                    continue
                unit = UNIT_MAP.get(field_data.get("unit"))
                entity_description = PentairSensorEntityDescription(
                    key=field,
                    name=(field_data.get("name") or field).strip().capitalize(),
                    entity_category=(
                        None
                        if field_data.get("category") == "data"
                        else EntityCategory.DIAGNOSTIC
                    ),
                    native_unit_of_measurement=unit,
                    state_class=SensorStateClass.MEASUREMENT if unit else None,
                    translation_key=field,
                    value_fn=lambda data, field=field: get_field_value(field, data),
                )
                entities.append(
                    PentairSensorEntity(
                        coordinator=device_coordinator,
                        config_entry=config_entry,
                        description=entity_description,
                        device_id=data["deviceId"],
                    )
                )

    if not entities:
        return

    async_add_entities(entities)


def _intellivibe_sensors() -> tuple[PentairSensorEntityDescription, ...]:
    """Current draw and controller temperature for an IntelliVibe."""
    return (
        PentairSensorEntityDescription(
            key=CURRENT_FIELD,
            device_class=SensorDeviceClass.CURRENT,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="current_draw",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda data: sensor_number(data, CURRENT_FIELD),
        ),
        PentairSensorEntityDescription(
            key=TEMPERATURE_FIELD,
            device_class=SensorDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="controller_temperature",
            value_fn=lambda data: sensor_number(data, TEMPERATURE_FIELD),
        ),
    )


# Sensors an IntelliVibe still has: the last report and the two CLW1 sensors,
# whose keys are the same fields earlier versions exposed as generic sensors.
_INTELLIVIBE_KEPT_SENSORS = {"last_report", CURRENT_FIELD, TEMPERATURE_FIELD}


def _intellivibe_device_ids(
    hass: HomeAssistant, config_entry: PentairConfigEntry
) -> set[str]:
    """Return the IntelliVibe device ids known from data or earlier setups.

    A device that isn't listed this time is recognized by the zone lights an
    earlier setup of this version registered for it. Only IntelliVibe devices
    get zone lights.
    """
    device_ids = {
        device_coordinator.device_id
        for device_coordinator in config_entry.runtime_data.device_coordinators
        if (data := device_coordinator.get_device_data())
        and data.get("deviceType") == INTELLIVIBE
    }
    entity_registry = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(
        entity_registry, config_entry.entry_id
    ):
        device_id, _, key = entry.unique_id.rpartition("-")
        if (
            entry.domain == "light"
            and entry.platform == DOMAIN
            and key in {f"zone_{zone}" for zone in ZONES}
        ):
            device_ids.add(device_id)
    return device_ids


def _is_removed_sensor(entry: er.RegistryEntry, intellivibe_ids: set[str]) -> bool:
    """Return True for a sensor earlier versions created that is obsolete."""
    if entry.domain != SENSOR_DOMAIN or entry.platform != DOMAIN:
        return False
    device_id, _, key = entry.unique_id.rpartition("-")
    if key in SECRET_FIELDS:
        return True
    # Earlier versions made a sensor for every IntelliVibe field, including
    # the reserved rsv* fields that hold the controller's location. The zones
    # are lights now, so those generic field sensors are removed.
    return device_id in intellivibe_ids and key not in _INTELLIVIBE_KEPT_SENSORS


async def _async_remove_secret_entities(
    hass: HomeAssistant, config_entry: PentairConfigEntry
) -> None:
    """Remove sensors created by earlier versions that are no longer used.

    This covers secret fields on any device and the generic field sensors of
    IntelliVibe devices. Checked against the registry rather than the device
    payload, so they are removed even if a device no longer reports the field.
    Their recorded history is purged too, as removing an entity doesn't remove
    its states.
    """
    entity_registry = er.async_get(hass)
    intellivibe_ids = _intellivibe_device_ids(hass, config_entry)
    removed = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if _is_removed_sensor(entry, intellivibe_ids)
    ]
    for entity_id in removed:
        entity_registry.async_remove(entity_id)

    if not removed:
        return
    if hass.services.has_service(RECORDER_DOMAIN, "purge_entities"):
        _LOGGER.info("Purging recorded history of removed sensors: %s", removed)
        try:
            # Blocking only waits for the recorder to queue the purge
            await hass.services.async_call(
                RECORDER_DOMAIN,
                "purge_entities",
                {ATTR_ENTITY_ID: removed},
                blocking=True,
            )
        except Exception:  # pylint: disable=broad-except
            _LOGGER.warning(
                "Couldn't purge the recorded history of removed sensors that "
                "exposed a security key or password. Purge them with the "
                "recorder.purge_entities action: %s",
                ", ".join(removed),
                exc_info=True,
            )
    else:
        # The registry entries are gone, so a later setup can't retry this
        _LOGGER.warning(
            "Removed sensors that exposed a security key or password, but the "
            "recorder isn't available to purge their history. If they were "
            "recorded, purge them with the recorder.purge_entities action: %s",
            ", ".join(removed),
        )


class PentairSensorEntity(PentairEntity, SensorEntity):
    """Pentair sensor entity."""

    entity_description: PentairSensorEntityDescription

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the sensor, fixing the unit of the IntelliVibe sensors."""
        super().__init__(*args, **kwargs)
        key = self.entity_description.key
        default = self.entity_description.native_unit_of_measurement
        if key in (CURRENT_FIELD, TEMPERATURE_FIELD) and isinstance(default, str):
            # Work the unit out once, so a unit that is missing or different on
            # a later poll doesn't change it and upset long-term statistics.
            device = self.get_device()
            self._attr_native_unit_of_measurement = (
                reported_unit(device, key, default)
                if isinstance(device, dict)
                else default
            )

    @property
    def native_value(self) -> str | int | datetime | None:
        """Return the value reported by the sensor."""
        if isinstance(device_data := self.get_device(), dict):
            return self.entity_description.value_fn(device_data)
        return None
