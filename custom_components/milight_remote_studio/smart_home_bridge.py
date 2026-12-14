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
        pct_step = float(attrs.get("percentage_step") or 16.67)
        def_steps = max(2, min(12, int(round(100.0 / pct_step)))) if pct_step > 0 else 6
        ctrls.append({"id": "speed", "label": f"Fan Speed ({def_steps}-Speed / %)", "type": "range", "min": 0, "max": 100, "step": max(1, int(round(pct_step))), "unit": "%", "defaultSteps": def_steps, "defaultPreset": 50})
        if "oscillating" in attrs or (attrs.get("supported_features", 0) & 2):
            ctrls.append({"id": "oscillate", "label": "Oscillation Toggle", "type": "binary", "actions": ["toggle"]})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "climate":
        min_t = int(attrs.get("min_temp") or 16)
        max_t = int(attrs.get("max_temp") or 30)
        ctrls.append({"id": "target_temp", "label": "Target Temperature", "type": "range", "min": min_t, "max": max_t, "step": 1, "unit": "\u00b0C", "defaultSteps": 5, "defaultPreset": 22})
        modes = attrs.get("hvac_modes") or ["off", "cool", "heat", "auto"]
        ctrls.append({"id": "hvac_mode", "label": "HVAC Mode Cycle", "type": "enum", "options": list(modes)})
        ctrls.append({"id": "power", "label": "Power On / Off", "type": "binary", "actions": ["toggle", "on", "off"]})
    elif domain == "cover":
        sup_pos = bool(attrs.get("supported_features", 0) & 4) or "current_position" in attrs
        if sup_pos:
            ctrls.append({"id": "position", "label": "Open Position", "type": "range", "min": 0, "max": 100, "step": 25, "unit": "%", "defaultSteps": 4, "defaultPreset": 50})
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


def discover_ha_smart_targets(hass: HomeAssistant) -> list[dict[str, Any]]:
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)

    out: list[dict[str, Any]] = []
    for st in hass.states.async_all():
        domain = st.domain
        if domain not in CONTROLLABLE_DOMAINS:
            continue
        eid = st.entity_id
        e_entry = ent_reg.async_get(eid)
        platform = e_entry.platform if e_entry else str(st.attributes.get("platform") or "")
        uid = e_entry.unique_id if e_entry else ""
        area_id = e_entry.area_id if e_entry else None
        if not area_id and e_entry and e_entry.device_id:
            d_entry = dev_reg.async_get(e_entry.device_id)
            if d_entry:
                area_id = d_entry.area_id
        area_obj = area_reg.async_get_area(area_id) if area_id else None
        room_name = area_obj.name if area_obj else str(st.attributes.get("room") or "Whole Home")

        source, badge = _classify_ha_ecosystem(platform, eid, st.attributes, uid)
        cat, rgb = _classify_category_and_rgb(domain, domain)
        friendly = str(st.attributes.get("friendly_name") or eid)

        s_val = st.state
        badge_state = s_val.capitalize()
        if domain == "climate" and s_val != "off":
            t_cur = st.attributes.get("temperature") or st.attributes.get("current_temperature")
            badge_state = f"{s_val.capitalize()} {t_cur}\u00b0C" if t_cur is not None else s_val.capitalize()
        elif domain == "fan" and s_val == "on":
            pct = st.attributes.get("percentage")
            badge_state = f"{pct}%" if pct is not None else "On"
        elif domain == "cover":
            pos = st.attributes.get("current_position")
            badge_state = f"{pos}%" if pos is not None else s_val.capitalize()

        out.append({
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
            "controls": _build_controls_for_state(domain, st),
        })

    out.sort(key=lambda x: (0 if x["source"] in ("alexa_sh", "google_sh") else 1, x["room"], x["name"]))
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
    ent_obj = live_entities.get(uid)
    if ent_obj is not None:
        ent_obj.update_from_item(item)
        return

    eid = item["entity_id"]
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
    item = next((d for d in folded_list if d.get("entity_id") == eid), None)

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


async def execute_ha_smart_rule(
    hass: HomeAssistant,
    http_session: aiohttp.ClientSession,
    rule: dict[str, Any],
    runtime_mem: dict[str, dict[str, Any]],
    incoming_pct: float | None = None,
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

    if mode == "slider_range":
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
        return {"ok": True, "entity_id": eid, "turn_off": turn_off, "value": target_val, "folded": True}

    if turn_off:
        if domain == "lock":
            await hass.services.async_call("lock", "lock", {"entity_id": eid}, blocking=False)
        elif domain == "cover":
            await hass.services.async_call("cover", "close_cover", {"entity_id": eid}, blocking=False)
        elif domain == "climate":
            await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"}, blocking=False)
        else:
            await hass.services.async_call(domain if hass.services.has_service(domain, "turn_off") else "homeassistant", "turn_off", {"entity_id": eid}, blocking=False)
        return {"ok": True, "entity_id": eid, "turn_off": True}

    if domain == "fan" and ctrl_id == "speed" and target_val is not None:
        await hass.services.async_call("fan", "set_percentage", {"entity_id": eid, "percentage": int(target_val)}, blocking=False)
    elif domain == "fan" and ctrl_id == "oscillate":
        cur_osc = bool(cur_st and cur_st.attributes.get("oscillating"))
        await hass.services.async_call("fan", "oscillate", {"entity_id": eid, "oscillating": not cur_osc}, blocking=False)
    elif domain == "climate" and ctrl_id == "target_temp" and target_val is not None:
        if cur_st and cur_st.state == "off":
            modes = cur_st.attributes.get("hvac_modes") or []
            wake_m = "cool" if "cool" in modes else ("heat_cool" if "heat_cool" in modes else ("heat" if "heat" in modes else None))
            if wake_m:
                await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": wake_m}, blocking=False)
        await hass.services.async_call("climate", "set_temperature", {"entity_id": eid, "temperature": float(target_val)}, blocking=False)
    elif domain == "climate" and ctrl_id == "hvac_mode" and target_val is not None:
        await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": str(target_val)}, blocking=False)
    elif domain == "cover" and ctrl_id == "position" and target_val is not None:
        await hass.services.async_call("cover", "set_cover_position", {"entity_id": eid, "position": int(target_val)}, blocking=False)
    elif domain == "cover":
        await hass.services.async_call("cover", "open_cover", {"entity_id": eid}, blocking=False)
    elif domain == "humidifier" and ctrl_id == "humidity" and target_val is not None:
        await hass.services.async_call("humidifier", "turn_on", {"entity_id": eid}, blocking=False)
        await hass.services.async_call("humidifier", "set_humidity", {"entity_id": eid, "humidity": int(target_val)}, blocking=False)
    elif domain == "media_player" and ctrl_id == "volume" and target_val is not None:
        await hass.services.async_call("media_player", "volume_set", {"entity_id": eid, "volume_level": max(0.0, min(1.0, float(target_val) / 100.0))}, blocking=False)
    elif domain == "media_player" and ctrl_id == "play_pause":
        await hass.services.async_call("media_player", "media_play_pause", {"entity_id": eid}, blocking=False)
    elif domain == "media_player" and ctrl_id == "source_cycle" and target_val is not None:
        await hass.services.async_call("media_player", "select_source", {"entity_id": eid, "source": str(target_val)}, blocking=False)
    elif domain == "light" and ctrl_id == "brightness" and target_val is not None:
        await hass.services.async_call("light", "turn_on", {"entity_id": eid, "brightness_pct": int(target_val)}, blocking=False)
    elif domain == "light" and ctrl_id == "color_temp" and target_val is not None:
        await hass.services.async_call("light", "turn_on", {"entity_id": eid, "color_temp_kelvin": int(target_val)}, blocking=False)
    elif domain == "light" and ctrl_id == "hue" and target_val is not None:
        await hass.services.async_call("light", "turn_on", {"entity_id": eid, "hs_color": [float(target_val) % 360.0, 90.0]}, blocking=False)
    elif domain == "lock":
        await hass.services.async_call("lock", "unlock", {"entity_id": eid}, blocking=False)
    else:
        await hass.services.async_call(domain if hass.services.has_service(domain, "turn_on") else "homeassistant", "turn_on", {"entity_id": eid}, blocking=False)

    return {"ok": True, "entity_id": eid, "turn_off": False, "value": target_val}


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
            res = await execute_ha_smart_rule(hass, http_session, body["rule"], runtime_mem, body.get("pct"))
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

