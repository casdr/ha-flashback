"""Diagnostics for the Flashback camera, without the network, token and address."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD

from .const import CONF_SSID, CONF_TOKEN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .sync import FlashbackConfigEntry

TO_REDACT = {CONF_ADDRESS, CONF_PASSWORD, CONF_SSID, CONF_TOKEN}


async def async_get_config_entry_diagnostics(
    _hass: HomeAssistant, entry: FlashbackConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a camera."""
    sync = entry.runtime_data
    return {
        "title": entry.title,
        "data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "status": sync.status,
        "photos_left": sync.photos_left,
        "battery": sync.battery,
        "last_fetch": sync.last_fetch,
        "last_files": sync.last_files,
        "last_error": sync.last_error,
    }
