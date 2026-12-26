"""Button that fetches photos right away."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity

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
    """Add the button."""
    async_add_entities([FetchPhotosButton(entry, "fetch_photos")])


class FetchPhotosButton(FlashbackEntity, ButtonEntity):
    """Move the photos to Home Assistant now."""

    async def async_press(self) -> None:
        """Fetch the photos."""
        await self._sync.async_fetch()
