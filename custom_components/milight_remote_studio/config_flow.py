from __future__ import annotations

from typing import Any
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import zeroconf
from homeassistant.core import callback
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_ALEXA_ALLOWED_BRANDS,
    CONF_ALEXA_SYNC_MODE,
    CONF_GOOGLE_ALLOWED_BRANDS,
    CONF_GOOGLE_SEED_JSON,
    CONF_GOOGLE_SYNC_MODE,
    CONF_HUB_DEVICE_ID,
    CONF_HUB_URL,
    CONF_INCLUDE_VIRTUAL_SANDBOXES,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    CONF_TOPIC_PREFIX,
    CONF_TWIN_URL,
    DEFAULT_ALEXA_SYNC_MODE,
    DEFAULT_GOOGLE_SYNC_MODE,
    DEFAULT_HUB_DEVICE_ID,
    DEFAULT_HUB_URL,
    DEFAULT_INCLUDE_VIRTUAL_SANDBOXES,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DEFAULT_TOPIC_PREFIX,
    DEFAULT_TWIN_URL,
    DOMAIN,
)
from .smart_home_bridge import (
    async_bulk_sync_all_groups,
    async_discover_alexa_brand_catalog,
    async_discover_gsh_brand_catalog,
    get_ecosystem_account_summary,
)

SYNC_MODE_VALUES = ["smart_auto", "custom_brands", "import_all", "disabled"]

ALEXA_MODE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=SYNC_MODE_VALUES,
        mode=SelectSelectorMode.LIST,
        translation_key="alexa_sync_mode",
    )
)

GOOGLE_MODE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=SYNC_MODE_VALUES,
        mode=SelectSelectorMode.LIST,
        translation_key="google_sync_mode",
    )
)


def _is_zh(hass) -> tuple[bool, bool]:
    lang = str(getattr(hass.config, "language", "") or "en").lower()
    is_zh = lang.startswith("zh")
    is_hant = any(t in lang for t in ("hant", "hk", "tw", "mo"))
    return (is_zh, is_hant)


def _build_status_placeholders(hass) -> dict[str, str]:
    summary = get_ecosystem_account_summary(hass)
    alx = summary["alexa"]
    gsh = summary["google"]
    is_zh, is_hant = _is_zh(hass)
    none_lbl = "無" if is_hant else ("无" if is_zh else "none")
    native_str = ", ".join(summary["installed_native"]) if summary["installed_native"] else none_lbl

    if alx["linked"]:
        gap_lbl = f"已補齊 {alx['imported_real']} 個設備" if is_hant else (f"已补齐 {alx['imported_real']} 个设备" if is_zh else f"{alx['imported_real']} gap-filled")
        alx_badge = f"🟢 {alx['id_display']} ({gap_lbl})"
    else:
        alx_badge = "⚪ 未連結 (請先新增 Alexa Devices)" if is_hant else ("⚪ 未连接 (请先添加 Alexa Devices)" if is_zh else "⚪ Not Linked (Add 'Alexa Devices')")

    if gsh["linked"]:
        sdk_lbl = " + Assistant SDK" if gsh["has_assistant_sdk"] else ""
        gsh_badge = f"🟢 {gsh['id_display']}{sdk_lbl}"
    else:
        gsh_badge = "⚪ 未連結 (請新增 Google Assistant SDK / Nest)" if is_hant else ("⚪ 未连接 (请添加 Google Assistant SDK / Nest)" if is_zh else "⚪ Not Linked (Add 'Google Assistant SDK' / 'Nest')")

    return {
        "installed_native": native_str,
        "alexa_status": alx_badge,
        "google_status": gsh_badge,
    }


def _format_brand_choices(catalog: list[dict[str, Any]], hass) -> dict[str, str]:
    is_zh, is_hant = _is_zh(hass)
    out: dict[str, str] = {}
    for c in catalog:
        exs = ", ".join(c["examples"])
        if c["native_domain"]:
            suffix = (
                f"HA 已內建 '{c['native_domain']}'" if is_hant
                else (f"HA 已内置 '{c['native_domain']}'" if is_zh else f"Already in HA via '{c['native_domain']}'")
            )
        else:
            suffix = "HA 尚未安裝 (建議匯入)" if is_hant else ("HA 尚未安装 (建议导入)" if is_zh else "Missing in HA (Recommended)")
        out[c["brand"]] = f"{c['brand']} ({c['count']}x: {exs}) — {suffix}"
    return out


class MilightRemoteStudioConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovered_hub_url: str | None = None
        self._discovered_hub_id: str | None = None
        self._discovered_hostname: str | None = None
        self._pending_data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return MilightRemoteStudioOptionsFlow(config_entry)

    async def async_step_zeroconf(
        self, discovery_info: zeroconf.ZeroconfServiceInfo
    ) -> config_entries.FlowResult:
        host = str(discovery_info.host)
        port = discovery_info.port or 80
        props = discovery_info.properties or {}
        esp_id = props.get("id") or discovery_info.hostname.rstrip(".").replace(".local", "")

        disc_url = f"http://{host}" if port == 80 else f"http://{host}:{port}"
        # Abort cleanly if an entry already points to this exact hub IP/host (even if configured earlier under numeric chip ID!)
        for existing in self._async_current_entries():
            cur_url = str((existing.options or {}).get(CONF_HUB_URL) or (existing.data or {}).get(CONF_HUB_URL) or "").rstrip("/")
            if cur_url == disc_url or host in cur_url:
                return self.async_abort(reason="already_configured")

        await self.async_set_unique_id(f"{DOMAIN}_{esp_id}")
        self._abort_if_unique_id_configured(updates={CONF_HUB_URL: disc_url})

        self._discovered_hub_url = f"http://{host}" if port == 80 else f"http://{host}:{port}"
        self._discovered_hub_id = str(esp_id)
        self._discovered_hostname = discovery_info.hostname.rstrip(".")
        self.context["title_placeholders"] = {"name": f"{self._discovered_hostname} ({host})"}
        return await self.async_step_user()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        if user_input is not None:
            if not self.unique_id:
                await self.async_set_unique_id(f"{DOMAIN}_{user_input[CONF_HUB_DEVICE_ID]}")
                self._abort_if_unique_id_configured()
            if user_input.get(CONF_ALEXA_SYNC_MODE) == "custom_brands" or user_input.get(CONF_GOOGLE_SYNC_MODE) == "custom_brands":
                self._pending_data = dict(user_input)
                return await self.async_step_brands()
            return self.async_create_entry(
                title=f"MiBoxer Remote Studio ({user_input[CONF_HUB_DEVICE_ID]})",
                data=user_input,
            )

        default_url = self._discovered_hub_url or DEFAULT_HUB_URL
        default_id = self._discovered_hub_id or DEFAULT_HUB_DEVICE_ID
        schema = vol.Schema(
            {
                vol.Required(CONF_ALEXA_SYNC_MODE, default=DEFAULT_ALEXA_SYNC_MODE): ALEXA_MODE_SELECTOR,
                vol.Required(CONF_GOOGLE_SYNC_MODE, default=DEFAULT_GOOGLE_SYNC_MODE): GOOGLE_MODE_SELECTOR,
                vol.Required(CONF_INCLUDE_VIRTUAL_SANDBOXES, default=DEFAULT_INCLUDE_VIRTUAL_SANDBOXES): bool,
                vol.Required(CONF_HUB_URL, default=default_url): str,
                vol.Required(CONF_TWIN_URL, default=DEFAULT_TWIN_URL): str,
                vol.Required(CONF_MQTT_HOST, default=DEFAULT_MQTT_HOST): str,
                vol.Required(CONF_MQTT_PORT, default=DEFAULT_MQTT_PORT): int,
                vol.Required(CONF_TOPIC_PREFIX, default=DEFAULT_TOPIC_PREFIX): str,
                vol.Required(CONF_HUB_DEVICE_ID, default=default_id): str,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            description_placeholders=_build_status_placeholders(self.hass),
        )

    async def async_step_brands(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        if user_input is not None:
            data = {**self._pending_data, **user_input}
            return self.async_create_entry(
                title=f"MiBoxer Remote Studio ({data[CONF_HUB_DEVICE_ID]})",
                data=data,
            )

        fields: dict[Any, Any] = {}
        if self._pending_data.get(CONF_ALEXA_SYNC_MODE) == "custom_brands":
            alx_cat = await async_discover_alexa_brand_catalog(self.hass)
            alx_map = _format_brand_choices(alx_cat, self.hass)
            fields[vol.Optional(CONF_ALEXA_ALLOWED_BRANDS, default=[c["brand"] for c in alx_cat if not c["native_domain"]])] = cv.multi_select(alx_map)

        if self._pending_data.get(CONF_GOOGLE_SYNC_MODE) == "custom_brands":
            gsh_cat = await async_discover_gsh_brand_catalog(self.hass)
            gsh_map = _format_brand_choices(gsh_cat, self.hass)
            fields[vol.Optional(CONF_GOOGLE_ALLOWED_BRANDS, default=[c["brand"] for c in gsh_cat if not c["native_domain"]])] = cv.multi_select(gsh_map)

        return self.async_show_form(step_id="brands", data_schema=vol.Schema(fields))


class MilightRemoteStudioOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry
        self._pending_opts: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        merged = {**(self._entry.data or {}), **(self._entry.options or {})}
        if user_input is not None:
            if user_input.get(CONF_ALEXA_SYNC_MODE) == "custom_brands" or user_input.get(CONF_GOOGLE_SYNC_MODE) == "custom_brands":
                self._pending_opts = dict(user_input)
                return await self.async_step_brands()
            next_opts = {**merged, **user_input}
            self.hass.config_entries.async_update_entry(self._entry, options=next_opts)
            await async_bulk_sync_all_groups(self.hass)
            return self.async_create_entry(title="", data=next_opts)

        schema = vol.Schema(
            {
                vol.Required(CONF_ALEXA_SYNC_MODE, default=merged.get(CONF_ALEXA_SYNC_MODE, DEFAULT_ALEXA_SYNC_MODE)): ALEXA_MODE_SELECTOR,
                vol.Required(CONF_GOOGLE_SYNC_MODE, default=merged.get(CONF_GOOGLE_SYNC_MODE, DEFAULT_GOOGLE_SYNC_MODE)): GOOGLE_MODE_SELECTOR,
                vol.Optional(CONF_GOOGLE_SEED_JSON, default=merged.get(CONF_GOOGLE_SEED_JSON, "")): str,
                vol.Required(CONF_INCLUDE_VIRTUAL_SANDBOXES, default=merged.get(CONF_INCLUDE_VIRTUAL_SANDBOXES, DEFAULT_INCLUDE_VIRTUAL_SANDBOXES)): bool,
                vol.Required(CONF_HUB_URL, default=merged.get(CONF_HUB_URL, DEFAULT_HUB_URL)): str,
                vol.Required(CONF_MQTT_HOST, default=merged.get(CONF_MQTT_HOST, DEFAULT_MQTT_HOST)): str,
                vol.Required(CONF_MQTT_PORT, default=merged.get(CONF_MQTT_PORT, DEFAULT_MQTT_PORT)): int,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            description_placeholders=_build_status_placeholders(self.hass),
        )

    async def async_step_brands(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        merged = {**(self._entry.data or {}), **(self._entry.options or {}), **self._pending_opts}
        if user_input is not None:
            next_opts = {**merged, **user_input}
            self.hass.config_entries.async_update_entry(self._entry, options=next_opts)
            await async_bulk_sync_all_groups(self.hass)
            return self.async_create_entry(title="", data=next_opts)

        fields: dict[Any, Any] = {}
        if merged.get(CONF_ALEXA_SYNC_MODE) == "custom_brands":
            alx_cat = await async_discover_alexa_brand_catalog(self.hass)
            alx_map = _format_brand_choices(alx_cat, self.hass)
            prev_a = merged.get(CONF_ALEXA_ALLOWED_BRANDS)
            def_a = [b for b in (prev_a or []) if b in alx_map] if prev_a else [c["brand"] for c in alx_cat if not c["native_domain"]]
            fields[vol.Optional(CONF_ALEXA_ALLOWED_BRANDS, default=def_a)] = cv.multi_select(alx_map)

        if merged.get(CONF_GOOGLE_SYNC_MODE) == "custom_brands":
            gsh_cat = await async_discover_gsh_brand_catalog(self.hass)
            gsh_map = _format_brand_choices(gsh_cat, self.hass)
            prev_g = merged.get(CONF_GOOGLE_ALLOWED_BRANDS)
            def_g = [b for b in (prev_g or []) if b in gsh_map] if prev_g else [c["brand"] for c in gsh_cat if not c["native_domain"]]
            fields[vol.Optional(CONF_GOOGLE_ALLOWED_BRANDS, default=def_g)] = cv.multi_select(gsh_map)

        return self.async_show_form(step_id="brands", data_schema=vol.Schema(fields))
