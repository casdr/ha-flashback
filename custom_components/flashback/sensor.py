"""Sensors with what the camera tells about itself and the last fetch."""

# pylint: disable=unexpected-keyword-arg

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothScanningMode,
    async_register_callback,
    async_track_unavailable,
)
from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CONF_ADDRESS, PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback

from .entity import FlashbackEntity
from .sync import STATUSES, FlashbackConfigEntry, PhotoSync

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


@dataclass(frozen=True, kw_only=True)
class FlashbackSensorDescription(SensorEntityDescription):
    """A sensor and where its value comes from."""

    value: Callable[[PhotoSync], str | int | datetime | None]


SENSORS = (
    FlashbackSensorDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUSES,
        value=lambda sync: sync.status,
    ),
    FlashbackSensorDescription(
        key="photos_left",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda sync: sync.photos_left,
    ),
    FlashbackSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda sync: sync.battery,
    ),
    FlashbackSensorDescription(
        key="last_fetch",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda sync: sync.last_fetch,
    ),
)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: FlashbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    async_add_entities(FlashbackSensor(entry, description) for description in SENSORS)


class FlashbackSensor(FlashbackEntity, RestoreSensor):
    """Keeps its last value: the camera is only heard while it is wound."""

    entity_description: FlashbackSensorDescription

    def __init__(
        self, entry: FlashbackConfigEntry, description: FlashbackSensorDescription
    ) -> None:
        """Initialize."""
        super().__init__(entry, description.key)
        self.entity_description = description
        self._address = entry.data[CONF_ADDRESS]

    async def async_added_to_hass(self) -> None:
        """Follow the camera and the fetches."""
        if last := await self.async_get_last_sensor_data():
            self._attr_native_value = last.native_value
        self._read()
        self.async_on_remove(self._sync.async_add_listener(self._update))
        self.async_on_remove(
            async_register_callback(
                self.hass,
                lambda _info, _change: self._update(),
                BluetoothCallbackMatcher(address=self._address, connectable=True),
                BluetoothScanningMode.PASSIVE,
            )
        )
        self.async_on_remove(
            async_track_unavailable(
                self.hass, lambda _info: self._update(), self._address, connectable=True
            )
        )

    @callback
    def _read(self) -> None:
        value = self.entity_description.value(self._sync)
        if value is not None:
            self._attr_native_value = value

    @callback
    def _update(self) -> None:
        self._read()
        self.async_write_ha_state()
