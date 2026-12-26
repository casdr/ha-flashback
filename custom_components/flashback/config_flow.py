"""Config flow for the Flashback camera."""

from __future__ import annotations

import secrets
from typing import Any

import probatio
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .camera import camera_model
from .const import CONF_SSID, CONF_TOKEN, DOMAIN

WIFI_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_SSID): TextSelector(),
        probatio.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


class FlashbackConfigFlow(ConfigFlow, domain=DOMAIN):
    """Find the camera over Bluetooth and ask for the WiFi it should join."""

    _address: str
    _title: str

    async def _use(self, info: BluetoothServiceInfoBleak) -> None:
        await self.async_set_unique_id(info.address)
        self._abort_if_unique_id_configured()
        self._address = info.address
        self._title = f"Flashback {camera_model(info.manufacturer_data)}"
        self.context["title_placeholders"] = {"name": self._title}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a discovered camera."""
        if camera_model(discovery_info.manufacturer_data) is None:
            return self.async_abort(reason="no_devices_found")
        await self._use(discovery_info)
        return await self.async_step_wifi()

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002
    ) -> ConfigFlowResult:
        """Use the first camera in range that is not set up yet."""
        known = self._async_current_ids()
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address not in known and camera_model(info.manufacturer_data):
                await self._use(info)
                return await self.async_step_wifi()
        return self.async_abort(reason="no_devices_found")

    async def async_step_wifi(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the WiFi network."""
        errors = {}
        if user_input is not None:
            if 1 <= len(user_input[CONF_SSID].encode()) <= 32:
                return self.async_create_entry(
                    title=self._title,
                    data={
                        CONF_ADDRESS: self._address,
                        CONF_TOKEN: secrets.token_hex(8),
                        **user_input,
                    },
                )
            errors[CONF_SSID] = "invalid_ssid"
        return self.async_show_form(
            step_id="wifi",
            data_schema=self.add_suggested_values_to_schema(WIFI_SCHEMA, user_input),
            errors=errors,
            description_placeholders={"name": self._title},
        )
