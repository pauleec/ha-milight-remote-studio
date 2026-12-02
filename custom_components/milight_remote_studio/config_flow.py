from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import zeroconf

from .const import (
    CONF_HUB_DEVICE_ID,
    CONF_HUB_URL,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    CONF_TOPIC_PREFIX,
    CONF_TWIN_URL,
    DEFAULT_HUB_DEVICE_ID,
    DEFAULT_HUB_URL,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DEFAULT_TOPIC_PREFIX,
    DEFAULT_TWIN_URL,
    DOMAIN,
)


class MilightRemoteStudioConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovered_hub_url: str | None = None
        self._discovered_hub_id: str | None = None
        self._discovered_hostname: str | None = None

    async def async_step_zeroconf(
        self, discovery_info: zeroconf.ZeroconfServiceInfo
    ) -> config_entries.FlowResult:
        host = str(discovery_info.host)
        port = discovery_info.port or 80
        props = discovery_info.properties or {}
        esp_id = props.get("id") or discovery_info.hostname.rstrip(".").replace(".local", "")

        await self.async_set_unique_id(f"{DOMAIN}_{esp_id}")
        self._abort_if_unique_id_configured(
            updates={CONF_HUB_URL: f"http://{host}" if port == 80 else f"http://{host}:{port}"}
        )

        self._discovered_hub_url = f"http://{host}" if port == 80 else f"http://{host}:{port}"
        self._discovered_hub_id = str(esp_id)
        self._discovered_hostname = discovery_info.hostname.rstrip(".")
        self.context["title_placeholders"] = {
            "name": f"{self._discovered_hostname} ({host})"
        }
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            if not self.unique_id:
                await self.async_set_unique_id(f"{DOMAIN}_{user_input[CONF_HUB_DEVICE_ID]}")
                self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"Mi-Light Remote Studio ({user_input[CONF_HUB_DEVICE_ID]})",
                data=user_input,
            )

        default_url = self._discovered_hub_url or DEFAULT_HUB_URL
        default_id = self._discovered_hub_id or DEFAULT_HUB_DEVICE_ID

        schema = vol.Schema(
            {
                vol.Required(CONF_HUB_URL, default=default_url): str,
                vol.Required(CONF_TWIN_URL, default=DEFAULT_TWIN_URL): str,
                vol.Required(CONF_MQTT_HOST, default=DEFAULT_MQTT_HOST): str,
                vol.Required(CONF_MQTT_PORT, default=DEFAULT_MQTT_PORT): int,
                vol.Required(CONF_TOPIC_PREFIX, default=DEFAULT_TOPIC_PREFIX): str,
                vol.Required(CONF_HUB_DEVICE_ID, default=default_id): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)
