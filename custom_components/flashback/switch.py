"""Switch for fetching photos automatically."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity

from .const import OPT_AUTOMATIC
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
    """Add the switch."""
    async_add_entities([AutomaticFetchSwitch(entry, "automatic_fetch")])


class AutomaticFetchSwitch(FlashbackEntity, SwitchEntity):
    """Fetch by itself once the camera has been left alone.

    Off by default: fetching interrupts taking photos and empties the camera.
    """

    async def async_added_to_hass(self) -> None:
        """Show the result of every fetch."""
        self.async_on_remove(self._sync.async_add_listener(self.async_write_ha_state))

    @property
    def is_on(self) -> bool:
        """Whether photos are fetched automatically."""
        return self._sync.automatic

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The last result."""
        return {
            "last_fetch": self._sync.last_fetch,
            "last_files": self._sync.last_files,
            "last_error": self._sync.last_error,
        }

    async def async_turn_on(self, **_kwargs: Any) -> None:
        """Fetch automatically."""
        self._sync.set_option(OPT_AUTOMATIC, value=True)
        self.async_write_ha_state()

    async def async_turn_off(self, **_kwargs: Any) -> None:
        """Only fetch when the button is pressed."""
        self._sync.set_option(OPT_AUTOMATIC, value=False)
        self.async_write_ha_state()
