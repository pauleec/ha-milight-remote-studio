from __future__ import annotations
from .smart_home_bridge import MilightStudioBrandIconView
# Copyright (C) 2025-2026 Paul Craton (You-Automate)
# SPDX-License-Identifier: GPL-3.0-or-later

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import re
import secrets
import time
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web
import voluptuous as vol
import yaml
from homeassistant.components import frontend, mqtt, panel_custom
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from .smart_home_bridge import (
    FOLDED_PLATFORMS,
    async_setup_smart_home_bridge_runtime,
    MilightEcosystemAccountsView,
    MilightFoldExternalDevicesView,
    MilightSmartRulesView,
    MilightSmartTargetsView,
    execute_ha_smart_rule,
    load_folded_devices,
    load_smart_rules,
    mount_folded_entity_state,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.network import get_url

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

_LOGGER = logging.getLogger(__name__)


_LAST_HA_SH_ANNOUNCE: dict[str, float] = {}


async def _announce_ha_sh_studio_to_hub(hass: HomeAssistant, hub_url: str) -> None:
    clean_hub = str(hub_url or "").rstrip("/")
    if not clean_hub:
        return
    now_m = time.monotonic()
    if now_m - _LAST_HA_SH_ANNOUNCE.get(clean_hub, 0.0) < 240.0:
        return
    try:
        base_url = get_url(hass, allow_internal=True, allow_ip=True).rstrip("/")
    except Exception:
        try:
            base_url = get_url(hass, prefer_external=False).rstrip("/")
        except Exception:
            return
    if not base_url:
        return
    studio_url = f"{base_url}/{DOMAIN}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.5)) as sess:
            cur_meta: dict[str, Any] = {}
            async with sess.get(f"{clean_hub}/api/remotes/studio_meta") as r_get:
                if r_get.status == 200:
                    raw = await r_get.json(content_type=None)
                    if isinstance(raw, dict):
                        cur_meta = raw
            cur_org = dict(cur_meta.get("_house_org") or {})
            cur_studios = dict(cur_org.get("_sh_studios") or {})
            cur_studios["ha"] = {
                "active": True,
                "platform": "home_assistant",
                "url": studio_url,
                "updatedAt": int(time.time() * 1000),
            }
            cur_org["_sh_studios"] = cur_studios
            await sess.post(f"{clean_hub}/api/remotes/studio_meta", json={"_house_org": cur_org})
            _LAST_HA_SH_ANNOUNCE[clean_hub] = now_m
    except Exception as err:
        _LOGGER.debug("Skipped Hub SH studio auto-registration (%s)", err)


BASE_ACTIONS = [
    "on", "off", "set_white", "mode",
    "mode_speed_up", "mode_speed_down", "night_mode",
]


def _extract_analog_val(data: dict[str, Any], act: str) -> Any:
    if data.get("value") is not None:
        return data["value"]
    if act == "brightness":
        # Prefer 0..100 'level'; if only 0..255 'brightness' is present, convert 0..255 -> 0..100 cleanly!
        if data.get("level") is not None:
            return data["level"]
        if data.get("brightness") is not None:
            return round((float(data["brightness"]) / 255.0) * 100.0, 1)
    if act in ("kelvin", "color_temp"):
        for k in ("color_temp", "kelvin"):
            if data.get(k) is not None:
                return data[k]
    if act in data and data[act] is not None:
        return data[act]
    for k in ("level", "saturation", "color_temp", "kelvin", "hue", "argument"):
        if data.get(k) is not None:
            return data[k]
    return None


def _build_event_types(remote: dict[str, Any]) -> list[str]:
    types = list(BASE_ACTIONS)
    gestures = remote.get("gestures") or {}
    if gestures.get("double"):
        types.extend(["on_double", "off_double", "mode_speed_up_double", "mode_speed_down_double", "set_white_double"])
    if gestures.get("triple"):
        types.extend(["on_triple", "off_triple", "mode_speed_up_triple", "mode_speed_down_triple"])

    touch_zones = remote.get("touch_zones") or {}
    for surf_key, prefix in [("hue_ring", "hue_seg_"), ("cct_bar", "cct_seg_"), ("sat_bar", "sat_seg_"), ("bri_bar", "bri_seg_")]:
        surf = touch_zones.get(surf_key) or {}
        if surf.get("enabled"):
            segs = max(1, min(12, int(surf.get("segments") or 4)))
            types.extend(f"{prefix}{i}" for i in range(1, segs + 1))

    return list(dict.fromkeys(types))


async def _publish_remote_discovery(hass: HomeAssistant, remote: dict[str, Any], hub_device_id: str) -> None:
    hex_id = str(remote.get("hex") or "").strip()
    if not hex_id:
        return
    slug = hex_id.lower()
    name = str(remote.get("name") or hex_id)
    model = str(remote.get("model") or remote.get("visual_model") or remote.get("type") or "FUT089")
    safe_model = re.sub(r"[^A-Z0-9_-]", "", model.upper()) or "FUT089"
    prefix = str(remote.get("prefix") or f"milight/actions/{slug}").strip("/")
    zones = max(0, min(100, int(remote.get("zones") or 4)))
    event_types = _build_event_types(remote)
    is_panel = safe_model.startswith(("B", "T", "S", "P"))
    icon = "mdi:light-switch" if is_panel else "mdi:remote"

    try:
        base_url = get_url(hass, allow_internal=True, allow_ip=True).rstrip("/")
    except Exception:
        base_url = get_url(hass, prefer_external=False)

    for z in range(0, zones + 1):
        disc_topic = f"homeassistant/event/milight_rem_{slug}_z{z}/config"
        zone_label = "All Zones (Z0)" if z == 0 else f"Zone {z}"
        payload = {
            "name": f"{name} · {zone_label}",
            "default_entity_id": f"event.milight_{slug}_zone_{z}",
            "unique_id": f"milight_rem_{slug}_z{z}_event",
            "icon": icon,
            "entity_picture": f"{base_url}/api/{DOMAIN}/thumb/{safe_model}.svg",
            "state_topic": f"{prefix}/zone/{z}/ha_event",
            "event_types": event_types,
            "json_attributes_topic": f"{prefix}/zone/{z}/event",
            "device": {
                "identifiers": ["milight_smart_home_twin_v1"] if (name.startswith("[Showcase]") or hex_id.upper().startswith("0X3DB")) else [f"milight_remote_{slug}"],
                "name": f"{name} ({hex_id})",
                "manufacturer": "MiBoxer / Futlight",
                "model": model,
                "via_device": hub_device_id,
            },
        }
        await mqtt.async_publish(hass, disc_topic, json.dumps(payload), retain=True)



def _is_hb_exclusive_remote(r: dict[str, Any], studio_meta: dict[str, Any]) -> bool:
    hx_q = str(r.get('hex_id') or r.get('hex') or '').upper()
    vm_q = str(r.get('visual_model') or r.get('model') or '').upper()
    if hx_q in ('0X8A10', '0X8A12') or vm_q in ('K6', 'K6-B'):
        return True
    if not isinstance(r, dict):
        return False
    hx_u = str(r.get("hex") or r.get("hex_id") or "").strip().upper()
    if hx_u and not hx_u.startswith("0X"):
        hx_u = "0X" + hx_u
    meta_up = {str(k).upper(): v for k, v in (studio_meta or {}).items() if isinstance(v, dict)}
    m = meta_up.get(hx_u) or {}
    f = r.get("facia") if isinstance(r.get("facia"), dict) else (m.get("facia") if isinstance(m.get("facia"), dict) else {})
    plat = str(r.get("managed_platform") or m.get("managed_platform") or f.get("managed_platform") or "").lower().strip()
    if plat in ("homebridge", "hb"):
        return True
    if hx_u.startswith("0X4B"):
        return True
    pads = f.get("pads") if isinstance(f.get("pads"), dict) else {}
    for p in pads.values():
        if isinstance(p, dict) and (p.get("hb_accessory") or p.get("hb_aid")):
            return True
    return False


def _stamp_ha_smart_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    f = dict(out["facia"]) if isinstance(out.get("facia"), dict) else None
    hx_u = str(out.get("hex") or out.get("hex_id") or "").strip().upper()
    has_sh = bool(out.get("is_virtual") or (hx_u and hx_u.startswith("0X3D")))
    if f:
        pads = f.get("pads") if isinstance(f.get("pads"), dict) else {}
        for p in pads.values():
            if isinstance(p, dict) and (p.get("entity_id") or p.get("smartBind") or p.get("multifunc")):
                has_sh = True
                break
        if f.get("managed_by") == "smarthome" or f.get("has_non_milight_bindings"):
            has_sh = True
    if out.get("managed_by") == "smarthome" or out.get("has_non_milight_bindings"):
        has_sh = True
    if has_sh:
        out["managed_by"] = "smarthome"
        out["managed_platform"] = "homeassistant"
        if f is not None:
            f["managed_by"] = "smarthome"
            f["managed_platform"] = "homeassistant"
            out["facia"] = f
    return out


def _norm_rem_dual(r: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(r, dict):
        return {}
    out = dict(r)
    dev_id = int(out.get("device_id") or out.get("id") or 0)
    hx = str(out.get("hex") or out.get("hex_id") or (f"0x{dev_id:04X}" if dev_id else "")).strip()
    if hx.lower().startswith("0x") and len(hx) >= 3:
        hx = "0x" + hx[2:].upper().zfill(4)
        if not dev_id:
            try:
                dev_id = int(hx[2:], 16)
            except ValueError:
                pass
    rtype = str(out.get("remote_type") or out.get("protocol") or out.get("type") or "fut089")
    vmod = str(out.get("visual_model") or out.get("model_id") or out.get("model") or "FUT089")
    nz = int(out.get("num_zones") or out.get("zones") or 8)
    pfx = str(out.get("topic_prefix") or out.get("prefix") or f"milight/actions/rem_{hx[2:].lower()}")
    purpose = str(out.get("purpose") or "hub_lights")
    studio_ready = bool(out.get("studio_ready")) if "studio_ready" in out else (purpose in ("smart_home", "hybrid"))
    try:
        obs_z = max(0, min(16, int(out.get("observed_zones") or 0)))
    except (TypeError, ValueError):
        obs_z = 0
    out.update({
        "id": dev_id,
        "device_id": dev_id,
        "hex": hx,
        "hex_id": hx,
        "type": rtype,
        "remote_type": rtype,
        "protocol": rtype,
        "model": vmod,
        "visual_model": vmod,
        "model_id": vmod,
        "zones": nz,
        "num_zones": nz,
        "prefix": pfx,
        "topic_prefix": pfx,
        "purpose": purpose,
        "studio_ready": studio_ready,
        "observed_zones": obs_z,
    })
    return out


def _ha_shadow_file(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", "milight_remotes_shadow.json"))


def _read_ha_shadow(hass: HomeAssistant) -> list[dict[str, Any]]:
    p = _ha_shadow_file(hass)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw.get("remotes", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    except Exception:
        return []


def _write_ha_shadow(hass: HomeAssistant, remotes_list: list[dict[str, Any]]) -> None:
    if not remotes_list:
        return
    try:
        p = _ha_shadow_file(hass)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"updated_at": int(time.time()), "remotes": remotes_list}, indent=2), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


async def _fetch_or_heal_hub_remotes(hass: HomeAssistant, hub_url: str) -> list[dict[str, Any]]:
    shadow = [_norm_rem_dual(r) for r in await hass.async_add_executor_job(_read_ha_shadow, hass)]
    live: list[dict[str, Any]] = []
    try:
        live = [_norm_rem_dual(r) for r in await _fetch_hub_remotes(hub_url)]
    except Exception:
        pass
    hub_wiped = (len(live) == 0 and len(shadow) > 0) or (
        len(live) == 1 and len(shadow) >= 2 and int(live[0].get("device_id") or live[0].get("id") or 0) == 0x125C
    )
    if hub_wiped:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as sess:
            for r in shadow:
                try:
                    await sess.post(f"{hub_url.rstrip('/')}/api/remotes", json=r)
                except Exception:
                    pass
        return shadow
    if live:
        await hass.async_add_executor_job(_write_ha_shadow, hass, live)
        return live
    return shadow


async def _fetch_hub_remotes(hub_url: str) -> list[dict[str, Any]]:
    url = f"{hub_url.rstrip('/')}/api/remotes"
    timeout = aiohttp.ClientTimeout(total=3)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
            if isinstance(data, list):
                return [_norm_rem_dual(x) for x in data if isinstance(x, dict)]
            if isinstance(data, dict) and isinstance(data.get("remotes"), list):
                return [_norm_rem_dual(x) for x in data["remotes"] if isinstance(x, dict)]
            return []


class MilightThumbSvgView(HomeAssistantView):
    url = f"/api/{DOMAIN}/thumb/{{model}}.svg"
    name = f"api:{DOMAIN}:thumb"
    requires_auth = False

    async def get(self, request, model: str):
        safe = re.sub(r"[^A-Z0-9_-]", "", (model or "FUT089").upper())
        thumbs_dir = Path(__file__).parent / "frontend" / "thumbs"
        svg_file = thumbs_dir / f"{safe}.svg"
        if not svg_file.exists():
            svg_file = thumbs_dir / "FUT089.svg"
        svg = svg_file.read_text(encoding="utf-8") if svg_file.exists() else '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"/>'
        return web.Response(text=svg, content_type="image/svg+xml")


class MilightRemotesApiView(HomeAssistantView):
    url = f"/api/{DOMAIN}/remotes"
    name = f"api:{DOMAIN}:remotes"
    requires_auth = True

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if not k.startswith("_") and isinstance(v, dict)), None)
        if not active:
            return self.json({"remotes": [], "source": "unconfigured"})

        hub_url = active["config"].get(CONF_HUB_URL, DEFAULT_HUB_URL)
        hub_device_id = active["config"].get(CONF_HUB_DEVICE_ID, DEFAULT_HUB_DEVICE_ID)
        remotes_cache: dict[str, dict[str, Any]] = active["remotes"]
        source = "mqtt_registry"

        hass.async_create_task(_announce_ha_sh_studio_to_hub(hass, hub_url))
        try:
            live = await _fetch_or_heal_hub_remotes(hass, hub_url)
            if live:
                source = "hub_http"
                for rem in live:
                    hx = str(rem.get("hex") or rem.get("hex_id") or "").upper()
                    if hx:
                        remotes_cache[hx] = rem
                        await _publish_remote_discovery(hass, rem, hub_device_id)
        except Exception as err:
            _LOGGER.debug("Using cached MQTT registry remotes (%s)", err)

        ordered = sorted(remotes_cache.values(), key=lambda r: str(r.get("hex") or ""))
        return self.json({"remotes": ordered, "source": source, "hub_url": hub_url})




class MilightPlumbingDoctorView(HomeAssistantView):
    """Unified Remote Plumbing Doctor proxy for Home Assistant Studio."""
    url = f"/api/{DOMAIN}/plumbing_doctor"
    name = f"api:{DOMAIN}:plumbing_doctor"
    requires_auth = True

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        op = str(body.get("op") or "snapshot")
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if isinstance(v, dict) and "config" in v), None)
        cfg = (active or {}).get("config", {})
        hub_url = str(cfg.get(CONF_HUB_URL, DEFAULT_HUB_URL)).rstrip("/")

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4.5)) as session:
            async def hget(path):
                try:
                    async with session.get(f"{hub_url}{path}") as r:
                        return await r.json(content_type=None)
                except Exception:
                    return {}

            async def hsend(path, method, payload):
                async with session.request(method, f"{hub_url}{path}", json=payload) as r:
                    txt = await r.text()
                    try:
                        return json.loads(txt)
                    except Exception:
                        return {"ok": r.status < 400}

            if op == "snapshot":
                remotes = await _fetch_or_heal_hub_remotes(hass, hub_url)
                studio_meta = await hget("/api/remotes/studio_meta")
                settings = await hget("/settings")
                about = await hget("/about")
                last_seen = await hget("/api/remotes/last_seen")
                return self.json({
                    "surface": "homeassistant",
                    "smartHomeAvailable": True,
                    "hub_url": hub_url,
                    "remotes": [r for r in (remotes if isinstance(remotes, list) else []) if not _is_hb_exclusive_remote(r, studio_meta if isinstance(studio_meta, dict) else {})],
                    "studio_meta": studio_meta if isinstance(studio_meta, dict) else {},
                    "settings": settings if isinstance(settings, dict) else {},
                    "about": about if isinstance(about, dict) else {},
                    "last_seen": last_seen if isinstance(last_seen, dict) else {},
                    "routing": None,
                })
            if op == "sniff":
                return self.json({"about": await hget("/about"), "last_seen": await hget("/api/remotes/last_seen")})
            if op == "events":
                try:
                    since_id = max(0, int(body.get("since") or 0))
                except Exception:
                    since_id = 0
                ev_res = await hget(f"/api/remotes/events?since={since_id}")
                out_ev = ev_res if isinstance(ev_res, dict) else {"latest_event_id": 0, "events": []}
                h_host = hub_url.replace("http://", "").replace("https://", "").rstrip("/")
                out_ev["hub_url"] = hub_url
                out_ev["hub_host"] = h_host
                return self.json(out_ev)
            if op == "save_remote":
                res = await hsend("/api/remotes", "POST", _stamp_ha_smart_payload(body.get("remote") or {}))
                return self.json(res)
            if op == "save_meta":
                res = await hsend("/api/remotes/studio_meta", "POST", _stamp_ha_smart_payload(body.get("meta") or {}))
                return self.json(res)
            if op == "save_settings":
                res = await hsend("/settings", "PUT", body.get("settings") or {})
                return self.json(res)
            if op == "virtual_send":
                res = await hsend("/api/remotes/virtual_send", "POST", body.get("cmd") or {})
                return self.json(res)
            return self.json({"error": f"Unknown op {op}"}, status_code=400)



def _ensure_rem_hex(rem: dict[str, Any], fallback_idx: int = 0) -> dict[str, Any]:
    hx = str(rem.get("hex") or rem.get("hex_id") or "").strip()
    if not hx and rem.get("device_id") is not None:
        try:
            hx = f"0x{int(rem['device_id']):04X}"
        except Exception:
            hx = ""
    if not hx:
        hx = f"0x{0xF000 + fallback_idx:04X}"
    hx = ("0x" + hx[2:].upper()) if hx.lower().startswith("0x") else ("0x" + hx.upper())
    rem["hex"] = hx
    rem["hex_id"] = rem.get("hex_id") or hx
    return rem


def _build_ha_remote_bindings_summary(
    hass: HomeAssistant,
    remotes_list: list[dict[str, Any]],
    studio_meta: dict[str, Any],
    settings: dict[str, Any],
    gateways: list[dict[str, Any]],
    twin_state: dict[str, Any],
) -> dict[str, Any]:
    meta = studio_meta if isinstance(studio_meta, dict) else {}
    meta_up = {str(k).upper(): v for k, v in meta.items() if isinstance(v, dict)}
    bridges = settings.get("zone_bridges") if isinstance(settings, dict) and isinstance(settings.get("zone_bridges"), list) else []
    ha_rules = hass.data.get(DOMAIN, {}).get("_smart_rules") or []

    twin_devs = twin_state.get("devices") if isinstance(twin_state, dict) and isinstance(twin_state.get("devices"), list) else []
    twin_by_id = {str(d.get("id")): d for d in twin_devs if isinstance(d, dict) and d.get("id")}

    def _fmt_twin(tid: str, z_num: int = 1) -> dict[str, Any]:
        td = twin_by_id.get(tid) or {}
        raw_nm = str(td.get("name") or tid)
        clean_nm = re.sub(r"^\[Virtual\]\s*", "", raw_nm, flags=re.I)
        clean_nm = re.sub(r"^Z\d+\s+", "", clean_nm, flags=re.I).strip()
        k = str(td.get("kind") or tid).lower()
        active = False
        status = "Off"
        if any(w in k for w in ("curtain", "blind", "garage", "gate")):
            pos = int(td.get("position") if td.get("position") is not None else (100 if td.get("open") else 0))
            active = bool(td.get("open") or pos > 3)
            status = ("Open" if pos >= 98 else f"{pos}%") if active else "Shut"
        elif any(w in k for w in ("ac", "radiator", "thermostat", "heat")):
            mode = str(td.get("hvacMode") or td.get("mode") or "").lower()
            active = bool(td.get("active")) and mode != "off"
            temp = td.get("targetTemp") or td.get("temp")
            status = (f"{temp}°C" if temp else "On") if active else "Off"
        elif "fan" in k:
            spd = int(td.get("speed") or 0)
            active = bool(td.get("active") or spd > 0)
            status = (f"{spd}%" if spd else "On") if active else "Off"
        elif any(w in k for w in ("sprinkler", "valve")):
            flw = int(td.get("flowPct") or 0)
            active = bool(td.get("active") or flw > 0)
            status = (f"{flw}%" if flw else "On") if active else "Off"
        else:
            bri = int(td.get("bri") or td.get("brightness") or 100)
            active = bool(td.get("on") or td.get("active"))
            status = f"{bri}%" if active else "Off"
        return {"id": tid, "name": clean_nm, "kind": k, "active": active, "status": status, "zone": z_num, "source": "twin_3d"}

    def _fmt_ha_entity(eid: str, fallback_name: str, fallback_kind: str, z_num: int = 1) -> dict[str, Any]:
        st = hass.states.get(eid) if eid else None
        dom = eid.split(".")[0].lower() if "." in str(eid) else str(fallback_kind or "switch").lower()
        nm = str((st.attributes.get("friendly_name") if st else "") or fallback_name or eid)
        nm = re.sub(r"^\[(ASH|GSH|Virtual|HA|Alexa)\]\s*", "", nm, flags=re.I).strip()
        active = False
        status = ""
        if st:
            s_val = str(st.state or "").lower()
            active = s_val not in ("off", "closed", "locked", "unavailable", "unknown", "idle", "standby")
            if dom == "cover":
                pos = st.attributes.get("current_position")
                active = s_val == "open" or (isinstance(pos, (int, float)) and pos > 3)
                status = f"{int(pos)}%" if isinstance(pos, (int, float)) and active else ("Open" if active else "Closed")
            elif dom == "climate":
                active = s_val not in ("off", "unavailable", "unknown")
                t = st.attributes.get("temperature") or st.attributes.get("current_temperature")
                status = f"{t}°C" if (active and t is not None) else (s_val.title() if active else "Off")
            elif dom == "fan":
                pct = st.attributes.get("percentage")
                status = f"{int(pct)}%" if (active and isinstance(pct, (int, float)) and pct > 0) else ("On" if active else "Off")
            elif dom == "light":
                bri = st.attributes.get("brightness")
                status = f"{max(1, round(int(bri) * 100 / 255))}%" if (active and isinstance(bri, (int, float))) else ("On" if active else "Off")
            else:
                status = "On" if active else "Off"
        return {"id": eid or nm, "name": nm, "kind": dom, "active": active, "status": status, "zone": z_num, "source": "ha_state"}

    showcase_map = {
        "0X3DB8": ["z1_curtains", "z2_blinds", "z3_ac", "z4_fan", "z5_radiator", "z8_sprinklers", "z7_gate", "z6_garage"],
        "0X3DB0": ["z4_fan", "z1_curtains", "z2_blinds", "z3_ac", "z5_radiator", "z0_driveway", "z6_garage", "z7_gate", "z8_sprinklers"],
        "0X3DB4": ["z4_fan", "z1_curtains", "z2_blinds", "z3_ac"],
    }

    def _is_virt(hx_u: str, r_obj: dict[str, Any], m_obj: dict[str, Any]) -> bool:
        pfx = str(r_obj.get("topic_prefix") or r_obj.get("prefix") or "").lower()
        gest = r_obj.get("gestures") if isinstance(r_obj.get("gestures"), dict) else {}
        f_virt = bool((isinstance(r_obj.get("facia"), dict) and r_obj["facia"].get("virtual_only")) or (isinstance(m_obj.get("facia"), dict) and m_obj["facia"].get("virtual_only")))
        if bool(r_obj.get("is_virtual") or r_obj.get("virtual_only") or m_obj.get("is_virtual") or m_obj.get("virtual_only") or f_virt):
            return True
        if hx_u.startswith("0X3DB") or hx_u.startswith("0X4B") or "virt_" in pfx or "showcase_" in pfx:
            return True
        if bool(gest.get("double") or gest.get("triple")):
            return True
        return False

    rem_by_hx: dict[str, tuple[dict[str, Any], int, dict[str, Any]]] = {}
    for r in (remotes_list or []):
        if not isinstance(r, dict):
            continue
        did = int(r.get("device_id") or r.get("id") or 0)
        if not did and r.get("hex_id"):
            try:
                did = int(str(r["hex_id"]).replace("0x", "").replace("0X", ""), 16)
            except ValueError:
                did = 0
        if not did:
            continue
        hx_u = f"0X{did:04X}"
        rem_by_hx[hx_u] = (r, did, meta_up.get(hx_u) or {})

    gws = gateways if isinstance(gateways, list) else []
    summary: dict[str, Any] = {}

    for hx_u, (r, did, m) in rem_by_hx.items():
        if _is_hb_exclusive_remote(r, meta):
            continue
        mod_name = str(r.get("visual_model") or r.get("model") or "FUT089")
        r_facia = r.get("facia") if isinstance(r.get("facia"), dict) and r["facia"].get("enabled") is not False else None
        m_facia = m.get("facia") if isinstance(m.get("facia"), dict) and m["facia"].get("enabled") is not False else None
        has_cust = mod_name.upper().startswith("CUST_") or bool(r_facia or m_facia)

        l_raw = str(m.get("linked_hex_id") or r.get("linked_hex_id") or "").strip()
        l_up = ("0X" + l_raw.lower().replace("0x", "").upper().zfill(4)) if l_raw else ""
        l_entry = rem_by_hx.get(l_up) if l_up else None
        self_virt = _is_virt(hx_u, r, m)
        linked_is_real = bool(l_up and (not l_entry or not _is_virt(l_up, l_entry[0], l_entry[2])) and not l_up.startswith("0X4B") and not l_up.startswith("0X3DB"))

        paired_cnt = sum(1 for g in gws if isinstance(g, dict) and isinstance(g.get("device"), dict) and int(g["device"].get("device_id") or 0) == did)
        b_tgt = next((b for b in bridges if isinstance(b, dict) and int(b.get("source_device_id") or 0) == did and int(b.get("target_device_id") or 0) != did), None)

        devs: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _push(d_item: dict[str, Any]) -> None:
            k_id = str(d_item.get("id") or d_item.get("name") or "").lower()
            if not k_id or k_id in seen:
                return
            seen.add(k_id)
            devs.append(d_item)

        for ru in ha_rules:
            if not isinstance(ru, dict) or ru.get("enabled") is False:
                continue
            if str(ru.get("remoteHex") or "").upper() == hx_u:
                spec = ru.get("ruleSpec") if isinstance(ru.get("ruleSpec"), dict) else {}
                eid = str(ru.get("entity_id") or spec.get("entity_id") or spec.get("targetKey") or "")
                _push(_fmt_ha_entity(eid, str(spec.get("deviceName") or ru.get("deviceName") or eid), str(spec.get("kind") or ""), int(ru.get("zone") or 1)))

        pads = {}
        if m_facia and isinstance(m_facia.get("pads"), dict):
            pads.update(m_facia["pads"])
        if r_facia and isinstance(r_facia.get("pads"), dict):
            pads.update(r_facia["pads"])
        for _, pad in pads.items():
            if isinstance(pad, dict) and isinstance(pad.get("smartBind"), dict):
                sb = pad["smartBind"]
                eid = str(sb.get("entity_id") or sb.get("targetKey") or "")
                if eid or sb.get("deviceName"):
                    _push(_fmt_ha_entity(eid, str(sb.get("deviceName") or pad.get("label") or eid), str(sb.get("kind") or pad.get("icon") or ""), 1))

        if hx_u in showcase_map:
            for tid in showcase_map[hx_u]:
                _push(_fmt_twin(tid, 1))

        carrier_kind = "physical_smart"
        is_pure_lighting = False
        if not has_cust and not self_virt and not devs and (did == 0x125C or paired_cnt > 0):
            carrier_kind = "master_lighting"
            is_pure_lighting = True
        elif not has_cust and not self_virt and not devs and b_tgt:
            carrier_kind = "rf_relay"
            is_pure_lighting = True
        elif has_cust:
            carrier_kind = "stencil_on_physical" if linked_is_real else "stencil_on_virtual"
        elif self_virt:
            carrier_kind = "virtual_smart"

        by_zone: dict[str, list[dict[str, Any]]] = {}
        for dv in devs:
            zk = str(dv.get("zone") or 1)
            by_zone.setdefault(zk, []).append(dv)

        summary[hx_u] = {
            "hex": "0x" + hx_u[2:],
            "carrier_kind": carrier_kind,
            "is_virtual_carrier": carrier_kind in ("stencil_on_virtual", "virtual_smart"),
            "is_pure_lighting": is_pure_lighting,
            "linked_physical_hex": ("0x" + l_up[2:]) if linked_is_real else None,
            "paired_bulb_zones": paired_cnt,
            "relay_target_hex": f"0x{int(b_tgt['target_device_id']):04X}" if b_tgt else None,
            "total_devices": len(devs),
            "active_devices": sum(1 for x in devs if x.get("active")),
            "devices": devs,
            "zones": by_zone,
        }
    return summary



OUTDOOR_GRP_RE = re.compile(r"fence|garden|outdoor|patio|yard|deck|garage|balcony|gate|pool", re.I)



VENDOR_STYLE_MAP: list[tuple[re.Pattern[str], str, str, str]] = [
    (re.compile(r"wiz", re.I), "wiz", "WiZ", "13, 148, 136"),
    (re.compile(r"tuya|smartlife|localtuya|tuya_local", re.I), "tuya", "Tuya", "234, 88, 12"),
    (re.compile(r"hue|signify|philips|zha|zigbee|deconz|mqtt_zigbee|z2m", re.I), "zigbee", "Zigbee/Hue", "217, 119, 6"),
    (re.compile(r"wled", re.I), "wled", "WLED", "217, 70, 239"),
    (re.compile(r"matter|thread", re.I), "matter", "Matter", "124, 58, 237"),
    (re.compile(r"lifx", re.I), "lifx", "LIFX", "16, 185, 129"),
    (re.compile(r"shelly", re.I), "shelly", "Shelly", "37, 99, 235"),
    (re.compile(r"govee", re.I), "govee", "Govee", "236, 72, 153"),
    (re.compile(r"nanoleaf", re.I), "nanoleaf", "Nanoleaf", "5, 150, 105"),
    (re.compile(r"esphome", re.I), "esphome", "ESPHome", "2, 132, 199"),
]


def _classify_ha_light_vendor(platform: str, manufacturer: str, entity_id: str) -> tuple[str, str, str]:
    blob = f"{platform} {manufacturer} {entity_id}"
    for pat, slug, label, rgb in VENDOR_STYLE_MAP:
        if pat.search(blob):
            return slug, label, rgb
    clean_plat = (manufacturer or platform or "HA Light").replace("_", " ").strip()
    if len(clean_plat) > 12:
        clean_plat = clean_plat[:12].strip()
    return "ha", clean_plat.title() if clean_plat else "HA Light", "99, 102, 241"


def _discover_ha_external_lights(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Discover non-MiBoxer HA light.* entities with vendor badges and normalized gateway-compatible state."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    out: list[dict[str, Any]] = []

    for st in hass.states.async_all("light"):
        eid = st.entity_id
        if st.state in ("unavailable", "unknown"):
            pass
        reg_entry = ent_reg.async_get(eid)
        platform = str(reg_entry.platform if reg_entry else (st.attributes.get("platform") or "")).lower()
        if platform == DOMAIN or eid in ("light.indoor_lights", "light.all_lights"):
            continue
        # Skip native MiBoxer MQTT entities exposed directly from the same 2.4G hub to avoid duplicate tiles
        if "milight" in eid.lower() or "miboxer" in eid.lower():
            continue
        # Skip HA group helpers that only wrap other lights unless user wants them; skip if entity_id list is pure milight
        attr_members = st.attributes.get("entity_id")
        if isinstance(attr_members, (list, tuple)) and attr_members and all("milight" in str(x).lower() for x in attr_members):
            continue

        manufacturer = ""
        if reg_entry and reg_entry.device_id:
            dev_entry = dev_reg.async_get(reg_entry.device_id)
            if dev_entry and dev_entry.manufacturer:
                manufacturer = str(dev_entry.manufacturer)

        v_slug, v_label, v_rgb = _classify_ha_light_vendor(platform, manufacturer, eid)
        is_on = st.state == "on"
        bri_255 = st.attributes.get("brightness")
        level = max(1, min(100, int(round((float(bri_255) / 255.0) * 100.0)))) if (is_on and bri_255 is not None) else (100 if is_on else 0)

        cmode_raw = str(st.attributes.get("color_mode") or "").lower()
        rgb_tuple = st.attributes.get("rgb_color")
        hs_tuple = st.attributes.get("hs_color")
        kelvin = st.attributes.get("color_temp_kelvin")
        mireds_attr = st.attributes.get("color_temp")
        if kelvin:
            mireds = max(153, min(370, int(round(1000000.0 / float(kelvin)))))
        elif mireds_attr:
            mireds = max(153, min(370, int(round(float(mireds_attr)))))
        else:
            mireds = 250

        is_rgb_mode = cmode_raw in ("hs", "rgb", "rgbw", "rgbww", "xy") and (rgb_tuple is not None or hs_tuple is not None)
        norm_state: dict[str, Any] = {
            "state": "ON" if is_on else "OFF",
            "level": level,
            "color_mode": "rgb" if is_rgb_mode else "color_temp",
            "bulb_mode": "color" if is_rgb_mode else "white",
            "color_temp": mireds,
        }
        if isinstance(rgb_tuple, (list, tuple)) and len(rgb_tuple) >= 3:
            norm_state["color"] = {"r": int(rgb_tuple[0]), "g": int(rgb_tuple[1]), "b": int(rgb_tuple[2])}
        if isinstance(hs_tuple, (list, tuple)) and len(hs_tuple) >= 2:
            norm_state["hue"] = int(round(float(hs_tuple[0]))) % 360
            norm_state["saturation"] = int(round(float(hs_tuple[1])))

        sup_modes = [str(m).lower() for m in (st.attributes.get("supported_color_modes") or [])]
        fname = str(st.attributes.get("friendly_name") or eid.split(".", 1)[-1].replace("_", " ").title())
        out.append({
            "member_key": f"entity:{eid}",
            "entity_id": eid,
            "name": fname,
            "platform": platform or "ha",
            "vendor_id": v_slug,
            "vendor": v_label,
            "vendor_rgb": v_rgb,
            "available": st.state not in ("unavailable", "unknown"),
            "supported_color_modes": sup_modes,
            "state": norm_state,
        })

    out.sort(key=lambda x: (x["vendor"].lower(), x["name"].lower()))
    return out


async def _dispatch_ha_external_lights(hass: HomeAssistant, entity_ids: list[str], cmd: dict[str, Any]) -> list[dict[str, Any]]:
    """Capability-clamped parallel dispatch to non-MiBoxer Home Assistant light.* entities."""
    clean_ids = [str(e).replace("entity:", "").strip() for e in (entity_ids or []) if str(e).strip()]
    clean_ids = [e for e in clean_ids if e.startswith("light.")]
    if not clean_ids:
        return []

    payload = dict(cmd or {})
    state_str = str(payload.get("state") or payload.get("status") or "ON").upper()

    async def _call_one(eid: str) -> dict[str, Any]:
        try:
            if state_str == "OFF" or (payload.get("level") is not None and int(payload.get("level")) <= 0):
                await hass.services.async_call("light", "turn_off", {"entity_id": eid}, blocking=True)
                return {"key": f"entity:{eid}", "ok": True}

            st = hass.states.get(eid)
            sup = {str(m).lower() for m in ((st.attributes.get("supported_color_modes") if st else None) or [])}
            supports_color = bool(sup & {"hs", "rgb", "rgbw", "rgbww", "xy"})
            supports_cct = "color_temp" in sup
            supports_bri = bool(sup - {"onoff"}) or (not sup)

            svc_data: dict[str, Any] = {"entity_id": eid}
            if payload.get("command") == "night_mode":
                if supports_bri:
                    svc_data["brightness_pct"] = 2
                if supports_cct:
                    svc_data["color_temp_kelvin"] = 2700
            else:
                if payload.get("level") is not None and supports_bri:
                    svc_data["brightness_pct"] = max(1, min(100, int(round(float(payload["level"])))))

                if payload.get("command") == "set_white" or "color_temp" in payload:
                    mireds = float(payload.get("color_temp") or 250)
                    kelvin = max(2000, min(6500, int(round(1000000.0 / max(153.0, min(370.0, mireds))))))
                    if supports_cct:
                        svc_data["color_temp_kelvin"] = kelvin
                    elif supports_color:
                        svc_data["hs_color"] = [30.0, 12.0] if kelvin < 3500 else [210.0, 8.0]
                elif "hue" in payload and "saturation" in payload:
                    if supports_color:
                        svc_data["hs_color"] = [float(payload["hue"]) % 360.0, max(0.0, min(100.0, float(payload["saturation"])))]
                elif isinstance(payload.get("color"), dict):
                    c = payload["color"]
                    if supports_color:
                        svc_data["rgb_color"] = [int(c.get("r", 255)), int(c.get("g", 255)), int(c.get("b", 255))]

            await hass.services.async_call("light", "turn_on", svc_data, blocking=True)
            return {"key": f"entity:{eid}", "ok": True}
        except Exception as err:
            return {"key": f"entity:{eid}", "ok": False, "error": str(err)}

    return list(await asyncio.gather(*(_call_one(e) for e in clean_ids)))


def _inject_auto_hub_groups(studio_meta: dict[str, Any], gateways: list[dict[str, Any]]) -> dict[str, Any]:
    """Ensure Hub-derived All Lights & Indoor Lights synchronized groups appear in Studio Dashboard custom_groups."""
    if not isinstance(studio_meta, dict):
        studio_meta = {}
    house = studio_meta.get("_house_org")
    if not isinstance(house, dict):
        house = {}
        studio_meta["_house_org"] = house
    existing = house.get("custom_groups")
    cgroups = list(existing) if isinstance(existing, list) else []
    existing_ids = {str(g.get("id") or "").lower() for g in cgroups if isinstance(g, dict)}
    existing_names = {str(g.get("name") or "").strip().lower() for g in cgroups if isinstance(g, dict)}

    all_keys: list[str] = []
    indoor_keys: list[str] = []
    sorted_gws = sorted(
        [g for g in (gateways or []) if isinstance(g, dict) and isinstance(g.get("device"), dict)],
        key=lambda g: (int(g["device"].get("device_id") or 0), int(g["device"].get("group_id") or 0)),
    )
    for g in sorted_gws:
        dev = g["device"]
        did = int(dev.get("device_id") or 0)
        gid = int(dev.get("group_id") or 0)
        rtype = str(dev.get("device_type") or dev.get("remote_type") or "fut089").lower()
        alias = str(dev.get("alias") or f"Zone {gid}")
        if did <= 0 or gid <= 0:
            continue
        mk = f"{rtype}:{did}:{gid}"
        all_keys.append(mk)
        if not OUTDOOR_GRP_RE.search(alias):
            indoor_keys.append(mk)

    prepend: list[dict[str, Any]] = []
    if len(indoor_keys) >= 2 and "sync_indoor_lights" not in existing_ids and "indoor lights" not in existing_names:
        prepend.append({
            "id": "sync_indoor_lights",
            "name": "Indoor Lights",
            "icon": "🏠",
            "ha_entity_id": "light.indoor_lights",
            "member_keys": indoor_keys,
        })
    if len(all_keys) >= 2 and "sync_all_lights" not in existing_ids and "all lights" not in existing_names:
        prepend.append({
            "id": "sync_all_lights",
            "name": "All Lights",
            "icon": "✨",
            "ha_entity_id": "light.all_lights",
            "member_keys": all_keys,
        })
    if prepend:
        house["custom_groups"] = prepend + cgroups
    return studio_meta


_THUMB_SVG_CACHE: dict[str, str] | None = None


def _load_thumb_svg_cache_sync() -> dict[str, str]:
    cache: dict[str, str] = {}
    thumbs_dir = Path(__file__).parent / "frontend" / "thumbs"
    if thumbs_dir.is_dir():
        for cand in thumbs_dir.iterdir():
            if cand.is_file() and cand.suffix.lower() == ".svg":
                cache[cand.name.lower()] = cand.read_text("utf-8")
    return cache


class MilightStaticThumbView(HomeAssistantView):
    """Non-blocking case-insensitive SVG thumbnail server for /milight_remote_studio_static/thumbs/{filename}."""
    url = f"/{DOMAIN}_static/thumbs/{{filename}}"
    name = f"{DOMAIN}:static_thumb"
    requires_auth = False

    async def get(self, request: web.Request, filename: str) -> web.Response:
        global _THUMB_SVG_CACHE
        hass: HomeAssistant = request.app["hass"]
        if _THUMB_SVG_CACHE is None:
            _THUMB_SVG_CACHE = await hass.async_add_executor_job(_load_thumb_svg_cache_sync)
        safe = re.sub(r"[^a-zA-Z0-9._-]", "", str(filename or "")).lower()
        svg = (_THUMB_SVG_CACHE or {}).get(safe)
        if svg is not None:
            return web.Response(text=svg, content_type="image/svg+xml")
        return web.Response(status=404, text="Thumb not found")


class MilightHubDashboardView(HomeAssistantView):
    url = f"/api/{DOMAIN}/hub_dashboard"
    name = f"api:{DOMAIN}:hub_dashboard"
    requires_auth = True

    def _resolve_hub_url(self, hass: HomeAssistant) -> str:
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if not k.startswith("_") and isinstance(v, dict) and "config" in v), None)
        return str((active or {}).get("config", {}).get(CONF_HUB_URL) or DEFAULT_HUB_URL).rstrip("/")

    _hub_poll_lock: asyncio.Lock | None = None
    _hub_mem_cache: dict[str, Any] = {}
    _hub_last_full_ts: float = 0.0

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hub_url = self._resolve_hub_url(hass)
        if MilightHubDashboardView._hub_poll_lock is None:
            MilightHubDashboardView._hub_poll_lock = asyncio.Lock()
        cache = MilightHubDashboardView._hub_mem_cache
        force = request.query.get("force") == "1"

        out: dict[str, Any] = {
            "hub_url": hub_url,
            "gateways": cache.get("gateways", []),
            "about": cache.get("about", {}),
            "studio_meta": cache.get("studio_meta", {}),
            "settings": cache.get("settings", {}),
            "hub_remotes": cache.get("hub_remotes", []),
        }

        # Coalesce bursts within 1.2s; refresh heavy static metadata (/settings, /about, /studio_meta) every 18s unless forced
        now_m = time.monotonic()
        need_meta = force or (now_m - MilightHubDashboardView._hub_last_full_ts > 18.0) or not cache.get("hub_remotes")

        if not MilightHubDashboardView._hub_poll_lock.locked() or force or not out["gateways"]:
            async with MilightHubDashboardView._hub_poll_lock:
                endpoints: list[tuple[str, str]] = [("gateways", "/gateways"), ("aliases", "/aliases")]
                if need_meta:
                    endpoints.extend([
                        ("studio_meta", "/api/remotes/studio_meta"),
                        ("hub_remotes", "/api/remotes"),
                        ("about", "/about"),
                        ("settings", "/settings"),
                    ])
                timeout = aiohttp.ClientTimeout(total=2.2)
                async with aiohttp.ClientSession(timeout=timeout, headers={"Connection": "close"}) as session:
                    for key, path in endpoints:
                        try:
                            async with session.get(f"{hub_url}{path}") as resp:
                                if resp.status < 400:
                                    val = await resp.json(content_type=None)
                                    if key == "gateways":
                                        gw_arr = val if isinstance(val, list) else (val.get("gateways") if isinstance(val, dict) else [])
                                        if isinstance(gw_arr, list) and len(gw_arr) > 0:
                                            cache["gateways"] = gw_arr
                                            out["gateways"] = gw_arr
                                    elif val is not None and (not isinstance(val, (dict, list)) or len(val) > 0):
                                        cache[key] = val
                                        out[key] = val
                        except Exception as err:
                            out[f"{key}_error"] = str(err)
                if need_meta and cache.get("hub_remotes"):
                    MilightHubDashboardView._hub_last_full_ts = time.monotonic()

        # D1: Merge canonical ESP32 /aliases + settings.group_id_aliases into gateways server-side (never "${remote} Zx")
        aliases_raw = out.get("aliases") or cache.get("aliases") or {}
        alias_list = aliases_raw if isinstance(aliases_raw, list) else (aliases_raw.get("aliases") if isinstance(aliases_raw, dict) else [])
        alias_by_key: dict[str, str] = {}
        settings_obj = out.get("settings") if isinstance(out.get("settings"), dict) else {}
        g_aliases = dict(settings_obj.get("group_id_aliases") or {}) if isinstance(settings_obj.get("group_id_aliases"), dict) else {}
        for a in (alias_list or []):
            if not isinstance(a, dict):
                continue
            nm = str(a.get("alias") or "").strip()
            try:
                raw_did = a.get("device_id")
                did = int(str(raw_did), 16) if isinstance(raw_did, str) and str(raw_did).lower().startswith("0x") else int(raw_did or 0)
                gid = int(a.get("group_id") or 0)
            except Exception:
                did, gid = 0, 0
            dt = str(a.get("device_type") or a.get("remote_type") or "fut089").lower()
            if nm and did > 0 and gid > 0:
                alias_by_key[f"{dt}:{did}:{gid}"] = nm
                alias_by_key.setdefault(f"{did}:{gid}", nm)
                g_aliases[nm] = [dt, did, gid]
        for aname, info in list(g_aliases.items()):
            if isinstance(info, list) and len(info) >= 3:
                try:
                    dt = str(info[0] or "fut089").lower()
                    did = int(str(info[1]), 16) if isinstance(info[1], str) and str(info[1]).lower().startswith("0x") else int(info[1] or 0)
                    gid = int(info[2] or 0)
                except Exception:
                    did, gid, dt = 0, 0, "fut089"
                if did > 0 and gid > 0:
                    alias_by_key.setdefault(f"{dt}:{did}:{gid}", str(aname).strip())
                    alias_by_key.setdefault(f"{did}:{gid}", str(aname).strip())
        if g_aliases:
            settings_obj = dict(settings_obj)
            settings_obj["group_id_aliases"] = g_aliases
            out["settings"] = settings_obj

        gw_list = out.get("gateways") if isinstance(out.get("gateways"), list) else []
        if not gw_list and isinstance(cache.get("gateways"), list) and cache.get("gateways"):
            gw_list = [dict(g) if isinstance(g, dict) else g for g in cache["gateways"]]
        if not gw_list and alias_list:
            gw_list = [
                {
                    "device": {
                        "alias": str(a.get("alias") or f"Zone {a.get('group_id', 1)}").strip(),
                        "device_id": int(a.get("device_id") or 0),
                        "group_id": int(a.get("group_id") or 1),
                        "device_type": str(a.get("device_type") or "fut089").lower(),
                    },
                    "state": {"state": "OFF"},
                }
                for a in alias_list if isinstance(a, dict) and a.get("device_id") and a.get("group_id")
            ]
        for gw in gw_list:
            if not isinstance(gw, dict):
                continue
            st_obj = gw.get("state")
            if not isinstance(st_obj, dict) or ("state" not in st_obj and "status" not in st_obj):
                gw["state"] = {**(st_obj if isinstance(st_obj, dict) else {}), "state": "OFF"}
            dev = gw.get("device") if isinstance(gw.get("device"), dict) else gw
            try:
                did = int(dev.get("device_id") or 0)
                gid = int(dev.get("group_id") or 0)
            except Exception:
                did, gid = 0, 0
            dt = str(dev.get("device_type") or dev.get("remote_type") or "fut089").lower()
            canon = alias_by_key.get(f"{dt}:{did}:{gid}") or alias_by_key.get(f"{did}:{gid}")
            cur_nm = str(dev.get("alias") or "").strip()
            if canon:
                dev["alias"] = canon
            elif not cur_nm or re.search(r"remote\s*[-·]?\s*z(?:one)?\s*\d+$", cur_nm, re.I):
                dev["alias"] = f"Zone {gid or 1}"
        out["gateways"] = gw_list
        out["aliases"] = alias_list
        domain_store = hass.data.get(DOMAIN, {})
        active_cfg = next((v.get("config", {}) for k, v in domain_store.items() if not k.startswith("_") and isinstance(v, dict) and "config" in v), {})
        twin_url = str(active_cfg.get(CONF_TWIN_URL) or DEFAULT_TWIN_URL).rstrip("/")
        twin_state: dict[str, Any] = {}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.2)) as tsess:
                async with tsess.get(f"{twin_url}/api/state") as tresp:
                    if tresp.status < 400:
                        twin_state = await tresp.json(content_type=None)
        except Exception:
            pass
        out["external_lights"] = _discover_ha_external_lights(hass)
        out["remote_bindings_summary"] = _build_ha_remote_bindings_summary(
            hass,
            out.get("hub_remotes") if isinstance(out.get("hub_remotes"), list) else [],
            out.get("studio_meta") if isinstance(out.get("studio_meta"), dict) else {},
            out.get("settings") if isinstance(out.get("settings"), dict) else {},
            out.get("gateways") if isinstance(out.get("gateways"), list) else [],
            twin_state,
        )
        return self.json(out)

    @staticmethod
    def _fmt_hex(dev_id: Any) -> str:
        s = str(dev_id or "").strip()
        if s.lower().startswith("0x"):
            return "0x" + s[2:].upper().zfill(4)
        try:
            return f"0x{int(s):04X}"
        except Exception:
            return s

    @staticmethod
    async def _publish_or_put(
        hass: HomeAssistant,
        session: aiohttp.ClientSession,
        hub_url: str,
        hx: str,
        rtype: str,
        grp_id: int,
        payload: dict[str, Any],
        use_mqtt: bool,
    ) -> bool:
        if use_mqtt:
            try:
                topic = f"milight/commands/{hx}/{rtype}/{grp_id}"
                await mqtt.async_publish(hass, topic, json.dumps(payload), qos=0, retain=False)
                return True
            except Exception:
                pass
        async with session.put(f"{hub_url}/gateways/{hx}/{rtype}/{grp_id}", json=payload) as resp:
            await resp.read()
            return resp.status < 400

    @staticmethod
    def _build_zone_steps(cmd: dict[str, Any], was_on: bool = False, was_rgb: bool = True) -> list[tuple[dict[str, Any], float]]:
        """Build minimal RF packet steps for a zone, skipping redundant ON or set_white bursts."""
        payload = dict(cmd)
        if "status" in payload and "state" not in payload:
            payload["state"] = payload.pop("status")
        else:
            payload.pop("status", None)

        # Turn OFF fast-path
        if str(payload.get("state") or "").upper() == "OFF":
            return [({"state": "OFF"}, 0.0)]

        # CCT / White transition: only send set_white if zone was previously in RGB mode (or explicit set_white with no ct)
        if payload.get("command") == "set_white" or "color_temp" in payload:
            ct = payload.get("color_temp")
            steps: list[tuple[dict[str, Any], float]] = []
            need_white = was_rgb or (ct is None)
            if need_white:
                w_cmd: dict[str, Any] = {"command": "set_white"}
                if not was_on:
                    w_cmd["state"] = "ON"
                if "level" in payload:
                    w_cmd["level"] = payload["level"]
                steps.append((w_cmd, 0.15 if ct is not None else 0.0))
                was_on = True
            if ct is not None:
                ct_clamped = max(153, min(370, int(round(float(ct)))))
                ct_cmd: dict[str, Any] = {"color_temp": ct_clamped}
                if not was_on:
                    ct_cmd["state"] = "ON"
                if "level" in payload and not need_white:
                    ct_cmd["level"] = payload["level"]
                steps.append((ct_cmd, 0.0))
            return steps

        # Hue + Saturation wheel command: omit redundant state:ON when bulb is already ON (-33% RF packets!)
        if "hue" in payload and "saturation" in payload:
            hs_cmd: dict[str, Any] = {
                "hue": int(round(float(payload["hue"]))) % 360,
                "saturation": max(0, min(100, int(round(float(payload["saturation"]))))),
            }
            if not was_on:
                hs_cmd["state"] = "ON"
            if "level" in payload:
                hs_cmd["level"] = payload["level"]
            return [(hs_cmd, 0.0)]

        # Brightness-only or Night mode: omit redundant state:ON if already ON and level > 0
        if "level" in payload and was_on and str(payload.get("state") or "").upper() == "ON" and len(payload) == 2:
            return [({"level": payload["level"]}, 0.0)]

        return [(payload, 0.0)]

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hub_url = self._resolve_hub_url(hass)
        body = await request.json()
        op = str(body.get("op") or "light_cmd")
        domain_store = hass.data.setdefault(DOMAIN, {})
        rf_lock: asyncio.Lock = domain_store.setdefault("_dash_rf_lock", asyncio.Lock())
        seq_map: dict[str, int] = domain_store.setdefault("_dash_grp_seq", {})
        use_mqtt = "mqtt" in hass.config.components
        step_gap = 0.045 if use_mqtt else 0.055

        timeout = aiohttp.ClientTimeout(total=15.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if op == "light_cmd":
                hx = self._fmt_hex(body.get("device_id"))
                rtype = str(body.get("device_type") or body.get("remote_type") or "fut089")
                grp_id = int(body.get("group_id", 1))
                cmd = body.get("command") or {}
                was_on = bool(body.get("was_on", False))
                was_rgb = bool(body.get("was_rgb", True))
                try:
                    async with rf_lock:
                        ok = True
                        for step_payload, post_wait in self._build_zone_steps(cmd, was_on=was_on, was_rgb=was_rgb):
                            ok = await self._publish_or_put(hass, session, hub_url, hx, rtype, grp_id, step_payload, use_mqtt) and ok
                            if post_wait > 0:
                                await asyncio.sleep(post_wait)
                    return self.json({"ok": ok, "transport": "mqtt" if use_mqtt else "http"})
                except Exception as err:
                    return self.json({"ok": False, "error": str(err)}, status_code=502)

            if op == "save_custom_groups":
                cgroups = body.get("custom_groups")
                if not isinstance(cgroups, list):
                    return self.json({"ok": False, "error": "custom_groups must be a list"}, status_code=400)
                cur_meta: dict[str, Any] = {}
                try:
                    async with session.get(f"{hub_url}/api/remotes/studio_meta") as mr:
                        if mr.status < 400:
                            cur_meta = await mr.json(content_type=None) or {}
                except Exception:
                    cur_meta = {}
                house = cur_meta.get("_house_org") if isinstance(cur_meta.get("_house_org"), dict) else {}
                house["custom_groups"] = cgroups
                try:
                    async with session.post(f"{hub_url}/api/remotes/studio_meta", json={"_house_org": house}) as pr:
                        await pr.read()
                        ok_save = pr.status < 400
                        if ok_save:
                            if isinstance(MilightHubDashboardView._hub_mem_cache.get("studio_meta"), dict):
                                MilightHubDashboardView._hub_mem_cache["studio_meta"]["_house_org"] = house
                            MilightHubDashboardView._hub_last_full_ts = 0.0
                            async_dispatcher_send(hass, f"{DOMAIN}_custom_groups_updated", cgroups)
                            if use_mqtt:
                                try:
                                    await mqtt.async_publish(hass, "milight/studio/groups_sync", json.dumps({"ts": int(time.time())}), qos=0, retain=False)
                                except Exception:
                                    pass
                        return self.json({"ok": ok_save, "custom_groups": cgroups})
                except Exception as err:
                    return self.json({"ok": False, "error": str(err)}, status_code=502)

            if op == "group_cmd":
                targets = body.get("targets") or []
                entity_targets = body.get("entity_targets") or []
                cmd = body.get("command") or {}
                broadcast_devs = body.get("broadcast_devices") or []
                ext_task = asyncio.create_task(_dispatch_ha_external_lights(hass, entity_targets, cmd)) if entity_targets else None
                if not targets and ext_task is not None:
                    ext_res = await ext_task
                    return self.json({"ok": True, "transport": "ha_services", "results": ext_res})
                grp_sig = ",".join(f"{t.get('device_id')}:{t.get('group_id')}" for t in targets)
                my_seq = seq_map.get(grp_sig, 0) + 1
                seq_map[grp_sig] = my_seq

                async with rf_lock:
                    if seq_map.get(grp_sig) != my_seq:
                        return self.json({"ok": True, "coalesced": True, "results": []})

                    # 1. INSTANT HARDWARE BROADCAST (Group 0): If group covers ALL zones of a remote (e.g. All Lights = 8/8),
                    #    fire Master Group 0 FIRST so all physical bulbs snap simultaneously in <90ms!
                    for bdev in broadcast_devs:
                        if seq_map.get(grp_sig) != my_seq:
                            break
                        bdid = int(bdev.get("device_id") or 0)
                        brt = str(bdev.get("device_type") or "fut089").lower()
                        req_slots = 8 if ("fut089" in brt or "b8" in brt) else (4 if any(x in brt for x in ("rgb_cct", "fut092", "fut096", "cct", "rgbw", "b4", "t4")) else 99)
                        targeted_gids = {int(t.get("group_id") or 0) for t in targets if int(t.get("device_id") or 0) == bdid and int(t.get("group_id") or 0) > 0}
                        # HARD SAFETY GUARD: Never transmit Group 0 unless EVERY hardware slot (1..8 on fut089) is explicitly in targets!
                        if len(targeted_gids) < req_slots or any(slot not in targeted_gids for slot in range(1, req_slots + 1)):
                            continue
                        bhx = self._fmt_hex(bdid)
                        any_off = bool(bdev.get("any_off", True))
                        any_rgb = bool(bdev.get("any_rgb", True))
                        for step_payload, post_wait in self._build_zone_steps(cmd, was_on=(not any_off), was_rgb=any_rgb):
                            await self._publish_or_put(hass, session, hub_url, bhx, brt, 0, step_payload, use_mqtt)
                            if post_wait > 0:
                                await asyncio.sleep(post_wait)
                        await asyncio.sleep(0.04)

                    # 2. DELTA-FILTERED PER-ZONE FAST SWEEP (45ms MQTT cadence hits Hub's <180ms repeat-throttle sweet spot
                    #    and guarantees every individual zone's /gateways state record stays 100% synchronized!)
                    results = []
                    is_cct_flip = (cmd.get("command") == "set_white" or "color_temp" in cmd)
                    if is_cct_flip:
                        ct = cmd.get("color_temp")
                        rgb_targets = [t for t in targets if bool(t.get("was_rgb", True)) or ct is None]
                        for idx, t in enumerate(rgb_targets):
                            if seq_map.get(grp_sig) != my_seq:
                                break
                            hx = self._fmt_hex(t.get("device_id"))
                            rt = str(t.get("device_type") or "fut089")
                            gid = int(t.get("group_id", 1))
                            if gid <= 0:
                                continue
                            w_cmd: dict[str, Any] = {"command": "set_white"}
                            if not bool(t.get("was_on", False)):
                                w_cmd["state"] = "ON"
                            if "level" in cmd:
                                w_cmd["level"] = cmd["level"]
                            await self._publish_or_put(hass, session, hub_url, hx, rt, gid, w_cmd, use_mqtt)
                            if idx < len(rgb_targets) - 1:
                                await asyncio.sleep(step_gap)
                        if ct is not None and seq_map.get(grp_sig) == my_seq:
                            if rgb_targets:
                                await asyncio.sleep(0.14)
                            ct_clamped = max(153, min(370, int(round(float(ct)))))
                            for idx, t in enumerate(targets):
                                if seq_map.get(grp_sig) != my_seq:
                                    break
                                hx = self._fmt_hex(t.get("device_id"))
                                rt = str(t.get("device_type") or "fut089")
                                gid = int(t.get("group_id", 1))
                                if gid <= 0:
                                    continue
                                already_woke = bool(t.get("was_on", False)) or bool(t.get("was_rgb", True))
                                ct_cmd: dict[str, Any] = {"color_temp": ct_clamped}
                                if not already_woke:
                                    ct_cmd["state"] = "ON"
                                ok = await self._publish_or_put(hass, session, hub_url, hx, rt, gid, ct_cmd, use_mqtt)
                                results.append({"key": f"{rt}:{hx}:{gid}", "ok": ok})
                                if idx < len(targets) - 1:
                                    await asyncio.sleep(step_gap)
                        if ext_task is not None:
                            results.extend(await ext_task)
                        return self.json({"ok": True, "transport": "mqtt" if use_mqtt else "http", "results": results})

                    for idx, t in enumerate(targets):
                        if seq_map.get(grp_sig) != my_seq:
                            break
                        hx = self._fmt_hex(t.get("device_id"))
                        rt = str(t.get("device_type") or "fut089")
                        gid = int(t.get("group_id", 1))
                        if gid <= 0:
                            continue
                        was_on = bool(t.get("was_on", False))
                        was_rgb = bool(t.get("was_rgb", True))
                        ok = True
                        for step_payload, post_wait in self._build_zone_steps(cmd, was_on=was_on, was_rgb=was_rgb):
                            ok = await self._publish_or_put(hass, session, hub_url, hx, rt, gid, step_payload, use_mqtt) and ok
                            if post_wait > 0:
                                await asyncio.sleep(post_wait)
                        results.append({"key": f"{rt}:{hx}:{gid}", "ok": ok})
                        if idx < len(targets) - 1:
                            await asyncio.sleep(step_gap)
                    if ext_task is not None:
                        results.extend(await ext_task)
                    return self.json({"ok": True, "transport": "mqtt" if use_mqtt else "http", "results": results})

        return self.json({"ok": False, "error": f"Unsupported op: {op}"}, status_code=400)

def _device_profiles_path(hass: HomeAssistant) -> str:
    return hass.config.path(".storage", "milight_remote_studio_device_profiles.json")


def _load_device_profiles(hass: HomeAssistant) -> dict[str, Any]:
    p = _device_profiles_path(hass)
    try:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def _save_device_profiles(hass: HomeAssistant, patch: dict[str, Any]) -> dict[str, Any]:
    cur = _load_device_profiles(hass)
    if isinstance(patch, dict):
        for k, v in patch.items():
            sk = str(k or "").strip().lower()
            if not sk:
                continue
            if v is None:
                cur.pop(sk, None)
            elif isinstance(v, dict):
                cur[sk] = v
    p = _device_profiles_path(hass)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cur, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception as err:
        _LOGGER.debug("device_profiles save error: %s", err)
    return cur


class MilightStudioMetaView(HomeAssistantView):
    url = f"/api/{DOMAIN}/studio_meta"
    name = f"api:{DOMAIN}:studio_meta"
    requires_auth = True

    def _resolve_hub_url(self, hass: HomeAssistant) -> str:
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if not str(k).startswith("_") and isinstance(v, dict) and "config" in v), None)
        url = str((active or {}).get("config", {}).get(CONF_HUB_URL) or "").rstrip("/")
        if not url:
            entries = hass.config_entries.async_entries(DOMAIN)
            if entries:
                e0 = entries[0]
                url = str(e0.options.get(CONF_HUB_URL) or e0.data.get(CONF_HUB_URL) or "").rstrip("/")
        return url or "http://192.168.7.121"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hub_url = ""
        meta: dict[str, Any] = {}
        cmodels: list[Any] = []
        panel_module_url = ""
        try:
            domain_store = hass.data.get(DOMAIN, {}) if isinstance(hass.data, dict) else {}
            panel_module_url = str(domain_store.get("panel_module_url") or "")
            hub_url = self._resolve_hub_url(hass)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                try:
                    async with session.get(f"{hub_url}/api/remotes/studio_meta") as resp:
                        if resp.status < 400:
                            parsed = await resp.json(content_type=None)
                            meta = parsed if isinstance(parsed, dict) else {}
                except Exception:
                    pass
                try:
                    async with session.get(f"{hub_url}/api/remotes/custom_models") as cresp:
                        if cresp.status < 400:
                            parsed_c = await cresp.json(content_type=None)
                            cmodels = parsed_c if isinstance(parsed_c, list) else []
                except Exception:
                    pass
        except Exception:
            pass
        if not isinstance(meta, dict):
            meta = {}
        dev_profiles = await hass.async_add_executor_job(_load_device_profiles, hass)
        meta["deviceProfiles"] = dev_profiles
        return self.json({"studio_meta": meta, "deviceProfiles": dev_profiles, "custom_models": cmodels, "hub_url": hub_url, "panel_module_url": panel_module_url})

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
        saved_profiles: dict[str, Any] | None = None
        if isinstance(body.get("deviceProfiles"), dict):
            saved_profiles = await hass.async_add_executor_job(_save_device_profiles, hass, body["deviceProfiles"])
        has_hub_keys = any(k in body for k in ("hex_id", "device_id", "_house_org", "facia", "visual_model", "purpose", "studio_ready", "linked_hex", "touch_zones"))
        if saved_profiles is not None and not has_hub_keys:
            return self.json({"success": True, "deviceProfiles": saved_profiles})
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if not str(k).startswith("_") and isinstance(v, dict) and "config" in v), None)
        hub_url = self._resolve_hub_url(hass)
        try:
            hub_body = {k: v for k, v in body.items() if k != "deviceProfiles"}
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.post(f"{hub_url}/api/remotes/studio_meta", json=hub_body) as resp:
                    res = await resp.json(content_type=None)
                if active and "remotes" in active:
                    live = await _fetch_or_heal_hub_remotes(hass, hub_url)
                    for rem in live:
                        hx = str(rem.get("hex_id") or rem.get("hex") or "").upper()
                        if hx:
                            rem["hex"] = rem.get("hex") or rem.get("hex_id") or hx
                            active["remotes"][hx] = {**active["remotes"].get(hx, {}), **rem}
            out = res if isinstance(res, dict) else {"success": True}
            if saved_profiles is not None:
                out["deviceProfiles"] = saved_profiles
            return self.json(out)
        except Exception as err:
            return self.json({"error": str(err)}, status_code=502)


def _is_private_lan_request(request: web.Request) -> bool:
    raw = str(request.remote or "").strip()
    if raw in ("127.0.0.1", "::1"):
        xff = str(request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if xff:
            raw = xff
    if not raw:
        return False
    try:
        ip = ipaddress.ip_address(raw)
        if ip.is_loopback or ip.is_private or ip.is_link_local:
            return True
    except ValueError:
        return False
    return False


def _get_or_create_twin_token(hass: HomeAssistant) -> str:
    store = hass.data.setdefault(DOMAIN, {})
    tok = store.get("_twin_token")
    if isinstance(tok, str) and len(tok) >= 16:
        return tok
    tok_path = Path(hass.config.config_dir) / ".storage" / "milight_remote_studio_twin_token"
    try:
        if tok_path.exists():
            saved = tok_path.read_text(encoding="utf-8").strip()
            if len(saved) >= 16:
                store["_twin_token"] = saved
                return saved
    except Exception:
        pass
    new_tok = secrets.token_urlsafe(18)
    try:
        tok_path.parent.mkdir(parents=True, exist_ok=True)
        tok_path.write_text(new_tok, encoding="utf-8")
    except Exception:
        pass
    store["_twin_token"] = new_tok
    return new_tok


def _twin_registry_path(hass: HomeAssistant) -> Path:
    return Path(hass.config.config_dir) / ".storage" / "milight_remote_studio_twin_registry.json"


def _load_twin_registry(hass: HomeAssistant) -> dict[str, Any]:
    store = hass.data.setdefault(DOMAIN, {})
    reg = store.get("_twin_registry")
    if isinstance(reg, dict):
        return reg
    reg = {}
    p = _twin_registry_path(hass)
    try:
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                reg = raw
    except Exception:
        pass
    store["_twin_registry"] = reg
    return reg


def _save_twin_registry(hass: HomeAssistant, reg: dict[str, Any]) -> None:
    store = hass.data.setdefault(DOMAIN, {})
    store["_twin_registry"] = reg
    p = _twin_registry_path(hass)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _resolve_active_hub_url(hass: HomeAssistant) -> str:
    domain_store = hass.data.get(DOMAIN, {})
    active = next((v for k, v in domain_store.items() if not str(k).startswith("_") and isinstance(v, dict) and "config" in v), None)
    url = str((active or {}).get("config", {}).get(CONF_HUB_URL) or "").rstrip("/")
    if not url:
        entries = hass.config_entries.async_entries(DOMAIN)
        if entries:
            e0 = entries[0]
            url = str(e0.options.get(CONF_HUB_URL) or e0.data.get(CONF_HUB_URL) or "").rstrip("/")
    return url or "http://192.168.7.121"


def _lookup_twin_remote(hass: HomeAssistant, remote_id: str) -> dict[str, Any] | None:
    key = str(remote_id or "").strip()
    if not key:
        return None
    reg = _load_twin_registry(hass)
    for k in (key, key.upper(), key.replace("0x", "0X"), re.sub(r"[^a-zA-Z0-9_-]", "_", key)):
        if k in reg and isinstance(reg[k], dict):
            return reg[k]
    # Also fallback to live remotes_cache
    store = hass.data.get(DOMAIN, {})
    for k, v in store.items():
        if str(k).startswith("_") or not isinstance(v, dict):
            continue
        rems = v.get("remotes") or {}
        if key.upper() in rems:
            r = rems[key.upper()]
            return {
                "id": key,
                "name": r.get("name") or r.get("visual_model") or key,
                "baseModelId": r.get("visual_model") or r.get("model") or "FUT089",
                "model": r.get("visual_model") or r.get("model") or "FUT089",
                "hexId": r.get("hex") or key.upper(),
                "device_id": r.get("device_id") or 0,
                "remote_type": r.get("remote_type") or "fut089",
                "num_zones": r.get("num_zones") or 8,
                "relayTargetHex": r.get("linked_hex_id") or "",
                "facia": r.get("facia"),
                "touchZones": r.get("touchZones") or r.get("touch_zones"),
            }
    return None


def _render_ha_twin_html(rem: dict[str, Any], token: str) -> str:
    payload_json = json.dumps(rem, ensure_ascii=False).replace("</", "<\\/")
    tok_json = json.dumps(token)
    title = str(rem.get("name") or rem.get("baseModelId") or "Virtual Remote").replace("<", "&lt;").replace(">", "&gt;")
    base_id = str(rem.get("baseModelId") or rem.get("model") or "FUT089").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"/>
<title>{title} — MiBoxer Virtual Twin</title>
<style>
  html,body{{margin:0;padding:0;width:100%;height:100dvh;overflow:hidden;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC",sans-serif;background:radial-gradient(circle at 50% 20%,#112a4a 0%,#061121 78%);color:#f8fafc;user-select:none;-webkit-tap-highlight-color:transparent}}
  body.night{{background:radial-gradient(circle at 50% 20%,#0a0f1c 0%,#02040a 80%)}}
  .wrap{{display:flex;flex-direction:column;flex:1 1 auto;width:100%;min-width:0;height:100dvh;padding:6px 8px calc(10px + env(safe-area-inset-bottom,0px));box-sizing:border-box;gap:6px;align-items:center;justify-content:space-between}}
  .twin-ripple{{position:fixed;width:44px;height:44px;margin:-22px 0 0 -22px;border-radius:999px;pointer-events:none;background:radial-gradient(circle,rgba(56,189,248,0.65) 0%,rgba(56,189,248,0) 70%);animation:twinRipple 180ms ease-out forwards;z-index:99}}
  @keyframes twinRipple{{from{{transform:scale(0.35);opacity:0.95}}to{{transform:scale(1.65);opacity:0}}}}
  .hdr{{width:100%;max-width:540px;min-height:36px;max-height:44px;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 10px;border-radius:14px;background:rgba(255,255,255,0.08);border:1px solid rgba(125,211,252,0.28);backdrop-filter:blur(12px);box-sizing:border-box;flex-shrink:0}}
  .ttl{{font-size:13.5px;font-weight:800;line-height:1.15;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
  .sub{{font-size:10.5px;color:#94a3b8;font-family:monospace;line-height:1.1}}
  .hdr-acts{{display:inline-flex;align-items:center;gap:4px;flex-shrink:0}}
  .bar{{display:none;align-items:center;gap:6px;flex-wrap:wrap;justify-content:center;max-width:540px;width:100%;flex-shrink:0}}
  .bar.is-open{{display:flex}}
  .btn{{appearance:none;border:1px solid rgba(125,211,252,0.38);background:rgba(2,132,199,0.22);color:#e0f2fe;border-radius:999px;padding:4px 9px;font-size:11px;font-weight:700;cursor:pointer;min-height:28px;line-height:1}}
  .btn.active{{background:#0284c7;color:#fff;border-color:#38bdf8}}
  .stage{{position:relative;flex:1;width:100%;max-width:none!important;display:flex;align-items:center;justify-content:center;min-height:0;overflow:hidden}}
  .layer{{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;overflow:hidden}}
  .layer svg{{display:block;max-width:100%;max-height:100%}}
  .foot{{width:100%;max-width:540px;max-height:34px;padding:4px 10px;border-radius:10px;background:rgba(15,23,42,0.72);border:1px solid rgba(148,163,184,0.22);font-size:11px;text-align:center;color:#bae6fd;font-family:ui-monospace,monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-sizing:border-box;flex-shrink:0}}
  .relay{{font-size:10px;padding:2px 7px;border-radius:999px;background:rgba(56,189,248,0.18);color:#bae6fd;border:1px solid rgba(56,189,248,0.35);white-space:nowrap}}
  .cand-bar{{display:none;align-items:center;justify-content:center;gap:5px;flex-wrap:wrap;max-width:540px;width:100%;flex-shrink:0;padding:2px 4px;box-sizing:border-box}}
  .cand-bar.is-open{{display:flex}}
  .cand-lbl{{font-size:10.5px;font-weight:800;color:#bae6fd;white-space:nowrap}}
  .cand-btn{{appearance:none;border:1px solid rgba(125,211,252,0.4);background:rgba(15,23,42,0.68);color:#e0f2fe;border-radius:999px;padding:4px 10px;font-size:11px;font-weight:800;cursor:pointer;min-height:28px;line-height:1}}
  .cand-btn.active{{background:#0284c7;color:#fff;border-color:#7dd3fc;box-shadow:0 0 0 1px rgba(125,211,252,0.45)}}
  .order-cta{{display:none;align-items:center;justify-content:center;gap:6px;max-width:540px;width:100%;min-height:44px;padding:8px 12px;border-radius:999px;background:linear-gradient(135deg,#0284c7,#0369a1);border:1px solid rgba(125,211,252,0.55);color:#fff;font-size:12px;font-weight:800;text-decoration:none;cursor:pointer;box-sizing:border-box;flex-shrink:0}}
  .order-cta.is-open{{display:inline-flex}}
  .rot-clutch-bar{{display:none;align-items:center;justify-content:center;gap:6px;flex-wrap:wrap;max-width:540px;width:100%;flex-shrink:0}}
  .rot-clutch-bar.is-open{{display:flex}}
  .rot-clutch-btn{{appearance:none;border:1.5px solid rgba(125,211,252,0.45);background:rgba(15,23,42,0.72);color:#e0f2fe;border-radius:999px;padding:6px 13px;font-size:11.5px;font-weight:800;cursor:pointer;min-height:36px;line-height:1;touch-action:manipulation;transition:background .15s,border-color .15s,box-shadow .15s}}
  .rot-clutch-btn[aria-pressed="true"]{{background:#0284c7;color:#fff;border-color:#7dd3fc;box-shadow:0 0 0 2px rgba(56,189,248,0.32)}}
  .split-shell{{display:flex;width:100%;height:100dvh;overflow:hidden;box-sizing:border-box}}
  .split-3d-pane{{display:none;position:relative;min-width:0;min-height:0;background:#071322;overflow:hidden}}
  .split-3d-pane iframe{{display:block;width:100%;height:100%;border:0;background:#071322}}
  .split-3d-exit{{position:absolute;bottom:10px;left:10px;z-index:20;appearance:none;border:1px solid rgba(125,211,252,0.45);background:rgba(15,23,42,0.86);color:#f8fafc;border-radius:999px;padding:5px 11px;font-size:11px;font-weight:800;cursor:pointer;min-height:30px;backdrop-filter:blur(10px)}}
  body.is-3d-split .split-shell{{display:grid;grid-template-columns:minmax(0,68fr) minmax(250px,32fr)}}
  body.is-3d-split .split-3d-pane{{display:block;border-right:1px solid rgba(125,211,252,0.28)}}
  body.is-3d-split .wrap{{width:100%;min-width:0;height:100dvh;padding:4px 6px calc(6px + env(safe-area-inset-bottom,0px));gap:4px}}
  @media (orientation:landscape) and (max-height:520px){{
    body.is-3d-split .split-shell{{grid-template-columns:minmax(0,62fr) minmax(190px,38fr)!important}}
    body.is-3d-split .hdr{{padding:3px 7px;min-height:30px;max-height:34px}}
    body.is-3d-split .ttl{{font-size:11.5px}}
    body.is-3d-split .sub{{font-size:9.5px}}
    body.is-3d-split .btn{{min-height:24px;padding:2px 7px;font-size:10px}}
    body.is-3d-split .rot-clutch-btn{{min-height:30px;padding:4px 10px;font-size:10.5px}}
    body.is-3d-split .foot{{padding:2px 7px;font-size:10px;max-height:24px}}
  }}
  .mob-3d-gate{{display:none;position:fixed;inset:0;z-index:200;flex-direction:column;align-items:center;justify-content:center;gap:14px;padding:24px;text-align:center;background:radial-gradient(circle at 50% 25%,rgba(2,132,199,0.28) 0%,rgba(6,17,33,0.96) 78%);backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px);color:#f8fafc;box-sizing:border-box}}
  .mob-3d-gate.is-open{{display:flex}}
  @keyframes twGateRot{{0%,20%{{transform:rotate(0deg)}}50%,75%{{transform:rotate(-90deg)}}100%{{transform:rotate(0deg)}}}}
  .mob-3d-gate-ico{{animation:twGateRot 2.4s ease-in-out infinite;transform-origin:32px 32px}}
</style>
<script src="/{DOMAIN}_static/miboxer_catalog.js"></script>
</head>
<body>
<div class="split-shell" id="twinSplitShell">
<div class="split-3d-pane" id="twin3dPane">
  <button type="button" class="split-3d-exit" id="twin3dExitBtn">✕ Exit 3D</button>
  <iframe id="twin3dIframe" title="MiBoxer Estate 3D Smart Home" allow="autoplay; fullscreen"></iframe>
</div>
<div class="wrap">
  <div class="hdr">
    <div style="min-width:0;flex:1"><div class="ttl">{title}</div><div class="sub" id="subMeta">{base_id}</div></div>
    <div class="hdr-acts" id="hdrActs">
      <span class="relay" id="relayBadge" style="display:none"></span>
    </div>
  </div>
  <div class="cand-bar" id="twinCandidateBar" data-twin-candidate-bar="1"></div>
  <div class="bar" id="twinToolbar"></div>
  <div class="stage" id="twinStage">
    <div class="layer" id="underLayer" style="display:none"></div>
    <div class="layer" id="overLayer"></div>
  </div>
  <a class="order-cta" id="twinOrderCta" data-twin-order-cta="1" href="#"></a>
  <div class="rot-clutch-bar" id="twinRotClutchBar"></div>
  <div id="twinActionHudHost" data-virtual-action-hud="1" style="width:100%;max-width:540px;flex-shrink:0"></div>
  <div class="foot" id="statusBar">Tap any button or slide to control live</div>
</div>
</div>
<div class="mob-3d-gate" id="twinRotateGate" data-mobile-3d-landscape-gate="1">
  <svg width="68" height="68" viewBox="0 0 64 64" fill="none" style="filter:drop-shadow(0 6px 16px rgba(2,132,199,0.5))">
    <g class="mob-3d-gate-ico">
      <rect x="20" y="10" width="24" height="44" rx="5" stroke="#7dd3fc" stroke-width="2.5" fill="rgba(14,116,144,0.28)"/>
      <circle cx="32" cy="48" r="2" fill="#e0f2fe"/>
    </g>
  </svg>
  <div id="twinGateTitle" style="font-size:18px;font-weight:800">Rotate phone to Landscape for 3D View</div>
  <div id="twinGateSub" style="font-size:12.5px;color:#cbd5e1;max-width:300px;line-height:1.45">3D Smart Home opens in a 62% 3D + 38% Remote split stage for effortless thumb control.</div>
  <button type="button" class="btn" id="twinGateBackBtn" style="min-height:42px;padding:0 18px;font-size:12.5px;font-weight:800;border-color:rgba(125,211,252,0.55)">← Back to Portrait Remote</button>
</div>
<script>
(function(){{
  const REM = {payload_json};
  const TOK = {tok_json};
  const Cat = window.MiBoxerCatalog;
  const SPI_EXCL = new Set(['B6','C6','C9','C10']);
  const initQ = new URLSearchParams(window.location.search);
  let twLang = (String(initQ.get('lang') || '').toLowerCase().startsWith('zh') || (String(localStorage.getItem('mlrs_ui_lang_v1') || '').toLowerCase().startsWith('zh') && !String(initQ.get('lang') || '').toLowerCase().startsWith('en'))) ? 'zh' : 'en';
  const twT = (en, zh) => twLang === 'zh' ? zh : en;
  function pulseFeedback(ev) {{
    try {{ if (navigator.vibrate) navigator.vibrate(10); }} catch (_) {{}}
    if (ev && typeof ev.clientX === 'number') {{
      const rp = document.createElement('div');
      rp.className = 'twin-ripple';
      rp.style.left = ev.clientX + 'px'; rp.style.top = ev.clientY + 'px';
      document.body.appendChild(rp);
      setTimeout(() => rp.remove(), 200);
    }}
  }}
  const sub = document.getElementById('subMeta');
  const relayEl = document.getElementById('relayBadge');
  if (relayEl && REM.relayTargetHex) {{
    relayEl.style.display = 'inline-flex';
    relayEl.textContent = '⇄ ' + REM.relayTargetHex;
  }}
  function resolveMod(mid) {{
    const up = String(mid || 'FUT089').trim().toUpperCase();
    return (Cat && Cat.MODELS && (Cat.MODELS.find(m => m.id === up && !m.isCustom) || Cat.MODELS.find(m => m.id === up) || Cat.MODELS[0])) || {{ id: up, zones: REM.num_zones || 8 }};
  }}
  function buildCandidateList() {{
    const out = [];
    const seen = new Set();
    const q = new URLSearchParams(window.location.search);
    const qCands = (q.get('candidates') || '').split(',').map(x => x.trim().toUpperCase()).filter(Boolean);
    const srcCands = Array.isArray(REM.candidateModels) && REM.candidateModels.length ? REM.candidateModels
      : (REM.facia && Array.isArray(REM.facia.candidateModels) ? REM.facia.candidateModels : []);
    const merged = [REM.baseModelId || REM.model || 'FUT089'].concat(qCands, srcCands);
    merged.forEach(c => {{
      const u = String(c || '').trim().toUpperCase();
      if (u && !SPI_EXCL.has(u) && !seen.has(u)) {{ seen.add(u); out.push(u); }}
    }});
    return out;
  }}
  const isTryOut = Boolean(REM.isVirtualTryOut || (REM.facia && REM.facia.isVirtualTryOut) || new URLSearchParams(window.location.search).get('tryout') === '1');
  const candidateModels = buildCandidateList();
  let activeModelId = candidateModels[0] || String(REM.baseModelId || REM.model || 'FUT089').toUpperCase();
  let baseMod = resolveMod(activeModelId);
  let isSt = Boolean(REM.facia && REM.facia.enabled !== false && Cat && (Cat.isStencilEditable ? Cat.isStencilEditable(baseMod) : (!Cat.isStencilCapable || Cat.isStencilCapable(baseMod))));
  function adaptFaciaForModel(srcFacia, targetMod) {{
    if (!srcFacia) return null;
    try {{
      const f = JSON.parse(JSON.stringify(srcFacia));
      const maxZ = Math.max(1, Math.min(8, Number((targetMod && targetMod.zones) || 4)));
      if (f.pads && typeof f.pads === 'object') {{
        const nextPads = {{}};
        Object.keys(f.pads).forEach(k => {{
          const m = /^zone_(\d+)$/.exec(k);
          if (m && Number(m[1]) > maxZ) return;
          nextPads[k] = f.pads[k];
        }});
        f.pads = nextPads;
      }}
      return f;
    }} catch (_) {{ return srcFacia; }}
  }}
  function syncMetaAndOrderCta() {{
    if (sub) sub.textContent = activeModelId + ' · ' + (REM.hexId || '');
    const ord = document.getElementById('twinOrderCta');
    if (ord) {{
      const show = candidateModels.length > 1 || isTryOut;
      ord.classList.toggle('is-open', show);
      if (show) {{
        ord.textContent = isSt
          ? twT('🛒 Love ' + activeModelId + '? Order Panel & Glow Stencil →', '🛒 喜欢 ' + activeModelId + '？定制面板与夜光贴膜 →')
          : twT('🛒 Love ' + activeModelId + '? Order Official MiBoxer ' + activeModelId + ' →', '🛒 喜欢 ' + activeModelId + '？选购原装 MiBoxer ' + activeModelId + ' →');
        const href = '/milight_remote_studio?openOrderModel=' + encodeURIComponent(activeModelId) + '&remote=' + encodeURIComponent(REM.id || '');
        ord.setAttribute('href', href);
        ord.onclick = (ev) => {{
          if (window.opener && typeof window.opener.postMessage === 'function') {{
            try {{
              window.opener.postMessage({{ type: 'MLRS_OPEN_ORDER_STEP4', model: activeModelId, remoteId: REM.id || '' }}, '*');
              ev.preventDefault();
              window.opener.focus();
            }} catch (_) {{}}
          }}
        }};
      }}
    }}
  }}
  function renderCandidateBar() {{
    const cb = document.getElementById('twinCandidateBar');
    if (!cb) return;
    if (candidateModels.length <= 1) {{ cb.classList.remove('is-open'); cb.innerHTML = ''; return; }}
    cb.classList.add('is-open');
    cb.innerHTML = '<span class="cand-lbl">' + twT('⇄ Try Form Factor:', '⇄ 切换面板型号:') + '</span>' + candidateModels.map(mid =>
      '<button type="button" class="cand-btn' + (mid === activeModelId ? ' active' : '') + '" data-twin-cand="' + mid + '">' + mid + '</button>'
    ).join('');
    cb.querySelectorAll('[data-twin-cand]').forEach(btn => {{
      btn.onclick = () => {{
        const nextMid = btn.getAttribute('data-twin-cand');
        if (!nextMid || nextMid === activeModelId) return;
        activeModelId = nextMid;
        baseMod = resolveMod(activeModelId);
        isSt = Boolean(REM.facia && REM.facia.enabled !== false && Cat && (Cat.isStencilEditable ? Cat.isStencilEditable(baseMod) : (!Cat.isStencilCapable || Cat.isStencilCapable(baseMod))));
        if (!isSt) {{ night = false; peel = 0; }}
        vsm = makeVsm(activeModelId);
        window.__twinVsm = vsm;
        activeZone = 1;
        syncMetaAndOrderCta();
        renderCandidateBar();
        renderToolbar();
        renderStage();
      }};
    }});
  }}
  let night = false, peel = 0, activeZone = 1;
  const underEl = document.getElementById('underLayer');
  const overEl = document.getElementById('overLayer');
  const stBar = document.getElementById('statusBar');
  const tb = document.getElementById('twinToolbar');
  const cueEng = () => window.MiBoxerCueEngine || (Cat && Cat.MiBoxerCueEngine) || null;
  const hudHost = document.getElementById('twinActionHudHost');
  const actionHud = (hudHost && cueEng() && cueEng().createActionHud) ? cueEng().createActionHud(hudHost, {{ isZh: () => twLang === 'zh', dark: true, showProfileBtn: false }}) : null;
  const twinSceneEngine = (Cat && typeof Cat.createSmartSceneToggleEngine === 'function') ? Cat.createSmartSceneToggleEngine({{ scenes: Array.isArray(REM.smartScenes) ? REM.smartScenes : [] }}) : null;
  window.__twinSceneEngine = twinSceneEngine;
  function getAllTwinPads() {{
    return Object.assign({{}}, (REM.facia && REM.facia.pads) || {{}}, REM.surfaceBindings || {{}});
  }}
  function getPadForKey(k) {{
    if (!k) return null;
    if (REM.facia && REM.facia.pads && REM.facia.pads[k]) return REM.facia.pads[k];
    if (REM.surfaceBindings && REM.surfaceBindings[k]) return REM.surfaceBindings[k];
    return null;
  }}
  function getTwinSharedMode() {{
    return String((REM.facia && REM.facia.sharedSurfaceMode) || REM.sharedSurfaceMode || '').toLowerCase();
  }}
  function resolveTwinSharedPad(slotKey) {{
    const allP = getAllTwinPads();
    const sm = getTwinSharedMode();
    if (Cat && typeof Cat.resolveMultiZoneSharedPad === 'function') {{
      return Cat.resolveMultiZoneSharedPad(activeModelId, {{ pads: allP, sharedSurfaceMode: sm }}, activeZone, slotKey);
    }}
    return allP[slotKey] || null;
  }}
  function resolveTwinRotaryPad(gKey) {{
    const allP = getAllTwinPads();
    const sm = getTwinSharedMode();
    if (Cat && typeof Cat.resolveZoneRotaryPad === 'function') return Cat.resolveZoneRotaryPad(allP, activeZone, gKey, {{ model: activeModelId, sharedSurfaceMode: sm }});
    return allP[gKey] || null;
  }}
  function isDeviceOrSceneKnobPadTw(p) {{
    if (!p || typeof p !== 'object') return false;
    const tp = String(p.targetPreset || '');
    const asp = String(p.aspect || p.actionMode || '');
    if (tp === '__shift_3s__' || asp === 'shift_knob_3s' || (p.smartBind && p.smartBind.kind === 'knob_shift')) return false;
    return Boolean(tp.startsWith('dev:') || tp.startsWith('scene:') || tp.startsWith('scene_id:') || (p.smartBind && (p.smartBind.id || p.smartBind.entityId || p.smartBind.sceneId)));
  }}
  function buildTwinK0sKnobBadge(zn) {{
    if (!/^K0S(-B|-W)?$/i.test(String(activeModelId || ''))) return null;
    const allP = getAllTwinPads();
    const sm = getTwinSharedMode();
    const isScComTw = sm !== 'pinned_stencil' && Cat && typeof Cat.isZoneUsingScenesCommonKnob === 'function' && Cat.isZoneUsingScenesCommonKnob(allP, zn, sm);
    const kp = (Cat && typeof Cat.resolveZoneRotaryPad === 'function') ? Cat.resolveZoneRotaryPad(allP, zn, 'rotary_turn_free', {{ model: activeModelId, sharedSurfaceMode: sm }}) : allP['rotary_turn_free'];
    const hdr = sm === 'pinned_stencil' ? 'PINNED KNOB' : (isScComTw ? 'SCENES KNOB' : ('Z' + zn + ' KNOB'));
    if (!kp || (!kp.targetPreset && !kp.label)) return {{ zone: zn, header: hdr, text: twLang === 'zh' ? '未绑定' : 'Unassigned' }};
    const em = (kp.smartBind && kp.smartBind.emoji) ? (kp.smartBind.emoji + ' ') : '';
    const nm = String((kp.smartBind && kp.smartBind.deviceName) || kp.label || '').slice(0, 8);
    const u = /^(position|position_inv|blind|tilt|brightness|fan|volume)$/i.test(String(kp.aspect || '')) ? ' %' : (String(kp.aspect || '') === 'kelvin' ? ' K' : '');
    return {{ zone: zn, header: hdr, text: em + nm + u }};
  }}
  function toggleTwinDeviceKnobPad(pCfg, prefixLbl, z) {{
    if (!pCfg) return false;
    const tp = String(pCfg.targetPreset || '');
    const sb = pCfg.smartBind && typeof pCfg.smartBind === 'object' ? pCfg.smartBind : null;
    const targetId = (sb && (sb.entityId || sb.id || sb.targetKey)) || (tp.startsWith('dev:') ? tp.slice(4) : '');
    if (!targetId) return false;
    const tHint = (sb && sb.targetHint) || pCfg.targetHint || '';
    const curSt = (twinSceneEngine && typeof twinSceneEngine.getDeviceState === 'function') ? twinSceneEngine.getDeviceState(targetId, tHint || undefined) : null;
    const nextOn = !(curSt && curSt.on === true);
    if (twinSceneEngine && typeof twinSceneEngine.setDeviceState === 'function') {{
      twinSceneEngine.setDeviceState(targetId, {{ on: nextOn }}, tHint || undefined);
    }}
    const ce = cueEng(); if (ce && ce.play) ce.play(nextOn ? 'button_tap_on' : 'button_tap_off', {{ userGesture: true }});
    const em = (sb && sb.emoji) ? (sb.emoji + ' ') : '';
    const nm = (sb && sb.deviceName) || pCfg.label || targetId;
    const hTxt = prefixLbl + em + nm + ' · ' + (nextOn ? 'ON' : 'OFF');
    if (stBar) stBar.textContent = '● ' + hTxt;
    if (actionHud) actionHud.show(hTxt);
    postToTwin3d({{ type: 'TWIN_VIRTUAL_ACT', modelId: activeModelId, hexId: REM.hexId || '', zone: z, action: nextOn ? 'on' : 'off', targetId: targetId, targetHint: tHint, value: nextOn ? 100 : 0, label: nm, reqId: 'twk_' + Date.now() }});
    fetch('/api/{DOMAIN}/twin_act?token=' + encodeURIComponent(TOK), {{
      method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ remote: REM.id, hexId: REM.hexId, zone: z, action: nextOn ? 'on' : 'off', targetId: targetId, value: nextOn ? 100 : 0 }})
    }}).catch(() => {{}});
    return true;
  }}
  function isScenePad(p) {{
    if (!p || typeof p !== 'object') return false;
    return Boolean((p.smartBind && p.smartBind.kind === 'scene') || String(p.targetPreset || '').startsWith('scene:'));
  }}
  function buildTwinK0sBadges() {{
    if (!/^K0S(-B|-W)?$/i.test(String(activeModelId || ''))) return null;
    const out = {{}};
    [1, 2, 3, 4].forEach(zn => {{
      const p = getPadForKey('zone_' + zn);
      if (!p || !p.targetPreset) return;
      if (isScenePad(p)) {{
        const sid = (p.smartBind && p.smartBind.sceneId) || String(p.targetPreset || '').slice(6);
        const isOn = Boolean(twinSceneEngine && twinSceneEngine.isActive(sid));
        const seen = Boolean(twinSceneEngine && twinSceneEngine.getSnapshot(sid));
        out[zn] = {{ emoji: (p.smartBind && p.smartBind.emoji) || '✨', name: String(p.label || (p.smartBind && p.smartBind.deviceName) || ('Zone ' + zn)).slice(0, 11), state: isOn ? '● ON · Tap=Off' : (seen ? '○ OFF · Tap=On' : '○ READY'), active: isOn }};
      }} else {{
        out[zn] = {{ name: String(p.label || ('Zone ' + zn)).slice(0, 11), state: String(p.aspect || 'READY').toUpperCase().slice(0, 10) }};
      }}
    }});
    return out;
  }}
  function triggerTwinScenePad(pCfg, z, labelPrefix) {{
    if (!twinSceneEngine) return false;
    const res = twinSceneEngine.trigger(pCfg, {{ isZh: twLang === 'zh', prefix: labelPrefix || '', zone: z, userGesture: true }});
    if (stBar && res.hudText) stBar.textContent = res.hudText;
    if (actionHud && res.hudText) actionHud.show(res.hudText);
    const mappedActs = (res.actions || []).map(a => Object.assign({{}}, a, {{ id: (a && (a.targetHint || a.id)) || '' }}));
    postToTwin3d({{ type: 'TWIN_EXEC_SCENE', sceneId: res.sceneId, state: res.phase, offMode: res.offMode, actions: mappedActs, reqId: 'tws_' + Date.now() }});
    fetch('/api/{DOMAIN}/twin_act?token=' + encodeURIComponent(TOK), {{
      method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ remote: REM.id, hexId: REM.hexId, zone: z, action: 'smart_scene', sceneId: res.sceneId, state: res.phase, offMode: res.offMode, actions: res.actions }})
    }}).catch(() => {{}});
    return true;
  }}
  let want3d = false;
  let pushTurnClutchOn = false;
  let twinClutchKelvin = 3200;
  let twin3dLoaded = false;
  function inferTwinFocusRoom() {{
    if (REM.conciergeScope && REM.conciergeScope.roomKey && REM.conciergeScope.roomKey !== 'all') return REM.conciergeScope.roomKey;
    const allP = getAllTwinPads();
    const hints = Object.values(allP).map(p => String((p && (p.targetHint || (p.smartBind && p.smartBind.targetHint))) || '')).join(' ');
    if (/garage|gate|fountain|patio|driveway/.test(hints)) return 'patio';
    if (/kitchen|espresso/.test(hints)) return 'kitchen';
    if (/bed|suite|master/.test(hints)) return 'suite';
    if (/lounge|sofa|cove/.test(hints)) return 'lounge';
    return 'whole';
  }}
  function inferTwinDeviceHints() {{
    const out = [];
    if (REM.conciergeScope && Array.isArray(REM.conciergeScope.targetHints)) {{
      REM.conciergeScope.targetHints.forEach(h => {{ if (h && out.indexOf(h) < 0) out.push(h); }});
    }}
    const allP = getAllTwinPads();
    Object.values(allP).forEach(p => {{
      const h = p && (p.targetHint || (p.smartBind && p.smartBind.targetHint));
      if (h && out.indexOf(h) < 0) out.push(h);
    }});
    return out;
  }}
  function postToTwin3d(msg) {{
    const fr = document.getElementById('twin3dIframe');
    if (fr && fr.contentWindow && want3d) {{
      try {{ fr.contentWindow.postMessage(msg, '*'); }} catch (_) {{}}
    }}
  }}
  function sync3dStageLayout() {{
    const gate = document.getElementById('twinRotateGate');
    const fr = document.getElementById('twin3dIframe');
    const gTtl = document.getElementById('twinGateTitle');
    const gSub = document.getElementById('twinGateSub');
    const gBack = document.getElementById('twinGateBackBtn');
    const exBtn = document.getElementById('twin3dExitBtn');
    if (gTtl) gTtl.textContent = twT('Rotate phone to Landscape for 3D View', '请将手机横屏以开启 3D 实景');
    if (gSub) gSub.textContent = twT('3D Smart Home opens in a 62% 3D + 38% Remote split stage for effortless thumb control.', '横屏自动进入 62% 3D 实景 + 38% 虚拟遥控并排操控模式。');
    if (gBack) gBack.textContent = twT('← Back to Portrait Remote', '← 返回竖屏遥控');
    if (exBtn) exBtn.textContent = twT('✕ Exit 3D', '✕ 退出 3D');
    const w = window.innerWidth || 393, h = window.innerHeight || 852;
    const isMobPortrait = w < 768 && h > w;
    if (!want3d) {{
      document.body.classList.remove('is-3d-split');
      if (gate) gate.classList.remove('is-open');
    }} else if (isMobPortrait) {{
      document.body.classList.remove('is-3d-split');
      if (gate) gate.classList.add('is-open');
    }} else {{
      if (gate) gate.classList.remove('is-open');
      document.body.classList.add('is-3d-split');
      if (fr && !twin3dLoaded) {{
        twin3dLoaded = true;
        fr.onload = () => {{
          const rm = inferTwinFocusRoom();
          const devIds = inferTwinDeviceHints();
          setTimeout(() => {{
            postToTwin3d({{ type: 'TWIN_SET_REMOTE_FOCUS', active: rm !== 'whole', room: rm === 'whole' ? 'all' : rm, deviceIds: devIds }});
            postToTwin3d({{ type: 'TWIN_RESIZE' }});
          }}, 260);
        }};
        fr.src = '/{DOMAIN}_static/smart-twin/twin3d.html?embed=1&labels=pins&lang=' + (twLang === 'zh' ? 'zh-CN' : 'en');
      }} else {{
        setTimeout(() => postToTwin3d({{ type: 'TWIN_RESIZE' }}), 80);
      }}
    }}
    requestAnimationFrame(() => {{ if (typeof fitTwinSvgToViewport === 'function') fitTwinSvgToViewport(); }});
  }}
  function renderRotClutchBar() {{
    const bar = document.getElementById('twinRotClutchBar');
    if (!bar) return;
    const isRot = /K0|K1|K2|K3|K5|K6|FUT087/i.test(String(activeModelId || ''));
    if (!isRot) {{ bar.classList.remove('is-open'); bar.innerHTML = ''; return; }}
    bar.classList.add('is-open');
    bar.innerHTML = '<button type="button" class="rot-clutch-btn" id="twinPushTurnClutchBtn" data-push-turn-clutch="1" aria-pressed="' + (pushTurnClutchOn ? 'true' : 'false') + '">' +
      twT('⬇↻ Push-Turn', '⬇↻ 按压旋转') + (pushTurnClutchOn ? ' ON' : '') + '</button>';
    const cb = bar.querySelector('#twinPushTurnClutchBtn');
    if (cb) {{
      cb.onclick = () => {{
        pushTurnClutchOn = !pushTurnClutchOn;
        cb.setAttribute('aria-pressed', pushTurnClutchOn ? 'true' : 'false');
        cb.textContent = twT('⬇↻ Push-Turn', '⬇↻ 按压旋转') + (pushTurnClutchOn ? ' ON' : '');
        const ce = cueEng();
        if (ce && ce.play) ce.play(pushTurnClutchOn ? 'dial_push_engage' : 'dial_push_release', {{ userGesture: true }});
        if (actionHud) actionHud.show(pushTurnClutchOn ? twT('⬇↻ Push-Turn ON · Twist controls secondary', '⬇↻ 按压旋转已开启 · 旋转控副档') : twT('○↻ Free Turn · Twist controls primary', '○↻ 轻转模式 · 旋转控主档'));
      }};
    }}
  }}
  const _gBackEl = document.getElementById('twinGateBackBtn');
  if (_gBackEl) _gBackEl.onclick = () => {{ want3d = false; sync3dStageLayout(); renderToolbar(); }};
  const _exBtnEl = document.getElementById('twin3dExitBtn');
  if (_exBtnEl) _exBtnEl.onclick = () => {{ want3d = false; sync3dStageLayout(); renderToolbar(); }};
  let prevTempModeOn = false;
  const vsmBadge = document.createElement('div');
  vsmBadge.style.cssText = 'display:flex;gap:6px;justify-content:center;align-items:center;margin:4px 0;flex-wrap:wrap;';
  vsmBadge.innerHTML = '<span data-vsm-mode-pill="1" style="display:none;font-size:10.5px;font-weight:700;padding:2px 8px;border-radius:999px;background:rgba(2,132,199,.18);color:#e0f2fe;border:1px solid rgba(56,189,248,.4)"></span><span data-vsm-timer="1" style="display:none;font-size:10.5px;font-weight:700;padding:2px 8px;border-radius:999px;background:rgba(14,116,144,.28);color:#bae6fd;border:1px solid rgba(125,211,252,.5)"></span>';
  if (stBar && stBar.parentElement) stBar.parentElement.insertBefore(vsmBadge, stBar);

  function sendAct(act, val, z) {{
    postToTwin3d({{ type: 'TWIN_VIRTUAL_ACT', modelId: activeModelId, hexId: REM.hexId || '', zone: z, action: act, value: val, reqId: 'twa_' + Date.now() }});
    stBar.textContent = 'TX [' + (REM.hexId || REM.id) + ' Z' + z + '] → ' + act + (val !== undefined && val !== '' ? '=' + val : '');
    fetch('/api/{DOMAIN}/twin_act?token=' + encodeURIComponent(TOK), {{
      method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ remote: REM.id, hexId: REM.hexId, zone: z, action: act, value: val }})
    }}).then(r => r.json()).then(d => {{
      if (d && d.ok) stBar.textContent = '✓ ' + (d.dispatched || (act + ' Z' + z));
    }}).catch(() => {{}});
  }}
  function makeVsm(mid) {{
    return (Cat && Cat.createVirtualRemoteStateMachine) ? Cat.createVirtualRemoteStateMachine(mid, {{
      onEmit: (r) => sendAct(r.action, r.value, (r.groupId !== undefined && r.groupId !== null) ? r.groupId : activeZone),
      onStateChange: (st) => {{
        const pill = vsmBadge.querySelector('[data-vsm-mode-pill="1"]');
        if (pill && st) {{
          const showPill = /S[12]|FUT006|C3|C4|C12|K3|K5|K6|U3/i.test(mid);
          pill.style.display = showPill ? 'inline-flex' : 'none';
          if (showPill) pill.textContent = (mid + ' · ' + (st.ledText || st.ringMode.toUpperCase()));
        }}
        const tm = vsmBadge.querySelector('[data-vsm-timer="1"]');
        if (tm && st) {{
          tm.style.display = st.countdownSec > 0 ? 'inline-flex' : 'none';
          if (st.countdownSec > 0) tm.textContent = '60S OFF: ' + st.countdownSec + 's';
        }}
        if (actionHud && st) {{
          if (st.tempMode) {{
            prevTempModeOn = true;
            const rem = Math.max(400, (st.tempMode.expiresAt || (Date.now() + 3000)) - Date.now());
            actionHud.startCountdown(rem, twLang === 'zh' ? st.tempMode.labelZh : st.tempMode.label, twLang === 'zh' ? st.tempMode.revertLabelZh : st.tempMode.revertLabel);
          }} else if (prevTempModeOn) {{
            prevTempModeOn = false;
            actionHud.clearCountdown(twT('↩ Default Brightness Mode', '↩ 默认亮度模式'));
          }}
        }}
      }}
    }}) : null;
  }}
  let vsm = makeVsm(activeModelId);
  let rotCtrl = null;
  window.__twinVsm = vsm;
  window.__twinRotary = null;

  function renderStage() {{
    if (rotCtrl && typeof rotCtrl.destroy === 'function') {{ try {{ rotCtrl.destroy(); }} catch (_) {{}} rotCtrl = null; window.__twinRotary = null; }}
    document.body.classList.toggle('night', night);
    if (!Cat || !Cat.renderModelSvg) {{ overEl.innerHTML = '<div>Catalog unavailable</div>'; return; }}
    if (isSt && peel > 0) {{
      underEl.style.display = 'flex';
      underEl.innerHTML = Cat.renderModelSvg(baseMod.id, {{ uid: 'tw_bare_' + activeModelId, activeZone, size: 'large' }});
      overEl.style.clipPath = 'inset(0 ' + peel + '% 0 0)';
    }} else {{
      underEl.style.display = 'none';
      overEl.style.clipPath = 'none';
    }}
    const isK0sTw = /^K0S(-B|-W)?$/i.test(String(baseMod.id || ''));
    const effFacia = (isSt && !isK0sTw) ? adaptFaciaForModel(REM.facia, baseMod) : null;
    overEl.innerHTML = Cat.renderModelSvg(baseMod.id, {{
      uid: 'tw_over_' + activeModelId, activeZone, size: 'large',
      facia: effFacia,
      quadrantBadges: isK0sTw ? (buildTwinK0sBadges() || undefined) : undefined,
      knobBadge: isK0sTw ? (buildTwinK0sKnobBadge(activeZone) || undefined) : undefined,
      touchZones: (isSt && !isK0sTw) ? (REM.touchZones || REM.touch_zones) : null,
      luminousPreview: isSt && !isK0sTw && night
    }});
    const overSvg = overEl.querySelector('svg');
    if (vsm) vsm.setSvgEl(overSvg);
    if (overSvg && Cat && typeof Cat.attachCircularRotaryTwist === 'function' && /K0|K1|K2|K3|K5|K6|FUT087/i.test(String(activeModelId || ''))) {{
      rotCtrl = Cat.attachCircularRotaryTwist(overSvg, {{
        modelId: activeModelId,
        vsm,
        actionHud,
        onStep: (dir, deg) => {{
          const ce = cueEng(); if (ce) ce.unlock();
          const stPre = (vsm && vsm.getState) ? vsm.getState() : null;
          const rotKeyTw = (pushTurnClutchOn || (stPre && stPre.tempMode)) ? 'rotary_turn_pushed' : 'rotary_turn_free';
          const rotPad = resolveTwinRotaryPad(rotKeyTw);
          if (rotPad && !isScenePad(rotPad) && Cat && typeof Cat.stepContinuousRotaryBinding === 'function') {{
            const isPinTwR = getTwinSharedMode() === 'pinned_stencil';
            const isScComTwR = Boolean(rotPad._scenesCommonKnob);
            const gLbl = isPinTwR
              ? (rotKeyTw === 'rotary_turn_pushed' ? '🏷️ Shift' : '🏷️ Knob')
              : (isScComTwR
                  ? (rotKeyTw === 'rotary_turn_pushed' ? (twLang === 'zh' ? '🎬 场景切档' : '🎬 Scenes Shift') : (twLang === 'zh' ? '🎬 场景共用旋钮' : '🎬 Scenes Knob'))
                  : (isK0sTw
                      ? (rotKeyTw === 'rotary_turn_pushed' ? ('Z' + activeZone + ' Shift') : ('Z' + activeZone + ' Knob'))
                      : ((stPre && stPre.tempMode) ? (twLang === 'zh' ? '⬇↻ 按下旋转' : '⬇↻ Push & Turn') : (twLang === 'zh' ? '○↻ 轻转调节' : '○↻ No-Push Turn'))));
            const cRes = Cat.stepContinuousRotaryBinding(rotPad, dir, {{ stateStore: twinSceneEngine, isZh: twLang === 'zh', gestureLabel: gLbl, userGesture: true }});
            if (cRes && cRes.handled) {{
              if (stBar) stBar.textContent = '● ' + cRes.hudText;
              if (actionHud) actionHud.show(cRes.hudText);
              postToTwin3d({{ type: 'TWIN_VIRTUAL_ACT', modelId: activeModelId, hexId: REM.hexId || '', zone: activeZone, action: cRes.dispatchAction, targetHint: cRes.targetHint || '', value: cRes.value, label: gLbl, reqId: 'twr_' + Date.now() }});
              fetch('/api/{DOMAIN}/twin_act?token=' + encodeURIComponent(TOK), {{
                method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{ remote: REM.id, hexId: REM.hexId, zone: activeZone, acceptGroups: rotPad.acceptGroups || null, action: cRes.dispatchAction, targetId: cRes.targetId, targetHint: cRes.targetHint || '', kind: cRes.kind, aspect: cRes.aspect, value: cRes.value }})
              }}).catch(() => {{}});
              return;
            }}
          }}
          if (pushTurnClutchOn && !(stPre && stPre.tempMode)) {{
            const pk = twinClutchKelvin;
            twinClutchKelvin = Math.max(2700, Math.min(6500, twinClutchKelvin + (dir > 0 ? 300 : -300)));
            const kPct = Math.round(((twinClutchKelvin - 2700) / 3800) * 100);
            const ceK = cueEng();
            if (ceK && ceK.play) {{
              ceK.play(dir > 0 ? 'dial_push_cw' : 'dial_push_ccw', {{ direction: dir > 0 ? 'cw' : 'ccw', valuePct: kPct }});
              if (twinClutchKelvin === pk || twinClutchKelvin === 2700 || twinClutchKelvin === 6500) ceK.play('slider_rail_limit');
            }}
            const lblC = '⬇↻ ' + activeModelId + ' · CCT ' + twinClutchKelvin + 'K';
            if (stBar) stBar.textContent = '● ' + lblC;
            if (actionHud) actionHud.show(lblC);
            sendAct('kelvin', kPct, activeZone);
            return;
          }}
          if (!vsm) return;
          const res = vsm.press('rotary_step', dir, activeZone, {{ dialAngleDeg: deg }});
          const stNow = vsm.getState ? vsm.getState() : null;
          if (stNow && Number.isFinite(Number(stNow.kelvin))) twinClutchKelvin = Number(stNow.kelvin);
          const lbl = (res && res.ledText)
            ? (activeModelId + ' · ' + res.ledText)
            : (res && res.action === 'kelvin' ? ('🎡 CCT ' + (res.kelvin || (2700 + Math.round((res.value || 0) * 38))) + 'K') : ('○↻ Brightness ' + (res && res.value !== undefined ? res.value : 0) + '%'));
          if (stBar) stBar.textContent = (res && res.emitRf ? '● ' : '◉ ') + lbl;
          if (actionHud && !(stNow && stNow.tempMode)) actionHud.show(lbl);
          if (res && res.emitRf) sendAct(res.action, res.value, res.groupId !== undefined ? res.groupId : activeZone);
        }}
      }});
      window.__twinRotary = rotCtrl;
    }}
    overEl.querySelectorAll('[data-zone]').forEach(el => {{
      el.style.cursor = 'pointer';
      el.onclick = () => {{
        if (overSvg && overSvg.getAttribute('data-rotary-suppress-click') === '1') return;
        const ce = cueEng(); if (ce) ce.unlock();
        activeZone = Number(el.getAttribute('data-zone')) || 1;
        const zPad = getPadForKey('zone_' + activeZone);
        if (isScenePad(zPad) && triggerTwinScenePad(zPad, activeZone, 'Zone ' + activeZone + ' · ')) {{
          renderStage();
          return;
        }}
        if (vsm) vsm.press('zone_' + activeZone, activeZone, activeZone);
        if (actionHud) actionHud.show('🔘 Zone ' + activeZone + ' Armed · ' + activeModelId);
        renderStage();
      }};
    }});
    let lastTapMs = 0, lastTapAct = '';
    overEl.querySelectorAll('[data-act],[data-action],[data-pad-key]').forEach(el => {{
      if (el.hasAttribute('data-zone')) return;
      el.style.cursor = 'pointer';
      const elAct = String(el.getAttribute('data-act') || el.getAttribute('data-action') || '');
      const elTag = String(el.tagName || '').toLowerCase();
      const elPk = String(el.getAttribute('data-pad-key') || elAct);
      const isDiscRgbTw = (elAct === 'hue' && (el.getAttribute('data-val') === '0' || el.getAttribute('data-val') === '120' || el.getAttribute('data-val') === '240') && elTag === 'rect');
      const isDiscPushTw = isDiscRgbTw || /_mode_rotate$/i.test(elPk) || /^(btn_|center_|zone_|stk_)/i.test(elPk) || elTag === 'text' || elTag === 'polygon' || el.hasAttribute('data-rotary-ring');
      const isContTw = /^(brightness|kelvin|saturation|hue)$/i.test(elAct) && !isDiscPushTw;
      if (isContTw && overSvg) {{
        let draggingTw = false, lastTxTw = 0, lastCueTw = -999, lastPtrScrubMs = 0;
        const clientToSvgTw = (cx, cy) => {{
          try {{
            const pt = overSvg.createSVGPoint();
            pt.x = cx; pt.y = cy;
            const ctm = overSvg.getScreenCTM();
            if (ctm) return pt.matrixTransform(ctm.inverse());
          }} catch (_) {{}}
          return {{ x: 0, y: 0 }};
        }};
        const scrubTw = (ev, forceTx) => {{
          const ce = cueEng(); if (ce) ce.unlock();
          const bb = el.getBBox();
          const sp = clientToSvgTw(ev.clientX, ev.clientY);
          let outVal = 50;
          if (elAct === 'hue' && (elTag === 'circle' || bb.height > bb.width * 0.75)) {{
            const cx = elTag === 'circle' && el.hasAttribute('cx') ? parseFloat(el.getAttribute('cx')) : (bb.x + bb.width / 2);
            const cy = elTag === 'circle' && el.hasAttribute('cy') ? parseFloat(el.getAttribute('cy')) : (bb.y + bb.height / 2);
            outVal = Math.round(((Math.atan2(sp.y - cy, sp.x - cx) * 180) / Math.PI + 90 + 360) % 360) % 360;
          }} else if (bb.width > 0 && bb.height > 0) {{
            const vert = bb.height > bb.width * 1.3;
            const frac = Math.max(0, Math.min(1, vert ? (1 - (sp.y - bb.y) / bb.height) : ((sp.x - bb.x) / bb.width)));
            outVal = Math.round(frac * 100);
          }}
          if (ce) {{
            if (elAct === 'hue' && Math.abs(outVal - lastCueTw) >= 15) {{ ce.play('wheel_hue_tick', {{ hueDeg: outVal }}); lastCueTw = outVal; }}
            else if (elAct !== 'hue' && Math.abs(outVal - lastCueTw) >= 5) {{ ce.play((outVal <= 0 || outVal >= 100) ? 'slider_rail_limit' : 'slider_scrub_tick', {{ valuePct: outVal }}); lastCueTw = outVal; }}
          }}
          const nowT = Date.now();
          if (!forceTx && nowT - lastTxTw < 135) return;
          lastTxTw = nowT;
          const sharedPadTw = resolveTwinSharedPad(elAct);
          if (sharedPadTw && isDeviceOrSceneKnobPadTw(sharedPadTw) && !isScenePad(sharedPadTw) && Cat && typeof Cat.applyContinuousSurfaceValue === 'function') {{
            const smTw = getTwinSharedMode();
            const cRes = Cat.applyContinuousSurfaceValue(sharedPadTw, outVal, {{
              stateStore: twinSceneEngine,
              isZh: twLang === 'zh',
              sourceSlot: elAct,
              gestureLabel: smTw === 'pinned_stencil' ? '🏷️ Stencil' : ('Z' + activeZone),
              skipCue: true
            }});
            if (cRes && cRes.handled) {{
              if (stBar) stBar.textContent = '● ' + cRes.hudText;
              if (actionHud) actionHud.show(cRes.hudText);
              fetch('/api/{DOMAIN}/twin_act?token=' + encodeURIComponent(TOK), {{
                method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{ remote: REM.id, hexId: REM.hexId, zone: activeZone, acceptGroups: sharedPadTw.acceptGroups || null, targetId: cRes.targetId, targetHint: cRes.targetHint || '', kind: cRes.kind, aspect: cRes.aspect, action: cRes.dispatchAction, value: cRes.value }})
              }}).catch(() => {{}});
              return;
            }}
          }}
          if (actionHud) actionHud.show('🎚️ ' + elAct + ' ' + outVal + (elAct === 'hue' ? '°' : '%'));
          sendAct(elAct, outVal, activeZone);
        }};
        const onMoveTw = (ev) => {{ if (draggingTw) scrubTw(ev, false); }};
        const onUpTw = (ev) => {{
          if (!draggingTw) return;
          draggingTw = false;
          lastPtrScrubMs = Date.now();
          window.removeEventListener('pointermove', onMoveTw, true);
          window.removeEventListener('pointerup', onUpTw, true);
          window.removeEventListener('pointercancel', onUpTw, true);
          scrubTw(ev, true);
        }};
        el.style.touchAction = 'none';
        el.onpointerdown = (ev) => {{
          ev.preventDefault(); ev.stopPropagation();
          draggingTw = true;
          lastPtrScrubMs = Date.now();
          window.addEventListener('pointermove', onMoveTw, true);
          window.addEventListener('pointerup', onUpTw, true);
          window.addEventListener('pointercancel', onUpTw, true);
          scrubTw(ev, true);
        }};
        el.onclick = (ev) => {{ if (Date.now() - lastPtrScrubMs < 400) return; scrubTw(ev, true); }};
        return;
      }}
      let ht = null, ct = null, held = false, clearWinBound = false;
      const clearH = () => {{
        if (ct) {{ clearTimeout(ct); ct = null; }}
        if (ht) {{ clearTimeout(ht); ht = null; }}
        if (clearWinBound) {{
          clearWinBound = false;
          window.removeEventListener('pointerup', clearH, true);
          window.removeEventListener('pointercancel', clearH, true);
        }}
      }};
      el.onpointerdown = (ev) => {{
        clearH();
        const ce = cueEng(); if (ce) ce.unlock();
        pulseFeedback(ev);
        held = false;
        if (!clearWinBound) {{
          clearWinBound = true;
          window.addEventListener('pointerup', clearH, true);
          window.addEventListener('pointercancel', clearH, true);
        }}
        ct = setTimeout(() => {{ if (overSvg && overSvg.getAttribute('data-rotary-twisting') === '1') return; if (ce) ce.play('button_hold_charge'); }}, 160);
        ht = setTimeout(() => {{
          clearH();
          if (overSvg && (overSvg.getAttribute('data-rotary-twisting') === '1' || overSvg.getAttribute('data-rotary-suppress-click') === '1')) return;
          held = true;
          const act = el.getAttribute('data-pad-key') || el.getAttribute('data-action') || el.getAttribute('data-act') || 'on';
          if (isK0sTw && (act === 'knob_center' || act === 'rotary_hold')) {{
            const hPad = resolveTwinRotaryPad('rotary_hold');
            const hPfx = getTwinSharedMode() === 'pinned_stencil' ? '🏷️ Knob Hold · ' : (hPad && hPad._scenesCommonKnob ? '🎬 Scenes Knob Hold · ' : ('Z' + activeZone + ' Knob Hold · '));
            if (isDeviceOrSceneKnobPadTw(hPad)) {{
              if (isScenePad(hPad) && triggerTwinScenePad(hPad, activeZone, hPfx)) {{ renderStage(); return; }}
              if (toggleTwinDeviceKnobPad(hPad, hPfx, activeZone)) return;
            }}
          }}
          if (ce) ce.play('button_hold_latch');
          if (vsm) {{
            const r = vsm.press(act, el.getAttribute('data-val'), activeZone, {{ hold: true, suppressCue: true }});
            if (r && !r.emitRf) stBar.textContent = '◉ Local: ' + (r.reason || r.ringMode || '0 RF');
          }} else sendAct(act + '_hold', undefined, activeZone);
          if (actionHud && !(vsm && vsm.getState && vsm.getState().tempMode)) actionHud.show('⏱️ Hold Latched · ' + act);
        }}, 600);
      }};
      el.onpointerup = clearH; el.onpointercancel = clearH; el.onpointerleave = clearH;
      el.onclick = () => {{
        if (overSvg && overSvg.getAttribute('data-rotary-suppress-click') === '1') return;
        if (held) {{ held = false; return; }}
        const ce = cueEng();
        const act = el.getAttribute('data-pad-key') || el.getAttribute('data-action') || el.getAttribute('data-act') || 'on';
        const val = el.getAttribute('data-val');
        if (isK0sTw && (act === 'knob_center' || act === 'rotary_push_1x')) {{
          const pPad = resolveTwinRotaryPad('rotary_push_1x');
          const pPfx = getTwinSharedMode() === 'pinned_stencil' ? '🏷️ Knob Push · ' : (pPad && pPad._scenesCommonKnob ? '🎬 Scenes Knob Push · ' : ('Z' + activeZone + ' Knob Push · '));
          if (isDeviceOrSceneKnobPadTw(pPad)) {{
            if (isScenePad(pPad) && triggerTwinScenePad(pPad, activeZone, pPfx)) {{ renderStage(); return; }}
            if (toggleTwinDeviceKnobPad(pPad, pPfx, activeZone)) return;
          }}
        }}
        if (/^(mode|btn_m|mode_pad|set_white|btn_w|white_pad|center_w|mode_speed_up|speed_up|btn_sup|mode_speed_down|speed_dn|btn_sdn|(?:hue|bri|cct|sat)_seg_\d+|(?:left|right)_bar(?:_\d+)?)$/i.test(act)) {{
          const shDisc = resolveTwinSharedPad(act);
          if (shDisc && isDeviceOrSceneKnobPadTw(shDisc)) {{
            const sPfx = (getTwinSharedMode() === 'pinned_stencil' ? '🏷️ ' : '') + (shDisc.label || act) + ' · ';
            if (isScenePad(shDisc) && triggerTwinScenePad(shDisc, activeZone, sPfx)) {{ renderStage(); return; }}
            if (toggleTwinDeviceKnobPad(shDisc, sPfx, activeZone)) return;
          }}
        }}
        const pCfg = getPadForKey(act);
        if (isScenePad(pCfg) && triggerTwinScenePad(pCfg, activeZone, '')) {{
          renderStage();
          return;
        }}
        const nowT = Date.now();
        const isDbl = (act === lastTapAct && (nowT - lastTapMs) < 360);
        lastTapMs = nowT; lastTapAct = act;
        if (isDbl && ce) ce.play('button_double_push');
        else if (ce && /^(brightness|kelvin|saturation|color_temp|level)$/i.test(act)) ce.play('slider_scrub_tick', {{ valuePct: val !== null ? Number(val) : 50 }});
        else if (ce && /^hue$/i.test(act)) ce.play('wheel_hue_tick', {{ hueDeg: val !== null ? Number(val) : 180 }});
        if (vsm) {{
          const r = vsm.press(act, val !== null ? Number(val) : undefined, activeZone, {{ suppressCue: isDbl }});
          if (r && !r.emitRf) stBar.textContent = '◉ Local: ' + (r.reason || r.ringMode || '0 RF');
          if (isK0sTw && (act === 'knob_center' || act === 'rotary_push_1x') && actionHud && vsm.getState && vsm.getState().tempMode) {{
            const shPad = resolveTwinRotaryPad('rotary_turn_pushed');
            if (isDeviceOrSceneKnobPadTw(shPad)) {{
              const shEm = (shPad.smartBind && shPad.smartBind.emoji) ? (shPad.smartBind.emoji + ' ') : '';
              const shNm = (shPad.smartBind && shPad.smartBind.deviceName) || shPad.label || 'Secondary';
              const shLbl = shPad._scenesCommonKnob ? twT('Scenes', '场景') : ('Z' + activeZone);
              actionHud.startCountdown(3000, twT('🎡 ' + shLbl + ' Shift Turn · ' + shEm + shNm, '🎡 ' + shLbl + ' 切档旋钮 · ' + shEm + shNm), twT('↩ Default ' + shLbl + ' Knob', '↩ 返回 ' + shLbl + ' 默认旋钮'));
            }}
          }}
        }} else sendAct(act, val !== null ? Number(val) : undefined, activeZone);
        if (actionHud && !(vsm && vsm.getState && vsm.getState().tempMode)) {{
          actionHud.show(isDbl ? ('👆👆 2× Push · ' + act) : ('👆 ' + act + (val !== null ? (' ' + val) : '')));
        }}
      }};
    }});
  }}

  function fitTwinSvgToViewport() {{
    const stageEl = document.getElementById('twinStage');
    const overSvg = overEl.querySelector('svg');
    const underSvg = underEl.querySelector('svg');
    if (!stageEl || !overSvg) return;
    let vbX = 0, vbY = 0, vbW = 0, vbH = 0;
    if (overSvg.isConnected && (typeof overSvg.getClientRects !== 'function' || overSvg.getClientRects().length > 0)) {{
      try {{
        const bb = overSvg.getBBox();
        if (bb && bb.width > 10 && bb.height > 10) {{
          const pad = 4;
          vbX = bb.x - pad; vbY = bb.y - pad;
          vbW = bb.width + pad * 2; vbH = bb.height + pad * 2;
        }}
      }} catch (_) {{}}
    }}
    if (!vbW || !vbH) {{
      const parts = String(overSvg.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
      if (parts.length === 4 && parts[2] > 0 && parts[3] > 0) {{
        vbX = parts[0]; vbY = parts[1]; vbW = parts[2]; vbH = parts[3];
      }} else {{
        vbW = 106; vbH = 146;
      }}
    }}
    const vbStr = vbX + ' ' + vbY + ' ' + vbW + ' ' + vbH;
    const stageRect = stageEl.getBoundingClientRect();
    const isSplit = document.body.classList.contains('is-3d-split');
    const isTallHandheld = vbH > 1.7 * vbW;
    const isMobPortrait = !isSplit && window.innerWidth <= 640;
    let availW = Math.max(isSplit ? 120 : 240, (stageRect.width || window.innerWidth) - 8);
    let availH = Math.max(isSplit ? 120 : 300, (stageRect.height || (window.innerHeight - 96)) - 4);
    if (isMobPortrait && isTallHandheld) {{
      availW = Math.min(availW, Math.floor(Math.min(window.innerWidth * 0.78, 230)));
      availH = Math.min(availH, Math.floor(Math.min(window.innerHeight * 0.58, 470)));
    }}
    let scale = Math.min(availW / vbW, availH / vbH);
    if (window.innerWidth >= 768 && !isSplit) scale = Math.min(scale, 520 / vbW);
    const wPx = Math.floor(vbW * scale);
    const hPx = Math.floor(vbH * scale);
    [overSvg, underSvg].forEach(s => {{
      if (!s) return;
      s.setAttribute('viewBox', vbStr);
      s.setAttribute('preserveAspectRatio', 'xMidYMid meet');
      s.removeAttribute('width');
      s.removeAttribute('height');
      s.style.setProperty('max-width', (isMobPortrait && isTallHandheld) ? 'min(78vw, 230px)' : 'none', 'important');
      s.style.setProperty('max-height', (isMobPortrait && isTallHandheld) ? 'min(58dvh, 470px)' : 'none', 'important');
      s.style.setProperty('width', wPx + 'px', 'important');
      s.style.setProperty('height', hPx + 'px', 'important');
    }});
  }}

  function renderToolbar() {{
    const hdrActs = document.getElementById('hdrActs');
    if (hdrActs) {{
      hdrActs.querySelectorAll('.tw-hdr-btn').forEach(x => x.remove());
      const b3d = document.createElement('button');
      b3d.type = 'button'; b3d.className = 'btn tw-hdr-btn' + (want3d ? ' active' : '');
      b3d.setAttribute('data-twin-3d-toggle', '1');
      b3d.textContent = twT('🏠 3D View', '🏠 3D 实景');
      b3d.onclick = () => {{ want3d = !want3d; sync3dStageLayout(); renderToolbar(); }};
      hdrActs.appendChild(b3d);
      const ceB = cueEng();
      if (ceB) {{
        const bc = document.createElement('button');
        bc.type = 'button'; bc.className = 'btn tw-hdr-btn';
        bc.setAttribute('data-cue-profile-btn', '1'); bc.setAttribute('data-cue-compact', '1');
        bc.textContent = ceB.getProfileMeta(undefined, twLang === 'zh').icon;
        bc.title = twT('Sound & Haptics', '触感音效与震动');
        bc.onclick = () => ceB.openAuditionPopover(bc, {{ isZh: () => twLang === 'zh' }});
        hdrActs.appendChild(bc);
      }}
      const bl = document.createElement('button');
      bl.type = 'button'; bl.id = 'twinLangBtn'; bl.setAttribute('data-twin-lang-btn', '1');
      bl.className = 'btn tw-hdr-btn'; bl.textContent = twLang === 'zh' ? 'EN' : '中文';
      bl.onclick = () => {{
        twLang = twLang === 'zh' ? 'en' : 'zh';
        document.documentElement.lang = twLang === 'zh' ? 'zh-CN' : 'en';
        try {{ localStorage.setItem('mlrs_ui_lang_v1', twLang === 'zh' ? 'zh-CN' : 'en'); }} catch (_) {{}}
        if (stBar) stBar.textContent = twT('Tap any button or slide to control live', '点击任意按键或滑动实时控制');
        syncMetaAndOrderCta(); renderCandidateBar(); renderToolbar(); renderRotClutchBar(); sync3dStageLayout();
      }};
      hdrActs.appendChild(bl);
      if (isSt) {{
        const bn = document.createElement('button');
        bn.type = 'button'; bn.className = 'btn tw-hdr-btn' + (night ? ' active' : '');
        bn.textContent = night ? '☀️' : '🌙'; bn.title = night ? twT('Daylight', '日光') : twT('Night Glow', '夜光');
        bn.onclick = () => {{ night = !night; renderToolbar(); renderStage(); }};
        const bp = document.createElement('button');
        bp.type = 'button'; bp.className = 'btn tw-hdr-btn' + (peel > 0 ? ' active' : '');
        bp.textContent = '◫'; bp.title = twT('X-Ray Peel', '透视');
        bp.onclick = () => {{ peel = peel > 0 ? 0 : 58; renderToolbar(); renderStage(); }};
        hdrActs.appendChild(bn); hdrActs.appendChild(bp);
      }}
    }}
    if (stBar && stBar.textContent === 'Tap any button or slide to control live' && twLang === 'zh') stBar.textContent = '点击任意按键或滑动实时控制';
    if (!isSt || peel <= 0) {{ tb.classList.remove('is-open'); tb.innerHTML = ''; return; }}
    tb.classList.add('is-open');
    tb.innerHTML = '<span style="font-size:11px;font-weight:700;color:#bae6fd">' + twT('◫ X-Ray Peel', '◫ 透视对比') + '</span>' +
      '<input type="range" id="twPeelRng" min="0" max="100" value="' + peel + '" style="flex:1;max-width:220px;accent-color:#38bdf8"/>' +
      '<span id="twPeelVal" style="font-size:11px;font-family:monospace;min-width:34px;text-align:right">' + peel + '%</span>';
    tb.querySelector('#twPeelRng').oninput = (e) => {{ peel = Number(e.target.value || 0); const pv = tb.querySelector('#twPeelVal'); if (pv) pv.textContent = peel + '%'; renderStage(); }};
  }}
  const _origRenderStage = renderStage;
  renderStage = function() {{ _origRenderStage(); renderRotClutchBar(); requestAnimationFrame(() => {{ fitTwinSvgToViewport(); setTimeout(fitTwinSvgToViewport, 60); }}); }};
  window.addEventListener('resize', () => {{ sync3dStageLayout(); fitTwinSvgToViewport(); }}, {{ passive: true }});
  window.addEventListener('orientationchange', () => {{ setTimeout(() => {{ sync3dStageLayout(); fitTwinSvgToViewport(); }}, 80); }}, {{ passive: true }});
  syncMetaAndOrderCta();
  renderCandidateBar();
  renderToolbar();
  renderRotClutchBar();
  renderStage();
}})();
</script>
</body>
</html>"""


class MilightTwinTokenView(HomeAssistantView):
    url = f"/api/{DOMAIN}/twin_token"
    name = f"api:{DOMAIN}:twin_token"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        return self.json({"token": _get_or_create_twin_token(hass)})


class MilightTwinRegisterView(HomeAssistantView):
    url = f"/api/{DOMAIN}/twin_register"
    name = f"api:{DOMAIN}:twin_register"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"ok": False, "error": "Invalid JSON"}, status_code=400)
        rem = body.get("remote") if isinstance(body, dict) and isinstance(body.get("remote"), dict) else body
        if not isinstance(rem, dict):
            return self.json({"ok": False, "error": "Missing remote payload"}, status_code=400)
        reg = _load_twin_registry(hass)
        keys = set()
        for fld in ("id", "hexId", "hex"):
            val = str(rem.get(fld) or "").strip()
            if val:
                keys.add(val)
                keys.add(val.upper())
                keys.add(re.sub(r"[^a-zA-Z0-9_-]", "_", val))
        if not keys:
            keys.add("default")
        for k in keys:
            reg[k] = rem
        _save_twin_registry(hass, reg)
        return self.json({"ok": True, "id": rem.get("id") or rem.get("hexId")})


class MilightTwinPageView(HomeAssistantView):
    url = f"/api/{DOMAIN}/twin"
    name = f"api:{DOMAIN}:twin"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not _is_private_lan_request(request):
            return web.Response(status=403, text="LAN access only")
        expected = _get_or_create_twin_token(hass)
        provided = str(request.query.get("token") or "")
        if not hmac.compare_digest(provided, expected):
            return web.Response(status=403, text="Invalid or missing twin token")
        rem_id = str(request.query.get("remote") or "")
        q_model = str(request.query.get("model") or "").strip().upper()
        q_cands_raw = str(request.query.get("candidates") or "")
        q_tryout = str(request.query.get("tryout") or "") == "1"
        spi_excl = {"B6", "C6", "C9", "C10"}
        q_cands = [c.strip().upper() for c in q_cands_raw.split(",") if c.strip() and c.strip().upper() not in spi_excl]
        rem = _lookup_twin_remote(hass, rem_id)
        if not rem:
            if q_model or q_cands or q_tryout:
                rem = {
                    "id": rem_id or (q_model or "B8"),
                    "name": rem_id or (q_model or "Virtual Panel"),
                    "baseModelId": q_model or (q_cands[0] if q_cands else "B8"),
                    "model": q_model or (q_cands[0] if q_cands else "B8"),
                    "hexId": "",
                    "num_zones": 8 if (q_model == "B8") else 4,
                    "isVirtualTryOut": q_tryout,
                    "candidateModels": q_cands,
                    "facia": {"v": 2, "enabled": True, "theme": "matte_black", "panelTitle": "VIRTUAL TRY-OUT", "isVirtualTryOut": q_tryout, "candidateModels": q_cands, "pads": {}},
                }
            else:
                return web.Response(status=404, text=f"Virtual remote '{rem_id}' not found")
        rem = dict(rem)
        if q_model:
            rem["baseModelId"] = q_model
            rem["model"] = q_model
        if q_cands:
            rem["candidateModels"] = q_cands
        if q_tryout:
            rem["isVirtualTryOut"] = True
        return web.Response(text=_render_ha_twin_html(rem, expected), content_type="text/html")


def _find_sibling_fan_speed_entity(
    hass: HomeAssistant,
    eid: str,
) -> tuple[str, str, list[str]] | None:
    """Find a sibling select.*/number.* speed entity sharing the same device_id as a fan.*."""
    try:
        from homeassistant.helpers import entity_registry as er
        ent_reg = er.async_get(hass)
        e_entry = ent_reg.async_get(eid)
        if not e_entry or not e_entry.device_id:
            return None
        dev_id = e_entry.device_id
        speed_specific_re = re.compile(r"speed|level|gear|wind|breeze|airflow", re.I)
        speed_opt_re = re.compile(r"^(?:[1-9]|1[0-2]|speed[_\s-]*\d+|level[_\s-]*\d+|gear[_\s-]*\d+|low|med(?:ium)?|high|mid|turbo|max|quiet|silent|breeze|auto|off)$", re.I)
        best: tuple[int, str, str, list[str]] | None = None
        for entry in er.async_entries_for_device(ent_reg, dev_id, include_disabled_entities=False):
            dom = entry.entity_id.split(".", 1)[0]
            if dom not in ("select", "number"):
                continue
            sib_st = hass.states.get(entry.entity_id)
            if not sib_st:
                continue
            opts: list[str] = []
            opt_score = 0
            if dom == "select":
                opts = [str(x).strip() for x in (sib_st.attributes.get("options") or []) if x is not None and str(x).strip()]
                if not (2 <= len(opts) <= 12):
                    continue
                if sum(1 for o in opts if speed_opt_re.match(o)) >= max(2, len(opts) - 1):
                    opt_score = 2
            else:
                try:
                    n_min = float(sib_st.attributes.get("min") if sib_st.attributes.get("min") is not None else 1)
                    n_max = float(sib_st.attributes.get("max") if sib_st.attributes.get("max") is not None else 6)
                    n_step = float(sib_st.attributes.get("step") if sib_st.attributes.get("step") is not None else 1)
                    if n_step <= 0 or n_max <= n_min:
                        continue
                    cur = n_min
                    while cur <= n_max + 1e-6 and len(opts) < 13:
                        opts.append(str(int(round(cur))) if abs(cur - round(cur)) < 1e-4 else f"{cur:g}")
                        cur += n_step
                    if not (2 <= len(opts) <= 12):
                        continue
                    opt_score = 1
                except (TypeError, ValueError, OverflowError):
                    continue
            fname = str(sib_st.attributes.get("friendly_name") or entry.entity_id)
            score = (2 if speed_specific_re.search(f"{entry.entity_id} {fname}") else 0) + opt_score
            if score > 0 and (not best or score > best[0] or (score == best[0] and entry.entity_id < best[1])):
                best = (score, entry.entity_id, dom, opts)
        return (best[1], best[2], best[3]) if best else None
    except Exception:
        return None


def _find_sibling_light_effect_speed_entity(hass: HomeAssistant, light_eid: str) -> str | None:
    """Locate sibling number.*_effect_speed entity sharing device_id with a light.* entity."""
    if not light_eid or "." not in light_eid:
        return None
    try:
        from homeassistant.helpers import entity_registry as er
        ent_reg = er.async_get(hass)
        l_entry = ent_reg.async_get(light_eid)
        if l_entry and l_entry.device_id:
            for entry in er.async_entries_for_device(ent_reg, l_entry.device_id):
                if entry.disabled_by or not entry.entity_id.startswith("number."):
                    continue
                if "effect_speed" in entry.entity_id.lower() or "effect_speed" in str(entry.unique_id or "").lower():
                    if hass.states.get(entry.entity_id) is not None:
                        return entry.entity_id
    except Exception:
        pass
    obj_id = light_eid.split(".", 1)[1]
    fallback = f"number.{obj_id}_effect_speed"
    return fallback if hass.states.get(fallback) is not None else None


async def _async_dispatch_ha_fan_action(
    hass: HomeAssistant,
    eid: str,
    speed_val: float | int | None = None,
    preset_mode: str | None = None,
    turn_off: bool = False,
    speed_index: int | None = None,
) -> str:
    """Capability-safe HA fan dispatch: never call fan.set_percentage when !(sf & 1)."""
    st = hass.states.get(eid)
    attrs = st.attributes if st else {}
    sf = int(attrs.get("supported_features") or 0)
    presets = [str(p) for p in (attrs.get("preset_modes") or []) if p is not None and str(p) != ""]
    pct_step = float(attrs.get("percentage_step") or 0)
    if turn_off or (speed_index is not None and int(speed_index) <= 0) or (not preset_mode and speed_index is None and speed_val is not None and float(speed_val) <= 0):
        await hass.services.async_call("fan", "turn_off", {"entity_id": eid})
        return f"fan.turn_off {eid}"
    if preset_mode and (sf & 8):
        await hass.services.async_call("fan", "set_preset_mode", {"entity_id": eid, "preset_mode": str(preset_mode)})
        return f"fan.set_preset_mode {eid}={preset_mode}"
    if sf & 1:
        if speed_index is not None and pct_step > 1:
            n = max(2, min(10, int(round(100.0 / pct_step))))
            idx = max(0, min(n, int(speed_index)))
            if idx <= 0:
                await hass.services.async_call("fan", "turn_off", {"entity_id": eid})
                return f"fan.turn_off {eid}"
            pct = 100 if idx >= n else max(1, min(100, int(round(idx * pct_step))))
        else:
            raw_pct = max(1.0, min(100.0, float(speed_val if speed_val is not None else 50)))
            pct = max(1, min(100, int(round(raw_pct / pct_step) * pct_step))) if pct_step > 1 else int(round(raw_pct))
        await hass.services.async_call("fan", "set_percentage", {"entity_id": eid, "percentage": pct})
        return f"fan.set_percentage {eid}={pct}"
    if not (sf & 1) and (speed_index is not None or (speed_val is not None and not preset_mode)):
        sib = _find_sibling_fan_speed_entity(hass, eid)
        if sib:
            sib_eid, sib_dom, sib_opts = sib
            if speed_index is not None:
                idx = max(0, min(len(sib_opts) - 1, int(speed_index) - 1))
            else:
                sv = float(speed_val if speed_val is not None else 50)
                idx = max(0, min(len(sib_opts) - 1, int(round((max(1.0, min(100.0, sv)) / 100.0) * len(sib_opts) - 0.5))))
            chosen_opt = sib_opts[idx]
            if not st or st.state != "on":
                await hass.services.async_call("fan", "turn_on", {"entity_id": eid})
            if sib_dom == "select":
                await hass.services.async_call("select", "select_option", {"entity_id": sib_eid, "option": chosen_opt})
                return f"select.select_option {sib_eid}={chosen_opt}"
            await hass.services.async_call("number", "set_value", {"entity_id": sib_eid, "value": float(chosen_opt)})
            return f"number.set_value {sib_eid}={chosen_opt}"
    if (sf & 8) and presets:
        if speed_index is not None and speed_index >= 1:
            idx = max(0, min(len(presets) - 1, int(speed_index) - 1))
        else:
            sv = float(speed_val if speed_val is not None else 50)
            idx = max(0, min(len(presets) - 1, int(round((max(1.0, min(100.0, sv)) / 100.0) * len(presets) - 0.5))))
        chosen = presets[idx]
        await hass.services.async_call("fan", "set_preset_mode", {"entity_id": eid, "preset_mode": chosen})
        return f"fan.set_preset_mode {eid}={chosen}"
    await hass.services.async_call("fan", "turn_on", {"entity_id": eid})
    return f"fan.turn_on {eid}"


class MilightTwinActView(HomeAssistantView):
    url = f"/api/{DOMAIN}/twin_act"
    name = f"api:{DOMAIN}:twin_act"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not _is_private_lan_request(request):
            return self.json({"ok": False, "error": "LAN access only"}, status_code=403)
        expected = _get_or_create_twin_token(hass)
        provided = str(request.query.get("token") or request.headers.get("X-Twin-Token") or "")
        if not hmac.compare_digest(provided, expected):
            return self.json({"ok": False, "error": "Invalid twin token"}, status_code=403)
        try:
            body = await request.json()
        except Exception:
            return self.json({"ok": False, "error": "Invalid JSON"}, status_code=400)
        rem_id = str(body.get("remote") or body.get("hexId") or "")
        rem = _lookup_twin_remote(hass, rem_id) or {}
        action = str(body.get("action") or "on").lower()
        zone = int(body.get("zone") or 1)
        val = body.get("value")
        hex_id = str(rem.get("hexId") or body.get("hexId") or "").upper()
        relay_hex = str(rem.get("relayTargetHex") or "").upper()
        eff_hex = relay_hex if relay_hex else hex_id
        # 1) Wave 37: Direct smart_scene action list dispatch (with HA entities)
        dispatched = []
        if action == "smart_scene" and isinstance(body.get("actions"), list):
            for a in body.get("actions") or []:
                if not isinstance(a, dict):
                    continue
                eid = str(a.get("entityId") or a.get("id") or "")
                if "." not in eid:
                    continue
                kind = str(a.get("kind") or "light").lower()
                try:
                    if kind == "cover":
                        c_act = str(a.get("coverAction") or "").lower()
                        c_mode = str(a.get("controlMode") or "").lower()
                        if c_act == "stop":
                            await hass.services.async_call("cover", "stop_cover", {"entity_id": eid})
                        elif c_mode == "up_stop_down":
                            await hass.services.async_call("cover", "open_cover" if (c_act == "open" or float(a.get("position") or 0) > 50) else "close_cover", {"entity_id": eid})
                        else:
                            await hass.services.async_call("cover", "set_cover_position", {"entity_id": eid, "position": max(0, min(100, int(round(float(a.get("position") or 0)))))})
                            if str(a.get("coverSubtype") or "").lower() == "venetian" and a.get("tilt") is not None:
                                t_raw = a.get("tilt")
                                t_pos = 0 if t_raw == "closed" else (100 if t_raw == "up" else (50 if t_raw == "view" else max(0, min(100, int(round(float(t_raw)))))))
                                await hass.services.async_call("cover", "set_cover_tilt_position", {"entity_id": eid, "tilt_position": t_pos})
                    elif kind == "climate":
                        if a.get("on") is False or a.get("mode") == "off":
                            await hass.services.async_call("climate", "turn_off", {"entity_id": eid})
                        else:
                            await hass.services.async_call("climate", "set_temperature", {"entity_id": eid, "temperature": float(a.get("temp") or 22)})
                    elif kind == "fan":
                        f_preset = a.get("presetMode") or a.get("preset_mode")
                        f_idx = a.get("speedIndex") if a.get("speedIndex") is not None else a.get("speed_index")
                        f_off = (a.get("on") is False) or (not f_preset and f_idx is None and not (float(a.get("speed") or 0) > 0))
                        await _async_dispatch_ha_fan_action(
                            hass, eid,
                            speed_val=a.get("speed"),
                            preset_mode=str(f_preset) if f_preset else None,
                            turn_off=f_off,
                            speed_index=int(f_idx) if f_idx is not None else None,
                        )
                    elif kind == "light":
                        st_l = hass.states.get(eid)
                        l_modes = [str(m).lower() for m in ((st_l.attributes.get("supported_color_modes") or []) if st_l else [])]
                        l_onoff_only = bool(l_modes) and all(m == "onoff" for m in l_modes)
                        eff_raw = a.get("effect")
                        eff_str = str(eff_raw).strip() if eff_raw is not None else ""
                        if a.get("on") is False:
                            await hass.services.async_call("light", "turn_off", {"entity_id": eid})
                        elif eff_str and eff_str.lower() not in ("none", "off", "exit"):
                            # WiZ-safe: NEVER mix brightness/color/Kelvin with effect in the same call
                            await hass.services.async_call("light", "turn_on", {"entity_id": eid, "effect": eff_str})
                            spd_raw = a.get("effectSpeed") if a.get("effectSpeed") is not None else a.get("effect_speed")
                            if spd_raw is not None and not isinstance(spd_raw, bool):
                                try:
                                    spd_f = float(spd_raw)
                                    if math.isfinite(spd_f):
                                        spd_eid = str(a.get("effectSpeedEntityId") or a.get("effect_speed_entity_id") or "") or _find_sibling_light_effect_speed_entity(hass, eid)
                                        spd_st = hass.states.get(spd_eid) if spd_eid else None
                                        if spd_eid and spd_st and str(spd_st.state).lower() not in ("unavailable", "unknown"):
                                            await hass.services.async_call("number", "set_value", {"entity_id": spd_eid, "value": max(10, min(200, int(round(spd_f))))})
                                except (TypeError, ValueError, OverflowError):
                                    pass
                        elif l_onoff_only:
                            await hass.services.async_call("light", "turn_on", {"entity_id": eid})
                        elif not (float(a.get("bri") or 0) > 0):
                            await hass.services.async_call("light", "turn_off", {"entity_id": eid})
                        else:
                            svc_data: dict[str, Any] = {"entity_id": eid, "brightness_pct": max(1, min(100, int(round(float(a.get("bri") or 30)))))}
                            if str(a.get("lightMode") or "").lower() == "rgb" and isinstance(a.get("rgb"), dict):
                                rg = a["rgb"]
                                if all(k in rg for k in ("r", "g", "b")):
                                    svc_data["rgb_color"] = [max(0, min(255, int(rg["r"]))), max(0, min(255, int(rg["g"]))), max(0, min(255, int(rg["b"])))]
                            elif a.get("colorTemp"):
                                svc_data["color_temp_kelvin"] = max(2000, min(6500, int(round(float(a["colorTemp"])))))
                            await hass.services.async_call("light", "turn_on", svc_data)
                    elif kind in ("gate", "lock"):
                        await hass.services.async_call("lock", "lock" if (a.get("locked") or float(a.get("position") or 0) <= 2) else "unlock", {"entity_id": eid})
                    else:
                        dom = eid.split(".")[0]
                        await hass.services.async_call(dom, "turn_off" if a.get("on") is False else "turn_on", {"entity_id": eid})
                    dispatched.append(eid)
                except Exception as err:
                    _LOGGER.debug("twin_act smart_scene dispatch error %s: %s", eid, err)
            try:
                hass.bus.async_fire("milight_remote_studio_twin_act", {"remote": rem_id, "hexId": eff_hex, "zone": zone, "action": "smart_scene", "sceneId": body.get("sceneId"), "state": body.get("state"), "ts": int(time.time() * 1000)})
            except Exception:
                pass
            return self.json({"ok": True, "dispatched": ", ".join(dispatched) or str(body.get("sceneId") or "smart_scene"), "state": body.get("state")})
        if action in ("open_cover", "stop_cover", "close_cover", "set_cover_position", "position", "position_inv", "blind", "tilt", "fan", "fan_preset", "fan_direction", "fan_oscillate", "volume", "ac", "ac_mode", "set_hvac_mode", "ac_fan_mode", "set_fan_mode", "ac_swing_mode", "set_swing_mode", "ac_preset_mode", "set_preset_mode", "media_queue_jump", "select_song", "switch_toggle", "brightness", "kelvin", "hue", "saturation", "effect", "effect_speed") and body.get("targetId"):
            target_id = str(body.get("targetId") or "")
            target_hint = str(body.get("targetHint") or "")
            try:
                f_val = float(val) if val is not None and not isinstance(val, bool) else 50.0
                if not math.isfinite(f_val):
                    f_val = 50.0
            except (TypeError, ValueError, OverflowError):
                f_val = 50.0
            out_val: float | int = max(0, min(100, int(round(f_val))))
            if action == "ac":
                out_val = round(max(16.0, min(30.0, f_val)), 1)
            elif action == "kelvin":
                out_val = max(2700, min(6500, int(round(f_val))))
            elif action == "hue":
                out_val = int(round(f_val)) % 360
            if "." in target_id:
                try:
                    if action in ("open_cover", "stop_cover", "close_cover"):
                        await hass.services.async_call("cover", action, {"entity_id": target_id})
                    elif action in ("set_cover_position", "position", "position_inv", "blind"):
                        await hass.services.async_call("cover", "set_cover_position", {"entity_id": target_id, "position": int(out_val)})
                    elif action == "tilt":
                        await hass.services.async_call("cover", "set_cover_tilt_position", {"entity_id": target_id, "tilt_position": int(out_val)})
                    elif action == "fan":
                        dispatched.append(await _async_dispatch_ha_fan_action(hass, target_id, speed_val=out_val, preset_mode=body.get("presetMode") or None, speed_index=body.get("speedIndex")))
                    elif action == "fan_preset":
                        dispatched.append(await _async_dispatch_ha_fan_action(hass, target_id, preset_mode=str(body.get("presetMode") or val or ""), turn_off=(not (body.get("presetMode") or val))))
                    elif action == "fan_direction":
                        await hass.services.async_call("fan", "set_direction", {"entity_id": target_id, "direction": str(body.get("direction") or val or "forward")})
                    elif action == "fan_oscillate":
                        await hass.services.async_call("fan", "oscillate", {"entity_id": target_id, "oscillating": bool(body.get("oscillating") if body.get("oscillating") is not None else val)})
                    elif action == "volume":
                        await hass.services.async_call("media_player", "volume_set", {"entity_id": target_id, "volume_level": round(float(out_val) / 100.0, 2)})
                    elif action == "ac":
                        await hass.services.async_call("climate", "set_temperature", {"entity_id": target_id, "temperature": float(out_val)})
                    elif action in ("ac_mode", "set_hvac_mode"):
                        await hass.services.async_call("climate", "set_hvac_mode", {"entity_id": target_id, "hvac_mode": str(body.get("hvac_mode") or val or "cool")})
                    elif action in ("ac_fan_mode", "set_fan_mode"):
                        await hass.services.async_call("climate", "set_fan_mode", {"entity_id": target_id, "fan_mode": str(body.get("fan_mode") or val or "auto")})
                    elif action in ("ac_swing_mode", "set_swing_mode"):
                        await hass.services.async_call("climate", "set_swing_mode", {"entity_id": target_id, "swing_mode": str(body.get("swing_mode") or val or "off")})
                    elif action in ("ac_preset_mode", "set_preset_mode"):
                        await hass.services.async_call("climate", "set_preset_mode", {"entity_id": target_id, "preset_mode": str(body.get("preset_mode") or val or "none")})
                    elif action in ("media_queue_jump", "select_song"):
                        coord_eid_m, sc_m = _resolve_sonos_soco(hass, target_id)
                        song_title = str(body.get("title") or val or "").strip()
                        if song_title and _is_hw_input_title(song_title):
                            await hass.services.async_call("media_player", "select_source", {"entity_id": coord_eid_m, "source": song_title})
                        elif sc_m is not None:
                            q_res = await hass.async_add_executor_job(_sonos_queue_jump_sync, sc_m, song_title, body.get("index"), str(body.get("uri") or ""))
                            if not q_res.get("ok") and song_title:
                                await hass.services.async_call("media_player", "select_source", {"entity_id": coord_eid_m, "source": song_title})
                        elif song_title:
                            await hass.services.async_call("media_player", "select_source", {"entity_id": coord_eid_m, "source": song_title})
                    elif action == "switch_toggle":
                        await hass.services.async_call("switch", "toggle", {"entity_id": target_id})
                    elif action == "brightness":
                        if int(out_val) <= 0:
                            await hass.services.async_call("light", "turn_off", {"entity_id": target_id})
                        else:
                            await hass.services.async_call("light", "turn_on", {"entity_id": target_id, "brightness_pct": int(out_val)})
                    elif action == "kelvin":
                        await hass.services.async_call("light", "turn_on", {"entity_id": target_id, "color_temp_kelvin": int(out_val)})
                    elif action == "hue":
                        await hass.services.async_call("light", "turn_on", {"entity_id": target_id, "hs_color": [int(out_val), 100]})
                    elif action == "saturation":
                        await hass.services.async_call("light", "turn_on", {"entity_id": target_id, "hs_color": [0, int(out_val)]})
                    elif action == "effect":
                        eff_s = str(body.get("effect") if body.get("effect") is not None else (val if val is not None else "")).strip()
                        if eff_s.lower() in ("", "none", "exit", "off"):
                            await hass.services.async_call("light", "turn_on", {"entity_id": target_id, "color_temp_kelvin": 3000})
                            out_val = "none"
                        else:
                            await hass.services.async_call("light", "turn_on", {"entity_id": target_id, "effect": eff_s})
                            out_val = eff_s
                    elif action == "effect_speed":
                        spd_v = max(10, min(200, int(round(f_val))))
                        spd_eid = target_id if target_id.startswith("number.") else _find_sibling_light_effect_speed_entity(hass, target_id)
                        spd_st = hass.states.get(spd_eid) if spd_eid else None
                        if spd_eid and spd_st and str(spd_st.state).lower() not in ("unavailable", "unknown"):
                            await hass.services.async_call("number", "set_value", {"entity_id": spd_eid, "value": spd_v})
                        out_val = spd_v
                    dispatched.append(f"{action} {target_id}={out_val}")
                except Exception as err:
                    _LOGGER.debug("twin_act %s error %s: %s", action, target_id, err)
            try:
                hass.bus.async_fire("milight_remote_studio_twin_act", {"remote": rem_id, "hexId": eff_hex, "zone": zone, "acceptGroups": body.get("acceptGroups"), "action": action, "targetId": target_id, "targetHint": target_hint, "value": out_val, "ts": int(time.time() * 1000)})
            except Exception:
                pass
            return self.json({"ok": True, "dispatched": ", ".join(dispatched) or f"virtual {target_id}={out_val}", "targetId": target_id, "targetHint": target_hint, "value": out_val})
        # 2) Dispatch matching HA smart rules if any
        try:
            rules = await hass.async_add_executor_job(load_smart_rules, hass)
            for ru in rules:
                if not ru.get("enabled", True):
                    continue
                ru_hx = str(ru.get("remoteHex") or "").upper()
                if ru_hx and ru_hx not in (hex_id, eff_hex):
                    continue
                ru_ag = ru.get("acceptGroups") or (ru.get("ruleSpec") or {}).get("acceptGroups")
                ru_z = ru.get("zone")
                valid_ag: list[int] = []
                if isinstance(ru_ag, list) and ru_ag:
                    try:
                        valid_ag = [int(g) for g in ru_ag]
                    except Exception:
                        valid_ag = []
                if valid_ag:
                    if zone not in valid_ag:
                        continue
                elif ru_z not in ("*", None, "") and int(ru_z) != zone:
                    continue
                ru_c = str(ru.get("control") or "").lower()
                if ru_c and ru_c not in ("*", action):
                    continue
                await execute_ha_smart_rule(hass, ru, {"action": action, "zone": zone, "value": val, "hex": eff_hex})
                dispatched.append(str(ru.get("entity_id") or ru.get("name") or "rule"))
        except Exception as err:
            _LOGGER.debug("twin_act rule dispatch error: %s", err)
        # 2) Forward to ESP32 Hub gateway (full parity payload builder)
        hub_url = _resolve_active_hub_url(hass)
        try:
            dev_id = int(eff_hex.replace("0X", ""), 16) if eff_hex.startswith("0X") else int(rem.get("device_id") or 0)
            rtype = str(rem.get("remote_type") or body.get("device_type") or body.get("remote_type") or "fut089")
            if dev_id > 0:
                payload = _build_esp32_light_payload(action, val, body.get("command") if isinstance(body.get("command"), dict) else None)
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.0)) as sess:
                    await sess.put(f"{hub_url}/gateways/{dev_id}/{rtype}/{zone}", json=payload)
                dispatched.append(f"hub:{eff_hex}/Z{zone}:{action}")
        except Exception as err:
            _LOGGER.debug("twin_act hub forward error: %s", err)
        # 3) Broadcast event so open HA 3D Home views animate live on external phone QR taps
        try:
            hass.bus.async_fire(
                "milight_remote_studio_twin_act",
                {
                    "remote": rem_id,
                    "hexId": eff_hex,
                    "zone": zone,
                    "acceptGroups": body.get("acceptGroups"),
                    "targetId": body.get("targetId"),
                    "targetHint": body.get("targetHint"),
                    "action": action,
                    "value": val,
                    "ts": int(time.time() * 1000),
                },
            )
        except Exception:
            pass
        return self.json({"ok": True, "dispatched": ", ".join(dispatched) or f"{eff_hex} Z{zone} {action}"})


def _build_esp32_light_payload(action: str, val: Any = None, explicit_cmd: dict[str, Any] | None = None) -> dict[str, Any]:
    if isinstance(explicit_cmd, dict) and explicit_cmd:
        return dict(explicit_cmd)
    act = str(action or "on").strip().lower()
    if act in ("on", "btn_on", "zone_on", "all_on"):
        return {"state": "ON"}
    if act in ("off", "btn_off", "zone_off", "all_off"):
        return {"state": "OFF"}
    if act in ("set_white", "btn_w", "white"):
        return {"state": "ON", "command": "set_white"}
    if act in ("night_mode", "btn_60s", "night"):
        return {"command": "night_mode"}
    if act in ("brightness", "level", "bri") and val is not None:
        try:
            lvl = max(0, min(100, int(round(float(val)))))
        except (TypeError, ValueError):
            lvl = 100
        return {"state": "OFF"} if lvl <= 0 else {"state": "ON", "level": lvl}
    if act in ("kelvin", "color_temp", "cct") and val is not None:
        try:
            fv = float(val)
        except (TypeError, ValueError):
            fv = 50.0
        if fv >= 1000.0:
            k = max(2700.0, min(6500.0, fv))
            mired = max(153, min(370, int(round(1000000.0 / k))))
        elif 153.0 <= fv <= 500.0:
            mired = max(153, min(370, int(round(fv))))
        else:
            pct = max(0.0, min(100.0, fv))
            mired = max(153, min(370, int(round(370.0 - (pct / 100.0) * (370.0 - 153.0)))))
        return {"state": "ON", "color_temp": mired}
    if act == "hue" and val is not None:
        try:
            hv = int(round(float(val))) % 360
        except (TypeError, ValueError):
            hv = 0
        return {"state": "ON", "hue": hv}
    if act in ("saturation", "sat") and val is not None:
        try:
            sv = max(0, min(100, int(round(float(val)))))
        except (TypeError, ValueError):
            sv = 100
        return {"state": "ON", "saturation": sv}
    if act in ("mode", "mode_speed_up", "mode_speed_down", "next_mode", "prev_mode"):
        return {"command": act}
    return {"command": act}


class MilightHubLightCmdView(HomeAssistantView):
    """Authenticated HA proxy for live 2.4 GHz RF Hub lighting commands."""

    url = f"/api/{DOMAIN}/hub_light_cmd"
    name = f"api:{DOMAIN}:hub_light_cmd"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return self.json({"ok": False, "error": "Invalid JSON"}, status_code=400)
        raw_dev = body.get("device_id")
        raw_hex = str(body.get("hex") or body.get("hex_id") or "").strip()
        dev_id = 0
        try:
            if raw_dev is not None and str(raw_dev).strip() != "":
                sdev = str(raw_dev).strip()
                dev_id = int(sdev, 16) if sdev.lower().startswith("0x") else int(sdev)
            elif raw_hex:
                dev_id = int(raw_hex.upper().replace("0X", ""), 16)
        except (TypeError, ValueError):
            dev_id = 0
        if dev_id <= 0 or dev_id > 0xFFFF:
            return self.json({"ok": False, "error": "Missing or invalid device_id (expected 1..65535)"}, status_code=400)
        dtype = str(body.get("device_type") or body.get("remote_type") or "fut089").strip().lower()
        if not re.match(r"^[a-z0-9_]+$", dtype):
            dtype = "fut089"
        try:
            raw_grp = body.get("group_id") if body.get("group_id") is not None else body.get("zone")
            grp_id = max(0, min(8, int(raw_grp if raw_grp is not None else 1)))
        except (TypeError, ValueError):
            grp_id = 1
        action = str(body.get("action") or "on").strip().lower()
        val = body.get("value")
        explicit_cmd = body.get("command") if isinstance(body.get("command"), dict) else None
        payload = _build_esp32_light_payload(action, val, explicit_cmd)
        hub_url = _resolve_active_hub_url(hass)
        if not hub_url:
            return self.json({"ok": False, "error": "No RF Hub configured"}, status_code=503)
        target_url = f"{hub_url.rstrip('/')}/gateways/{dev_id}/{dtype}/{grp_id}"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.0)) as sess:
                async with sess.put(target_url, json=payload) as resp:
                    status = int(resp.status)
                    resp_txt = await resp.text()
            return self.json({
                "ok": 200 <= status < 300,
                "device_id": dev_id,
                "device_type": dtype,
                "group_id": grp_id,
                "action": action,
                "payload": payload,
                "hub_status": status,
                "hub_body": resp_txt[:240],
            }, status_code=200 if 200 <= status < 300 else 502)
        except Exception as err:
            return self.json({"ok": False, "error": str(err), "device_id": dev_id, "device_type": dtype, "group_id": grp_id, "payload": payload}, status_code=502)


_HUB_PROXY_ALLOWED_PREFIXES = (
    "aliases",
    "settings",
    "gateways",
    "transitions",
    "about",
    "api/remotes",
    "api/backup",
    "studio/",
)


def _is_hub_proxy_path_allowed(subpath: str) -> bool:
    clean = str(subpath or "").lstrip("/")
    if not clean or ".." in clean or "\\" in clean or "\r" in clean or "\n" in clean:
        return False
    for pfx in _HUB_PROXY_ALLOWED_PREFIXES:
        if pfx.endswith("/"):
            if clean.startswith(pfx):
                return True
        elif clean == pfx or clean.startswith(pfx + "/"):
            return True
    return False


class MilightHubProxyView(HomeAssistantView):
    """Same-origin authenticated proxy to the ESP32 Mi-Boxer Hub (eliminates browser CORS errors)."""

    url = f"/api/{DOMAIN}/hub_proxy/{{subpath:.*}}"
    name = f"api:{DOMAIN}:hub_proxy"
    requires_auth = True

    async def _forward(self, request: web.Request, subpath: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not _is_hub_proxy_path_allowed(subpath):
            return self.json({"ok": False, "error": "hub_proxy_path_denied", "path": subpath}, status_code=403)
        hub_url = _resolve_active_hub_url(hass)
        clean_sub = str(subpath or "").lstrip("/")
        qs = request.query_string
        target = f"{hub_url}/{clean_sub}" + (f"?{qs}" if qs else "")
        method = request.method.upper()
        body_bytes: bytes | None = None
        headers: dict[str, str] = {"Connection": "close"}
        if method in ("POST", "PUT", "PATCH"):
            try:
                body_bytes = await request.read()
            except Exception:
                body_bytes = None
            ct = request.headers.get("Content-Type")
            headers["Content-Type"] = ct if ct else "application/json"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6.0)) as sess:
                async with sess.request(method, target, data=body_bytes, headers=headers) as resp:
                    raw = await resp.read()
                    ctype = resp.headers.get("Content-Type", "application/json")
                    if ";" in ctype:
                        ctype = ctype.split(";", 1)[0].strip()
                    return web.Response(status=resp.status, body=raw, content_type=ctype or "application/json")
        except Exception as err:
            return self.json({"ok": False, "error": f"hub_proxy_error: {err}"}, status_code=502)

    async def get(self, request: web.Request, subpath: str) -> web.Response:
        return await self._forward(request, subpath)

    async def post(self, request: web.Request, subpath: str) -> web.Response:
        return await self._forward(request, subpath)

    async def put(self, request: web.Request, subpath: str) -> web.Response:
        return await self._forward(request, subpath)

    async def delete(self, request: web.Request, subpath: str) -> web.Response:
        return await self._forward(request, subpath)


class MilightDownloadStageView(HomeAssistantView):
    url = f"/api/{DOMAIN}/download_stage"
    name = f"api:{DOMAIN}:download_stage"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        import secrets, time
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        filename = re.sub(r"[^a-zA-Z0-9._-]", "_", str(body.get("filename") or "stencil_1to1.svg"))
        content = str(body.get("content") or "")
        mime = str(body.get("mime") or "application/octet-stream")
        store = hass.data.setdefault(DOMAIN, {}).setdefault("_dl_tokens", {})
        now = time.time()
        for k in [k for k, v in store.items() if now - v["ts"] > 180]:
            store.pop(k, None)
        token = secrets.token_urlsafe(18)
        store[token] = {"filename": filename, "content": content, "mime": mime, "ts": now}
        return self.json({"url": f"/api/{DOMAIN}/dl/{token}/{filename}"})


class MilightDownloadFetchView(HomeAssistantView):
    url = f"/api/{DOMAIN}/dl/{{token}}/{{filename}}"
    name = f"api:{DOMAIN}:download_fetch"
    requires_auth = False

    async def get(self, request: web.Request, token: str, filename: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        store = hass.data.get(DOMAIN, {}).get("_dl_tokens", {})
        item = store.get(token)
        if not item:
            return web.Response(status=404, text="Download token expired")
        safe_fn = item["filename"]
        raw_bytes = item["content"].encode("utf-8")
        return web.Response(
            body=raw_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(raw_bytes)),
                "Content-Disposition": f'attachment; filename="{safe_fn}"',
                "Cache-Control": "no-store",
                "Connection": "close",
            },
        )

class MilightStudioResetView(HomeAssistantView):
    """Wave 49A: Clear Studio-only caches without touching real HA entities or RF Hub."""
    url = f"/api/{DOMAIN}/studio_reset"
    name = f"api:{DOMAIN}:studio_reset"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        if str(body.get("confirm") or "").strip().upper() != "RESET":
            return self.json({"ok": False, "error": "Confirmation RESET required"}, status_code=400)
        domain_store = hass.data.get(DOMAIN, {}) if isinstance(hass.data, dict) else {}
        if isinstance(domain_store, dict):
            domain_store.pop("_smart_runtime_mem", None)
        try:
            MilightHubDashboardView._hub_mem_cache.clear()
            MilightHubDashboardView._hub_last_full_ts = 0.0
        except Exception:
            pass
        return self.json({"ok": True, "scope": "studio_only", "real_entities_untouched": True})


class MilightMediaArtView(HomeAssistantView):
    """Wave 60: Authenticated / LAN twin-token proxy for existing media_player artwork (zero SSRF)."""

    url = f"/api/{DOMAIN}/media_art"
    name = f"api:{DOMAIN}:media_art"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        authed = request.get("hass_user") is not None
        if not authed and _is_private_lan_request(request):
            expected = _get_or_create_twin_token(hass)
            provided = str(request.query.get("token") or "")
            authed = bool(provided) and hmac.compare_digest(provided, expected)
        if not authed:
            return web.Response(status=403, text="Forbidden")

        entity_id = str(request.query.get("entity_id") or "").strip()
        if not re.match(r"^media_player\.[a-z0-9_]+$", entity_id):
            return web.Response(status=400, text="Invalid media_player entity_id")
        st = hass.states.get(entity_id)
        if st is None:
            return web.Response(status=404, text="Entity not found")

        comp = None
        ec = hass.data.get("entity_components")
        if isinstance(ec, dict):
            comp = ec.get("media_player")
        if comp is None:
            comp = hass.data.get("media_player")
        if comp is None or not hasattr(comp, "get_entity"):
            return web.Response(status=404, text="Media player component unavailable")

        async def _fetch_ent_art(eid: str):
            ent = comp.get_entity(eid)
            if ent is not None and hasattr(ent, "async_get_media_image"):
                return await ent.async_get_media_image()
            return None, None

        candidates = [entity_id]
        gm = st.attributes.get("group_members")
        if isinstance(gm, (list, tuple)) and gm:
            coord_eid = str(gm[0] or "").strip()
            if coord_eid != entity_id and re.match(r"^media_player\.[a-z0-9_]+$", coord_eid) and hass.states.get(coord_eid) is not None:
                candidates.append(coord_eid)

        for cand_eid in candidates:
            try:
                img_bytes, ctype = await _fetch_ent_art(cand_eid)
            except Exception:
                img_bytes, ctype = None, None
            if img_bytes:
                safe_ct = str(ctype or "image/jpeg").split(";", 1)[0].strip().lower()
                if not safe_ct.startswith("image/") or safe_ct == "image/svg+xml":
                    safe_ct = "image/jpeg"
                return web.Response(
                    body=img_bytes,
                    content_type=safe_ct,
                    headers={
                        "Cache-Control": "private, max-age=30",
                        "X-Content-Type-Options": "nosniff",
                        "Content-Security-Policy": "sandbox",
                    },
                )
        return web.Response(status=404, text="No artwork available")


_HW_INPUT_RE = re.compile(r"^(?:tv|line[\s-]?in|hdmi|optical|spdif|aux|audio\s*in)\b", re.I)
_NON_QUEUEABLE_URI_PREFIXES = (
    "x-sonosapi-stream:",
    "x-sonosapi-radio:",
    "x-rincon-mp3radio:",
    "hls-radio:",
    "aac://",
)


def _is_hw_input_title(title: str) -> bool:
    return bool(_HW_INPUT_RE.match(str(title or "").strip()))


def _is_non_queueable_uri(uri: str) -> bool:
    u = str(uri or "").strip().lower()
    if not u:
        return True
    return u.startswith(_NON_QUEUEABLE_URI_PREFIXES)


def _resolve_sonos_soco(hass: HomeAssistant, entity_id: str) -> tuple[str, Any | None]:
    """Return (coordinator_entity_id, soco_instance_or_None) for a Sonos media_player."""
    st = hass.states.get(entity_id)
    gm = (st.attributes.get("group_members") if st else None) or []
    coord_eid = str(gm[0]).strip() if (isinstance(gm, (list, tuple)) and gm) else entity_id
    if not re.match(r"^media_player\.[a-z0-9_]+$", coord_eid):
        coord_eid = entity_id

    uid_target = ""
    cfg_ip = ""
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        e_entry = ent_reg.async_get(coord_eid) or ent_reg.async_get(entity_id)
        if e_entry and e_entry.device_id:
            d_entry = dev_reg.async_get(e_entry.device_id)
            if d_entry:
                for dom, ident in (d_entry.identifiers or ()):
                    if dom == "sonos" and ident:
                        uid_target = str(ident)
                        break
                if d_entry.configuration_url:
                    from urllib.parse import urlparse
                    parsed = urlparse(str(d_entry.configuration_url))
                    if parsed.hostname:
                        cfg_ip = str(parsed.hostname)
    except Exception:
        pass

    # 1) Reuse live SoCo instance from HA Sonos integration runtime_data
    try:
        for entry in hass.config_entries.async_entries("sonos"):
            rd = getattr(entry, "runtime_data", None)
            disc = getattr(rd, "discovered", None) if rd is not None else None
            if isinstance(disc, dict):
                if uid_target and uid_target in disc:
                    spk = disc[uid_target]
                    sc = getattr(spk, "soco", None)
                    if sc is not None:
                        return coord_eid, sc
                for spk in disc.values():
                    sc = getattr(spk, "soco", None)
                    if sc is not None and cfg_ip and getattr(sc, "ip_address", None) == cfg_ip:
                        return coord_eid, sc
    except Exception:
        pass

    # 2) Fallback to direct private-LAN SoCo(ip)
    if cfg_ip:
        try:
            ip_obj = ipaddress.ip_address(cfg_ip)
            if ip_obj.is_private or ip_obj.is_link_local:
                import soco
                return coord_eid, soco.SoCo(cfg_ip)
        except Exception:
            pass
    return coord_eid, None


def _norm_track_title(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip()).lower()


def _sonos_get_queue_sync(sc: Any) -> dict[str, Any]:
    coord = sc
    try:
        grp = sc.group
        if grp and grp.coordinator:
            coord = grp.coordinator
    except Exception:
        coord = sc
    q_list: list[dict[str, Any]] = []
    try:
        raw_q = coord.get_queue(start=0, max_items=100)
        for i, item in enumerate(raw_q):
            uri = ""
            try:
                if getattr(item, "resources", None):
                    uri = str(item.resources[0].uri or "")
            except Exception:
                uri = ""
            q_list.append({
                "index": i,
                "title": str(getattr(item, "title", "") or f"Track {i + 1}"),
                "artist": str(getattr(item, "creator", "") or ""),
                "album": str(getattr(item, "album", "") or ""),
                "uri": uri,
            })
    except Exception as err:
        _LOGGER.debug("sonos get_queue error: %s", err)
    q_pos = 0
    try:
        cur = coord.get_current_track_info() or {}
        q_pos = int(cur.get("playlist_position") or 0)
    except Exception:
        q_pos = 0
    fav_list: list[dict[str, Any]] = []
    try:
        raw_favs = coord.music_library.get_sonos_favorites(max_items=100)
        for fav in raw_favs:
            f_title = str(getattr(fav, "title", "") or "")
            f_uri = ""
            try:
                f_uri = str(fav.get_uri() or "")
            except Exception:
                try:
                    if getattr(fav, "resources", None):
                        f_uri = str(fav.resources[0].uri or "")
                except Exception:
                    f_uri = ""
            is_inp = _is_hw_input_title(f_title)
            queueable = (not is_inp) and (not _is_non_queueable_uri(f_uri))
            fav_list.append({
                "title": f_title,
                "uri": f_uri,
                "is_input": is_inp,
                "queueable": queueable,
            })
    except Exception as err:
        _LOGGER.debug("sonos get_sonos_favorites error: %s", err)
    return {
        "queue": q_list,
        "queue_position": q_pos,
        "queue_size": len(q_list),
        "favorites": fav_list,
    }


def _sonos_queue_jump_sync(sc: Any, title: str = "", target_index: int | None = None, uri: str = "") -> dict[str, Any]:
    coord = sc
    try:
        grp = sc.group
        if grp and grp.coordinator:
            coord = grp.coordinator
    except Exception:
        coord = sc
    norm_t = _norm_track_title(title)
    norm_u = str(uri or "").strip()
    raw_q = []
    try:
        raw_q = list(coord.get_queue(start=0, max_items=100))
    except Exception:
        raw_q = []

    # Case 2: Song already in Coordinator's live queue (NEVER clear_queue!)
    if len(raw_q) > 1 or (len(raw_q) == 1 and target_index is not None and not norm_t):
        matched_idx: int | None = None
        if target_index is not None and 0 <= int(target_index) < len(raw_q):
            item_at = raw_q[int(target_index)]
            if not norm_t or _norm_track_title(getattr(item_at, "title", "")) == norm_t:
                matched_idx = int(target_index)
        if matched_idx is None and norm_u:
            for i, item in enumerate(raw_q):
                try:
                    iu = str(item.resources[0].uri or "") if getattr(item, "resources", None) else ""
                except Exception:
                    iu = ""
                if iu and iu == norm_u:
                    matched_idx = i
                    break
        if matched_idx is None and norm_t:
            for i, item in enumerate(raw_q):
                it = _norm_track_title(getattr(item, "title", ""))
                if it == norm_t or (len(norm_t) >= 4 and (norm_t in it or it in norm_t)):
                    matched_idx = i
                    break
        if matched_idx is not None:
            coord.play_from_queue(matched_idx, start=True)
            return {
                "ok": True,
                "strategy": "play_from_queue",
                "index": matched_idx,
                "queue_size": len(raw_q),
                "title": str(getattr(raw_q[matched_idx], "title", title) or title),
            }

    # Case 3: Song picked from Favorites when full list isn't queued -> enqueue all queueable Favorites in order
    try:
        raw_favs = list(coord.music_library.get_sonos_favorites(max_items=100))
    except Exception:
        raw_favs = []

    existing_titles = {_norm_track_title(getattr(x, "title", "")) for x in raw_q}
    queueable_favs: list[tuple[Any, str, str]] = []
    target_is_stream = False
    for fav in raw_favs:
        ft = str(getattr(fav, "title", "") or "")
        fu = ""
        try:
            fu = str(fav.get_uri() or "")
        except Exception:
            try:
                fu = str(fav.resources[0].uri or "") if getattr(fav, "resources", None) else ""
            except Exception:
                fu = ""
        if _is_hw_input_title(ft):
            continue
        if _is_non_queueable_uri(fu):
            if norm_t and _norm_track_title(ft) == norm_t:
                target_is_stream = True
            continue
        queueable_favs.append((fav, ft, fu))

    if target_is_stream:
        return {"ok": False, "fallback": "select_source", "reason": "non_queueable_stream"}

    if queueable_favs:
        found_idx: int | None = None
        new_q_size = len(raw_q)
        for fav, ft, fu in queueable_favs:
            nt = _norm_track_title(ft)
            if nt in existing_titles:
                continue
            try:
                pos_1based = int(coord.add_to_queue(fav))
                existing_titles.add(nt)
                new_q_size = max(new_q_size + 1, pos_1based)
                if (norm_u and fu == norm_u) or (norm_t and nt == norm_t):
                    found_idx = max(0, pos_1based - 1)
            except Exception as err:
                _LOGGER.debug("sonos add_to_queue skip %s: %s", ft, err)
        if found_idx is None and norm_t:
            try:
                refreshed = list(coord.get_queue(start=0, max_items=100))
                new_q_size = len(refreshed)
                for i, item in enumerate(refreshed):
                    if _norm_track_title(getattr(item, "title", "")) == norm_t:
                        found_idx = i
                        break
            except Exception:
                pass
        if found_idx is not None:
            coord.play_from_queue(found_idx, start=True)
            return {
                "ok": True,
                "strategy": "enqueue_favorites_and_play",
                "index": found_idx,
                "queue_size": new_q_size,
                "title": title,
            }
    return {"ok": False, "fallback": "select_source", "reason": "not_found_in_queue_or_favorites"}


class MilightMediaQueueView(HomeAssistantView):
    """Wave 60.2: Queue-preserving Sonos track inspector & jump API (never calls clear_queue)."""

    url = f"/api/{DOMAIN}/media_queue"
    name = f"api:{DOMAIN}:media_queue"
    requires_auth = False

    def _is_authorized(self, request: web.Request, hass: HomeAssistant) -> bool:
        if request.get("hass_user") is not None:
            return True
        if _is_private_lan_request(request):
            expected = _get_or_create_twin_token(hass)
            provided = str(request.query.get("token") or request.headers.get("X-Twin-Token") or "")
            return bool(provided) and hmac.compare_digest(provided, expected)
        return False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not self._is_authorized(request, hass):
            return self.json({"ok": False, "error": "Forbidden"}, status_code=403)
        entity_id = str(request.query.get("entity_id") or "").strip()
        if not re.match(r"^media_player\.[a-z0-9_]+$", entity_id):
            return self.json({"ok": False, "error": "Invalid media_player entity_id"}, status_code=400)
        st = hass.states.get(entity_id)
        if st is None:
            return self.json({"ok": False, "error": "Entity not found"}, status_code=404)
        coord_eid, sc = _resolve_sonos_soco(hass, entity_id)
        raw_sources = [str(x).strip() for x in (st.attributes.get("source_list") or []) if x]
        inputs = [s for s in raw_sources if _is_hw_input_title(s)]
        if sc is None:
            return self.json({
                "ok": True,
                "entity_id": entity_id,
                "coordinator": coord_eid,
                "queue_position": int(st.attributes.get("queue_position") or 0),
                "queue_size": int(st.attributes.get("queue_size") or 0),
                "queue": [],
                "inputs": inputs,
                "favorites": [{"title": s, "uri": "", "is_input": False, "queueable": False} for s in raw_sources if not _is_hw_input_title(s)],
                "soco_available": False,
            })
        data = await hass.async_add_executor_job(_sonos_get_queue_sync, sc)
        q_pos = data.get("queue_position") or int(st.attributes.get("queue_position") or 0)
        q_size = data.get("queue_size") or int(st.attributes.get("queue_size") or 0)
        for fav in data.get("favorites") or []:
            if fav.get("is_input") and fav.get("title") and fav["title"] not in inputs:
                inputs.append(fav["title"])
        return self.json({
            "ok": True,
            "entity_id": entity_id,
            "coordinator": coord_eid,
            "queue_position": q_pos,
            "queue_size": q_size,
            "queue": data.get("queue") or [],
            "inputs": inputs,
            "favorites": data.get("favorites") or [],
            "soco_available": True,
        })

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if not self._is_authorized(request, hass):
            return self.json({"ok": False, "error": "Forbidden"}, status_code=403)
        try:
            body = await request.json()
        except Exception:
            return self.json({"ok": False, "error": "Invalid JSON"}, status_code=400)
        entity_id = str(body.get("entity_id") or "").strip()
        if not re.match(r"^media_player\.[a-z0-9_]+$", entity_id):
            return self.json({"ok": False, "error": "Invalid media_player entity_id"}, status_code=400)
        if hass.states.get(entity_id) is None:
            return self.json({"ok": False, "error": "Entity not found"}, status_code=404)
        title = str(body.get("title") or "").strip()
        uri = str(body.get("uri") or "").strip()
        raw_idx = body.get("index")
        target_idx: int | None = None
        if raw_idx is not None and raw_idx != "":
            try:
                target_idx = int(raw_idx)
            except (TypeError, ValueError):
                target_idx = None
        coord_eid, sc = _resolve_sonos_soco(hass, entity_id)

        # Case 1: Hardware Input (TV, Line-in, HDMI, Optical) -> select_source on Coordinator
        if title and _is_hw_input_title(title):
            await hass.services.async_call("media_player", "select_source", {"entity_id": coord_eid, "source": title})
            return self.json({"ok": True, "strategy": "select_source_input", "coordinator": coord_eid, "title": title})

        if sc is not None:
            res = await hass.async_add_executor_job(_sonos_queue_jump_sync, sc, title, target_idx, uri)
            if res.get("ok"):
                res["coordinator"] = coord_eid
                return self.json(res)
            if res.get("fallback") == "select_source" and title:
                await hass.services.async_call("media_player", "select_source", {"entity_id": coord_eid, "source": title})
                return self.json({"ok": True, "strategy": "select_source_stream_fallback", "coordinator": coord_eid, "title": title})

        if title:
            await hass.services.async_call("media_player", "select_source", {"entity_id": coord_eid, "source": title})
            return self.json({"ok": True, "strategy": "select_source_fallback", "coordinator": coord_eid, "title": title})
        return self.json({"ok": False, "error": "Missing title or valid queue index"}, status_code=400)



class MilightPanelJsView(HomeAssistantView):
    url = f"/{DOMAIN}_static/panel.js"
    name = f"api:{DOMAIN}:panel_js"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        p_file = Path(__file__).parent / "frontend" / "panel.js"
        def _read_panel():
            raw = p_file.read_bytes()
            h = hashlib.sha256(raw).hexdigest()[:10]
            return raw, f"w62_{h}"
        try:
            raw, ver = await hass.async_add_executor_job(_read_panel)
        except Exception:
            return web.Response(status=404, text="panel.js not found")
        return web.Response(
            body=raw,
            headers={
                "Content-Type": "text/javascript; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-MLRS-Panel-Version": ver,
            },
        )


class MilightCalibrationView(HomeAssistantView):
    url = f"/api/{DOMAIN}/calibration"
    name = f"api:{DOMAIN}:calibration"
    requires_auth = True

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        cal_file = Path(hass.config.path(".milight_remote_calibration.json"))
        def _load():
            if cal_file.exists():
                try:
                    return json.loads(cal_file.read_text(encoding="utf-8"))
                except Exception:
                    return {}
            return {}
        data = await hass.async_add_executor_job(_load)
        return self.json(data)

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        hx = str(body.get("hex") or "").upper()
        if not hx:
            return self.json({"error": "hex required"}, status_code=400)
        cal_file = Path(hass.config.path(".milight_remote_calibration.json"))
        def _save():
            cur = {}
            if cal_file.exists():
                try:
                    cur = json.loads(cal_file.read_text(encoding="utf-8"))
                except Exception:
                    cur = {}
            if body.get("reset"):
                cur.pop(hx, None)
            else:
                cur[hx] = body.get("cal") or {}
            cal_file.write_text(json.dumps(cur, indent=2), encoding="utf-8")
            return cur
        updated = await hass.async_add_executor_job(_save)
        return self.json({"ok": True, "calibration": updated})



def _zone_binds_file(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", "milight_zone_light_bindings.json"))


def _load_zone_light_bindings(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    p = _zone_binds_file(hass)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_zone_light_bindings(hass: HomeAssistant, data: dict[str, dict[str, Any]]) -> None:
    p = _zone_binds_file(hass)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


class MilightZoneLightBindingsView(HomeAssistantView):
    url = f"/api/{DOMAIN}/zone_light_bindings"
    name = f"api:{DOMAIN}:zone_light_bindings"
    requires_auth = True

    async def get(self, request):
        hass: HomeAssistant = request.app["hass"]
        binds = hass.data.get(DOMAIN, {}).get("_zone_light_bindings")
        if binds is None:
            binds = await hass.async_add_executor_job(_load_zone_light_bindings, hass)
            hass.data.setdefault(DOMAIN, {})["_zone_light_bindings"] = binds
        return self.json({"bindings": binds})

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        hx = str(body.get("hex") or "").upper()
        zone = int(body.get("zone", 1))
        bkey = f"{hx}:{zone}"
        binds = dict(hass.data.get(DOMAIN, {}).get("_zone_light_bindings") or await hass.async_add_executor_job(_load_zone_light_bindings, hass))
        if body.get("remove") or not body.get("entity_id"):
            binds.pop(bkey, None)
        else:
            binds[bkey] = {
                "hex": hx,
                "zone": zone,
                "entity_id": str(body["entity_id"]),
                "label": str(body.get("label") or f"{hx} Z{zone} -> {body['entity_id']}"),
                "updated_at": int(time.time()),
            }
        await hass.async_add_executor_job(_save_zone_light_bindings, hass, binds)
        hass.data.setdefault(DOMAIN, {})["_zone_light_bindings"] = binds
        return self.json({"ok": True, "bindings": binds})


class MilightCreateAutomationView(HomeAssistantView):
    url = f"/api/{DOMAIN}/create_automation"
    name = f"api:{DOMAIN}:create_automation"
    requires_auth = True

    async def post(self, request):
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        hex_id = str(body.get("hex") or "0x125C").lower()
        zone = int(body.get("zone", 1))
        action = str(body.get("action") or "on")
        entity_id = str(body.get("entity_id") or "")
        service = str(body.get("service") or "homeassistant.toggle")
        label = str(body.get("label") or f"MiBoxer {hex_id.upper()} Z{zone} {action} -> {entity_id}")

        if not entity_id:
            return self.json({"error": "entity_id required"}, status_code=400)

        if action == "whole_zone_light" or body.get("whole_zone"):
            binds = _load_zone_light_bindings(hass)
            bkey = f"{hex_id.upper()}:{zone}"
            binds[bkey] = {
                "hex": hex_id.upper(),
                "zone": zone,
                "entity_id": entity_id,
                "label": label,
                "updated_at": int(time.time()),
            }
            await hass.async_add_executor_job(_save_zone_light_bindings, hass, binds)
            hass.data.setdefault(DOMAIN, {})["_zone_light_bindings"] = binds
            return self.json({"ok": True, "id": f"zone_bind_{bkey}", "alias": f"{hex_id.upper()} Zone {zone} <=> {entity_id} (80ms Coalesced Direct Sync)"})

        auto_id = f"milight_{hex_id}_{zone}_{action}_{int(time.time())}"
        rule = {
            "id": auto_id,
            "alias": label,
            "description": f"Created visually in MiBoxer Studio ({hex_id.upper()} Zone {zone} [{action}])",
            "triggers": [{"trigger": "state", "entity_id": f"event.milight_{hex_id}_zone_{zone}"}],
            "conditions": [{
                "condition": "template",
                "value_template": f"{{{{ state_attr(trigger.entity_id, 'event_type') == '{action}' or (trigger.to_state is not none and trigger.to_state.attributes.get('event_type') == '{action}') }}}}",
            }],
            "actions": [{"action": service, "target": {"entity_id": entity_id}}],
            "mode": "queued",
        }

        auto_file = Path(hass.config.path("automations.yaml"))

        def _save():
            existing = []
            if auto_file.exists():
                raw = auto_file.read_text(encoding="utf-8").strip()
                if raw:
                    loaded = yaml.safe_load(raw)
                    if isinstance(loaded, list):
                        existing = loaded
            existing.append(rule)
            auto_file.write_text(yaml.safe_dump(existing, sort_keys=False), encoding="utf-8")

        await hass.async_add_executor_job(_save)
        await hass.services.async_call("automation", "reload", {}, blocking=True)
        return self.json({"ok": True, "id": auto_id, "alias": label})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    cfg = {**entry.data, **entry.options}
    hub_url = cfg.get(CONF_HUB_URL, DEFAULT_HUB_URL)
    twin_url = cfg.get(CONF_TWIN_URL, DEFAULT_TWIN_URL)
    topic_prefix = cfg.get(CONF_TOPIC_PREFIX, DEFAULT_TOPIC_PREFIX).strip("/")
    hub_device_id = cfg.get(CONF_HUB_DEVICE_ID, DEFAULT_HUB_DEVICE_ID)

    remotes_cache: dict[str, dict[str, Any]] = {}
    http_session = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=2.2),
        connector=aiohttp.TCPConnector(limit=2, force_close=True),
        headers={"Connection": "close"},
    )

    async def refresh_remotes(_call: ServiceCall | None = None) -> None:
        try:
            remotes = await _fetch_hub_remotes(hub_url)
            for rem in remotes:
                hx = str(rem.get("hex") or rem.get("hex_id") or "").upper()
                if hx:
                    rem["hex"] = rem.get("hex") or hx
                    remotes_cache[hx] = rem
                    await _publish_remote_discovery(hass, rem, hub_device_id)
        except Exception as err:
            _LOGGER.debug("Hub HTTP sync skipped (using MQTT registry): %s", err)

    async def sync_remote_config(call: ServiceCall) -> None:
        rem_payload = dict(call.data)
        hx = str(rem_payload.get("hex") or "").upper()
        try:
            url = f"{hub_url.rstrip('/')}/api/remotes"
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.post(url, json=rem_payload) as resp:
                    resp.raise_for_status()
        except Exception:
            if hx:
                await mqtt.async_publish(hass, f"{topic_prefix}/remotes_registry/{hx}", json.dumps(rem_payload), retain=True)
        if hx:
            remotes_cache[hx] = rem_payload
            await _publish_remote_discovery(hass, rem_payload, hub_device_id)

    async def _fast_dispatch(hx: str, zone: int, action: str, val: Any) -> None:
        rem_cached = remotes_cache.get(hx.upper()) or {}
        try:
            dev_id_int = int(str(hx).strip(), 16)
        except ValueError:
            dev_id_int = int(rem_cached.get("device_id") or rem_cached.get("id") or 0)
        rem_type = str(rem_cached.get("remote_type") or rem_cached.get("type") or "fut089")
        body: dict[str, Any] = {
            "hex": hx,
            "zone": zone,
            "group_id": zone,
            "remote_type": rem_type,
            "action": action,
        }
        if dev_id_int > 0:
            body["device_id"] = dev_id_int
        if val is not None:
            body["value"] = val
        try:
            url = f"{hub_url.rstrip('/')}/api/remotes/virtual_send"
            async with http_session.post(url, json=body) as resp:
                if resp.status < 400:
                    return
        except Exception:
            pass

        rem = remotes_cache.get(hx) or {}
        prefix = str(rem.get("prefix") or f"{topic_prefix}/actions/{hx.lower()}").strip("/")
        ev_payload: dict[str, Any] = {"action": action, "gesture": "virtual", "gesture_action": action, "source": "ha_studio"}
        if val is not None:
            ev_payload["value"] = val
        await mqtt.async_publish(hass, f"{prefix}/zone/{zone}/event", json.dumps(ev_payload), retain=False)
        if action not in ("hue", "brightness", "kelvin", "color_temp", "saturation"):
            await mqtt.async_publish(hass, f"{prefix}/zone/{zone}/ha_event", json.dumps({"event_type": action}), retain=False)

    async def send_virtual_action(call: ServiceCall) -> None:
        hx = str(call.data["hex"]).upper()
        zone = int(call.data.get("zone", 1))
        action = str(call.data["action"])
        val = call.data.get("value")
        hass.async_create_task(_fast_dispatch(hx, zone, action, val))

    hass.services.async_register(DOMAIN, "refresh_registry", refresh_remotes)
    hass.services.async_register(DOMAIN, "sync_remote_config", sync_remote_config, schema=vol.Schema({vol.Required("hex"): str}, extra=vol.ALLOW_EXTRA))
    hass.services.async_register(
        DOMAIN, "send_virtual_action", send_virtual_action,
        schema=vol.Schema({vol.Required("hex"): str, vol.Optional("zone", default=1): int, vol.Required("action"): str, vol.Optional("value"): vol.Any(int, float, str)}, extra=vol.ALLOW_EXTRA),
    )

    async def _on_registry_msg(msg: mqtt.ReceiveMessage) -> None:
        if not msg.payload:
            remotes_cache.pop(msg.topic.rsplit("/", 1)[-1].upper(), None)
            return
        try:
            rem = json.loads(msg.payload)
        except Exception:
            return
        hx = str(rem.get("hex") or msg.topic.rsplit("/", 1)[-1]).upper()
        if hx:
            remotes_cache[hx] = rem
            await _publish_remote_discovery(hass, rem, hub_device_id)


    # 85ms Trailing-Edge Coalescer for Direct Whole-Zone -> HA / Matter Light Control (Zero Lag, Zero Bounce!)
    store_dom = hass.data.setdefault(DOMAIN, {})
    store_dom["_http_session"] = http_session
    store_dom["_zone_light_bindings"] = await hass.async_add_executor_job(_load_zone_light_bindings, hass)
    store_dom["_smart_rules"] = await hass.async_add_executor_job(load_smart_rules, hass)
    store_dom["_smart_runtime_mem"] = {}
    store_dom["_folded_devices"] = await hass.async_add_executor_job(load_folded_devices, hass)
    for _fd in store_dom["_folded_devices"]:
        mount_folded_entity_state(hass, _fd)
    _coalesce_pending: dict[str, dict[str, Any]] = {}
    _coalesce_handles: dict[str, Any] = {}
    _last_hue_sat: dict[str, list[float]] = {}

    def _recalibrate_rf_bri_pct(raw_pct: float, src: str) -> int:
        # Physical MiBoxer FUT089/B8 touch sliders send ~24..100%; remap cleanly to 1..100%!
        if src == "ui":
            return max(0, min(100, int(round(raw_pct))))
        if raw_pct <= 26.0:
            return 1
        if raw_pct >= 97.0:
            return 100
        return max(1, min(100, int(round(((raw_pct - 26.0) / 71.0) * 99.0 + 1.0))))

    async def _flush_zone_light(bkey: str, entity_id: str) -> None:
        patch = _coalesce_pending.pop(bkey, None)
        _coalesce_handles.pop(bkey, None)
        if not patch:
            return
        if patch.get("turn_off") and not any(k in patch for k in ("brightness_pct", "hs_color", "color_temp_kelvin")):
            await hass.services.async_call("light", "turn_off", {"entity_id": entity_id}, blocking=False)
            return
        svc_data: dict[str, Any] = {"entity_id": entity_id}
        if "brightness_pct" in patch:
            svc_data["brightness_pct"] = patch["brightness_pct"]
        if "color_temp_kelvin" in patch:
            svc_data["color_temp_kelvin"] = patch["color_temp_kelvin"]
        elif "hs_color" in patch:
            svc_data["hs_color"] = patch["hs_color"]
        await hass.services.async_call("light", "turn_on", svc_data, blocking=False)

    def _schedule_zone_light_event(ev: dict[str, Any]) -> None:
        hx = str(ev.get("hex") or "").upper()
        z = int(ev.get("zone") or 0)
        binds = hass.data.get(DOMAIN, {}).get("_zone_light_bindings") or {}
        targets: list[tuple[str, str]] = []
        if z == 0:
            # Master Zone 0 drives all bound zones on this remote!
            for bk, binfo in binds.items():
                if bk.startswith(f"{hx}:") and binfo.get("entity_id"):
                    targets.append((bk, binfo["entity_id"]))
        else:
            binfo = binds.get(f"{hx}:{z}")
            if binfo and binfo.get("entity_id"):
                targets.append((f"{hx}:{z}", binfo["entity_id"]))
        if not targets:
            return

        act = str(ev.get("base_action") or ev.get("action") or "").lower()
        val = ev.get("value")
        src = str(ev.get("source") or "rf")

        for bk, eid in targets:
            p = _coalesce_pending.setdefault(bk, {})
            hs = _last_hue_sat.setdefault(bk, [0.0, 100.0])
            is_instant = False
            if act == "off":
                p.clear()
                p["turn_off"] = True
                is_instant = True
            elif act == "on":
                p.pop("turn_off", None)
                is_instant = True
            elif act == "night_mode":
                p.pop("turn_off", None)
                p["brightness_pct"] = 5
                p["color_temp_kelvin"] = 2700
                is_instant = True
            elif act == "set_white":
                p.pop("turn_off", None)
                p.pop("hs_color", None)
                p["color_temp_kelvin"] = 4000
                is_instant = True
            elif act in ("brightness_up", "ring_bri_up"):
                p.pop("turn_off", None)
                cur_st = hass.states.get(eid)
                cur_bri_255 = cur_st.attributes.get("brightness") if cur_st else None
                cur_pct = round((float(cur_bri_255) / 255.0) * 100.0) if isinstance(cur_bri_255, (int, float)) else 50
                p["brightness_pct"] = max(1, min(100, int(p.get("brightness_pct", cur_pct)) + 15))
                is_instant = True
            elif act in ("brightness_down", "ring_bri_down"):
                p.pop("turn_off", None)
                cur_st = hass.states.get(eid)
                cur_bri_255 = cur_st.attributes.get("brightness") if cur_st else None
                cur_pct = round((float(cur_bri_255) / 255.0) * 100.0) if isinstance(cur_bri_255, (int, float)) else 50
                p["brightness_pct"] = max(1, min(100, int(p.get("brightness_pct", cur_pct)) - 15))
                is_instant = True
            elif act in ("ring_cct_plus", "temperature_down"):
                # V1 cct Mireds polarity: temperature_down = lower Mireds = Cooler / +Kelvin!
                p.pop("turn_off", None)
                p.pop("hs_color", None)
                cur_st = hass.states.get(eid)
                cur_k = cur_st.attributes.get("color_temp_kelvin") if cur_st else None
                base_k = int(cur_k) if isinstance(cur_k, (int, float)) else 4000
                p["color_temp_kelvin"] = max(2000, min(6535, int(p.get("color_temp_kelvin", base_k)) + 400))
                is_instant = True
            elif act in ("ring_cct_minus", "temperature_up"):
                # V1 cct Mireds polarity: temperature_up = higher Mireds = Warmer / -Kelvin!
                p.pop("turn_off", None)
                p.pop("hs_color", None)
                cur_st = hass.states.get(eid)
                cur_k = cur_st.attributes.get("color_temp_kelvin") if cur_st else None
                base_k = int(cur_k) if isinstance(cur_k, (int, float)) else 4000
                p["color_temp_kelvin"] = max(2000, min(6535, int(p.get("color_temp_kelvin", base_k)) - 400))
                is_instant = True
            elif act == "brightness" and val is not None:
                p.pop("turn_off", None)
                p["brightness_pct"] = _recalibrate_rf_bri_pct(float(val), src)
            elif act == "hue" and val is not None:
                p.pop("turn_off", None)
                p.pop("color_temp_kelvin", None)
                hs[0] = float(val) % 360.0
                p["hs_color"] = [round(hs[0], 1), round(hs[1], 1)]
            elif act == "saturation" and val is not None:
                p.pop("turn_off", None)
                p.pop("color_temp_kelvin", None)
                hs[1] = max(0.0, min(100.0, float(val)))
                p["hs_color"] = [round(hs[0], 1), round(hs[1], 1)]
            elif act in ("kelvin", "color_temp") and val is not None:
                p.pop("turn_off", None)
                p.pop("hs_color", None)
                fv = float(val)
                # MiBoxer Hub sends mireds (153..370) or 0..100% kelvin slider
                if 140.0 <= fv <= 500.0:
                    kelvin = int(round(1000000.0 / fv))
                elif fv <= 100.0:
                    kelvin = int(round(2700.0 + (fv / 100.0) * (6500.0 - 2700.0)))
                else:
                    kelvin = int(round(fv))
                p["color_temp_kelvin"] = max(2000, min(6535, kelvin))
            else:
                continue

            old_h = _coalesce_handles.pop(bk, None)
            if old_h is not None:
                old_h.cancel()
            delay_s = 0.01 if is_instant else 0.085
            _coalesce_handles[bk] = hass.loop.call_later(
                delay_s,
                lambda b=bk, e=eid: hass.async_create_task(_flush_zone_light(b, e)),
            )

    _last_actions_topic_ts: dict[str, float] = {}
    _discrete_lift_lock: dict[str, float] = {}

    async def _on_remote_event(msg: mqtt.ReceiveMessage) -> None:
        try:
            data = json.loads(msg.payload)
        except Exception:
            return
        gesture_action = data.get("gesture_action") or data.get("action")
        if not gesture_action or not msg.topic.endswith("/event"):
            return

        if str(gesture_action) not in ("hue", "brightness", "kelvin", "color_temp", "saturation"):
            now_l = time.monotonic()
            lkey = f"{msg.topic}:{gesture_action}"
            prev_l = _discrete_lift_lock.get(lkey, 0.0)
            _discrete_lift_lock[lkey] = now_l
            if (now_l - prev_l) >= 0.52:
                await mqtt.async_publish(hass, msg.topic[:-6] + "ha_event", json.dumps({"event_type": str(gesture_action)}), retain=False)

        # Parse prefix and zone from <prefix>/zone/<z>/event
        m = re.match(r"^(.+)/zone/(\d+)/event$", msg.topic)
        zone = int(m.group(2)) if m else int(data.get("group_id", data.get("zone", 1)))
        pfx = m.group(1).strip("/") if m else ""

        # Resolve hex ID from payload, remotes_cache prefix match, or topic slug
        hx = str(data.get("device_id_hex") or data.get("hex") or "").upper()
        if not hx and isinstance(data.get("device_id"), int):
            hx = f"0x{int(data['device_id']):04X}"
        if not hx:
            for cand_hx, rem in remotes_cache.items():
                rp = str(rem.get("prefix") or "").strip("/")
                if rp and rp == pfx:
                    hx = cand_hx
                    break
        if not hx:
            hm = re.search(r"(0x[0-9a-fA-F]{4}|[0-9a-fA-F]{4})$", pfx)
            if hm:
                raw = hm.group(1).upper()
                hx = raw if raw.startswith("0X") else f"0x{raw}"
                hx = "0x" + hx[2:].upper()

        raw_src = str(data.get("source") or "").lower()
        is_ui = raw_src in ("ui", "web", "virtual", "ha_studio", "homebridge") or str(data.get("gesture") or "") == "virtual"

        if not is_ui and hx:
            _last_actions_topic_ts[f"{hx.upper()}:{zone}"] = time.monotonic()
        _ev_data = {
            "hex": hx,
            "zone": zone,
            "action": str(gesture_action),
            "base_action": str(data.get("action") or gesture_action),
            "source": "ui" if is_ui else "rf",
            "value": _extract_analog_val(data, str(gesture_action)),
            "topic": msg.topic,
        }
        hass.bus.async_fire(f"{DOMAIN}_event", _ev_data)
        hass.bus.async_fire("milight_remote_event", _ev_data)
        _schedule_zone_light_event(_ev_data)
        _dispatch_matching_smart_rules(_ev_data, is_ui, gesture_action, data)

    _CERTIFIED_OPCODE_RULES: list[dict[str, Any]] = []
    _COMPANION_HEX_MAP: dict[str, dict[str, Any]] = {}
    try:
        _rules_path = Path(__file__).with_name("certified_opcode_rules.json")
        if _rules_path.exists():
            _rjson = json.loads(_rules_path.read_text(encoding="utf-8"))
            if isinstance(_rjson, dict):
                if isinstance(_rjson.get("opcodeRules"), list):
                    _CERTIFIED_OPCODE_RULES = _rjson["opcodeRules"]
                if isinstance(_rjson.get("companionHexMap"), dict):
                    _COMPANION_HEX_MAP = {str(k).upper(): v for k, v in _rjson["companionHexMap"].items() if isinstance(v, dict)}
    except Exception as _r_err:
        _LOGGER.warning("Could not load certified_opcode_rules.json: %s", _r_err)

    def _match_certified_opcode_rule(proto: str, data: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(data, dict):
            return None
        raw_btn = data.get("button_id")
        raw_arg = data.get("argument")
        if raw_btn is None or raw_arg is None:
            return None
        try:
            b_id = int(raw_btn)
            arg = int(raw_arg)
        except (TypeError, ValueError):
            return None
        p_low = str(proto or "").lower()
        for rule in _CERTIFIED_OPCODE_RULES:
            if not isinstance(rule, dict):
                continue
            r_proto = str(rule.get("proto") or "").lower()
            if r_proto and p_low and r_proto != p_low:
                continue
            if rule.get("button_id") == b_id and rule.get("argument") == arg:
                return rule
        # Safe built-in fallbacks (scenes 0x09/0x89, C2 timers 0x0A, FUT092/FUT088 holds 0x11)
        if b_id in (9, 137) and 0 <= arg <= 3:
            snum = arg + 1
            return {
                "model": "K0",
                "proto": p_low or "fut089",
                "button_id": b_id,
                "argument": arg,
                "action": f"scene_{snum}_hold" if b_id == 137 else f"scene_{snum}",
                "gesture": "long" if b_id == 137 else "single",
                "isNativeHold": b_id == 137,
            }
        if b_id == 10 and 0 <= arg <= 4:
            _c2_timers = ("timer_0p5h", "timer_1h", "timer_2h", "timer_4h", "timer_8h")
            return {
                "model": "C2",
                "proto": p_low or "fut089",
                "button_id": b_id,
                "argument": arg,
                "action": _c2_timers[arg],
                "gesture": "single",
                "isNativeHold": False,
            }
        if b_id == 17 and 0 <= arg <= 19:
            if arg <= 8:
                return {
                    "model": "FUT092",
                    "proto": p_low or "fut089",
                    "button_id": b_id,
                    "argument": arg,
                    "groupId": arg,
                    "action": "hold_on_white",
                    "gesture": "long",
                    "isNativeHold": True,
                }
            if arg <= 17:
                return {
                    "model": "FUT092",
                    "proto": p_low or "fut089",
                    "button_id": b_id,
                    "argument": arg,
                    "groupId": arg - 9,
                    "action": "night_mode",
                    "gesture": "long",
                    "isNativeHold": True,
                }
            if arg == 18:
                return {
                    "model": "FUT088",
                    "proto": p_low or "fut089",
                    "button_id": b_id,
                    "argument": arg,
                    "action": "delay_off_10m",
                    "aliasAction": "mode_speed_up_hold",
                    "gesture": "long",
                    "isNativeHold": True,
                }
            return {
                "model": "FUT088",
                "proto": p_low or "fut089",
                "button_id": b_id,
                "argument": arg,
                "action": "delay_off_60s",
                "aliasAction": "mode_speed_down_hold",
                "gesture": "long",
                "isNativeHold": True,
            }
        return None

    def _dispatch_matching_smart_rules(ev_data: dict[str, Any], is_ui: bool, raw_action: str = "", raw_data: dict[str, Any] | None = None) -> None:
        # Real-time Smart Home Studio rule dispatch (Physical RF = single/analog only; Web Virtual = single/double/triple/long!)
        _srules = hass.data.get(DOMAIN, {}).get("_smart_rules") or []
        if not _srules:
            return
        _rmem = hass.data.setdefault(DOMAIN, {}).setdefault("_smart_runtime_mem", {})
        _ev_hx = str(ev_data.get("hex") or "").upper()
        _ev_z = int(ev_data.get("zone") or 0)
        _ev_act = str(ev_data.get("action") or "").lower()
        _ev_base = str(ev_data.get("base_action") or _ev_act).lower()
        _rd = raw_data or {}
        _btn_id = _rd.get("button_id")
        _cert_rule = _match_certified_opcode_rule(str(_rd.get("protocol") or ev_data.get("protocol") or ""), _rd)
        _is_hw_scene_hold = bool(re.match(r"^scene_[1-4]_hold$", _ev_act)) or (_btn_id == 137) or bool(_cert_rule and _cert_rule.get("isNativeHold"))
        _ev_gest = "long" if (_ev_act.endswith("_hold") or _rd.get("gesture") in ("long", "long_hold", "hold") or _btn_id == 137 or (_cert_rule and _cert_rule.get("gesture") == "long")) else ("double" if _ev_act.endswith("_double") else ("triple" if _ev_act.endswith("_triple") else "single"))
        if not is_ui and _ev_gest != "single" and not _is_hw_scene_hold:
            return  # Physical 2.4 GHz hardware executes single-tap, analog tracks, and native K0 scene holds!
        _ev_val = ev_data.get("value")
        _ev_pct: float | None = None
        if isinstance(_ev_val, (int, float)):
            fv = float(_ev_val)
            # Normalize hue (0..360 deg -> 0..100%) and mired/kelvin color_temp -> 0..100%
            if _ev_act == "hue" or _ev_base == "hue":
                _ev_pct = max(0.0, min(100.0, ((360.0 if fv == 360.0 else (fv % 360.0)) / 360.0) * 100.0))
            elif _ev_act in ("kelvin", "color_temp") and fv > 100.0:
                if fv > 1000.0:
                    _ev_pct = max(0.0, min(100.0, (fv - 2700.0) / (6500.0 - 2700.0) * 100.0))
                else:
                    _ev_pct = max(0.0, min(100.0, (370.0 - fv) / (370.0 - 153.0) * 100.0))
            else:
                _ev_pct = max(0.0, min(100.0, fv))
        _act_aliases = {_ev_act, _ev_base}
        if _ev_act in ("kelvin", "color_temp") or _ev_base in ("kelvin", "color_temp"):
            _act_aliases.update(("kelvin", "color_temp", "knob_cct"))
        if _ev_act in ("brightness", "level") or _ev_base in ("brightness", "level"):
            _act_aliases.update(("brightness", "knob_bri"))
        if _ev_act in ("on", "off", "night_mode") or _ev_base in ("on", "off", "night_mode"):
            _act_aliases.update(("knob_toggle", "btn_power"))
        _step_dir = 0
        if _ev_act in ("ring_bri_up", "brightness_up") or _ev_base in ("ring_bri_up", "brightness_up"):
            _act_aliases.update(("ring_bri_up", "brightness_up"))
            _step_dir = 1
        elif _ev_act in ("ring_bri_down", "brightness_down") or _ev_base in ("ring_bri_down", "brightness_down"):
            _act_aliases.update(("ring_bri_down", "brightness_down"))
            _step_dir = -1
        elif _ev_act in ("ring_cct_plus", "temperature_down") or _ev_base in ("ring_cct_plus", "temperature_down"):
            _act_aliases.update(("ring_cct_plus", "temperature_down"))
            _step_dir = 1
        elif _ev_act in ("ring_cct_minus", "temperature_up") or _ev_base in ("ring_cct_minus", "temperature_up"):
            _act_aliases.update(("ring_cct_minus", "temperature_up"))
            _step_dir = -1
        _sc_m = re.match(r"^scene_([1-4])(_hold)?$", _ev_act)
        if _sc_m:
            _sn = _sc_m.group(1)
            if _sc_m.group(2):
                _act_aliases.update((f"scene_{_sn}_hold", f"scene_save_{_sn}"))
            else:
                _act_aliases.update((f"scene_{_sn}", f"scene_recall_{_sn}"))
        for _sr in _srules:
            if _sr.get("enabled") is False:
                continue
            if not is_ui and _sr.get("virtualOnly"):
                continue
            _rhx = str(_sr.get("remoteHex") or "*").upper()
            if _rhx != "*" and _rhx != _ev_hx:
                continue
            # Mode A: zoneAgnostic or compiled acceptGroups matches incoming group_id 0..8
            _rz = _sr.get("zone", "*")
            _is_za = bool(_sr.get("zoneAgnostic") or (_sr.get("ruleSpec") or {}).get("zoneAgnostic"))
            _rag = _sr.get("acceptGroups") or (_sr.get("ruleSpec") or {}).get("acceptGroups")
            _valid_rag: list[int] = []
            if not _is_za and isinstance(_rag, list) and _rag:
                try:
                    _valid_rag = [int(_g) for _g in _rag]
                except Exception:
                    _valid_rag = []
            if not _is_za and _valid_rag:
                if _ev_z not in _valid_rag:
                    continue
            elif not _is_za and _rz != "*":
                if int(_rz) != _ev_z:
                    continue
            # Mode B: skip unused silent zones above activeRoomCount
            _arc = int(_sr.get("activeRoomCount") or 0)
            if _arc >= 2 and str(_sr.get("panelMode") or "") == "room_switcher" and _ev_z > _arc:
                continue
            _rg = str(_sr.get("gesture") or "single")
            _rc = str(_sr.get("control") or "*").lower()
            if _rg != _ev_gest and not (_is_hw_scene_hold and _rc in _act_aliases and _rg in ("single", "long")):
                continue
            _is_dual_left = bool(_sr.get("dualSlider") or (_sr.get("ruleSpec") or {}).get("dualSlider"))
            # NEVER apply dual-mode kelvin<->saturation aliasing on separate-slider models (FUT092 / FUT092-B / B4 / B4-B / T4)!
            _rem_obj = remotes_cache.get(_ev_hx) or {}
            _rem_mod = str(_rem_obj.get("visual_model") or _rem_obj.get("model") or "").upper()
            if re.match(r"^(FUT092|B4|T4)(-B)?$", _rem_mod):
                _is_dual_left = False
            _dual_match = _is_dual_left and _rc in ("kelvin", "color_temp", "saturation", "sat_bar", "left_slider") and bool(_act_aliases & {"kelvin", "color_temp", "saturation"})
            _white_hold_match = _rc in ("hold_on_white", "white_mode", "set_white") and bool(_act_aliases & {"hold_on_white", "white_mode", "set_white"})
            if _rc == "*" or _rc in _act_aliases or _dual_match or _white_hold_match:
                hass.async_create_task(execute_ha_smart_rule(hass, http_session, _sr, _rmem, _ev_pct, step_dir=_step_dir))

    _recent_rf_sig: dict[str, float] = {}

    async def _on_hub_update(msg: mqtt.ReceiveMessage) -> None:
        # Handles raw physical remote packets on milight/updates/<hex>/<type>/<group> even when touch_zones are disabled!
        try:
            data = json.loads(msg.payload)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        parts = msg.topic.strip("/").split("/")
        if len(parts) < 5:
            return
        raw_hx = parts[-3].upper()
        hx = ("0x" + raw_hx[2:]) if raw_hx.startswith("0X") else f"0x{raw_hx}"
        _comp_entry = _COMPANION_HEX_MAP.get(hx.upper())
        if _comp_entry and _comp_entry.get("primaryHex"):
            hx = str(_comp_entry["primaryHex"])
        elif hx.upper() not in remotes_cache:
            # Universal MiBoxer ^ 0x0080 companion-hex resolution (C1, U3, Y3, C5, and hybrid fut089+rgbw/cct remotes)
            try:
                _hx_xor = f"0x{(int(hx.replace('0x','').replace('0X',''), 16) ^ 0x0080):04X}"
                _xor_rem = remotes_cache.get(_hx_xor.upper())
                if _xor_rem:
                    _xm = str(_xor_rem.get("visual_model") or _xor_rem.get("model") or "").upper()
                    _pkt_p = str(parts[-2]).lower() if len(parts) >= 2 else ""
                    if _xm in ("C1", "U3", "Y3", "C5") or _pkt_p in ("rgbw", "fut089", "cct"):
                        hx = _hx_xor
            except Exception:
                pass
        try:
            zone = int(parts[-1])
        except ValueError:
            zone = int(data.get("group_id", 1))

        act = None
        val: Any = None
        _pkt_proto = str(parts[-2]).lower() if len(parts) >= 2 else ""
        _cert_rule = _match_certified_opcode_rule(_pkt_proto, data)
        if _cert_rule:
            act = str(_cert_rule.get("action") or "")
            val = int(_cert_rule.get("argument", 0)) + 1 if _cert_rule.get("argument") is not None else None
        elif "hue" in data:
            act, val = "hue", data["hue"]
        elif "saturation" in data:
            act, val = "saturation", data["saturation"]
        elif "color_temp" in data or "kelvin" in data:
            act, val = "kelvin", data.get("color_temp", data.get("kelvin"))
        elif "level" in data or "brightness" in data:
            act = "brightness"
            val = data["level"] if "level" in data else round((float(data["brightness"]) / 255.0) * 100.0, 1)
        elif "command" in data:
            cmd = str(data["command"]).lower()
            sc_raw = data.get("scene_id", data.get("scene"))
            sc_id = int(sc_raw) if sc_raw is not None and str(sc_raw).isdigit() else 0
            if cmd in ("scene", "scene_recall") and 1 <= sc_id <= 4:
                act = f"scene_{sc_id}"
                val = sc_id
            elif cmd in ("save_scene", "scene_save") and 1 <= sc_id <= 4:
                act = f"scene_{sc_id}_hold"
                val = sc_id
            elif cmd in ("white_mode", "set_white"):
                act = "set_white"
            elif cmd == "night_mode":
                act = "night_mode"
            elif _pkt_proto == "cct" and cmd == "temperature_down":
                act = "ring_cct_plus"
            elif _pkt_proto == "cct" and cmd == "temperature_up":
                act = "ring_cct_minus"
            elif cmd == "brightness_up":
                act = "ring_bri_up"
            elif cmd == "brightness_down":
                act = "ring_bri_down"
            else:
                act = cmd
        elif "mode" in data:
            act, val = "mode", data["mode"]
        elif "state" in data:
            act = "on" if str(data["state"]).upper() == "ON" else "off"

        if not act:
            return
        now_m = time.monotonic()
        if now_m - _last_actions_topic_ts.get(f"{hx.upper()}:{zone}", 0.0) < 0.85:
            return
        sig = f"{hx.upper()}:{zone}:{act}:{val}"
        if now_m - _recent_rf_sig.get(sig, 0.0) < 0.18:
            return
        _recent_rf_sig[sig] = now_m

        _u_data = {
            "hex": hx,
            "zone": zone,
            "action": act,
            "base_action": act,
            "source": "rf",
            "value": val,
            "topic": msg.topic,
        }
        hass.bus.async_fire(f"{DOMAIN}_event", _u_data)
        if hx.upper() not in remotes_cache:
            rtype_guess = str(parts[-2] if len(parts) >= 2 else "fut089").lower()
            vmod_guess = "FUT089" if rtype_guess == "fut089" else ("FUT092" if rtype_guess == "rgb_cct" else rtype_guess.upper())
            remotes_cache[hx.upper()] = _norm_rem_dual({
                "hex": hx,
                "name": f"Sniffed {vmod_guess} ({hx})",
                "remote_type": rtype_guess,
                "visual_model": vmod_guess,
                "num_zones": 8 if rtype_guess == "fut089" else 4,
            })
        hass.bus.async_fire("milight_remote_event", _u_data)
        _schedule_zone_light_event(_u_data)
        _dispatch_matching_smart_rules(_u_data, False, act, data)
        if act not in ("hue", "brightness", "kelvin", "color_temp", "saturation"):
            pfx_u = str((remotes_cache.get(hx.upper()) or {}).get("prefix") or f"milight/actions/rem_{hx[2:].lower()}").strip("/")
            await mqtt.async_publish(hass, f"{pfx_u}/zone/{zone}/ha_event", json.dumps({"event_type": act}), retain=False)

    u0 = await mqtt.async_subscribe(hass, f"{topic_prefix}/remotes_registry/+", _on_registry_msg, qos=0)
    u1 = await mqtt.async_subscribe(hass, f"{topic_prefix}/+/zone/+/event", _on_remote_event, qos=0)
    u2 = await mqtt.async_subscribe(hass, "milight/actions/+/zone/+/event", _on_remote_event, qos=0)
    u3 = await mqtt.async_subscribe(hass, "milight/updates/+/+/+", _on_hub_update, qos=0)

    domain_store = hass.data.setdefault(DOMAIN, {})
    if not domain_store.get("_views_registered"):
        hass.http.register_view(MilightStudioBrandIconView())
        hass.http.register_view(MilightThumbSvgView())
        hass.http.register_view(MilightRemotesApiView())
        hass.http.register_view(MilightCreateAutomationView())
        hass.http.register_view(MilightSmartTargetsView())
        hass.http.register_view(MilightSmartRulesView())
        hass.http.register_view(MilightFoldExternalDevicesView())
        hass.http.register_view(MilightEcosystemAccountsView())
        hass.http.register_view(MilightZoneLightBindingsView())
        hass.http.register_view(MilightCalibrationView())
        hass.http.register_view(MilightStudioMetaView())
        hass.http.register_view(MilightHubDashboardView())
        hass.http.register_view(MilightStaticThumbView())
        hass.http.register_view(MilightPlumbingDoctorView())
        hass.http.register_view(MilightDownloadStageView())
        hass.http.register_view(MilightDownloadFetchView())
        hass.http.register_view(MilightTwinTokenView())
        hass.http.register_view(MilightTwinRegisterView())
        hass.http.register_view(MilightTwinPageView())
        hass.http.register_view(MilightTwinActView())
        hass.http.register_view(MilightHubLightCmdView())
        hass.http.register_view(MilightHubProxyView())
        hass.http.register_view(MilightStudioResetView())
        hass.http.register_view(MilightMediaArtView())
        hass.http.register_view(MilightMediaQueueView())
        hass.http.register_view(MilightPanelJsView())
        fe_dir = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths([
            StaticPathConfig(f"/{DOMAIN}_static/miboxer_catalog.js", str(fe_dir / "miboxer_catalog.js"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/icon.png", str(fe_dir / "icon.png"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/miboxer_logo.svg", str(fe_dir / "miboxer_logo.svg"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/brand_icon.js", str(fe_dir / "brand_icon.js"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/smart-twin", str(fe_dir / "smart-twin"), cache_headers=False),
        ])

        def _compute_panel_hash() -> str:
            p_file = fe_dir / "panel.js"
            try:
                return hashlib.sha256(p_file.read_bytes()).hexdigest()[:10]
            except Exception:
                return str(int(time.time()))

        panel_hash = await hass.async_add_executor_job(_compute_panel_hash)
        panel_module_url = f"/{DOMAIN}_static/panel.js?v=w62_{panel_hash}"
        domain_store["panel_module_url"] = panel_module_url
        await panel_custom.async_register_panel(
            hass=hass,
            webcomponent_name="milight-remote-studio-panel",
            frontend_url_path=DOMAIN,
            sidebar_title="MiBoxer Studio",
            sidebar_icon="mdi:remote",
            module_url=panel_module_url,
            embed_iframe=False,
            require_admin=False,
            config={"hub_url": hub_url, "twin_url": twin_url},
        )
        frontend.add_extra_js_url(hass, f"/{DOMAIN}_static/brand_icon.js?v=2")
        domain_store["_views_registered"] = True

    u_shb = await async_setup_smart_home_bridge_runtime(hass, http_session)
    await hass.config_entries.async_forward_entry_setups(entry, FOLDED_PLATFORMS)
    domain_store[entry.entry_id] = {"remotes": remotes_cache, "config": cfg, "unsubs": [u0, u1, u2, u3, u_shb], "session": http_session}
    await refresh_remotes()
    hass.async_create_task(_announce_ha_sh_studio_to_hub(hass, hub_url))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.config_entries.async_unload_platforms(entry, FOLDED_PLATFORMS)
    entry_data = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if entry_data:
        sess = entry_data.get('session')
        if sess:
            await sess.close()
        for unsub in entry_data.get("unsubs", []):
            try:
                unsub()
            except Exception:
                pass
    return True
