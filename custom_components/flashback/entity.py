"""Base entity for the Flashback camera."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN

if TYPE_CHECKING:
    from .sync import FlashbackConfigEntry


class FlashbackEntity(Entity):
    """An entity of one camera."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: FlashbackConfigEntry, key: str) -> None:
        """Initialize."""
        self._sync = entry.runtime_data
        address = entry.data[CONF_ADDRESS]
        self._attr_translation_key = key
        self._attr_unique_id = f"{address}_{key}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, address)},
            identifiers={(DOMAIN, address)},
            manufacturer="Flashback",
            name=entry.title,
        )
