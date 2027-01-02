"""Real Home Assistant Platform Entities for Bulk-Imported Amazon Alexa GraphQL & Google Smart Home Groups."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.components.cover import ATTR_POSITION, CoverEntity, CoverEntityFeature
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.humidifier import HumidifierEntity
from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_COLOR_TEMP_KELVIN, ATTR_HS_COLOR, ColorMode, LightEntity
from homeassistant.components.lock import LockEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .smart_home_bridge import DOMAIN, SIGNAL_FOLDED_UPDATED, execute_folded_external_command


class BaseFoldedSmartEntity(Entity):
    """Shared base class attaching each bulk-imported entity to its Alexa or Google Smart Home Group."""

    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(self, hass: HomeAssistant, item: dict[str, Any]) -> None:
        self.hass = hass
        self._item = item
        self._attr_unique_id = str(item["unique_id"])
        self._attr_name = str(item.get("name") or item["entity_id"])
        self.entity_id = str(item["entity_id"])

    @property
    def device_info(self) -> DeviceInfo:
        eco = str(self._item.get("ecosystem") or "alexa_sh")
        is_cloud_alexa = bool(self._item.get("alexa_endpoint_id"))
        if is_cloud_alexa:
            return DeviceInfo(
                identifiers={(DOMAIN, "alexa_cloud_bulk_group")},
                name="Amazon Alexa Smart Home (Bulk Group)",
                manufacturer="Amazon Alexa GraphQL",
                model="Plain-HA Direct Cloud Group",
            )
        if eco == "alexa_sh":
            return DeviceInfo(
                identifiers={(DOMAIN, "alexa_sandbox_bulk_group")},
                name="Alexa Smart Home 3D Group",
                manufacturer="You-Automate",
                model="ASH Bulk Group",
            )
        return DeviceInfo(
            identifiers={(DOMAIN, "google_sh_bulk_group")},
            name="Google Smart Home (Bulk Group)",
            manufacturer="Google Smart Home",
            model="GSH Bulk Group",
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = dict(self._item.get("attributes") or {})
        attrs["external_ecosystem"] = self._item.get("ecosystem") or "alexa_sh"
        attrs["room"] = self._item.get("room") or "Whole Home"
        if self._item.get("alexa_endpoint_id"):
            attrs["alexa_endpoint_id"] = self._item["alexa_endpoint_id"]
        if self._item.get("bridge_endpoint"):
            attrs["bridge_endpoint"] = self._item["bridge_endpoint"]
        if self._item.get("bridge_device_id"):
            attrs["bridge_device_id"] = self._item["bridge_device_id"]
        attrs["voice_phrase_prefix"] = self._item.get("voice_phrase_prefix") or self._attr_name
        return attrs

    async def async_added_to_hass(self) -> None:
        store = self.hass.data.setdefault(DOMAIN, {})
        store.setdefault("_folded_entity_objs", {})[self._attr_unique_id] = self
        raw_eid = self._item.get("entity_id")
        if self.entity_id and raw_eid and self.entity_id != raw_eid:
            ent_reg = er.async_get(self.hass)
            if ent_reg.async_get(raw_eid) is None and self.hass.states.get(raw_eid) is not None:
                self.hass.states.async_remove(raw_eid)

    async def async_will_remove_from_hass(self) -> None:
        store = self.hass.data.get(DOMAIN) or {}
        (store.get("_folded_entity_objs") or {}).pop(self._attr_unique_id, None)

    @callback
    def update_from_item(self, item: dict[str, Any]) -> None:
        self._item = item
        self._attr_name = str(item.get("name") or self._attr_name)
        if self.hass and self.entity_id:
            self.async_write_ha_state()

    async def _dispatch(self, ctrl_id: str, turn_off: bool, val: Any = None) -> None:
        http_session = (self.hass.data.get(DOMAIN) or {}).get("_http_session")
        await execute_folded_external_command(
            self.hass, http_session, self.entity_id or self._item["entity_id"], None, ctrl_id, turn_off, val
        )


class FoldedClimateEntity(BaseFoldedSmartEntity, ClimateEntity):
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT, HVACMode.AUTO]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
    )
    _attr_min_temp = 16.0
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 1.0
    _enable_turn_on_off_backwards_compatibility = False

    @property
    def hvac_mode(self) -> HVACMode:
        s = str(self._item.get("state") or "off").lower()
        if s == "cool":
            return HVACMode.COOL
        if s == "heat":
            return HVACMode.HEAT
        if s == "auto":
            return HVACMode.AUTO
        return HVACMode.OFF

    @property
    def native_current_temperature(self) -> float | None:
        attrs = self._item.get("attributes") or {}
        v = attrs.get("current_temperature") or attrs.get("temperature")
        return float(v) if v is not None else 22.0

    @property
    def native_target_temperature(self) -> float | None:
        attrs = self._item.get("attributes") or {}
        return float(attrs.get("temperature") or 22.0)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            await self._dispatch("target_temp", False, kwargs[ATTR_TEMPERATURE])

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        m = str(hvac_mode.value if hasattr(hvac_mode, "value") else hvac_mode).lower()
        await self._dispatch("hvac_mode", m == "off", m)

    async def async_turn_on(self) -> None:
        attrs = self._item.get("attributes") or {}
        await self._dispatch("hvac_mode", False, attrs.get("hvac_mode_active") or "cool")

    async def async_turn_off(self) -> None:
        await self._dispatch("hvac_mode", True, "off")


class FoldedFanEntity(BaseFoldedSmartEntity, FanEntity):
    _attr_supported_features = FanEntityFeature.SET_SPEED | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF

    @property
    def is_on(self) -> bool:
        return str(self._item.get("state") or "off") == "on"

    @property
    def percentage(self) -> int | None:
        if not self.is_on:
            return 0
        return int((self._item.get("attributes") or {}).get("percentage") or 50)

    @property
    def speed_count(self) -> int:
        return max(2, min(100, int((self._item.get("attributes") or {}).get("max_speed") or 6)))

    async def async_set_percentage(self, percentage: int) -> None:
        if percentage <= 0:
            await self._dispatch("power", True)
        else:
            await self._dispatch("speed", False, percentage)

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs: Any) -> None:
        if percentage is not None:
            await self.async_set_percentage(percentage)
        else:
            await self._dispatch("power", False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._dispatch("power", True)


class FoldedLightEntity(BaseFoldedSmartEntity, LightEntity):
    _attr_min_color_temp_kelvin = 2200
    _attr_max_color_temp_kelvin = 6500

    @property
    def is_on(self) -> bool:
        return str(self._item.get("state") or "off") == "on"

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        attrs = self._item.get("attributes") or {}
        modes: set[ColorMode] = set()
        if attrs.get("has_color"):
            modes.add(ColorMode.HS)
        if attrs.get("has_cct"):
            modes.add(ColorMode.COLOR_TEMP)
        if not modes:
            modes.add(ColorMode.BRIGHTNESS if attrs.get("has_brightness", True) else ColorMode.ONOFF)
        return modes

    @property
    def color_mode(self) -> ColorMode:
        modes = self.supported_color_modes
        active = str((self._item.get("attributes") or {}).get("active_color_mode") or "")
        if active == "hs" and ColorMode.HS in modes:
            return ColorMode.HS
        if ColorMode.COLOR_TEMP in modes:
            return ColorMode.COLOR_TEMP
        return next(iter(modes))

    @property
    def brightness(self) -> int | None:
        return int((self._item.get("attributes") or {}).get("brightness") or 204)

    @property
    def color_temp_kelvin(self) -> int | None:
        return int((self._item.get("attributes") or {}).get("color_temp_kelvin") or 4000)

    @property
    def hs_color(self) -> tuple[float, float] | None:
        hs = (self._item.get("attributes") or {}).get("hs_color") or [0.0, 0.0]
        return (float(hs[0]), float(hs[1]))

    async def async_turn_on(self, **kwargs: Any) -> None:
        if ATTR_HS_COLOR in kwargs:
            h, s = kwargs[ATTR_HS_COLOR]
            self._item.setdefault("attributes", {})["sat_override"] = float(s)
            await self._dispatch("hue", False, float(h))
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            await self._dispatch("color_temp", False, int(kwargs[ATTR_COLOR_TEMP_KELVIN]))
        elif ATTR_BRIGHTNESS in kwargs:
            pct = max(1, min(100, int(round((float(kwargs[ATTR_BRIGHTNESS]) / 255.0) * 100.0))))
            await self._dispatch("brightness", False, pct)
        else:
            await self._dispatch("power", False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._dispatch("power", True)


class FoldedSwitchEntity(BaseFoldedSmartEntity, SwitchEntity):
    @property
    def is_on(self) -> bool:
        return str(self._item.get("state") or "off") == "on"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._dispatch("power", False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._dispatch("power", True)


class FoldedCoverEntity(BaseFoldedSmartEntity, CoverEntity):
    _attr_supported_features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.SET_POSITION

    @property
    def is_closed(self) -> bool:
        return str(self._item.get("state") or "closed") == "closed"

    @property
    def current_cover_position(self) -> int | None:
        return int((self._item.get("attributes") or {}).get("current_position") or (0 if self.is_closed else 100))

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._dispatch("position", False, 100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._dispatch("position", True, 0)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        pos = int(kwargs.get(ATTR_POSITION, 50))
        await self._dispatch("position", pos <= 0, pos)


class FoldedLockEntity(BaseFoldedSmartEntity, LockEntity):
    @property
    def is_locked(self) -> bool:
        return str(self._item.get("state") or "locked") != "unlocked"

    async def async_lock(self, **kwargs: Any) -> None:
        await self._dispatch("lock_toggle", True)

    async def async_unlock(self, **kwargs: Any) -> None:
        await self._dispatch("lock_toggle", False)


class FoldedHumidifierEntity(BaseFoldedSmartEntity, HumidifierEntity):
    _attr_min_humidity = 30
    _attr_max_humidity = 80

    @property
    def is_on(self) -> bool:
        return str(self._item.get("state") or "off") == "on"

    @property
    def target_humidity(self) -> int | None:
        return int((self._item.get("attributes") or {}).get("humidity") or 55)

    async def async_set_humidity(self, humidity: int) -> None:
        await self._dispatch("humidity", False, humidity)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._dispatch("power", False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._dispatch("power", True)


ENTITY_CLASS_BY_DOMAIN = {
    "climate": FoldedClimateEntity,
    "fan": FoldedFanEntity,
    "light": FoldedLightEntity,
    "switch": FoldedSwitchEntity,
    "cover": FoldedCoverEntity,
    "lock": FoldedLockEntity,
    "humidifier": FoldedHumidifierEntity,
}


async def async_setup_folded_platform(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    target_domain: str,
) -> None:
    """Dynamically register new bulk-imported Alexa & GSH entities for target_domain."""
    cls = ENTITY_CLASS_BY_DOMAIN[target_domain]
    known_uids: set[str] = set()

    @callback
    def _sync_platform_entities() -> None:
        folded = (hass.data.get(DOMAIN) or {}).get("_folded_devices") or []
        new_ents = []
        for item in folded:
            eid = str(item.get("entity_id") or "")
            uid = str(item.get("unique_id") or "")
            if not eid.startswith(f"{target_domain}.") or not uid or uid in known_uids:
                continue
            known_uids.add(uid)
            new_ents.append(cls(hass, item))
        if new_ents:
            async_add_entities(new_ents)

    _sync_platform_entities()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_FOLDED_UPDATED, _sync_platform_entities))
