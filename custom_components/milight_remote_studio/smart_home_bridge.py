"""Universal Smart Home Target Discovery, Plain-HA Amazon Alexa GraphQL Bulk Sync, GSH Folding & Rule Engine."""
from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

_LOGGER = logging.getLogger(__name__)
DOMAIN = "milight_remote_studio"
SIGNAL_FOLDED_UPDATED = f"{DOMAIN}_folded_entities_updated"

FOLDED_PLATFORMS = ["climate", "fan", "light", "switch", "cover", "lock", "humidifier"]

CONTROLLABLE_DOMAINS = {
    "light", "fan", "climate", "cover", "switch", "lock",
    "media_player", "humidifier", "valve", "water_heater", "vacuum", "scene", "script",
    "select", "number",
}

ALEXA_GRAPHQL_QUERY = """
query CustomerSmartHome {
  endpoints {
    items {
      id
      endpointId
      friendlyNameObject { value { text } }
      displayCategories { primary { value } }
      manufacturer { value { text } }
      model { value { text } }
      legacyAppliance {
        applianceId
        entityId
        friendlyName
        friendlyDescription
        manufacturerName
        applianceTypes
        capabilities
      }
      features {
        name
        instance
        properties {
          __typename
          ... on Power { powerStateValue timeOfLastChange }
          ... on Brightness { brightnessStateValue }
          ... on Color { colorStateValue { hue saturation brightness } }
          ... on ColorTemperature { colorTemperatureInKelvinStateValue }
          ... on ThermostatMode { thermostatModeValue }
          ... on Setpoint { value { value scale } }
          ... on TemperatureSensor { value { value scale } }
          ... on RangeValue { rangeValue { value } }
          ... on Percentage { percentageValue }
          ... on ToggleState { toggleStateValue }
          ... on Mode { modeValue { value } }
          ... on Lock { lockState }
        }
      }
    }
  }
}
"""

ALEXA_CONTROL_MUTATION = """
mutation ControlInbound($input: SetEndpointFeaturesInput!) {
  setEndpointFeatures(setEndpointFeaturesInput: $input) {
    featureControlResponses { endpointId featureOperationName }
    errors { endpointId code message }
  }
}
"""


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s or "device"


def _classify_ha_ecosystem(platform: str, entity_id: str, attrs: dict[str, Any], unique_id: str = "") -> tuple[str, str]:
    p = (platform or "").lower()
    eid = (entity_id or "").lower()
    uid = (unique_id or "").lower()
    ext_src = str(attrs.get("external_ecosystem") or "").lower()
    if ext_src == "alexa_sh" or eid.startswith(("climate.alexa_", "fan.alexa_", "light.alexa_", "switch.alexa_", "cover.alexa_", "lock.alexa_", "fan.ash_", "light.ash_", "switch.ash_", "cover.ash_", "climate.ash_", "lock.ash_")):
        return ("alexa_sh", "Alexa Cloud" if attrs.get("alexa_endpoint_id") else "Alexa SH")
    if ext_src == "google_sh" or p in ("google_assistant_sdk", "nest", "cast") or eid.startswith(("fan.gsh_", "light.gsh_", "switch.gsh_", "cover.gsh_", "climate.gsh_", "lock.gsh_", "humidifier.gsh_")):
        return ("google_sh", "Google SH")
    if "broadlink_rf_" in uid or p == "broadlink":
        return ("ha_native", "Broadlink RF")
    if p == "matter":
        return ("matter", "Matter")
    if p == "homekit_controller":
        return ("homekit_lan", "HomeKit LAN")
    if p == "sonos":
        return ("sonos", "Sonos")
    if p == "mqtt" and ("milight" in eid or "miboxer" in eid):
        return ("milight_rf", "MiBoxer RF")
    return ("ha_native", "Native HA")


def _classify_category_and_rgb(domain: str, kind: str) -> tuple[str, str]:
    if domain in ("light", "cover", "switch", "media_player", "scene", "script"):
        rgb = "139, 92, 246" if domain == "cover" else ("168, 85, 247" if domain == "media_player" else "14, 165, 233")
        return ("lights_shades", rgb)
    if domain in ("climate", "fan", "humidifier", "water_heater"):
        rgb = "20, 184, 166" if domain == "fan" else "6, 182, 212"
        return ("climate_air", rgb)
    return ("locks_safety", "16, 185, 129")


def _build_controls_for_state(domain: str, st: State) -> list[dict[str, Any]]:
    attrs = st.attributes or {}
    ctrls: list[dict[str, Any]] = []
    if domain == "fan":
        sf = int(attrs.get("supported_features") or 0)
        sup_pct = bool(sf & 1)
        sup_preset = bool(sf & 8)
        raw_presets = list(attrs.get("preset_modes") or [])
        pct_step = float(attrs.get("percentage_step") or 0)
        if pct_step > 0:
            def_steps = max(2, min(12, int(round(100.0 / pct_step))))
        elif raw_presets:
            def_steps = max(2, min(12, len(raw_presets)))
        else:
            def_steps = 6
        speed_lbl = f"Fan Speed ({def_steps}-Speed{' %' if sup_pct else ' Preset' if sup_preset else ''})"
        ctrls.append({
            "id": "speed",
            "label": speed_lbl,
            "type": "range",
            "min": 0,
            "max": 100,
            "step": max(1, int(round(100.0 / def_steps))),
            "unit": "%",
            "defaultSteps": def_steps,
            "defaultPreset": 50,
            "supports_set_percentage": sup_pct,
            "supports_preset_mode": sup_preset,
            "preset_modes": raw_presets,
        })
        if "oscillating" in attrs or (sf & 2):
            ctrls.append({"id": "oscillate", "label": "Oscillation Toggle", "type": "binary", "actions": ["toggle"]})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "select":
        opts = list(attrs.get("options") or [])
        if opts:
            ctrls.append({"id": "select_option", "label": "Option / Speed Step", "type": "enum", "options": opts})
        ctrls.append({"id": "power", "label": "Cycle Option", "type": "enum", "options": opts or ["low", "medium", "high"]})
    elif domain == "number":
        n_min = float(attrs.get("min") if attrs.get("min") is not None else 0)
        n_max = float(attrs.get("max") if attrs.get("max") is not None else 100)
        n_step = float(attrs.get("step") if attrs.get("step") is not None else 1)
        n_unit = str(attrs.get("unit_of_measurement") or "")
        n_steps = max(2, min(12, int(round((n_max - n_min) / n_step)) if n_step > 0 else 6))
        ctrls.append({"id": "number_value", "label": "Numeric Level / Speed", "type": "range", "min": n_min, "max": n_max, "step": n_step, "unit": n_unit, "defaultSteps": n_steps, "defaultPreset": round((n_min + n_max) / 2, 1)})
    elif domain == "climate":
        min_t = int(attrs.get("min_temp") or 16)
        max_t = int(attrs.get("max_temp") or 30)
        ctrls.append({"id": "target_temp", "label": "Target Temperature", "type": "range", "min": min_t, "max": max_t, "step": 1, "unit": "\u00b0C", "defaultSteps": 5, "defaultPreset": 22})
        modes = attrs.get("hvac_modes") or ["off", "cool", "heat", "auto"]
        ctrls.append({"id": "hvac_mode", "label": "HVAC Mode Cycle", "type": "enum", "options": list(modes)})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "cover":
        sup_feat = int(attrs.get("supported_features") or 0)
        sup_pos = bool(sup_feat & 4)
        # Always offer Open Position (0..100%) — timed Broadlink RF covers emulate position!
        ctrls.append({
            "id": "position",
            "label": "Open Position" if sup_pos else "Open Position (Timed RF)",
            "type": "range",
            "min": 0,
            "max": 100,
            "step": 25,
            "unit": "%",
            "defaultSteps": 4,
            "defaultPreset": 50,
            "emulated": not sup_pos,
        })
        ctrls.append({"id": "cover_toggle", "label": "Open / Close / Stop", "type": "binary", "actions": ["toggle", "open", "close"]})
    elif domain == "humidifier":
        min_h = int(attrs.get("min_humidity") or 30)
        max_h = int(attrs.get("max_humidity") or 80)
        ctrls.append({"id": "humidity", "label": "Target Humidity", "type": "range", "min": min_h, "max": max_h, "step": 10, "unit": "%", "defaultSteps": 5, "defaultPreset": 55})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "media_player":
        ctrls.append({"id": "volume", "label": "Speaker / TV Volume", "type": "range", "min": 0, "max": 100, "step": 10, "unit": "%", "defaultSteps": 6, "defaultPreset": 35})
        ctrls.append({"id": "play_pause", "label": "Play / Pause", "type": "binary", "actions": ["toggle"]})
        if attrs.get("source_list"):
            ctrls.append({"id": "source_cycle", "label": "Input Source Cycle", "type": "enum", "options": list(attrs.get("source_list"))})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "light":
        cm = attrs.get("supported_color_modes") or []
        if any(m not in ("onoff",) for m in cm) or "brightness" in attrs or attrs.get("has_brightness"):
            ctrls.append({"id": "brightness", "label": "Brightness Level", "type": "range", "min": 0, "max": 100, "step": 20, "unit": "%", "defaultSteps": 5, "defaultPreset": 80})
        if any(m in ("color_temp", "hs", "rgb", "rgbw", "rgbww", "xy") for m in cm) or "color_temp_kelvin" in attrs or attrs.get("has_cct"):
            ctrls.append({"id": "color_temp", "label": "White Warmth (Kelvin)", "type": "range", "min": 2200, "max": 6500, "step": 750, "unit": "K", "defaultSteps": 5, "defaultPreset": 4000})
        if any(m in ("hs", "rgb", "rgbw", "rgbww", "xy") for m in cm) or "hs_color" in attrs or attrs.get("has_color"):
            ctrls.append({"id": "hue", "label": "RGB Color Hue", "type": "range", "min": 0, "max": 360, "step": 60, "unit": "\u00b0", "defaultSteps": 6, "defaultPreset": 200})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "lock":
        ctrls.append({"id": "lock_toggle", "label": "Lock / Unlock", "type": "binary", "actions": ["toggle", "lock", "unlock"]})
    else:
        ctrls.append({"id": "power", "label": "Activate / Toggle", "type": "binary", "actions": ["toggle", "on", "off"]})
    return ctrls


def _extract_real_power_w(attrs: dict[str, Any]) -> float | None:
    """Return real finite numeric power in watts ONLY when exposed by the entity."""
    for key in ("current_power_w", "power", "load_power"):
        raw = attrs.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if val == val and abs(val) != float("inf"):
            return round(val, 2)
    return None


def _extract_mapped_entity_ids(hass: HomeAssistant) -> set[str]:
    mapped: set[str] = set()
    store = hass.data.get(DOMAIN, {}) or {}
    for ru in (store.get("_smart_rules") or []):
        if not isinstance(ru, dict) or not ru.get("enabled", True):
            continue
        for k in ("entity_id", "target_entity_id", "targetEntityId"):
            eid = str(ru.get(k) or "").strip()
            if eid and "." in eid:
                mapped.add(eid)
        spec = ru.get("ruleSpec") or {}
        if isinstance(spec, dict):
            eid2 = str(spec.get("entity_id") or spec.get("target_entity_id") or "").strip()
            if eid2 and "." in eid2:
                mapped.add(eid2)
    return mapped


_OTHER_ASSISTANT_RE = re.compile(
    r"(echo|alexa|fire_?tv|firetv|bedside_dot|do_not_disturb|_wha\b|\bwha\b|everywhere|announcements|communications)",
    re.I,
)
_OTHER_HELPER_RE = re.compile(
    r"(security_camera|_(flip|motion|video|recording|infrared|night_vision|siren|privacy|osd|ptz|watermark|ungroup|autoplay|crossfade|loudness|child_lock|auto_update|schedule|status_light|touch_controls|surround_)|night_sound|speech_enhancement|tv_autoplay|ungroup_on_autoplay|touch_controls|status_light)",
    re.I,
)
_USEFUL_AUDIO_SUB_RE = re.compile(
    r"(loudness|crossfade|night_sound|speech_enhancement|surround_enabled)",
    re.I,
)
_CHILD_PARENT_DOMAINS = {"media_player", "camera", "climate", "fan", "cover"}


def _short_sub_label(name: str, eid: str) -> str:
    txt = str(name or eid or "").strip()
    low = f"{eid} {txt}".lower()
    if "crossfade" in low:
        return "Crossfade"
    if "loudness" in low:
        return "Loudness"
    if "night_sound" in low or "night sound" in low:
        return "Night Sound"
    if "speech_enhancement" in low or "speech enhancement" in low:
        return "Speech"
    if "surround_music_full_volume" in low or "surround music" in low:
        return "Surround Full"
    if "surround_enabled" in low or "surround enabled" in low:
        return "Surround"
    if "ungroup_on_autoplay" in low or "ungroup" in low:
        return "Ungroup Auto"
    if "tv_autoplay" in low or "autoplay" in low:
        return "TV Autoplay"
    if "status_light" in low or "status light" in low:
        return "Status LED"
    if "touch_controls" in low or "touch controls" in low:
        return "Touch Ctrl"
    return txt


def discover_ha_smart_targets(hass: HomeAssistant) -> list[dict[str, Any]]:
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)

    mapped_eids = _extract_mapped_entity_ids(hass)
    all_states = list(hass.states.async_all())

    # Map device_id -> parent domains (media_player, camera, climate, fan, cover) & primary media_player eid
    dev_parent_domains: dict[str, set[str]] = {}
    dev_media_parent: dict[str, str] = {}
    fan_device_ids: set[str] = set()
    light_device_ids: set[str] = set()
    media_prefix_parent: list[tuple[str, str]] = []
    for st0 in all_states:
        e0 = ent_reg.async_get(st0.entity_id)
        if e0 and e0.device_id and st0.domain in _CHILD_PARENT_DOMAINS:
            dev_parent_domains.setdefault(e0.device_id, set()).add(st0.domain)
            if st0.domain == "media_player" and e0.device_id not in dev_media_parent:
                dev_media_parent[e0.device_id] = st0.entity_id
            if st0.domain == "fan":
                fan_device_ids.add(e0.device_id)
        if e0 and e0.device_id and st0.domain == "light":
            light_device_ids.add(e0.device_id)
        if st0.domain == "media_player":
            obj_id = st0.entity_id.split(".", 1)[1].lower()
            if obj_id:
                media_prefix_parent.append((obj_id, st0.entity_id))
                parts = [p for p in obj_id.split("_") if p]
                # Handle duplicated Sonos slugs like kitchen_kitchen -> kitchen
                if len(parts) >= 2 and parts[0] == parts[1]:
                    media_prefix_parent.append((parts[0], st0.entity_id))
    media_prefix_parent.sort(key=lambda pair: len(pair[0]), reverse=True)

    _fan_speed_specific_re = re.compile(r"speed|level|gear|wind|breeze|airflow", re.I)
    _fan_speed_name_re = re.compile(r"fan|speed|level|gear|wind|breeze|airflow|vent|purifier", re.I)
    _light_effect_speed_re = re.compile(r"effect[_\s-]*speed", re.I)
    _speed_opt_re = re.compile(r"^(?:[1-9]|1[0-2]|speed[_\s-]*\d+|level[_\s-]*\d+|gear[_\s-]*\d+|low|med(?:ium)?|high|mid|turbo|max|quiet|silent|breeze|auto|off)$", re.I)
    dev_fan_speed_sibling: dict[str, tuple[int, str, dict[str, Any]]] = {}
    dev_light_effect_speed_sibling: dict[str, dict[str, Any]] = {}

    out: list[dict[str, Any]] = []
    by_eid: dict[str, dict[str, Any]] = {}
    for st in all_states:
        domain = st.domain
        if domain not in CONTROLLABLE_DOMAINS:
            continue
        eid = st.entity_id
        friendly_pre = str(st.attributes.get("friendly_name") or eid)
        e_entry = ent_reg.async_get(eid)
        dev_id = e_entry.device_id if e_entry else None
        is_fan_helper = False
        is_light_effect_speed_helper = False
        if domain in ("select", "number"):
            on_fan_dev = bool(dev_id and dev_id in fan_device_ids)
            on_light_dev = bool(dev_id and dev_id in light_device_ids)
            if domain == "number" and _light_effect_speed_re.search(f"{eid} {friendly_pre}"):
                is_light_effect_speed_helper = True
                if not on_light_dev and not on_fan_dev:
                    continue
            else:
                name_match = bool(_fan_speed_name_re.search(f"{eid} {friendly_pre}"))
                opts_match = False
                if domain == "select":
                    _opts_pre = [str(x).strip() for x in (st.attributes.get("options") or []) if x is not None and str(x).strip()]
                    if 2 <= len(_opts_pre) <= 12 and sum(1 for o in _opts_pre if _speed_opt_re.match(o)) >= max(2, len(_opts_pre) - 1):
                        opts_match = True
                elif domain == "number":
                    try:
                        _mn = float(st.attributes.get("min") if st.attributes.get("min") is not None else 0)
                        _mx = float(st.attributes.get("max") if st.attributes.get("max") is not None else 100)
                        _sp = float(st.attributes.get("step") if st.attributes.get("step") is not None else 1)
                        if _sp > 0 and 2 <= int(round((_mx - _mn) / _sp)) + 1 <= 13:
                            opts_match = True
                    except (TypeError, ValueError):
                        opts_match = False
                if not (name_match or (on_fan_dev and opts_match)):
                    continue
                is_fan_helper = True
        platform = e_entry.platform if e_entry else str(st.attributes.get("platform") or "")
        ent_cat = (
            str(e_entry.entity_category.value)
            if e_entry and e_entry.entity_category is not None
            else None
        )
        hidden_by = str(e_entry.hidden_by) if e_entry and e_entry.hidden_by is not None else None
        disabled_by = str(e_entry.disabled_by) if e_entry and e_entry.disabled_by is not None else None
        uid = e_entry.unique_id if e_entry else ""
        area_id = e_entry.area_id if e_entry else None
        d_entry = dev_reg.async_get(dev_id) if dev_id else None
        if not area_id and d_entry:
            area_id = d_entry.area_id
        device_model = str(d_entry.model or "") if d_entry else ""
        device_manufacturer = str(d_entry.manufacturer or "") if d_entry else ""
        device_name = str(d_entry.name_by_user or d_entry.name or "") if d_entry else ""
        area_obj = area_reg.async_get_area(area_id) if area_id else None
        room_name = area_obj.name if area_obj else str(st.attributes.get("room") or "Whole Home")

        source, badge = _classify_ha_ecosystem(platform, eid, st.attributes, uid)
        cat, rgb = ("climate_air", "20, 184, 166") if is_fan_helper else _classify_category_and_rgb(domain, domain)
        friendly = str(st.attributes.get("friendly_name") or eid)
        if domain == "light" and friendly.strip().lower() == "fan":
            if (dev_id and dev_id in fan_device_ids) or str(uid or "").lower().endswith("light") or "fan" in eid.lower():
                friendly = "Fan Light"

        s_val = st.state
        badge_state = s_val.capitalize()
        vol_pct: int | None = None
        is_muted: bool | None = None
        if domain == "climate" and s_val != "off":
            t_cur = st.attributes.get("temperature") or st.attributes.get("current_temperature")
            badge_state = f"{s_val.capitalize()} {t_cur}\u00b0C" if t_cur is not None else s_val.capitalize()
        elif domain == "fan" and s_val == "on":
            pct = st.attributes.get("percentage")
            badge_state = f"{pct}%" if pct is not None else "On"
        elif domain == "cover":
            pos = st.attributes.get("current_position")
            badge_state = f"{pos}%" if pos is not None else s_val.capitalize()
        elif domain == "media_player":
            raw_vol = st.attributes.get("volume_level")
            if raw_vol is not None:
                try:
                    vol_pct = max(0, min(100, int(round(float(raw_vol) * 100))))
                except (TypeError, ValueError):
                    vol_pct = None
            if st.attributes.get("is_volume_muted") is not None:
                is_muted = bool(st.attributes.get("is_volume_muted"))
            if vol_pct is not None and s_val not in ("unavailable", "unknown"):
                badge_state = f"{s_val.capitalize()} {vol_pct}%"

        sup_feat = int(st.attributes.get("supported_features") or 0)
        supports_set_pos = bool(sup_feat & 4) if domain == "cover" else False
        fan_sup_pct = bool(sup_feat & 1) if domain == "fan" else False
        fan_sup_preset = bool(sup_feat & 8) if domain == "fan" else False
        fan_presets = list(st.attributes.get("preset_modes") or []) if domain == "fan" else []
        fan_pct_step = float(st.attributes.get("percentage_step") or 0) if domain == "fan" else 0.0
        fan_speed_count = (
            max(2, min(12, int(round(100.0 / fan_pct_step)))) if (fan_sup_pct and fan_pct_step > 0)
            else (len(fan_presets) if fan_presets else None)
        ) if domain == "fan" else None
        is_virt_3d = bool(
            eid.startswith(("cover.miboxer_3d_", "cover.twincraft_", "light.miboxer_3d_", "light.twincraft_", "fan.miboxer_3d_", "fan.twincraft_", "climate.miboxer_3d_", "climate.twincraft_", "switch.miboxer_3d_", "switch.twincraft_", "lock.miboxer_3d_", "lock.twincraft_", "valve.miboxer_3d_", "valve.twincraft_", "media_player.miboxer_3d_", "media_player.twincraft_"))
            or re.search(r"(?:^|_)virtual_z\d|(?:^|\.)virtual_", eid, re.I)
            or re.search(r"^\[(Virtual|TwinCraft|3D|Showcase|HB Showcase)\]", friendly, re.I)
        )
        is_voice_bridge = bool(
            (source == "google_sh" and platform != "cast")
            or re.search(r"^\[(ASH|GSH)\]", friendly, re.I)
            or re.search(r"^(light|cover|fan|climate|switch|lock|humidifier|media_player)\.(ash|gsh)_", eid, re.I)
            or re.search(r"(?:Alexa Smart Home 3D|Google Smart Home \(Bulk Group\))", friendly, re.I)
        )
        is_wha_group = bool(
            domain == "media_player"
            and re.search(r"(?:_wha\b|\bwha\b|\beverywhere\b|firetvwha|this_device)", f"{eid} {friendly}", re.I)
        )
        is_real_alexa_appliance = bool(
            not is_virt_3d
            and not is_voice_bridge
            and (
                (domain == "climate" and not re.search(r"^\[(ASH|GSH)\]", friendly, re.I))
                or (
                    domain == "media_player"
                    and platform in ("alexa_devices", "alexa_media", "cast")
                    and not is_wha_group
                )
            )
        )
        if re.search(r"^(?:Amazon\s+Alexa\s+Smart\s+Home\s*\(Bulk\s+Group\)\s*)?\[Alexa\]\s*", friendly, re.I):
            friendly = re.sub(r"^(?:Amazon\s+Alexa\s+Smart\s+Home\s*\(Bulk\s+Group\)\s*)?\[Alexa\]\s*", "", friendly, flags=re.I).strip() or friendly
        media_platform = ""
        if domain == "media_player":
            if platform == "sonos":
                media_platform = "sonos"
            elif platform in ("alexa_devices", "alexa_media"):
                media_platform = "alexa"
            elif platform == "cast":
                media_platform = "cast"
            else:
                media_platform = platform or source
        is_miboxer_light = bool(
            domain == "light" and (
                eid.startswith("light.milight_hub_")
                or (platform == DOMAIN and not is_virt_3d)
                or eid in ("light.all_lights", "light.indoor_lights", "light.outdoor_lights")
            )
        )
        is_mapped = eid in mapped_eids
        real_power_w = _extract_real_power_w(st.attributes) if domain == "switch" else None

        # Detect parent entity & classify "Other" (assistants, diagnostics/config, child sub-settings)
        parent_eid: str | None = None
        parent_doms = dev_parent_domains.get(dev_id, set()) if dev_id else set()
        if domain == "switch":
            if dev_id and dev_id in dev_media_parent:
                parent_eid = dev_media_parent[dev_id]
            elif not (parent_doms - {"media_player"}) and not re.search(r"security_camera|_(flip|motion|video|recording|infrared|night_vision|siren|privacy|osd|ptz|watermark)", f"{eid} {friendly}", re.I):
                if re.search(r"(crossfade|loudness|tv_autoplay|ungroup|night_sound|speech_enhancement|status_light|touch_controls|surround)", f"{eid} {friendly}", re.I):
                    obj_sw = eid.split(".", 1)[1].lower()
                    for pfx, mp_eid in media_prefix_parent:
                        if obj_sw.startswith(pfx + "_"):
                            parent_eid = mp_eid
                            break

        other_reason: str | None = None
        if not is_mapped:
            if domain == "climate" and not is_virt_3d and not is_voice_bridge:
                # Guaranteed climate curation: keep real AC units visible even if temporarily unavailable
                other_reason = None
            elif ent_cat in ("config", "diagnostic"):
                other_reason = f"entity_category:{ent_cat}"
            elif hidden_by or disabled_by:
                other_reason = "hidden_or_disabled"
            elif domain == "switch" and (parent_eid or bool(parent_doms)):
                other_reason = "child_sub_setting"
            elif is_wha_group:
                other_reason = "voice_assistant"
            elif domain == "media_player" and platform in ("alexa_devices", "alexa_media", "cast") and s_val in ("unavailable", "unknown"):
                other_reason = "voice_assistant"
            elif is_voice_bridge:
                other_reason = "voice_assistant"
            elif is_real_alexa_appliance:
                other_reason = None
            elif platform == "alexa_devices" or _OTHER_ASSISTANT_RE.search(f"{eid} {friendly}"):
                other_reason = "voice_assistant"
            elif _OTHER_HELPER_RE.search(f"{eid} {friendly}"):
                other_reason = "helper_toggle"
            elif is_light_effect_speed_helper:
                other_reason = "light_effect_speed_helper"
            elif is_fan_helper:
                other_reason = "fan_helper"

        is_other = bool(other_reason)
        if is_virt_3d:
            curated_rank = 90
        elif is_mapped:
            curated_rank = 0
        elif is_other:
            curated_rank = 80
        elif domain == "cover":
            curated_rank = 1
        elif domain == "fan":
            curated_rank = 2
        elif domain == "climate":
            curated_rank = 3
        elif domain == "light":
            curated_rank = 4
        elif domain == "switch":
            curated_rank = 5
        elif domain == "lock":
            curated_rank = 6
        elif domain == "media_player":
            curated_rank = 7
        else:
            curated_rank = 20

        _cap_keys = (
            "supported_features", "device_class", "preset_modes", "preset_mode",
            "percentage", "percentage_step", "oscillating", "direction",
            "supported_color_modes", "color_mode", "min_color_temp_kelvin",
            "max_color_temp_kelvin", "color_temp_kelvin", "brightness",
            "rgb_color", "hs_color", "effect_list", "effect",
            "current_position", "current_tilt_position",
            "hvac_modes", "fan_modes", "fan_mode", "swing_modes", "swing_mode",
            "swing_horizontal_modes", "swing_horizontal_mode", "preset_modes", "preset_mode",
            "hvac_action", "hvac_mode_active",
            "min_temp", "max_temp", "target_temp_step", "current_temperature",
            "temperature", "humidity", "current_humidity",
            "volume_level", "is_volume_muted", "source_list", "source", "media_title",
            "media_artist", "media_album_name", "media_channel", "media_content_type",
            "app_name", "app_id", "media_series_title", "media_season", "media_episode",
            "media_image_url", "queue_position", "queue_size", "media_playlist",
            "entity_picture", "entity_picture_local", "group_members", "shuffle", "repeat",
        )
        _safe_attrs: dict[str, Any] = {}
        for _ck in _cap_keys:
            if _ck in st.attributes and st.attributes.get(_ck) is not None:
                _cv = st.attributes.get(_ck)
                if isinstance(_cv, (str, int, float, bool)):
                    _safe_attrs[_ck] = _cv
                elif isinstance(_cv, (list, tuple)):
                    _safe_attrs[_ck] = [str(x) if not isinstance(x, (str, int, float, bool)) else x for x in _cv]
                else:
                    _safe_attrs[_ck] = str(_cv)

        t_rec: dict[str, Any] = {
            "key": eid,
            "entity_id": eid,
            "name": friendly,
            "room": room_name,
            "kind": domain,
            "category": cat,
            "accentRgb": rgb,
            "source": source,
            "sourceBadge": badge,
            "state": s_val,
            "statusBadge": badge_state,
            "device_class": st.attributes.get("device_class") or "",
            "supported_features": sup_feat,
            "supports_set_position": supports_set_pos,
            "is_timed_rf_default": (domain == "cover" and not supports_set_pos),
            "attributes": _safe_attrs,
            "isVirtual3d": is_virt_3d,
            "is_miboxer_light": is_miboxer_light,
            "device_id": dev_id,
            "device_name": device_name,
            "device_model": device_model,
            "device_manufacturer": device_manufacturer,
            "unique_id": str(uid or "").strip(),
            "platform": platform,
            "media_platform": media_platform if domain == "media_player" else None,
            "entity_category": ent_cat,
            "hidden_by": hidden_by,
            "disabled_by": disabled_by,
            "is_mapped": is_mapped,
            "is_other_entity": is_other,
            "other_reason": other_reason,
            "parent_entity_id": parent_eid,
            "curated_rank": curated_rank,
            "power_w": real_power_w,
            "_is_registered": bool(e_entry),
            "_is_restored": bool(st.attributes.get("restored")),
            "sub_controls": [] if domain in ("media_player", "climate") else None,
            "controls": _build_controls_for_state(domain, st),
        }
        if domain == "fan":
            t_rec["supports_set_percentage"] = fan_sup_pct
            t_rec["supports_preset_mode"] = fan_sup_preset
            t_rec["supports_oscillate"] = bool(sup_feat & 2)
            t_rec["supports_direction"] = bool(sup_feat & 4)
            t_rec["percentage_step"] = fan_pct_step if fan_pct_step > 0 else None
            t_rec["speed_count"] = fan_speed_count
            t_rec["preset_modes"] = fan_presets
            t_rec["preset_mode"] = st.attributes.get("preset_mode")
            t_rec["oscillating"] = st.attributes.get("oscillating")
            t_rec["direction"] = st.attributes.get("direction")
            t_rec["percentage"] = st.attributes.get("percentage")
        elif domain == "cover":
            t_rec["current_position"] = st.attributes.get("current_position")
            t_rec["current_tilt_position"] = st.attributes.get("current_tilt_position")
            t_rec["supports_stop"] = bool(sup_feat & 8)
            t_rec["supports_tilt"] = bool(sup_feat & (16 | 32 | 128))
        elif domain == "light":
            for _lk in ("supported_color_modes", "color_mode", "min_color_temp_kelvin", "max_color_temp_kelvin", "color_temp_kelvin", "brightness", "rgb_color", "hs_color", "effect_list", "effect"):
                if _lk in _safe_attrs:
                    t_rec[_lk] = _safe_attrs[_lk]
        elif domain == "climate":
            t_rec["current_temperature"] = st.attributes.get("current_temperature")
            t_rec["temperature"] = st.attributes.get("temperature")
            t_rec["hvac_mode"] = s_val
            for _ck2 in ("hvac_modes", "fan_modes", "fan_mode", "swing_modes", "swing_mode", "swing_horizontal_modes", "swing_horizontal_mode", "preset_modes", "preset_mode", "hvac_action", "hvac_mode_active", "min_temp", "max_temp", "target_temp_step"):
                if _ck2 in _safe_attrs:
                    t_rec[_ck2] = _safe_attrs[_ck2]
            if "current_humidity" in _safe_attrs:
                t_rec["humidity"] = _safe_attrs["current_humidity"]
            elif "humidity" in _safe_attrs:
                t_rec["humidity"] = _safe_attrs["humidity"]
        elif domain == "media_player":
            t_rec["volume_level"] = vol_pct
            t_rec["is_volume_muted"] = is_muted
            t_rec["media_title"] = st.attributes.get("media_title")
            t_rec["media_artist"] = st.attributes.get("media_artist")
            t_rec["media_album_name"] = st.attributes.get("media_album_name")
            t_rec["media_channel"] = st.attributes.get("media_channel")
            t_rec["media_content_type"] = st.attributes.get("media_content_type")
            t_rec["media_series_title"] = st.attributes.get("media_series_title")
            t_rec["app_name"] = st.attributes.get("app_name")
            t_rec["app_id"] = st.attributes.get("app_id")
            t_rec["media_image_url"] = st.attributes.get("media_image_url")
            t_rec["queue_position"] = st.attributes.get("queue_position")
            t_rec["queue_size"] = st.attributes.get("queue_size")
            t_rec["media_playlist"] = st.attributes.get("media_playlist")
            t_rec["media_source"] = st.attributes.get("source")
            t_rec["entity_picture"] = st.attributes.get("entity_picture_local") or st.attributes.get("entity_picture") or st.attributes.get("media_image_url")
            t_rec["entity_picture_local"] = st.attributes.get("entity_picture_local")
            _gm_raw = st.attributes.get("group_members")
            t_rec["group_members"] = [str(m) for m in (_gm_raw if isinstance(_gm_raw, (list, tuple)) else []) if m]
            t_rec["shuffle"] = st.attributes.get("shuffle")
            t_rec["repeat"] = st.attributes.get("repeat")
            if "source_list" in _safe_attrs:
                t_rec["source_list"] = _safe_attrs["source_list"]
            if "source" in _safe_attrs:
                t_rec["source_active"] = _safe_attrs["source"]
        elif domain == "select":
            opts = [str(x).strip() for x in (st.attributes.get("options") or []) if x is not None and str(x).strip()]
            t_rec["options"] = opts
            t_rec["isFanHelper"] = is_fan_helper
            t_rec["speed_count"] = max(2, len(opts)) if opts else 6
            t_rec["supports_preset_mode"] = True
            t_rec["preset_modes"] = opts
            if dev_id and dev_id in fan_device_ids and 2 <= len(opts) <= 12:
                _spec = 2 if _fan_speed_specific_re.search(f"{eid} {friendly}") else 0
                _om = 2 if sum(1 for o in opts if _speed_opt_re.match(o)) >= max(2, len(opts) - 1) else 0
                _sc = _spec + _om
                prev_s = dev_fan_speed_sibling.get(dev_id)
                if _sc > 0 and (not prev_s or _sc > prev_s[0] or (_sc == prev_s[0] and eid < prev_s[1])):
                    dev_fan_speed_sibling[dev_id] = (_sc, eid, t_rec)
        elif domain == "number":
            import math as _math
            try:
                n_min = float(st.attributes.get("min") if st.attributes.get("min") is not None else 0)
                n_max = float(st.attributes.get("max") if st.attributes.get("max") is not None else 100)
                n_step = float(st.attributes.get("step") if st.attributes.get("step") is not None else 1)
                if not (_math.isfinite(n_min) and _math.isfinite(n_max) and _math.isfinite(n_step) and n_step > 0 and n_max > n_min):
                    raise ValueError("invalid range")
                n_steps_cnt = int(round((n_max - n_min) / n_step)) + 1
            except (TypeError, ValueError, OverflowError):
                n_min, n_max, n_step, n_steps_cnt = 0.0, 100.0, 1.0, 0
            t_rec["min"] = n_min
            t_rec["max"] = n_max
            t_rec["step"] = n_step
            t_rec["isFanHelper"] = is_fan_helper
            t_rec["isLightEffectSpeedHelper"] = is_light_effect_speed_helper
            t_rec["speed_count"] = max(2, min(12, n_steps_cnt)) if n_steps_cnt > 0 else 6
            if is_light_effect_speed_helper and dev_id and dev_id in light_device_ids:
                dev_light_effect_speed_sibling[dev_id] = t_rec
            elif dev_id and dev_id in fan_device_ids and 2 <= n_steps_cnt <= 12 and n_step > 0:
                _spec = 2 if _fan_speed_specific_re.search(f"{eid} {friendly}") else 0
                _sc = _spec + 1
                prev_n = dev_fan_speed_sibling.get(dev_id)
                if _sc > 0 and (not prev_n or _sc > prev_n[0] or (_sc == prev_n[0] and eid < prev_n[1])):
                    dev_fan_speed_sibling[dev_id] = (_sc, eid, t_rec)
        out.append(t_rec)
        by_eid[eid] = t_rec

    # Stitch sibling number.*_effect_speed entities onto light.* targets (e.g. WiZ 10..200)
    import math as _math_fx
    for item in out:
        if item.get("kind") != "light":
            continue
        d_id = item.get("device_id")
        if not d_id or d_id not in dev_light_effect_speed_sibling:
            continue
        sib = dev_light_effect_speed_sibling[d_id]
        raw_s = str(sib.get("state") or "").strip().lower()
        item["effect_speed_entity_id"] = sib["entity_id"]
        item["effect_speed_min"] = sib.get("min", 10)
        item["effect_speed_max"] = sib.get("max", 200)
        item["effect_speed_step"] = sib.get("step", 1)
        avail = raw_s not in ("unavailable", "unknown", "")
        item["effect_speed_available"] = avail
        if avail:
            try:
                fv = float(sib.get("state"))
                item["effect_speed_val"] = int(round(fv)) if (_math_fx.isfinite(fv) and abs(fv - round(fv)) < 1e-4) else (fv if _math_fx.isfinite(fv) else None)
            except (TypeError, ValueError):
                item["effect_speed_val"] = None
        else:
            item["effect_speed_val"] = None
        sib["is_other_entity"] = True
        sib["other_reason"] = "stitched_light_effect_speed"
        sib["parent_entity_id"] = item["entity_id"]

    # Stitch sibling select.*/number.* speed entities onto fan.* targets lacking SET_SPEED (sf & 1)
    for item in out:
        if item.get("kind") != "fan":
            continue
        if int(item.get("supported_features") or 0) & 1:
            continue
        d_id = item.get("device_id")
        if not d_id or d_id not in dev_fan_speed_sibling:
            continue
        _, _, sib = dev_fan_speed_sibling[d_id]
        sib_dom = str(sib.get("kind") or "")
        if sib_dom == "select":
            sib_opts = [str(o) for o in (sib.get("options") or []) if str(o).strip()]
        elif sib_dom == "number":
            n_min = float(sib.get("min") if sib.get("min") is not None else 1)
            n_max = float(sib.get("max") if sib.get("max") is not None else 6)
            n_step = float(sib.get("step") if sib.get("step") is not None else 1)
            vals: list[str] = []
            cur_v = n_min
            while cur_v <= n_max + 1e-6 and len(vals) < 13:
                vals.append(str(int(round(cur_v))) if abs(cur_v - round(cur_v)) < 1e-4 else f"{cur_v:g}")
                cur_v += max(n_step, 0.01)
            sib_opts = vals
            item["speed_min"] = n_min
            item["speed_max"] = n_max
            item["speed_step"] = n_step
        else:
            sib_opts = []
        if 2 <= len(sib_opts) <= 12:
            item["speed_entity_id"] = sib["entity_id"]
            item["speed_entity_domain"] = sib_dom
            item["speed_options"] = sib_opts
            item["current_speed_value"] = sib.get("state")
            item["speed_count"] = len(sib_opts)
            sib["is_other_entity"] = True
            sib["other_reason"] = "stitched_fan_speed"
            sib["parent_entity_id"] = item["entity_id"]

    # Fold child switches onto their parent media_player tile as sub_controls
    for item in out:
        p_eid = item.get("parent_entity_id")
        if p_eid and p_eid in by_eid and by_eid[p_eid].get("kind") == "media_player":
            sub_list = by_eid[p_eid].setdefault("sub_controls", [])
            sub_eid = item["entity_id"]
            sub_name = item["name"]
            sub_list.append({
                "entity_id": sub_eid,
                "label": sub_name,
                "shortLabel": _short_sub_label(sub_name, sub_eid),
                "state": item["state"],
                "isOn": str(item["state"]).lower() == "on",
                "useful": bool(_USEFUL_AUDIO_SUB_RE.search(f"{sub_eid} {sub_name}")),
            })

    # Stitch sibling Gree / AC switches onto parent climate.* tile (never from shared Bulk Groups)
    _climate_sub_re = re.compile(r"(?:panel[_\s-]*light|display|quiet|turbo|x[_\s-]*fan|health|sleep|beep|fresh[_\s-]*air|\beco\b|\bion\b|auto[_\s-]*clean|anti[_\s-]*freeze|light)", re.I)
    _dev_climate_parent: dict[str, list[dict[str, Any]]] = {}
    _dev_all_doms: dict[str, set[str]] = {}
    for item in out:
        did_c = item.get("device_id")
        if not did_c:
            continue
        _dev_all_doms.setdefault(did_c, set()).add(str(item.get("kind") or ""))
        if item.get("kind") == "climate" and not item.get("isVirtual3d"):
            _dev_climate_parent.setdefault(did_c, []).append(item)
    for item in out:
        if item.get("kind") != "switch" or item.get("is_mapped"):
            continue
        did_s = item.get("device_id")
        if not did_s or did_s not in _dev_climate_parent:
            continue
        cl_parents = _dev_climate_parent[did_s]
        if len(cl_parents) != 1:
            continue
        cl_p = cl_parents[0]
        # Guard: skip bulk multi-device groups (e.g. "Amazon Alexa Smart Home (Bulk Group)")
        dev_name_chk = f"{cl_p.get('device_name', '')} {cl_p.get('device_model', '')} {cl_p.get('device_manufacturer', '')}"
        if re.search(r"bulk\s*group|smart\s*home.*group", dev_name_chk, re.I) or bool(_dev_all_doms.get(did_s, set()) - {"climate", "switch", "sensor", "binary_sensor", "select", "number"}):
            continue
        hay_s = f"{item.get('entity_id', '')} {item.get('name', '')}"
        if not _climate_sub_re.search(hay_s):
            continue
        sub_list_c = cl_p.setdefault("sub_controls", [])
        if not any(sc.get("entity_id") == item["entity_id"] for sc in sub_list_c):
            raw_lbl = str(item.get("name") or item["entity_id"])
            p_nm = str(cl_p.get("name") or "")
            short_c = re.sub(rf"^{re.escape(p_nm)}\s*[-:·]?\s*", "", raw_lbl, flags=re.I).strip() or raw_lbl
            sub_list_c.append({
                "entity_id": item["entity_id"],
                "label": raw_lbl,
                "shortLabel": short_c,
                "state": item["state"],
                "isOn": str(item["state"]).lower() == "on",
                "useful": True,
            })
            item["is_other_entity"] = True
            item["other_reason"] = "child_sub_setting"
            item["parent_entity_id"] = cl_p["entity_id"]

    # Sonos / multi-room group coordinator metadata & artwork fallback
    _media_inherit_keys = (
        "media_title", "media_artist", "media_album_name", "media_channel",
        "media_content_type", "media_series_title", "app_name", "app_id",
        "media_image_url", "queue_position", "queue_size", "media_playlist",
        "entity_picture", "entity_picture_local",
        "media_source", "source_active",
    )
    for item in out:
        if item.get("kind") != "media_player":
            continue
        gm = item.get("group_members") or []
        if len(gm) > 1:
            coord_eid = str(gm[0])
            coord = by_eid.get(coord_eid)
            item["group_coordinator"] = coord_eid
            item["group_size"] = len(gm)
            item["group_member_names"] = [
                str(by_eid[m]["name"]) if m in by_eid else m.split(".", 1)[-1].replace("_", " ").title()
                for m in gm
            ]
            if coord and coord_eid != item.get("entity_id"):
                item_attrs = item.setdefault("attributes", {})
                coord_attrs = coord.get("attributes") if isinstance(coord.get("attributes"), dict) else {}
                for mk in _media_inherit_keys:
                    if not item.get(mk) and coord.get(mk):
                        item[mk] = coord.get(mk)
                    attr_k = "source" if mk in ("media_source", "source_active") else mk
                    if not item_attrs.get(attr_k) and coord_attrs.get(attr_k):
                        item_attrs[attr_k] = coord_attrs.get(attr_k)
        elif len(gm) == 1:
            item["group_coordinator"] = str(gm[0])
            item["group_size"] = 1
            item["group_member_names"] = [str(item.get("name") or gm[0])]

    # Deduplicate unregistered shadow / restored-ghost duplicate states against registered live entities
    _live_by_dom_name: dict[tuple[str, str], dict[str, Any]] = {}
    _live_by_base_eid: dict[str, dict[str, Any]] = {}
    for _cand in out:
        _c_eid = str(_cand.get("entity_id") or "").lower()
        _c_dom = str(_cand.get("kind") or "")
        _c_nm = re.sub(r"\s+", " ", str(_cand.get("name") or "").strip().lower())
        _c_unavail = str(_cand.get("state") or "").lower() in ("unavailable", "unknown")
        if _cand.get("_is_registered") and not (_cand.get("_is_restored") and _c_unavail):
            _live_by_dom_name.setdefault((_c_dom, _c_nm), _cand)
            _base_eid = re.sub(r"_\d+$", "", _c_eid)
            _live_by_base_eid.setdefault(_base_eid, _cand)
    _deduped_out: list[dict[str, Any]] = []
    for _cand in out:
        _c_eid = str(_cand.get("entity_id") or "").lower()
        _c_dom = str(_cand.get("kind") or "")
        _c_nm = re.sub(r"\s+", " ", str(_cand.get("name") or "").strip().lower())
        _c_unavail = str(_cand.get("state") or "").lower() in ("unavailable", "unknown")
        _base_eid = re.sub(r"_\d+$", "", _c_eid)
        _is_ghost = (not _cand.get("_is_registered")) or (bool(_cand.get("_is_restored")) and _c_unavail)
        if _is_ghost:
            _sib = _live_by_dom_name.get((_c_dom, _c_nm)) or _live_by_base_eid.get(_base_eid)
            if _sib and _sib.get("entity_id") != _cand.get("entity_id"):
                continue
        _cand.pop("_is_registered", None)
        _cand.pop("_is_restored", None)
        _deduped_out.append(_cand)
    out = _deduped_out

    out.sort(key=lambda x: (
        1 if x.get("isVirtual3d") else 0,
        1 if x.get("is_other_entity") else 0,
        int(x.get("curated_rank", 20)),
        1 if str(x.get("state") or "").lower() in ("unavailable", "unknown") else 0,
        str(x.get("name") or "").lower(),
    ))
    return out


def _rules_path(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", f"{DOMAIN}_smart_rules.json"))


def _folded_path(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", f"{DOMAIN}_folded_external_devices.json"))


def load_smart_rules(hass: HomeAssistant) -> list[dict[str, Any]]:
    p = _rules_path(hass)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, list):
                return d
        except Exception:
            pass
    return []


def save_smart_rules(hass: HomeAssistant, rules: list[dict[str, Any]]) -> None:
    p = _rules_path(hass)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rules, indent=2), encoding="utf-8")


def load_folded_devices(hass: HomeAssistant) -> list[dict[str, Any]]:
    p = _folded_path(hass)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, list):
                return d
        except Exception:
            pass
    return []


def save_folded_devices(hass: HomeAssistant, devs: list[dict[str, Any]]) -> None:
    p = _folded_path(hass)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(devs, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Direct Plain-HA Amazon Alexa Smart Home GraphQL Session, Discovery & Control
# ---------------------------------------------------------------------------

BRAND_TO_NATIVE_HA_DOMAINS: dict[str, set[str]] = {
    "google nest": {"nest"},
    "nest": {"nest"},
    "chromecast": {"cast"},
    "wiz": {"wiz"},
    "tuya": {"tuya", "localtuya", "tuya_local"},
    "smart life": {"tuya", "localtuya", "tuya_local"},
    "gree": {"gree"},
    "ewpe": {"gree"},
    "dyson": {"dyson", "dyson_local", "dyson_cloud"},
    "meross": {"meross_lan", "meross_cloud"},
    "hisense": {"hisense_tv", "vidaa"},
    "broadlink": {"broadlink"},
    "philips": {"hue"},
    "signify": {"hue"},
    "hue": {"hue"},
    "lifx": {"lifx"},
    "shelly": {"shelly"},
    "tp-link": {"tplink"},
    "kasa": {"tplink"},
    "tapo": {"tplink"},
    "govee": {"govee_light_local", "govee_ble"},
    "switchbot": {"switchbot", "switchbot_cloud"},
    "yeelight": {"yeelight"},
    "nanoleaf": {"nanoleaf"},
    "ikea": {"tradfri", "dirigera"},
    "sensibo": {"sensibo"},
    "ecobee": {"ecobee"},
}


def get_installed_native_domains(hass: HomeAssistant) -> set[str]:
    """Return active non-studio integration domains currently configured in Home Assistant."""
    ignore = {
        DOMAIN, "alexa_devices", "sun", "backup", "analytics", "go2rtc", "shopping_list",
        "google_translate", "radio_browser", "met", "upnp", "marketplace", "bluetooth", "thread",
    }
    return {
        e.domain.lower()
        for e in hass.config_entries.async_entries()
        if e.domain and e.domain.lower() not in ignore and e.disabled_by is None
    }


def normalize_alexa_brand_key(mfg: str, desc: str = "") -> str:
    low = f"{mfg} {desc}".lower()
    for token, label in (
        ("wiz", "WiZ"),
        ("tuya", "Tuya"),
        ("smart life", "Tuya"),
        ("gree", "GREE Smart Home"),
        ("dyson", "Dyson"),
        ("meross", "meross"),
        ("hisense", "Hisense Smart TV"),
        ("hue", "Philips Hue"),
        ("lifx", "LIFX"),
        ("shelly", "Shelly"),
        ("tapo", "TP-Link"),
        ("kasa", "TP-Link"),
        ("tp-link", "TP-Link"),
        ("govee", "Govee"),
        ("switchbot", "SwitchBot"),
    ):
        if token in low:
            return label
    clean = (mfg or "Other Alexa Skill").strip()
    return clean or "Other Alexa Skill"


def matching_native_ha_domain(brand_label: str, mfg: str, desc: str, installed_domains: set[str]) -> str | None:
    hay = f"{brand_label} {mfg} {desc}".lower()
    for keyword, dom_set in BRAND_TO_NATIVE_HA_DOMAINS.items():
        if keyword in hay:
            hit = dom_set & installed_domains
            if hit:
                return sorted(hit)[0]
    return None


def get_studio_sync_preferences(hass: HomeAssistant) -> dict[str, Any]:
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        return {
            "alexa_sync_mode": "smart_auto",
            "alexa_allowed_brands": [],
            "google_sync_mode": "smart_auto",
            "google_allowed_brands": [],
            "google_seed_json": "",
            "include_virtual_sandboxes": True,
        }
    ent = entries[0]
    merged = {**(ent.data or {}), **(ent.options or {})}
    return {
        "alexa_sync_mode": str(merged.get("alexa_sync_mode") or "smart_auto"),
        "alexa_allowed_brands": list(merged.get("alexa_allowed_brands") or []),
        "google_sync_mode": str(merged.get("google_sync_mode") or "smart_auto"),
        "google_allowed_brands": list(merged.get("google_allowed_brands") or []),
        "google_seed_json": str(merged.get("google_seed_json") or ""),
        "include_virtual_sandboxes": bool(merged.get("include_virtual_sandboxes", True)),
    }


def _gsh_seeds_path(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", f"{DOMAIN}_gsh_seed_devices.json"))


def _decode_jwt_sub(token: str) -> str | None:
    try:
        parts = str(token or "").split(".")
        if len(parts) >= 2:
            b64 = parts[1] + "=" * (-len(parts[1]) % 4)
            payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8", "ignore"))
            return str(payload.get("id") or payload.get("sub") or "") or None
    except Exception:
        pass
    return None


def get_ecosystem_account_summary(hass: HomeAssistant) -> dict[str, Any]:
    """Build rich Amazon Alexa & Google Smart Home linked-account metadata for UI headers & ConfigFlow."""
    installed_native = sorted(get_installed_native_domains(hass))
    folded: list[dict[str, Any]] = (hass.data.get(DOMAIN) or {}).get("_folded_devices") or []

    # 1. Amazon Alexa Account Details
    alexa_entries = hass.config_entries.async_entries("alexa_devices")
    alx_linked = bool(alexa_entries)
    alx_email = ""
    alx_site = "amazon.co.uk"
    alx_cid = ""
    if alexa_entries:
        ae = alexa_entries[0]
        alx_email = str(ae.title or (ae.data or {}).get("username") or "")
        ld = (ae.data or {}).get("login_data") or {}
        alx_site = str(ld.get("site") or "amazon.co.uk").replace("https://", "").replace("www.", "").strip("/")
        alx_cid = str(ld.get("account_customer_id") or "")
    alx_cloud_count = sum(1 for d in folded if d.get("ecosystem") == "alexa_sh" and d.get("alexa_endpoint_id"))
    alx_sandbox_count = sum(1 for d in folded if d.get("ecosystem") == "alexa_sh" and not d.get("alexa_endpoint_id"))

    # 2. Google Smart Home Account Details (HA google_assistant_sdk / nest / cast + linked OAuth ID)
    ga_entries = hass.config_entries.async_entries("google_assistant_sdk")
    nest_entries = hass.config_entries.async_entries("nest")
    cast_entries = hass.config_entries.async_entries("cast")

    gsh_oauth_id = ""
    for hb_p in ("/var/lib/homebridge/config.json",):
        try:
            if Path(hb_p).exists():
                hb_c = json.loads(Path(hb_p).read_text(encoding="utf-8"))
                for pl in (hb_c.get("platforms") or []):
                    if pl.get("platform") == "google-smarthome" and pl.get("token"):
                        gsh_oauth_id = _decode_jwt_sub(pl["token"]) or ""
                        break
        except Exception:
            pass

    gsh_title = ""
    if ga_entries:
        gsh_title = str(ga_entries[0].title or "Google Assistant SDK")
    elif nest_entries:
        gsh_title = str(nest_entries[0].title or "Google Nest SDM")
    elif gsh_oauth_id:
        gsh_title = gsh_oauth_id
    elif cast_entries:
        gsh_title = f"Google Cast ({len(cast_entries)} LAN)"

    gsh_linked = bool(ga_entries or nest_entries or gsh_oauth_id or cast_entries)
    gsh_real_count = sum(1 for d in folded if d.get("ecosystem") == "google_sh" and not str(d.get("bridge_endpoint") or "").endswith(":8590"))
    gsh_sandbox_count = sum(1 for d in folded if d.get("ecosystem") == "google_sh" and str(d.get("bridge_endpoint") or "").endswith(":8590"))

    return {
        "installed_native": installed_native,
        "duplex_health": hass.data.get("milight_remote_studio_duplex_health", {}),
        "alexa": {
            "linked": alx_linked,
            "account": alx_email or "Not signed in",
            "site": alx_site,
            "customer_id": alx_cid,
            "imported_real": alx_cloud_count,
            "imported_sandbox": alx_sandbox_count,
            "id_display": f"{alx_email} ({alx_site})" if alx_email else "Link via HA Alexa Devices",
        },
        "google": {
            "linked": gsh_linked,
            "account": gsh_title or "Not linked yet",
            "oauth_id": gsh_oauth_id,
            "has_assistant_sdk": hass.services.has_service("google_assistant_sdk", "send_text_command"),
            "has_nest_sdm": bool(nest_entries),
            "has_cast": bool(cast_entries),
            "imported_real": gsh_real_count,
            "imported_sandbox": gsh_sandbox_count,
            "id_display": gsh_oauth_id or gsh_title or "Link Google Assistant SDK / Nest",
        },
    }


def _load_gsh_candidate_seeds(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Collect controllable Works-with-Google / Nest SDM / GSH manifest devices for Plain-HA Gap-Fill."""
    prefs = get_studio_sync_preferences(hass)
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _push(raw: dict[str, Any], src: str) -> None:
        if not isinstance(raw, dict):
            return
        did = str(raw.get("id") or _slugify(str(raw.get("name") or "")))
        nm = str(raw.get("name") or "").strip()
        if not did or not nm or did in seen_ids:
            return
        seen_ids.add(did)
        item = dict(raw)
        item.setdefault("source", src)
        candidates.append(item)

    # 1. Inline JSON seeds configured in HA OptionsFlow / ConfigFlow
    raw_json = prefs.get("google_seed_json", "").strip()
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                for x in parsed:
                    _push(x, "ha_options")
        except Exception as exc:
            _LOGGER.warning("Invalid google_seed_json in options: %s", exc)

    # 2. Persisted HA storage file (.storage/milight_remote_studio_gsh_seed_devices.json)
    sp = _gsh_seeds_path(hass)
    if sp.exists():
        try:
            arr = json.loads(sp.read_text(encoding="utf-8"))
            if isinstance(arr, list):
                for x in arr:
                    _push(x, "ha_storage")
        except Exception:
            pass

    # 3. Any persisted gsh-duplex-inventory.json on the host if mounted/accessible
    for inv_p in ("/var/lib/homebridge/persist/gsh-duplex-inventory.json",):
        try:
            if Path(inv_p).exists():
                inv = json.loads(Path(inv_p).read_text(encoding="utf-8"))
                for x in (inv.get("inbound") or []):
                    _push(x, "gsh_inbound")
        except Exception:
            pass

    return candidates


def _map_gsh_seed_to_ha(seed: dict[str, Any]) -> dict[str, Any] | None:
    """Convert a Google Smart Home / Nest SDM / Works-with-Google seed record into a native HA entity spec."""
    raw_name = str(seed.get("name") or "").strip()
    if not raw_name:
        return None
    mfg = str(seed.get("manufacturer") or "Google Home").strip()
    mdl = str(seed.get("model") or "Works with Google").strip()
    raw_cat = str(seed.get("category") or seed.get("type") or "SWITCH").upper().replace("ACTION.DEVICES.TYPES.", "")

    if any(skip in raw_cat for skip in ("SPEAKER", "DISPLAY", "CHROMECAST", "SCENE", "CAMERA", "DOORBELL", "_SENSOR")):
        return None
    low_mfg = mfg.lower()
    if any(loop_tok in low_mfg for loop_tok in ("you-automate", "miboxer", "milight", "homebridge", "broadlink")):
        return None

    bkey = normalize_alexa_brand_key(mfg, mdl) if mfg.lower() != "google home" else "Google Home"
    slug = _slugify(raw_name)
    st_in = seed.get("state") if isinstance(seed.get("state"), dict) else {}
    is_on = bool(st_in.get("on", False))

    domain = "switch"
    st_val = "on" if is_on else "off"
    attrs: dict[str, Any] = {
        "external_ecosystem": "google_sh",
        "gsh_device_id": str(seed.get("id") or slug),
        "manufacturer": mfg,
        "model": mdl,
        "brand_group": bkey,
    }
    if seed.get("executeWebhookUrl"):
        attrs["gsh_webhook_url"] = str(seed["executeWebhookUrl"])

    if any(k in raw_cat for k in ("THERMOSTAT", "AC_UNIT", "CLIMATE")):
        domain = "climate"
        t_mode = str(st_in.get("thermostatMode") or ("cool" if is_on else "off")).lower()
        st_val = t_mode if t_mode in ("off", "cool", "heat", "auto") else "off"
        attrs.update({
            "min_temp": 16,
            "max_temp": 30,
            "temperature": int(round(float(st_in.get("targetTempC") or 22))),
            "current_temperature": round(float(st_in.get("currentTempC") or 22), 1),
            "hvac_modes": ["off", "cool", "heat", "auto"],
            "hvac_mode_active": t_mode if t_mode != "off" else "cool",
        })
    elif any(k in raw_cat for k in ("FAN", "PURIFIER")):
        domain = "fan"
        max_spd = int(seed.get("maxSpeed") or 6)
        attrs.update({
            "max_speed": max_spd,
            "percentage": int(st_in.get("fanSpeedPct") or 50),
            "percentage_step": round(100.0 / float(max(2, max_spd)), 2),
        })
    elif "LIGHT" in raw_cat:
        domain = "light"
        has_color = bool(seed.get("hasColor", True))
        has_cct = bool(seed.get("hasCct", True))
        c_modes = (["hs"] if has_color else []) + (["color_temp"] if has_cct else [])
        if not c_modes:
            c_modes = ["brightness"]
        attrs.update({
            "has_color": has_color,
            "has_cct": has_cct,
            "has_brightness": True,
            "supported_color_modes": c_modes,
            "brightness": int(round((float(st_in.get("brightness") or 80) / 100.0) * 255.0)),
            "color_temp_kelvin": int(st_in.get("colorTempK") or 4000),
            "hs_color": [float(st_in.get("hue") or 0.0), float(st_in.get("saturation") or 0.0)],
        })
    elif any(k in raw_cat for k in ("BLIND", "CURTAIN", "SHUTTER", "GARAGE", "GATE")):
        domain = "cover"
        pos = int(st_in.get("openPercent") or (100 if is_on else 0))
        st_val = "open" if pos > 3 else "closed"
        attrs["current_position"] = pos
    elif "LOCK" in raw_cat:
        domain = "lock"
        st_val = "locked" if st_in.get("locked", True) else "unlocked"
    elif "HUMIDIFIER" in raw_cat:
        domain = "humidifier"
        attrs.update({"min_humidity": 30, "max_humidity": 80, "humidity": int(st_in.get("humidityPct") or 55)})

    return {
        "unique_id": f"mlrs_gsh_cloud_{_slugify(str(seed.get('id') or slug))[-24:]}",
        "entity_id": f"{domain}.google_{slug}",
        "name": f"[Google] {raw_name}",
        "room": str(seed.get("room") or "Whole Home"),
        "ecosystem": "google_sh",
        "state": st_val,
        "attributes": attrs,
        "gsh_device_id": str(seed.get("id") or slug),
        "voice_phrase_prefix": str(seed.get("voicePhrase") or raw_name),
    }


async def async_discover_gsh_brand_catalog(hass: HomeAssistant, host: str = "127.0.0.1") -> list[dict[str, Any]]:
    """Build brand catalog for Google Smart Home (real GSH seeds + :8590 virtual group) with Native-HA overlap check."""
    installed = get_installed_native_domains(hass)
    by_brand: dict[str, dict[str, Any]] = {}

    for seed in _load_gsh_candidate_seeds(hass):
        mapped = _map_gsh_seed_to_ha(seed)
        if not mapped:
            continue
        attrs = mapped.get("attributes") or {}
        mfg = str(attrs.get("manufacturer") or "Google Home")
        mdl = str(attrs.get("model") or "")
        bkey = str(attrs.get("brand_group") or "Google Home")
        nat = matching_native_ha_domain(bkey, mfg, mdl, installed)
        rec = by_brand.setdefault(bkey, {"brand": bkey, "count": 0, "native_domain": nat, "examples": []})
        rec["count"] += 1
        if len(rec["examples"]) < 3:
            rec["examples"].append(mapped["voice_phrase_prefix"])

    # Also check reachable :8590 Google Smart Home 25-Type group
    sess = async_get_clientsession(hass)
    try:
        async with sess.get(f"http://{host}:8590/api/state", timeout=aiohttp.ClientTimeout(total=1.8)) as resp:
            if resp.status == 200:
                data = await resp.json()
                cnt = 0
                exs: list[str] = []
                for d in (data.get("devices") or []):
                    m = _map_showcase_dev_to_folded_ha(d, "google_sh", f"http://{host}:8590")
                    if m:
                        cnt += 1
                        if len(exs) < 3:
                            exs.append(m["voice_phrase_prefix"])
                if cnt > 0:
                    by_brand.setdefault("Google 3D Group (:8590)", {
                        "brand": "Google 3D Group (:8590)",
                        "count": cnt,
                        "native_domain": None,
                        "examples": exs,
                    })
    except Exception:
        pass

    return sorted(by_brand.values(), key=lambda x: (1 if x["native_domain"] else 0, x["brand"].lower()))


async def async_sync_google_smart_home_devices(
    hass: HomeAssistant,
) -> list[dict[str, Any]]:
    """Bulk-pull Works-with-Google / GSH devices while honoring Native-HA Gap-Fill Deduplication!"""
    prefs = get_studio_sync_preferences(hass)
    mode = prefs["google_sync_mode"]
    if mode == "disabled":
        _LOGGER.info("Plain-HA Google Smart Home bulk import is disabled in preferences.")
        return []

    installed_native = get_installed_native_domains(hass)
    allowed_brands = {str(b).lower() for b in (prefs.get("google_allowed_brands") or [])}

    imported: list[dict[str, Any]] = []
    skipped: list[str] = []
    seen_eids: set[str] = set()

    for seed in _load_gsh_candidate_seeds(hass):
        mapped = _map_gsh_seed_to_ha(seed)
        if not mapped:
            continue
        attrs = mapped.get("attributes") or {}
        mfg = str(attrs.get("manufacturer") or "")
        mdl = str(attrs.get("model") or "")
        bkey = str(attrs.get("brand_group") or "Google Home")

        if mode == "smart_auto":
            nat_dom = matching_native_ha_domain(bkey, mfg, mdl, installed_native)
            if nat_dom:
                skipped.append(f"{mapped['voice_phrase_prefix']} ({bkey} -> native '{nat_dom}')")
                continue
        elif mode == "custom_brands":
            if allowed_brands and bkey.lower() not in allowed_brands:
                skipped.append(f"{mapped['voice_phrase_prefix']} ({bkey} deselected)")
                continue

        if mapped["entity_id"] in seen_eids:
            mapped["entity_id"] = f"{mapped['entity_id']}_{_slugify(mapped['unique_id'])[-5:]}"
        seen_eids.add(mapped["entity_id"])
        imported.append(mapped)

    _LOGGER.info(
        "Plain-HA Google Smart Home (%s): imported %d gap device(s), auto-skipped %d native-covered device(s)",
        mode, len(imported), len(skipped),
    )
    return imported


async def async_discover_alexa_brand_catalog(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return summary of controllable 3rd-party brands in Alexa + whether HA already has a native integration."""
    session = async_get_clientsession(hass)
    res = await _post_alexa_graphql(hass, session, ALEXA_GRAPHQL_QUERY)
    items = (((res or {}).get("data") or {}).get("endpoints") or {}).get("items") or []
    installed = get_installed_native_domains(hass)
    by_brand: dict[str, dict[str, Any]] = {}
    for it in items:
        mapped = _map_alexa_graphql_item_to_ha(it)
        if not mapped:
            continue
        attrs = mapped.get("attributes") or {}
        mfg = str(attrs.get("manufacturer") or "")
        desc = str(attrs.get("model") or "")
        bkey = normalize_alexa_brand_key(mfg, desc)
        nat = matching_native_ha_domain(bkey, mfg, desc, installed)
        rec = by_brand.setdefault(bkey, {"brand": bkey, "count": 0, "native_domain": nat, "examples": []})
        rec["count"] += 1
        if len(rec["examples"]) < 3:
            rec["examples"].append(mapped["voice_phrase_prefix"])
    return sorted(by_brand.values(), key=lambda x: (1 if x["native_domain"] else 0, x["brand"].lower()))


def _get_ha_alexa_session_headers(hass: HomeAssistant) -> tuple[str, dict[str, str]] | None:
    """Extract live authenticated website_cookies & site directly from HA's own alexa_devices integration."""
    entries = hass.config_entries.async_entries("alexa_devices")
    if not entries:
        return None
    ld = (entries[0].data or {}).get("login_data") or {}
    site = str(ld.get("site") or "amazon.co.uk").replace("https://", "").replace("www.", "").strip("/")
    wc = ld.get("website_cookies") or {}
    cookie_hdr = ""
    csrf_val = ""
    if isinstance(wc, dict):
        cookie_hdr = "; ".join(f"{k}={v}" for k, v in wc.items())
        csrf_val = str(wc.get("csrf") or "")
    elif isinstance(wc, list):
        cookie_hdr = "; ".join(f"{c.get('name')}={c.get('value')}" for c in wc if isinstance(c, dict))
        for c in wc:
            if isinstance(c, dict) and c.get("name") == "csrf":
                csrf_val = str(c.get("value") or "")
    if not cookie_hdr:
        return None
    headers = {
        "Content-Type": "application/json",
        "Cookie": cookie_hdr,
        "csrf": csrf_val,
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36",
        "Accept": "application/json",
    }
    return (site, headers)


async def _post_alexa_graphql(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession,
    query: str,
    variables: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    sess_info = _get_ha_alexa_session_headers(hass)
    if not sess_info:
        return None
    site, headers = sess_info
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    url = f"https://alexa.{site}/nexus/v1/graphql"
    try:
        sess = async_get_clientsession(hass)
        async with sess.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=10.0)) as resp:
            if resp.status == 200:
                return await resp.json()
            _LOGGER.warning("Alexa GraphQL HTTP %s from %s", resp.status, url)
    except Exception as exc:
        _LOGGER.warning("Alexa GraphQL request error (%s): %s", url, exc)
    return None


def _extract_range_meta(item: dict[str, Any], mfg: str) -> tuple[str | None, int, int]:
    """Resolve exact RangeController instance & discrete speed range (e.g. Dyson 1..10, Tuya Fan 1..6)."""
    la = item.get("legacyAppliance") or {}
    caps = la.get("capabilities") or []
    best_inst: str | None = None
    min_v, max_v = 1, (10 if "dyson" in mfg.lower() else 6)

    for cap in caps:
        if not isinstance(cap, dict) or cap.get("interfaceName") != "Alexa.RangeController":
            continue
        inst = str(cap.get("instance") or "")
        sr = ((cap.get("configuration") or {}).get("supportedRange")) or {}
        c_min = int(round(float(sr.get("minimumValue", 1))))
        c_max = int(round(float(sr.get("maximumValue", max_v))))
        res_str = json.dumps(cap.get("capabilityResources") or cap.get("resources") or "").lower()
        if any(bad in inst.lower() or bad in res_str for bad in ("angle", "oscill", "timer", "filter", "sleep")):
            continue
        if c_max <= 100:
            best_inst = inst or best_inst
            min_v, max_v = c_min, max(2, c_max)
            if any(good in inst.lower() or good in res_str for good in ("speed", "airflow", "fan")):
                break

    if not best_inst:
        for feat in (item.get("features") or []):
            if feat.get("name") == "range":
                inst = str(feat.get("instance") or "")
                if any(bad in inst.lower() for bad in ("angle", "oscill", "timer", "filter")):
                    continue
                best_inst = inst or None
                break

    return (best_inst, min_v, max_v)


def _map_alexa_graphql_item_to_ha(item: dict[str, Any]) -> dict[str, Any] | None:
    """Filter Echo/outbound mirrors and convert real 3rd-party Alexa Smart Home endpoints into native HA entity specs."""
    endpoint_id = str(item.get("endpointId") or "")
    if not endpoint_id:
        return None
    la = item.get("legacyAppliance") or {}
    raw_name = str((((item.get("friendlyNameObject") or {}).get("value") or {}).get("text")) or la.get("friendlyName") or "").strip()
    mfg = str((((item.get("manufacturer") or {}).get("value") or {}).get("text")) or la.get("manufacturerName") or "").strip()
    desc = str(la.get("friendlyDescription") or "").strip()
    cat = str((((item.get("displayCategories") or {}).get("primary") or {}).get("value")) or "OTHER").upper()

    if not raw_name:
        return None
    # 1. Exclude voice speakers, cameras, and passive sensors
    if cat in ("ALEXA_VOICE_ENABLED", "SPEAKER", "CAMERA", "DOORBELL", "TEMPERATURE_SENSOR", "MOTION_SENSOR", "CONTACT_SENSOR"):
        return None
    if mfg.lower() in ("amazon", "sonos", "sonos, inc."):
        return None
    # 2. Loop prevention: exclude Homebridge / MiBoxer / Broadlink outbound mirrors
    low_mfg, low_desc = mfg.lower(), desc.lower()
    if low_desc.startswith("homebridge ") or any(x in low_mfg for x in ("you-automate", "miboxer", "milight", "homebridge", "broadlink")):
        return None

    features = item.get("features") or []
    feat_names = {str(f.get("name") or "") for f in features}
    if not (feat_names & {"power", "thermostat", "brightness", "color", "colorTemperature", "range", "lock", "percentage"}):
        return None

    # Disambiguate generic names like "Bedroom" (Dyson) or "Light" (Tuya Fan)
    disp_label = raw_name
    if raw_name.lower() in ("bedroom", "living room", "lounge", "kitchen", "office") and mfg and mfg.lower() not in raw_name.lower():
        if cat != "LIGHT":
            disp_label = f"{raw_name} ({mfg})"
    elif raw_name.lower() == "light" and "fan" in low_desc:
        disp_label = "Fan Light"
    if mfg and "gree" in low_mfg and "gree" not in disp_label.lower():
        disp_label = f"{disp_label} (Gree AC)"

    short_hash = _slugify(endpoint_id)[-6:]
    base_slug = _slugify(disp_label)
    attrs: dict[str, Any] = {
        "external_ecosystem": "alexa_sh",
        "alexa_endpoint_id": endpoint_id,
        "manufacturer": mfg or "Amazon Alexa",
        "model": desc[:48] or cat,
    }

    # Parse live feature properties
    is_on = False
    bri_pct = 80
    kelvin = 4000
    hue_val, sat_pct = 0.0, 0.0
    target_temp = 22.0
    cur_temp: float | None = None
    thermo_mode = "cool"
    range_val: float | None = None
    lock_locked = True

    for f in features:
        for p in (f.get("properties") or []):
            if not isinstance(p, dict):
                continue
            tn = p.get("__typename")
            if tn == "Power" and p.get("powerStateValue"):
                is_on = str(p["powerStateValue"]).upper() == "ON"
            elif tn == "Brightness" and p.get("brightnessStateValue") is not None:
                bri_pct = max(1, min(100, int(round(float(p["brightnessStateValue"])))))
            elif tn == "ColorTemperature" and p.get("colorTemperatureInKelvinStateValue") is not None:
                kelvin = max(2200, min(6500, int(round(float(p["colorTemperatureInKelvinStateValue"])))))
            elif tn == "Color" and isinstance(p.get("colorStateValue"), dict):
                cv = p["colorStateValue"]
                hue_val = float(cv.get("hue") or 0.0)
                sat_pct = float(cv.get("saturation") or 0.0) * 100.0
            elif tn == "ThermostatMode" and p.get("thermostatModeValue"):
                thermo_mode = str(p["thermostatModeValue"]).lower()
            elif tn == "Setpoint" and isinstance(p.get("value"), dict) and p["value"].get("value") is not None:
                target_temp = float(p["value"]["value"])
            elif tn == "TemperatureSensor" and isinstance(p.get("value"), dict) and p["value"].get("value") is not None:
                cur_temp = float(p["value"]["value"])
            elif tn == "RangeValue" and isinstance(p.get("rangeValue"), dict) and p["rangeValue"].get("value") is not None:
                if range_val is None:
                    range_val = float(p["rangeValue"]["value"])
            elif tn == "Lock" and p.get("lockState"):
                lock_locked = str(p["lockState"]).upper() != "UNLOCKED"

    domain = "switch"
    st_val = "on" if is_on else "off"

    if cat in ("THERMOSTAT", "AIR_CONDITIONER") or "thermostat" in feat_names:
        domain = "climate"
        m_clean = thermo_mode if thermo_mode in ("cool", "heat", "auto", "off") else "cool"
        st_val = "off" if (not is_on or m_clean == "off") else m_clean
        attrs.update({
            "min_temp": 16,
            "max_temp": 30,
            "temperature": int(round(target_temp)),
            "current_temperature": round(cur_temp, 1) if cur_temp is not None else int(round(target_temp)),
            "hvac_modes": ["off", "cool", "heat", "auto"],
            "hvac_mode_active": m_clean if m_clean != "off" else "cool",
        })
    elif cat in ("FAN", "AIR_PURIFIER") or ("range" in feat_names and cat not in ("LIGHT", "INTERIOR_BLIND", "EXTERIOR_BLIND")):
        domain = "fan"
        r_inst, r_min, r_max = _extract_range_meta(item, mfg)
        span = max(1, r_max - r_min)
        cur_step = max(r_min, min(r_max, int(round(range_val if range_val is not None else ((r_min + r_max) / 2.0)))))
        pct = max(1, min(100, int(round((cur_step / float(r_max)) * 100.0)))) if is_on else 0
        attrs.update({
            "range_instance": r_inst or "",
            "range_min": r_min,
            "range_max": r_max,
            "max_speed": r_max,
            "percentage": pct if is_on else 50,
            "percentage_step": round(100.0 / float(r_max), 2),
        })
    elif cat == "LIGHT" or ("brightness" in feat_names or "color" in feat_names or "colorTemperature" in feat_names):
        domain = "light"
        has_color = "color" in feat_names
        has_cct = "colorTemperature" in feat_names
        has_bri = "brightness" in feat_names or has_color or has_cct
        c_modes = []
        if has_color:
            c_modes.append("hs")
        if has_cct:
            c_modes.append("color_temp")
        if not c_modes:
            c_modes.append("brightness" if has_bri else "onoff")
        attrs.update({
            "has_color": has_color,
            "has_cct": has_cct,
            "has_brightness": has_bri,
            "supported_color_modes": c_modes,
            "brightness": int(round((bri_pct / 100.0) * 255.0)),
            "color_temp_kelvin": kelvin,
            "hs_color": [round(hue_val, 1), round(sat_pct, 1)],
        })
    elif cat in ("SMARTLOCK", "LOCK") or "lock" in feat_names:
        domain = "lock"
        st_val = "locked" if lock_locked else "unlocked"
    elif cat in ("INTERIOR_BLIND", "EXTERIOR_BLIND", "GARAGE_DOOR", "DOOR"):
        domain = "cover"
        st_val = "open" if is_on else "closed"
        attrs["current_position"] = 100 if is_on else 0

    # Keep clean stable entity_id; append short hash only if needed
    eid = f"{domain}.alexa_{base_slug}"
    return {
        "unique_id": f"mlrs_alexa_gql_{_slugify(endpoint_id)[-24:]}",
        "entity_id": eid,
        "short_hash": short_hash,
        "name": f"[Alexa] {disp_label}",
        "room": "Whole Home",
        "ecosystem": "alexa_sh",
        "state": st_val,
        "attributes": attrs,
        "alexa_endpoint_id": endpoint_id,
        "voice_phrase_prefix": raw_name,
    }


async def async_sync_alexa_graphql_devices(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Bulk-pull 3rd-party Alexa devices while honoring Native-HA Deduplication / Brand Preferences!"""
    prefs = get_studio_sync_preferences(hass)
    mode = prefs["alexa_sync_mode"]
    if mode == "disabled":
        _LOGGER.info("Plain-HA Alexa GraphQL bulk import is disabled in preferences.")
        return ([], set())

    sess = async_get_clientsession(hass)
    res = await _post_alexa_graphql(hass, sess, ALEXA_GRAPHQL_QUERY)
    items = (((res or {}).get("data") or {}).get("endpoints") or {}).get("items")
    if not isinstance(items, list):
        if res and res.get("errors"):
            _LOGGER.warning("Plain-HA Alexa GraphQL warning: %s", res["errors"][0].get("message"))
        return ([], set())

    installed_native = get_installed_native_domains(hass)
    allowed_brands = {str(b).lower() for b in (prefs.get("alexa_allowed_brands") or [])}

    imported: list[dict[str, Any]] = []
    skipped_brands: list[str] = []
    seen_eids: set[str] = set()
    all_candidate_uids: set[str] = set()

    for it in items:
        mapped = _map_alexa_graphql_item_to_ha(it)
        if not mapped:
            continue
        all_candidate_uids.add(mapped["unique_id"])
        attrs = mapped.get("attributes") or {}
        mfg = str(attrs.get("manufacturer") or "")
        desc = str(attrs.get("model") or "")
        bkey = normalize_alexa_brand_key(mfg, desc)
        attrs["brand_group"] = bkey

        if mode == "smart_auto":
            nat_dom = matching_native_ha_domain(bkey, mfg, desc, installed_native)
            if nat_dom:
                skipped_brands.append(f"{mapped['voice_phrase_prefix']} ({bkey} -> native '{nat_dom}')")
                continue
        elif mode == "custom_brands":
            if allowed_brands and bkey.lower() not in allowed_brands:
                skipped_brands.append(f"{mapped['voice_phrase_prefix']} ({bkey} deselected)")
                continue

        if mapped["entity_id"] in seen_eids:
            mapped["entity_id"] = f"{mapped['entity_id']}_{mapped['short_hash']}"
        seen_eids.add(mapped["entity_id"])
        imported.append(mapped)

    kept_uids = {m["unique_id"] for m in imported}
    pruned_uids = all_candidate_uids - kept_uids
    _LOGGER.info(
        "Plain-HA Alexa GraphQL (%s): imported %d gap device(s), auto-skipped %d native-covered device(s): %s",
        mode, len(imported), len(skipped_brands), ", ".join(skipped_brands) or "none",
    )
    return (imported, pruned_uids)


async def _send_alexa_feature_op(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession,
    endpoint_id: str,
    feature_name: str,
    operation_name: str,
    instance: str | None = None,
    payload: dict[str, Any] | None = None,
) -> bool:
    req_obj: dict[str, Any] = {
        "endpointId": endpoint_id,
        "featureName": feature_name,
        "featureOperationName": operation_name,
    }
    if instance:
        req_obj["instance"] = instance
    if payload:
        req_obj["payload"] = payload

    res = await _post_alexa_graphql(
        hass,
        http_session,
        ALEXA_CONTROL_MUTATION,
        {"input": {"featureControlRequests": [req_obj]}},
    )
    out = ((res or {}).get("data") or {}).get("setEndpointFeatures") or {}
    errs = out.get("errors") or (res or {}).get("errors") or []
    if errs:
        # Automatic 1x retry on transient skill INTERNAL_ERROR
        if isinstance(errs, list) and errs[0].get("code") == "INTERNAL_ERROR":
            await asyncio.sleep(0.45)
            res2 = await _post_alexa_graphql(
                hass,
                http_session,
                ALEXA_CONTROL_MUTATION,
                {"input": {"featureControlRequests": [req_obj]}},
            )
            out2 = ((res2 or {}).get("data") or {}).get("setEndpointFeatures") or {}
            if not (out2.get("errors") or (res2 or {}).get("errors")):
                return True
        _LOGGER.warning("Alexa GraphQL control warning (%s.%s): %s", feature_name, operation_name, errs)
        return False
    return True


def mount_folded_entity_state(hass: HomeAssistant, item: dict[str, Any]) -> None:
    """Update live registered HA Platform Entity if mounted, or seed HA StateMachine."""
    store = hass.data.setdefault(DOMAIN, {})
    live_entities: dict[str, Any] = store.setdefault("_folded_entity_objs", {})
    uid = item.get("unique_id") or f"mlrs_folded_{_slugify(item['entity_id'])}"
    item["unique_id"] = uid
    eid = item["entity_id"]
    dom = eid.split(".", 1)[0] if "." in eid else ""
    ent_reg = er.async_get(hass)
    reg_eid = ent_reg.async_get_entity_id(dom, DOMAIN, uid) if dom else None

    ent_obj = live_entities.get(uid)
    if ent_obj is not None:
        ent_obj.update_from_item(item)
        if ent_obj.entity_id and ent_obj.entity_id != eid and not ent_reg.async_get(eid):
            hass.states.async_remove(eid)
        return

    if reg_eid:
        if reg_eid != eid and not ent_reg.async_get(eid):
            hass.states.async_remove(eid)
        return

    st_val = str(item.get("state") or "off")
    attrs = dict(item.get("attributes") or {})
    attrs["friendly_name"] = item.get("name") or eid
    attrs["room"] = item.get("room") or "Whole Home"
    attrs["external_ecosystem"] = item.get("ecosystem") or "alexa_sh"
    if item.get("alexa_endpoint_id"):
        attrs["alexa_endpoint_id"] = item["alexa_endpoint_id"]
    if item.get("bridge_endpoint"):
        attrs["bridge_endpoint"] = item["bridge_endpoint"]
    if item.get("bridge_device_id"):
        attrs["bridge_device_id"] = item["bridge_device_id"]
    attrs["voice_phrase_prefix"] = item.get("voice_phrase_prefix") or item.get("name") or eid
    hass.states.async_set(eid, st_val, attrs)


async def execute_folded_external_command(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession,
    eid: str,
    cur_state: State | None,
    ctrl_id: str,
    turn_off: bool,
    target_val: float | int | str | None,
) -> bool:
    """Drive bulk-imported Amazon Alexa GraphQL device, GSH device, or 3D bridge endpoint two-way!"""
    store = hass.data.setdefault(DOMAIN, {})
    folded_list: list[dict[str, Any]] = store.setdefault("_folded_devices", [])
    ent_reg = er.async_get(hass)
    e_entry = ent_reg.async_get(eid)
    item = next(
        (
            d for d in folded_list
            if d.get("entity_id") == eid
            or (e_entry is not None and d.get("unique_id") and d.get("unique_id") == e_entry.unique_id)
        ),
        None,
    )

    attrs = dict((item.get("attributes") if item else None) or (cur_state.attributes if cur_state else {}) or {})
    eco = (item.get("ecosystem") if item else None) or attrs.get("external_ecosystem")
    if not eco:
        return False

    domain = eid.split(".")[0]
    cur_val = (item.get("state") if item else None) or (cur_state.state if cur_state else "off")
    new_state = cur_val
    patch_3d: dict[str, Any] = {}
    voice_cmd = ""
    dev_label = (item.get("voice_phrase_prefix") if item else None) or attrs.get("voice_phrase_prefix") or attrs.get("friendly_name") or eid

    if turn_off:
        new_state = "locked" if domain == "lock" else ("closed" if domain == "cover" else "off")
        patch_3d = {"on": False, "active": False, "open": False, "position": 0, "locked": True}
        voice_cmd = f"Lock {dev_label}" if domain == "lock" else (f"Close {dev_label}" if domain == "cover" else f"Turn off {dev_label}")
    else:
        if ctrl_id == "speed" and target_val is not None:
            v = max(1, min(100, int(round(float(target_val)))))
            new_state = "on"
            attrs["percentage"] = v
            patch_3d = {"active": True, "speed": v}
            voice_cmd = f"Set {dev_label} speed to {v} percent"
        elif ctrl_id == "target_temp" and target_val is not None:
            v = max(16, min(30, int(round(float(target_val)))))
            new_state = str(attrs.get("hvac_mode_active") or "cool")
            if new_state == "off":
                new_state = "cool"
            attrs["temperature"] = v
            patch_3d = {"active": True, "mode": new_state, "targetTemp": v}
            voice_cmd = f"Set {dev_label} to {v} degrees"
        elif ctrl_id == "hvac_mode" and target_val is not None:
            m = str(target_val).lower()
            new_state = m
            if m != "off":
                attrs["hvac_mode_active"] = m
            patch_3d = {"active": m != "off", "mode": m}
            voice_cmd = f"Set {dev_label} mode to {m}"
        elif ctrl_id == "position" and target_val is not None:
            v = max(0, min(100, int(round(float(target_val)))))
            new_state = "open" if v > 3 else "closed"
            attrs["current_position"] = v
            patch_3d = {"open": v > 3, "position": v}
            voice_cmd = f"Set {dev_label} to {v} percent"
        elif ctrl_id == "humidity" and target_val is not None:
            v = max(30, min(85, int(round(float(target_val)))))
            new_state = "on"
            attrs["humidity"] = v
            patch_3d = {"active": True, "humidity": v}
            voice_cmd = f"Set {dev_label} humidity to {v} percent"
        elif ctrl_id == "brightness" and target_val is not None:
            v = max(1, min(100, int(round(float(target_val)))))
            new_state = "on"
            attrs["brightness"] = int(round((v / 100.0) * 255))
            patch_3d = {"on": True, "bri": v}
            voice_cmd = f"Set {dev_label} brightness to {v} percent"
        elif ctrl_id == "color_temp" and target_val is not None:
            k = max(2200, min(6500, int(round(float(target_val) / 50.0) * 50)))
            mired = int(round(1000000.0 / k))
            new_state = "on"
            attrs["color_temp_kelvin"] = k
            attrs["active_color_mode"] = "color_temp"
            patch_3d = {"on": True, "ct": mired}
            voice_cmd = f"Set {dev_label} to {k} kelvin"
        elif ctrl_id == "hue" and target_val is not None:
            h = float(target_val) % 360.0
            s_val = float(attrs.get("sat_override") or 90.0)
            new_state = "on"
            attrs["hs_color"] = [round(h, 1), round(s_val, 1)]
            attrs["active_color_mode"] = "hs"
            patch_3d = {"on": True, "hue": int(round(h)), "sat": int(round(s_val))}
            voice_cmd = f"Set {dev_label} hue to {int(round(h))}"
        else:
            new_state = "unlocked" if domain == "lock" else ("open" if domain == "cover" else ("cool" if domain == "climate" and cur_val == "off" else "on"))
            patch_3d = {"on": True, "active": True, "open": True, "position": 100, "locked": False}
            voice_cmd = f"Unlock {dev_label}" if domain == "lock" else (f"Open {dev_label}" if domain == "cover" else f"Turn on {dev_label}")

    if item is not None:
        item["state"] = new_state
        item["attributes"] = attrs
        item["_last_mutation_ts"] = time.monotonic()
        mount_folded_entity_state(hass, item)
    else:
        _uid_fb = e_entry.unique_id if e_entry else None
        _live_fb = (store.get("_folded_entity_objs") or {}).get(_uid_fb) if _uid_fb else None
        if _live_fb is not None:
            _live_fb._item["state"] = new_state
            _live_fb._item["attributes"] = attrs
            _live_fb.async_write_ha_state()
        else:
            hass.states.async_set(eid, new_state, attrs)

    # 1. Direct Plain-HA Amazon Alexa GraphQL Dispatch (Andy Gree AC, Dyson, Meross, Tuya, WiZ, TV!)
    alexa_ep = str((item.get("alexa_endpoint_id") if item else None) or attrs.get("alexa_endpoint_id") or "")
    if alexa_ep and http_session:
        was_off = cur_val in ("off", "closed", "locked")
        if turn_off or (ctrl_id == "hvac_mode" and str(target_val).lower() == "off"):
            if domain == "lock":
                await _send_alexa_feature_op(hass, http_session, alexa_ep, "lock", "lock")
            else:
                await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOff")
        elif ctrl_id == "target_temp" and target_val is not None:
            if was_off:
                await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
            await _send_alexa_feature_op(
                hass, http_session, alexa_ep, "thermostat", "setTargetSetpoint",
                payload={"targetSetpoint": {"value": int(round(float(target_val))), "scale": "CELSIUS"}},
            )
        elif ctrl_id == "hvac_mode" and target_val is not None:
            m_up = str(target_val).upper()
            if m_up not in ("COOL", "HEAT", "AUTO"):
                m_up = "COOL"
            await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
            await _send_alexa_feature_op(
                hass, http_session, alexa_ep, "thermostat", "setThermostatMode",
                payload={"thermostatMode": m_up},
            )
        elif ctrl_id == "speed" and target_val is not None:
            pct = max(1, min(100, int(round(float(target_val)))))
            r_inst = str(attrs.get("range_instance") or "") or None
            r_min = int(attrs.get("range_min") or 1)
            r_max = int(attrs.get("range_max") or 6)
            raw_step = max(r_min, min(r_max, int(round(r_min + ((pct / 100.0) * (r_max - r_min))))))
            if pct == 100:
                raw_step = r_max
            elif pct <= int(round(100.0 / r_max)):
                raw_step = r_min
            await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
            await _send_alexa_feature_op(
                hass, http_session, alexa_ep, "range", "setRangeValue",
                instance=r_inst, payload={"rangeValue": raw_step},
            )
        elif ctrl_id == "brightness" and target_val is not None:
            b = max(1, min(100, int(round(float(target_val)))))
            if was_off:
                await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
            await _send_alexa_feature_op(
                hass, http_session, alexa_ep, "brightness", "setBrightness",
                payload={"brightness": b},
            )
        elif ctrl_id == "color_temp" and target_val is not None:
            k = max(2200, min(6500, int(round(float(target_val) / 50.0) * 50)))
            if was_off:
                await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
                await asyncio.sleep(0.25)
            await _send_alexa_feature_op(
                hass, http_session, alexa_ep, "colorTemperature", "setColorTemperature",
                payload={"colorTemperatureInKelvin": k},
            )
        elif ctrl_id == "hue" and target_val is not None:
            hs = attrs.get("hs_color") or [float(target_val) % 360.0, 90.0]
            bri01 = round(max(0.1, min(1.0, float(attrs.get("brightness") or 204) / 255.0)), 3)
            if was_off:
                await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
                await asyncio.sleep(0.25)
            await _send_alexa_feature_op(
                hass, http_session, alexa_ep, "color", "setColor",
                payload={"color": {"hue": round(float(hs[0]), 2), "saturation": round(float(hs[1]) / 100.0, 3), "brightness": bri01}},
            )
        elif domain == "lock":
            await _send_alexa_feature_op(hass, http_session, alexa_ep, "lock", "unlock")
        else:
            await _send_alexa_feature_op(hass, http_session, alexa_ep, "power", "turnOn")
        return True

    # 2. Live 3D ASH (:8589) or GSH (:8590) bridge endpoint patch
    ep = str(attrs.get("bridge_endpoint") or "").rstrip("/")
    b_id = str(attrs.get("bridge_device_id") or "")
    if ep and b_id and http_session:
        try:
            body = dict(patch_3d)
            body["id"] = b_id
            async with http_session.post(f"{ep}/api/command", json=body, timeout=aiohttp.ClientTimeout(total=2.0)) as resp:
                await resp.read()
        except Exception as exc:
            _LOGGER.debug("Folded bridge patch note (%s): %s", ep, exc)

    # 3. Pure-HA Google Assistant SDK text command dispatch
    if eco == "google_sh" and voice_cmd and hass.services.has_service("google_assistant_sdk", "send_text_command"):
        hass.async_create_task(
            hass.services.async_call("google_assistant_sdk", "send_text_command", {"command": voice_cmd}, blocking=False)
        )

    return True


def _update_in_flight_cover_pos(store: dict[str, Any], eid: str) -> float | None:
    """Estimate current % from an active timed travel entry and freeze it."""
    pos_map: dict[str, dict[str, Any]] = store.setdefault("_timed_cover_pos", {})
    rec = pos_map.get(eid)
    if not rec:
        return None
    if rec.get("moving"):
        elapsed = max(0.0, time.monotonic() - float(rec.get("started_at") or time.monotonic()))
        est = float(rec.get("start_pos") or 0.0) + float(rec.get("dir") or 0.0) * float(rec.get("rate") or 0.0) * elapsed
        est = max(0.0, min(100.0, est))
        rec["pos"] = est
        rec["moving"] = False
        return est
    return float(rec.get("pos") or 0.0)


async def _execute_ha_cover_action(
    hass: HomeAssistant,
    eid: str,
    cur_st: State | None,
    spec: dict[str, Any],
    ctrl_id: str,
    turn_off: bool,
    target_val: float | int | str | None,
    blocking: bool = True,
) -> dict[str, Any]:
    """Execute direct UP/STOP/DOWN or Timed Broadlink RF position-slider emulation for covers."""
    store = hass.data.setdefault(DOMAIN, {})
    tasks: dict[str, asyncio.Task] = store.setdefault("_timed_cover_tasks", {})
    pos_map: dict[str, dict[str, Any]] = store.setdefault("_timed_cover_pos", {})

    # Cancel any in-flight timed travel cleanly while recording estimated position
    est_before = _update_in_flight_cover_pos(store, eid)
    prev_task = tasks.pop(eid, None)
    if prev_task and not prev_task.done():
        prev_task.cancel()

    direct_cmd = str(spec.get("blindDirectCmd") or "").lower().strip()
    try:
        if direct_cmd in ("up", "open"):
            await hass.services.async_call("cover", "open_cover", {"entity_id": eid}, blocking=blocking)
            pos_map[eid] = {"pos": 100.0, "moving": False}
            return {"ok": True, "entity_id": eid, "service": f"cover.open_cover \u2192 {eid}", "position": 100}
        if direct_cmd in ("down", "close"):
            await hass.services.async_call("cover", "close_cover", {"entity_id": eid}, blocking=blocking)
            pos_map[eid] = {"pos": 0.0, "moving": False}
            return {"ok": True, "entity_id": eid, "service": f"cover.close_cover \u2192 {eid}", "position": 0}
        if direct_cmd == "stop":
            await hass.services.async_call("cover", "stop_cover", {"entity_id": eid}, blocking=blocking)
            return {"ok": True, "entity_id": eid, "service": f"cover.stop_cover \u2192 {eid}", "position": int(round(est_before)) if est_before is not None else None}
        if direct_cmd == "tilt_open":
            await hass.services.async_call("cover", "stop_cover", {"entity_id": eid}, blocking=blocking)
            return {"ok": True, "entity_id": eid, "service": f"cover.stop_cover (tilt 50%) \u2192 {eid}"}

        if turn_off:
            await hass.services.async_call("cover", "close_cover", {"entity_id": eid}, blocking=blocking)
            pos_map[eid] = {"pos": 0.0, "moving": False}
            return {"ok": True, "entity_id": eid, "service": f"cover.close_cover \u2192 {eid}", "position": 0}

        if ctrl_id == "position" and target_val is not None:
            t_pct = max(0, min(100, int(round(float(target_val)))))
            sup_feat = int((cur_st.attributes if cur_st else {}).get("supported_features") or 0)
            supports_set_pos = bool(sup_feat & 4)
            bcfg = spec.get("blindConfig") or {}
            motor_type = str(bcfg.get("motorType") or ("native_pos" if supports_set_pos else "timed_rf"))

            if motor_type == "native_pos" and supports_set_pos:
                await hass.services.async_call("cover", "set_cover_position", {"entity_id": eid, "position": t_pct}, blocking=blocking)
                pos_map[eid] = {"pos": float(t_pct), "moving": False}
                return {"ok": True, "entity_id": eid, "service": f"cover.set_cover_position({t_pct}%) \u2192 {eid}", "position": t_pct}

            # Timed RF / Broadlink emulation
            up_sec = max(1.0, float(bcfg.get("upSec") or 18.0))
            down_sec = max(1.0, float(bcfg.get("downSec") or 16.0))
            if t_pct >= 98:
                await hass.services.async_call("cover", "open_cover", {"entity_id": eid}, blocking=blocking)
                pos_map[eid] = {"pos": 100.0, "moving": False}
                return {"ok": True, "entity_id": eid, "service": f"cover.open_cover (100%) \u2192 {eid}", "position": 100}
            if t_pct <= 2:
                await hass.services.async_call("cover", "close_cover", {"entity_id": eid}, blocking=blocking)
                pos_map[eid] = {"pos": 0.0, "moving": False}
                return {"ok": True, "entity_id": eid, "service": f"cover.close_cover (0%) \u2192 {eid}", "position": 0}

            if est_before is not None:
                cur_pos = est_before
            elif cur_st and cur_st.attributes.get("current_position") is not None:
                cur_pos = float(cur_st.attributes.get("current_position"))
            else:
                cur_pos = 100.0 if (cur_st and cur_st.state == "open") else 0.0

            delta = float(t_pct) - cur_pos
            if abs(delta) < 1.5:
                pos_map[eid] = {"pos": float(t_pct), "moving": False}
                return {"ok": True, "entity_id": eid, "service": f"Already at {int(round(cur_pos))}% ({eid})", "position": int(round(cur_pos))}

            move_svc = "open_cover" if delta > 0 else "close_cover"
            full_sec = up_sec if delta > 0 else down_sec
            travel_sec = max(0.4, round((abs(delta) / 100.0) * full_sec, 2))
            await hass.services.async_call("cover", move_svc, {"entity_id": eid}, blocking=blocking)
            pos_map[eid] = {
                "pos": cur_pos,
                "start_pos": cur_pos,
                "started_at": time.monotonic(),
                "dir": 1.0 if delta > 0 else -1.0,
                "rate": 100.0 / full_sec,
                "moving": True,
            }

            async def _stop_after(delay_s: float, final_pct: float) -> None:
                try:
                    await asyncio.sleep(delay_s)
                    await hass.services.async_call("cover", "stop_cover", {"entity_id": eid}, blocking=False)
                    pos_map[eid] = {"pos": final_pct, "moving": False}
                except asyncio.CancelledError:
                    return
                except Exception as exc_stop:
                    _LOGGER.warning("Timed RF cover stop_cover error for %s: %s", eid, exc_stop)
                finally:
                    if tasks.get(eid) is asyncio.current_task():
                        tasks.pop(eid, None)

            tasks[eid] = hass.async_create_task(_stop_after(travel_sec, float(t_pct)))
            return {
                "ok": True,
                "entity_id": eid,
                "service": f"cover.{move_svc} ({travel_sec}s \u2192 stop_cover @ {t_pct}%) \u2192 {eid}",
                "travel_sec": travel_sec,
                "position": t_pct,
            }

        await hass.services.async_call("cover", "open_cover", {"entity_id": eid}, blocking=blocking)
        pos_map[eid] = {"pos": 100.0, "moving": False}
        return {"ok": True, "entity_id": eid, "service": f"cover.open_cover \u2192 {eid}", "position": 100}
    except Exception as exc:
        _LOGGER.warning("Cover action failed for %s: %s", eid, exc)
        return {"ok": False, "entity_id": eid, "error": str(exc)}


def _quantize_fan_speed(
    pct_0_100: float,
    speed_count: int = 6,
    include_off: bool = True,
    preset_modes: list[str] | None = None,
) -> dict[str, Any]:
    """Quantize a 0..100% track or wheel angle into discrete bucket k in {0..N}."""
    p = max(0.0, min(100.0, float(pct_0_100)))
    n = max(2, min(12, int(speed_count or 6)))
    if include_off:
        total_slots = n + 1
        idx = min(n, int(p * total_slots / 100.0001))
        if idx == 0:
            return {"bucket": 0, "pct": 0, "is_off": True, "preset": None, "n": n}
        k = idx
    else:
        k = min(n, max(1, int(p * n / 100.0001) + 1))
    q_pct = int(round((k * 100.0) / n))
    preset = None
    if preset_modes and len(preset_modes) > 0:
        p_idx = min(len(preset_modes) - 1, max(0, int(round((k - 1) * (len(preset_modes) - 1) / max(1, n - 1)))))
        preset = str(preset_modes[p_idx])
    return {"bucket": k, "pct": q_pct, "is_off": False, "preset": preset, "n": n}


async def _execute_ha_fan_action(
    hass: HomeAssistant,
    eid: str,
    cur_st: State | None,
    spec: dict[str, Any],
    mem: dict[str, Any],
    ctrl_id: str,
    turn_off: bool,
    target_val: float | int | str | None,
    incoming_pct: float | None,
    blocking: bool = False,
) -> dict[str, Any]:
    """D30: N-speed quantized fan dispatch with bucket dedupe and non-% set_preset_mode fallback."""
    attrs = (cur_st.attributes or {}) if cur_st else {}
    sf = int(attrs.get("supported_features") or 0)
    sup_pct = bool(sf & 1)
    sup_preset = bool(sf & 8)
    presets = list(attrs.get("preset_modes") or [])
    fc = spec.get("fanConfig") or {}
    pct_step = float(attrs.get("percentage_step") or 0)
    auto_n = int(round(100.0 / pct_step)) if pct_step > 0 else (len(presets) if presets else 6)
    raw_n = fc.get("speedCount") or spec.get("fanSpeedCount") or spec.get("steps") or auto_n
    smooth_mode = str(raw_n).lower() == "smooth"
    n_speeds = max(2, min(12, auto_n if smooth_mode else int(raw_n or auto_n)))
    inc_off = bool(fc.get("includeOff", spec.get("includeOff", True)))

    if ctrl_id == "oscillate" and not turn_off:
        cur_osc = bool(attrs.get("oscillating"))
        await hass.services.async_call("fan", "oscillate", {"entity_id": eid, "oscillating": not cur_osc}, blocking=blocking)
        return {"ok": True, "entity_id": eid, "service": f"fan.oscillate({not cur_osc}) \u2192 {eid}"}

    if turn_off:
        await hass.services.async_call("fan", "turn_off", {"entity_id": eid}, blocking=blocking)
        mem["lastFanBucket"] = 0
        mem["lastFanBucketTs"] = time.monotonic()
        return {"ok": True, "entity_id": eid, "turn_off": True, "bucket": 0, "pct": 0, "service": f"fan.turn_off \u2192 {eid}"}

    # Explicit test bucket pill override (e.g. clicking Speed 4 (67%))
    raw_test_b = spec.get("fanTestBucket")
    if raw_test_b is not None:
        tb = max(0, min(n_speeds, int(raw_test_b)))
        if tb == 0:
            await hass.services.async_call("fan", "turn_off", {"entity_id": eid}, blocking=blocking)
            return {"ok": True, "entity_id": eid, "turn_off": True, "bucket": 0, "pct": 0, "service": f"fan.turn_off \u2192 {eid}"}
        q_pct = int(round((tb * 100.0) / n_speeds))
        q = {
            "bucket": tb,
            "pct": q_pct,
            "is_off": False,
            "preset": str(presets[min(len(presets) - 1, max(0, int(round((tb - 1) * (len(presets) - 1) / max(1, n_speeds - 1)))))]) if presets else None,
            "n": n_speeds,
        }
    else:
        eff_pct = incoming_pct if incoming_pct is not None else (float(target_val) if isinstance(target_val, (int, float)) else 50.0)
        if smooth_mode and sup_pct:
            q_pct = int(round(max(0.0, min(100.0, eff_pct))))
            q = {"bucket": q_pct, "pct": q_pct, "is_off": q_pct == 0, "preset": None, "n": n_speeds}
        else:
            q = _quantize_fan_speed(eff_pct, n_speeds, inc_off, presets)

    now_mono = time.monotonic()
    skip_dedupe = bool(raw_test_b is not None)
    if (not skip_dedupe) and mem.get("lastFanBucket") == q["bucket"] and (now_mono - float(mem.get("lastFanBucketTs") or 0)) < 1.2:
        return {"ok": True, "entity_id": eid, "deduped": True, "bucket": q["bucket"], "pct": q["pct"], "service": f"fan.dedupe(b={q['bucket']}) \u2192 {eid}"}
    mem["lastFanBucket"] = q["bucket"]
    mem["lastFanBucketTs"] = now_mono

    if q["is_off"]:
        await hass.services.async_call("fan", "turn_off", {"entity_id": eid}, blocking=blocking)
        return {"ok": True, "entity_id": eid, "turn_off": True, "bucket": 0, "pct": 0, "service": f"fan.turn_off \u2192 {eid}"}

    # STRICT: never call fan.set_percentage when !(supported_features & 1)!
    if sup_pct:
        await hass.services.async_call("fan", "set_percentage", {"entity_id": eid, "percentage": int(q["pct"])}, blocking=blocking)
        return {"ok": True, "entity_id": eid, "turn_off": False, "bucket": q["bucket"], "value": q["pct"], "pct": q["pct"], "service": f"fan.set_percentage({q['pct']}%) \u2192 {eid}"}
    if sup_preset and q.get("preset"):
        await hass.services.async_call("fan", "set_preset_mode", {"entity_id": eid, "preset_mode": str(q["preset"])}, blocking=blocking)
        return {"ok": True, "entity_id": eid, "turn_off": False, "bucket": q["bucket"], "preset_mode": q["preset"], "service": f"fan.set_preset_mode({q['preset']}) \u2192 {eid}"}
    await hass.services.async_call("fan", "turn_on", {"entity_id": eid}, blocking=blocking)
    return {"ok": True, "entity_id": eid, "turn_off": False, "bucket": q["bucket"], "service": f"fan.turn_on \u2192 {eid}"}


async def execute_ha_smart_rule(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession,
    rule: dict[str, Any],
    runtime_mem: dict[str, dict[str, Any]],
    incoming_pct: float | None = None,
    blocking: bool = False,
    step_dir: int = 0,
) -> dict[str, Any]:
    """Execute Continuous Slider, Step-Cycle, Preset-Jump, or Binary/Enum rule on any HA entity!"""
    eid = str(rule.get("entity_id") or "")
    if not eid:
        return {"ok": False, "error": "missing entity_id"}
    domain = eid.split(".")[0]
    spec = rule.get("ruleSpec") or {}
    mode = str(spec.get("behaviorMode") or "binary")
    ctrl_id = str(spec.get("controlId") or "power")
    min_v = float(spec.get("minVal", 0))
    max_v = float(spec.get("maxVal", 100))

    mkey = f"{rule.get('id') or eid}:{ctrl_id}"
    mem = runtime_mem.setdefault(mkey, {"stepIdx": -1, "lastVal": None, "isOn": False})

    cur_st = hass.states.get(eid)
    is_currently_on = bool(cur_st and cur_st.state not in ("off", "closed", "locked", "unavailable", "unknown"))

    turn_off = False
    target_val: float | int | str | None = None

    if step_dir != 0 and mode in ("slider_range", "step_cycle"):
        steps_n = max(2, min(12, int(spec.get("steps") or 6)))
        step_sz = max(5.0, (max_v - min_v) / float(steps_n))
        base_v = mem.get("lastVal")
        if base_v is None and cur_st is not None:
            for attr_k in ("percentage", "current_position", "temperature", "color_temp_kelvin"):
                av = cur_st.attributes.get(attr_k)
                if isinstance(av, (int, float)):
                    base_v = float(av)
                    break
            if base_v is None and isinstance(cur_st.attributes.get("brightness"), (int, float)):
                base_v = round((float(cur_st.attributes["brightness"]) / 255.0) * 100.0)
        cur_num = float(base_v) if isinstance(base_v, (int, float)) else ((min_v + max_v) / 2.0)
        nxt = max(min_v, min(max_v, cur_num + (step_dir * step_sz)))
        target_val = int(round(nxt))
        turn_off = target_val <= 0 and min_v == 0 and ctrl_id in ("speed", "brightness", "volume")
        mem["isOn"] = not turn_off
        mem["lastVal"] = target_val
    elif mode == "slider_range":
        pct01 = max(0.0, min(100.0, float(incoming_pct if incoming_pct is not None else 50.0))) / 100.0
        target_val = round(min_v + pct01 * (max_v - min_v))
        if target_val <= 0 and min_v == 0 and ctrl_id in ("speed", "brightness", "volume"):
            turn_off = True
    elif mode == "step_cycle":
        steps_n = max(2, min(12, int(spec.get("steps") or 6)))
        inc_off = spec.get("includeOff", True) is not False
        seq: list[int | None] = [None] if inc_off else []
        for i in range(steps_n):
            frac = 1.0 if steps_n == 1 else (((i + 1) / steps_n) if inc_off else (i / (steps_n - 1)))
            seq.append(int(round(min_v + frac * (max_v - min_v))))
        mem["stepIdx"] = (int(mem["stepIdx"]) + 1) % len(seq)
        picked = seq[mem["stepIdx"]]
        if picked is None:
            turn_off = True
            mem["isOn"] = False
        else:
            target_val = picked
            mem["isOn"] = True
            mem["lastVal"] = picked
    elif mode == "preset_jump":
        p_val = float(spec.get("presetVal", 50))
        if spec.get("smartToggleOff", True) is not False and (mem["isOn"] or is_currently_on) and mem["lastVal"] == p_val:
            turn_off = True
            mem["isOn"] = False
        else:
            target_val = int(round(p_val)) if p_val.is_integer() else p_val
            mem["isOn"] = True
            mem["lastVal"] = p_val
    elif mode == "enum_cycle":
        opts = list(spec.get("options") or ["off", "cool", "heat", "auto"])
        mem["stepIdx"] = (int(mem["stepIdx"]) + 1) % max(1, len(opts))
        target_val = opts[mem["stepIdx"]]
        turn_off = str(target_val).lower() == "off"
    else:
        b_act = str(spec.get("binaryAction") or "toggle")
        if b_act in ("off", "close", "lock"):
            turn_off = True
            mem["isOn"] = False
        elif b_act in ("on", "open", "unlock"):
            turn_off = False
            mem["isOn"] = True
            target_val = 100
        else:
            turn_off = is_currently_on
            mem["isOn"] = not turn_off
            target_val = 0 if turn_off else 100

    if cur_st and cur_st.attributes.get("external_ecosystem"):
        await execute_folded_external_command(hass, http_session, eid, cur_st, ctrl_id, turn_off, target_val)
        return {"ok": True, "entity_id": eid, "turn_off": turn_off, "value": target_val, "folded": True, "service": f"folded.{domain} \u2192 {eid}"}

    if domain == "cover":
        if spec.get("blindDirectCmd") or str(spec.get("behaviorMode") or "") == "slider_range" or ctrl_id == "position" or incoming_pct is not None:
            eff_target = incoming_pct if (incoming_pct is not None and (ctrl_id == "position" or spec.get("behaviorMode") == "slider_range")) else target_val
            if eff_target is None and spec.get("blindTargetPct") is not None:
                eff_target = spec.get("blindTargetPct")
            return await _execute_ha_cover_action(hass, eid, cur_st, spec, ctrl_id, turn_off, eff_target, blocking=blocking)
        return await _execute_ha_cover_action(hass, eid, cur_st, spec, ctrl_id, turn_off, target_val, blocking=blocking)

    if domain == "fan" and (ctrl_id == "speed" or ctrl_id == "oscillate" or spec.get("fanTestBucket") is not None or spec.get("fanConfig") or str(spec.get("behaviorMode") or "") == "slider_range"):
        return await _execute_ha_fan_action(hass, eid, cur_st, spec, mem, ctrl_id, turn_off, target_val, incoming_pct, blocking=blocking)

    try:
        if turn_off:
            if domain == "lock":
                svc_used = "lock.lock"
                await hass.services.async_call("lock", "lock", {"entity_id": eid}, blocking=blocking)
            elif domain == "climate":
                svc_used = "climate.set_hvac_mode(off)"
                await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"}, blocking=blocking)
            else:
                tgt_dom = domain if hass.services.has_service(domain, "turn_off") else "homeassistant"
                svc_used = f"{tgt_dom}.turn_off"
                await hass.services.async_call(tgt_dom, "turn_off", {"entity_id": eid}, blocking=blocking)
            return {"ok": True, "entity_id": eid, "turn_off": True, "service": f"{svc_used} \u2192 {eid}"}

        svc_used = f"{domain}.turn_on"
        if domain == "fan":
            return await _execute_ha_fan_action(hass, eid, cur_st, spec, mem, ctrl_id, False, target_val, incoming_pct, blocking=blocking)
        elif domain == "select":
            attrs = (cur_st.attributes or {}) if cur_st else {}
            opts = list(attrs.get("options") or [])
            fc = spec.get("fanConfig") or {}
            if opts and (spec.get("fanTestBucket") is not None or fc):
                tb = spec.get("fanTestBucket")
                if tb is not None:
                    opt_idx = max(0, min(len(opts) - 1, int(tb) - 1)) if int(tb) > 0 else 0
                else:
                    q = _quantize_fan_speed(incoming_pct if incoming_pct is not None else 50.0, len(opts), bool(fc.get("includeOff", False)), opts)
                    opt_idx = max(0, min(len(opts) - 1, int(q["bucket"]) - 1)) if q["bucket"] > 0 else 0
                target_val = str(opts[opt_idx])
            svc_used = f"select.select_option({target_val})"
            await hass.services.async_call("select", "select_option", {"entity_id": eid, "option": str(target_val)}, blocking=blocking)
        elif domain == "number":
            attrs = (cur_st.attributes or {}) if cur_st else {}
            n_min = float(attrs.get("min") if attrs.get("min") is not None else 0)
            n_max = float(attrs.get("max") if attrs.get("max") is not None else 100)
            fc = spec.get("fanConfig") or {}
            if spec.get("fanTestBucket") is not None or fc:
                n_spd = max(2, min(12, int(fc.get("speedCount") or spec.get("steps") or 6)))
                if spec.get("fanTestBucket") is not None:
                    k_b = max(0, min(n_spd, int(spec.get("fanTestBucket"))))
                else:
                    q = _quantize_fan_speed(incoming_pct if incoming_pct is not None else 50.0, n_spd, bool(fc.get("includeOff", True)))
                    k_b = int(q["bucket"])
                target_val = round(n_min + (k_b / n_spd) * (n_max - n_min), 1)
            svc_used = f"number.set_value({target_val})"
            await hass.services.async_call("number", "set_value", {"entity_id": eid, "value": float(target_val)}, blocking=blocking)
        elif domain == "climate" and ctrl_id == "target_temp" and target_val is not None:
            if cur_st and cur_st.state == "off":
                modes = cur_st.attributes.get("hvac_modes") or []
                wake_m = "cool" if "cool" in modes else ("heat_cool" if "heat_cool" in modes else ("heat" if "heat" in modes else None))
                if wake_m:
                    await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": wake_m}, blocking=blocking)
            svc_used = f"climate.set_temperature({float(target_val)}\u00b0C)"
            await hass.services.async_call("climate", "set_temperature", {"entity_id": eid, "temperature": float(target_val)}, blocking=blocking)
        elif domain == "climate" and ctrl_id == "hvac_mode" and target_val is not None:
            svc_used = f"climate.set_hvac_mode({target_val})"
            await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": str(target_val)}, blocking=blocking)
        elif domain == "humidifier" and ctrl_id == "humidity" and target_val is not None:
            svc_used = f"humidifier.set_humidity({int(target_val)}%)"
            await hass.services.async_call("humidifier", "turn_on", {"entity_id": eid}, blocking=blocking)
            await hass.services.async_call("humidifier", "set_humidity", {"entity_id": eid, "humidity": int(target_val)}, blocking=blocking)
        elif domain == "media_player" and ctrl_id == "volume" and target_val is not None:
            svc_used = f"media_player.volume_set({int(target_val)}%)"
            await hass.services.async_call("media_player", "volume_set", {"entity_id": eid, "volume_level": max(0.0, min(1.0, float(target_val) / 100.0))}, blocking=blocking)
        elif domain == "media_player" and ctrl_id == "play_pause":
            svc_used = "media_player.media_play_pause"
            await hass.services.async_call("media_player", "media_play_pause", {"entity_id": eid}, blocking=blocking)
        elif domain == "media_player" and ctrl_id == "source_cycle" and target_val is not None:
            svc_used = f"media_player.select_source({target_val})"
            await hass.services.async_call("media_player", "select_source", {"entity_id": eid, "source": str(target_val)}, blocking=blocking)
        elif domain == "light" and ctrl_id == "brightness" and target_val is not None:
            svc_used = f"light.turn_on({int(target_val)}%)"
            await hass.services.async_call("light", "turn_on", {"entity_id": eid, "brightness_pct": int(target_val)}, blocking=blocking)
        elif domain == "light" and ctrl_id == "color_temp" and target_val is not None:
            svc_used = f"light.turn_on({int(target_val)}K)"
            await hass.services.async_call("light", "turn_on", {"entity_id": eid, "color_temp_kelvin": int(target_val)}, blocking=blocking)
        elif domain == "light" and ctrl_id == "hue" and target_val is not None:
            svc_used = f"light.turn_on(hue={round(float(target_val))}\u00b0)"
            await hass.services.async_call("light", "turn_on", {"entity_id": eid, "hs_color": [float(target_val) % 360.0, 90.0]}, blocking=blocking)
        elif domain == "lock":
            svc_used = "lock.unlock"
            await hass.services.async_call("lock", "unlock", {"entity_id": eid}, blocking=blocking)
        else:
            tgt_dom = domain if hass.services.has_service(domain, "turn_on") else "homeassistant"
            svc_used = f"{tgt_dom}.turn_on"
            await hass.services.async_call(tgt_dom, "turn_on", {"entity_id": eid}, blocking=blocking)

        return {"ok": True, "entity_id": eid, "turn_off": False, "value": target_val, "service": f"{svc_used} \u2192 {eid}"}
    except Exception as exc:
        _LOGGER.warning("Smart rule execution failed for %s: %s", eid, exc)
        return {"ok": False, "entity_id": eid, "error": str(exc)}


def _map_showcase_dev_to_folded_ha(dev: dict[str, Any], eco: str, ep_url: str) -> dict[str, Any] | None:
    """Convert a GSH (:8590) or ASH (:8589) device into a registered HA entity spec."""
    k = str(dev.get("kind") or "")
    if k in ("occupancy", "motion", "contact", "leak", "smoke", "co", "temp_sensor", "humidity_sensor", "lux_sensor", "doorbell", "camera", "media", "tv", "valve", "faucet"):
        return None
    raw_id = str(dev.get("id") or "").lower().replace("-", "_")
    pfx = "ash" if eco == "alexa_sh" else "gsh"
    clean_slug = raw_id.replace("alx_", "").replace("gsh_", "")
    name = f"[{'ASH' if eco == 'alexa_sh' else 'GSH'}] {dev.get('name') or clean_slug}"
    room = str(dev.get("room") or "Whole Home")

    domain = "switch"
    st_val = "on" if dev.get("on") or dev.get("active") else "off"
    attrs: dict[str, Any] = {"external_ecosystem": eco}

    if k in ("rgb_light", "cct_light"):
        domain = "light"
        st_val = "on" if dev.get("on") else "off"
        attrs["has_color"] = k == "rgb_light"
        attrs["has_cct"] = True
        attrs["has_brightness"] = True
        attrs["supported_color_modes"] = ["hs", "color_temp"] if k == "rgb_light" else ["color_temp"]
        attrs["brightness"] = int(round((float(dev.get("bri") or 80) / 100.0) * 255))
        attrs["color_temp_kelvin"] = 4000
    elif k in ("fan", "purifier"):
        domain = "fan"
        st_val = "on" if dev.get("active") else "off"
        attrs["percentage"] = int(dev.get("speed") or 60)
        attrs["max_speed"] = 6
        attrs["percentage_step"] = 16.67
    elif k in ("thermostat", "heater_cooler"):
        domain = "climate"
        st_val = str(dev.get("mode") or ("cool" if dev.get("active", True) else "off")).lower()
        attrs["min_temp"] = 16
        attrs["max_temp"] = 30
        attrs["temperature"] = int(dev.get("targetTemp") or 21)
        attrs["hvac_modes"] = ["off", "cool", "heat", "auto"]
    elif k in ("blind", "curtain", "window", "door", "garage", "gate"):
        domain = "cover"
        is_open = bool(dev.get("open")) or int(dev.get("position") or 0) > 3
        st_val = "open" if is_open else "closed"
        attrs["current_position"] = int(dev.get("position") if dev.get("position") is not None else (100 if is_open else 0))
    elif k == "humidifier":
        domain = "humidifier"
        st_val = "on" if dev.get("active") else "off"
        attrs["min_humidity"] = 30
        attrs["max_humidity"] = 80
        attrs["humidity"] = int(dev.get("humidity") or 55)
    elif k == "lock":
        domain = "lock"
        st_val = "locked" if dev.get("locked", True) else "unlocked"

    eid = f"{domain}.{pfx}_{clean_slug}"
    return {
        "unique_id": f"mlrs_{pfx}_{clean_slug}",
        "entity_id": eid,
        "name": name,
        "room": room,
        "ecosystem": eco,
        "state": st_val,
        "attributes": attrs,
        "bridge_endpoint": ep_url,
        "bridge_device_id": str(dev.get("id") or ""),
        "voice_phrase_prefix": str(dev.get("name") or clean_slug),
    }


def _prune_removed_entities(hass: HomeAssistant, removed_items: list[dict[str, Any]]) -> None:
    """Remove deselected or native-covered folded entities from HA's Entity Registry & StateMachine."""
    if not removed_items:
        return
    ent_reg = er.async_get(hass)
    for old in removed_items:
        uid = str(old.get("unique_id") or "")
        eid = str(old.get("entity_id") or "")
        domain = eid.split(".")[0] if "." in eid else ""
        if domain and uid:
            reg_eid = ent_reg.async_get_entity_id(domain, DOMAIN, uid)
            if reg_eid:
                ent_reg.async_remove(reg_eid)
        if eid and ent_reg.async_get(eid):
            ent_reg.async_remove(eid)
        if eid and hass.states.get(eid):
            hass.states.async_remove(eid)


async def async_bulk_sync_all_groups(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession | None = None,
    host: str = "127.0.0.1",
    include_sandboxes: bool | None = None,
) -> int:
    """Sync gap-filled Amazon Alexa GraphQL group + optional GSH/ASH sandboxes & prune duplicates."""
    store = hass.data.setdefault(DOMAIN, {})
    sess = async_get_clientsession(hass)
    prefs = get_studio_sync_preferences(hass)
    use_sandboxes = prefs["include_virtual_sandboxes"] if include_sandboxes is None else include_sandboxes

    prev_folded: list[dict[str, Any]] = list(store.get("_folded_devices") or [])
    by_eid: dict[str, dict[str, Any]] = {}
    removed_items: list[dict[str, Any]] = []

    # Keep custom user-created voice items; rebuild cloud & sandbox items according to active preferences
    for d in prev_folded:
        uid = str(d.get("unique_id") or "")
        if uid.startswith("mlrs_custom_"):
            by_eid[d["entity_id"]] = d

    added_or_updated = 0

    # 1. Plain-HA Amazon Alexa GraphQL Gap-Fill Sync
    alexa_imported, _ = await async_sync_alexa_graphql_devices(hass, sess)
    prev_by_eid = {d["entity_id"]: d for d in prev_folded if d.get("entity_id")}
    now_m = time.monotonic()
    for item in alexa_imported:
        prev = prev_by_eid.get(item["entity_id"])
        if prev and (now_m - float(prev.get("_last_mutation_ts") or 0.0) < 12.0):
            by_eid[item["entity_id"]] = prev
            continue
        by_eid[item["entity_id"]] = item
        mount_folded_entity_state(hass, item)
        added_or_updated += 1

    # 1b. Plain-HA Google Smart Home (GSH) Gap-Fill Sync
    gsh_imported = await async_sync_google_smart_home_devices(hass)
    for g_item in gsh_imported:
        prev_g = prev_by_eid.get(g_item["entity_id"])
        if prev_g and (now_m - float(prev_g.get("_last_mutation_ts") or 0.0) < 12.0):
            by_eid[g_item["entity_id"]] = prev_g
            continue
        by_eid[g_item["entity_id"]] = g_item
        mount_folded_entity_state(hass, g_item)
        added_or_updated += 1

    # 2. Optional 3D Virtual ASH (:8589) & GSH (:8590) Sandbox Groups
    if use_sandboxes:
        for eco, ep in (("google_sh", f"http://{host}:8590"), ("alexa_sh", f"http://{host}:8589")):
            if (eco == "google_sh" and prefs["google_sync_mode"] == "disabled") or (eco == "alexa_sh" and prefs["alexa_sync_mode"] == "disabled"):
                continue
            try:
                async with sess.get(f"{ep}/api/state", timeout=aiohttp.ClientTimeout(total=2.0)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for d in (data.get("devices") or []):
                            mapped = _map_showcase_dev_to_folded_ha(d, eco, ep)
                            if mapped:
                                by_eid[mapped["entity_id"]] = mapped
                                mount_folded_entity_state(hass, mapped)
                                added_or_updated += 1
            except Exception:
                # Preserve previously-saved sandbox entities if sandbox HTTP port is temporarily sleeping
                for old in prev_folded:
                    if old.get("bridge_endpoint") == ep and old["entity_id"] not in by_eid:
                        by_eid[old["entity_id"]] = old

    # Prune any previous cloud/sandbox entity that is now excluded by Smart Deduplication or Options!
    kept_uids = {str(v.get("unique_id") or "") for v in by_eid.values()}
    for old in prev_folded:
        if str(old.get("unique_id") or "") not in kept_uids:
            removed_items.append(old)
    _prune_removed_entities(hass, removed_items)

    next_list = list(by_eid.values())
    store["_folded_devices"] = next_list
    await hass.async_add_executor_job(save_folded_devices, hass, next_list)
    async_dispatcher_send(hass, SIGNAL_FOLDED_UPDATED)
    return added_or_updated


async def async_setup_smart_home_bridge_runtime(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession | None = None,
) -> Any:
    """Initialize saved folded entities, run native-aware Alexa GraphQL sync, and schedule 90s refresh."""
    store = hass.data.setdefault(DOMAIN, {})
    sess = async_get_clientsession(hass)
    store["_http_session"] = sess
    if "_smart_rules" not in store:
        store["_smart_rules"] = await hass.async_add_executor_job(load_smart_rules, hass)
    if "_folded_devices" not in store:
        saved = await hass.async_add_executor_job(load_folded_devices, hass)
        for d in saved:
            d.setdefault("unique_id", f"mlrs_folded_{_slugify(d.get('entity_id', 'dev'))}")
        store["_folded_devices"] = saved
    async_dispatcher_send(hass, SIGNAL_FOLDED_UPDATED)

    async def _initial_and_periodic_sync(_now=None):
        try:
            await async_bulk_sync_all_groups(hass, sess)
        except Exception as exc:
            _LOGGER.warning("Alexa GraphQL bulk sync error: %s", exc)

    hass.async_create_task(_initial_and_periodic_sync(None))
    return async_track_time_interval(hass, _initial_and_periodic_sync, timedelta(seconds=90))


class MilightSmartTargetsView(HomeAssistantView):
    url = f"/api/{DOMAIN}/smart_targets"
    name = f"api:{DOMAIN}:smart_targets"
    requires_auth = True

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        targets = discover_ha_smart_targets(hass)
        rules = hass.data.get(DOMAIN, {}).get("_smart_rules") or []
        return self.json({
            "ok": True,
            "devices": targets,
            "rules": rules,
            "has_google_assistant_sdk": hass.services.has_service("google_assistant_sdk", "send_text_command"),
            "has_alexa_integration": bool(hass.config_entries.async_entries("alexa_devices")) or any(t["source"] == "alexa_sh" for t in targets),
        })


class MilightSmartRulesView(HomeAssistantView):
    url = f"/api/{DOMAIN}/smart_rules"
    name = f"api:{DOMAIN}:smart_rules"
    requires_auth = True

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        store = hass.data.setdefault(DOMAIN, {})
        rules: list[dict[str, Any]] = list(store.get("_smart_rules") or [])
        runtime_mem: dict[str, dict[str, Any]] = store.setdefault("_smart_runtime_mem", {})
        http_session: aiohttp.ClientSession = store.get("_http_session")

        op = str(body.get("op") or "upsert")
        if op == "test" and body.get("rule"):
            rule_obj = dict(body["rule"])
            spec_obj = rule_obj.get("ruleSpec") or {}
            eff_pct = body.get("pct")
            if eff_pct is None:
                eff_pct = spec_obj.get("blindTargetPct")
            if eff_pct is None:
                eff_pct = spec_obj.get("testPct")
            res = await execute_ha_smart_rule(hass, http_session, rule_obj, runtime_mem, eff_pct, blocking=True)
            return self.json(res)
        if op == "delete":
            rid = str(body.get("id") or "")
            rules = [r for r in rules if r.get("id") != rid]
        elif body.get("rule"):
            new_r = dict(body["rule"])
            if not new_r.get("id"):
                new_r["id"] = f"shr_{int(time.time() * 1000)}"
            rules = [
                r for r in rules
                if not (
                    r.get("id") == new_r["id"]
                    or (
                        new_r.get("replaceSlot")
                        and str(r.get("remoteHex", "")).upper() == str(new_r.get("remoteHex", "")).upper()
                        and str(r.get("zone")) == str(new_r.get("zone"))
                        and str(r.get("control")) == str(new_r.get("control"))
                        and str(r.get("gesture", "single")) == str(new_r.get("gesture", "single"))
                    )
                )
            ]
            rules.append(new_r)

        store["_smart_rules"] = rules
        await hass.async_add_executor_job(save_smart_rules, hass, rules)
        return self.json({"ok": True, "rules": rules})


class MilightFoldExternalDevicesView(HomeAssistantView):
    """Bulk-sync Amazon Alexa Cloud GraphQL devices + GSH group + custom voice devices into plain HA."""
    url = f"/api/{DOMAIN}/fold_external_devices"
    name = f"api:{DOMAIN}:fold_external_devices"
    requires_auth = True

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        store = hass.data.setdefault(DOMAIN, {})
        http_session: aiohttp.ClientSession = store.get("_http_session")
        folded: list[dict[str, Any]] = list(store.get("_folded_devices") or [])
        by_eid: dict[str, dict[str, Any]] = {d["entity_id"]: d for d in folded if d.get("entity_id")}

        mode = str(body.get("mode") or "sync_bridges")
        added_count = 0

        if mode == "add_custom":
            eco = str(body.get("ecosystem") or "google_sh")
            dom = str(body.get("domain") or "switch")
            nm = str(body.get("name") or "External Smart Device").strip()
            slug = _slugify(nm)
            pfx = "ash" if eco == "alexa_sh" else "gsh"
            eid = f"{dom}.{pfx}_{slug}"
            item = {
                "unique_id": f"mlrs_custom_{pfx}_{slug}",
                "entity_id": eid,
                "name": f"[{'ASH' if eco == 'alexa_sh' else 'GSH'}] {nm}",
                "room": str(body.get("room") or "Whole Home"),
                "ecosystem": eco,
                "state": "off",
                "attributes": {"external_ecosystem": eco, "min_temp": 16, "max_temp": 30, "hvac_modes": ["off", "cool", "heat", "auto"], "percentage_step": 16.67},
                "voice_phrase_prefix": str(body.get("voice_phrase") or nm),
            }
            by_eid[eid] = item
            store["_folded_devices"] = list(by_eid.values())
            await hass.async_add_executor_job(save_folded_devices, hass, store["_folded_devices"])
            async_dispatcher_send(hass, SIGNAL_FOLDED_UPDATED)
            added_count = 1
        elif mode == "clear":
            store["_folded_devices"] = []
            await hass.async_add_executor_job(save_folded_devices, hass, [])
        else:
            host = str(body.get("host") or "127.0.0.1")
            added_count = await async_bulk_sync_all_groups(hass, http_session, host=host, include_sandboxes=True)

        return self.json({
            "ok": True,
            "added": added_count,
            "total_folded": len(store.get("_folded_devices") or []),
            "devices": discover_ha_smart_targets(hass),
        })


class MilightEcosystemAccountsView(HomeAssistantView):
    """Serve live Amazon Alexa & Google Smart Home linked-account banner metadata to MiBoxer Studio."""
    url = f"/api/{DOMAIN}/ecosystem_accounts"
    name = f"api:{DOMAIN}:ecosystem_accounts"
    requires_auth = True

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        return self.json({"ok": True, **get_ecosystem_account_summary(hass)})


class MilightStudioBrandIconView(HomeAssistantView):
    """Serve crisp inline Amazon Alexa & Google Smart Home SVG icons for HA ConfigFlow & OptionsFlow Markdown."""
    url = "/api/milight_remote_studio/brand_icon/{brand}.svg"
    name = "api:milight_remote_studio:brand_icon"
    requires_auth = False

    async def get(self, request, brand: str):
        from aiohttp import web
        if brand == "alexa":
            svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="20" height="20"><circle cx="12" cy="12" r="11" fill="#00CAFF"/><path d="M6.2 13.6c2.6 2.7 7.6 2.9 11.2.3" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"/><path d="M15.8 12.6l2.1 1-.7 2.2" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        else:
            svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="20" height="20"><path d="M12 2.5L3.5 9.8v10.7h17V9.8L12 2.5z" fill="#fff" stroke="#cbd5e1"/><path d="M12 2.5L3.5 9.8h5.1L12 6.8l3.4 3h5.1L12 2.5z" fill="#EA4335"/><rect x="3.5" y="9.8" width="4" height="10.7" fill="#FBBC05"/><rect x="16.5" y="9.8" width="4" height="10.7" fill="#4285F4"/><rect x="7.5" y="16.3" width="9" height="4.2" fill="#34A853"/></svg>'
        return web.Response(text=svg, content_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

