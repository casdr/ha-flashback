"""Choice of the film preset for new photos."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.select import SelectEntity

from .const import OPT_PRESET, PRESETS
from .entity import FlashbackEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .sync import FlashbackConfigEntry


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: FlashbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the preset choice."""
    async_add_entities([PresetSelect(entry, "preset")])


class PresetSelect(FlashbackEntity, SelectEntity):
    """The preset saved next to each original."""

    _attr_options = PRESETS

    @property
    def current_option(self) -> str:
        """The chosen preset."""
        return self._sync.preset

    async def async_select_option(self, option: str) -> None:
        """Use another preset for the next photos."""
        self._sync.set_option(OPT_PRESET, option)
        self.async_write_ha_state()
