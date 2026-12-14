from .smart_home_bridge import MilightStudioBrandIconView
# Copyright (C) 2025-2026 Paul Craton (You-Automate)
# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import logging
import re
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
    rtype = str(out.get("remote_type") or out.get("type") or "fut089")
    vmod = str(out.get("visual_model") or out.get("model") or "FUT089")
    nz = int(out.get("num_zones") or out.get("zones") or 8)
    pfx = str(out.get("topic_prefix") or out.get("prefix") or f"milight/actions/rem_{hx[2:].lower()}")
    out.update({
        "id": dev_id,
        "device_id": dev_id,
        "hex": hx,
        "hex_id": hx,
        "type": rtype,
        "remote_type": rtype,
        "model": vmod,
        "visual_model": vmod,
        "zones": nz,
        "num_zones": nz,
        "prefix": pfx,
        "topic_prefix": pfx,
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
                    "remotes": remotes if isinstance(remotes, list) else [],
                    "studio_meta": studio_meta if isinstance(studio_meta, dict) else {},
                    "settings": settings if isinstance(settings, dict) else {},
                    "about": about if isinstance(about, dict) else {},
                    "last_seen": last_seen if isinstance(last_seen, dict) else {},
                    "routing": None,
                })
            if op == "sniff":
                return self.json({"about": await hget("/about"), "last_seen": await hget("/api/remotes/last_seen")})
            if op == "save_remote":
                res = await hsend("/api/remotes", "POST", body.get("remote") or {})
                return self.json(res)
            if op == "save_meta":
                res = await hsend("/api/remotes/studio_meta", "POST", body.get("meta") or {})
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

class MilightHubDashboardView(HomeAssistantView):
    url = f"/api/{DOMAIN}/hub_dashboard"
    name = f"api:{DOMAIN}:hub_dashboard"
    requires_auth = True

    def _resolve_hub_url(self, hass: HomeAssistant) -> str:
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if not k.startswith("_") and isinstance(v, dict) and "config" in v), None)
        return str((active or {}).get("config", {}).get(CONF_HUB_URL) or DEFAULT_HUB_URL).rstrip("/")

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hub_url = self._resolve_hub_url(hass)
        timeout = aiohttp.ClientTimeout(total=4.0)
        out: dict[str, Any] = {"hub_url": hub_url, "gateways": [], "about": {}, "studio_meta": {}, "settings": {}, "hub_remotes": []}
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for key, path in (
                ("gateways", "/gateways"),
                ("about", "/about"),
                ("studio_meta", "/api/remotes/studio_meta"),
                ("settings", "/settings"),
                ("hub_remotes", "/api/remotes"),
            ):
                try:
                    async with session.get(f"{hub_url}{path}") as resp:
                        if resp.status < 400:
                            out[key] = await resp.json(content_type=None)
                except Exception as err:
                    out[f"{key}_error"] = str(err)
        return self.json(out)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hub_url = self._resolve_hub_url(hass)
        body = await request.json()
        op = str(body.get("op") or "light_cmd")
        timeout = aiohttp.ClientTimeout(total=4.0)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            if op == "light_cmd":
                dev_id = body.get("device_id")
                rtype = str(body.get("device_type") or body.get("remote_type") or "fut089")
                grp_id = int(body.get("group_id", 1))
                cmd = body.get("command") or {}
                url = f"{hub_url}/gateways/{dev_id}/{rtype}/{grp_id}"
                try:
                    async with session.put(url, json=cmd) as resp:
                        txt = await resp.text()
                        try:
                            res = json.loads(txt)
                        except Exception:
                            res = {"ok": resp.status < 400, "raw": txt}
                        return self.json({"ok": resp.status < 400, "result": res})
                except Exception as err:
                    return self.json({"ok": False, "error": str(err)}, status_code=502)

            if op == "group_cmd":
                targets = body.get("targets") or []
                cmd = body.get("command") or {}
                results = []
                for t in targets:
                    dev_id = t.get("device_id")
                    rtype = str(t.get("device_type") or "fut089")
                    grp_id = int(t.get("group_id", 1))
                    try:
                        async with session.put(f"{hub_url}/gateways/{dev_id}/{rtype}/{grp_id}", json=cmd) as resp:
                            results.append({"key": f"{rtype}:{dev_id}:{grp_id}", "ok": resp.status < 400})
                    except Exception as err:
                        results.append({"key": f"{rtype}:{dev_id}:{grp_id}", "ok": False, "error": str(err)})
                return self.json({"ok": True, "results": results})

        return self.json({"ok": False, "error": f"Unsupported op: {op}"}, status_code=400)


class MilightStudioMetaView(HomeAssistantView):
    url = f"/api/{DOMAIN}/studio_meta"
    name = f"api:{DOMAIN}:studio_meta"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if isinstance(v, dict) and "config" in v), None)
        hub_url = str((active or {}).get("config", {}).get("hub_url") or DEFAULT_HUB_URL).rstrip("/")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(f"{hub_url}/api/remotes/studio_meta") as resp:
                    meta = await resp.json(content_type=None)
                async with session.get(f"{hub_url}/api/remotes/custom_models") as cresp:
                    cmodels = await cresp.json(content_type=None)
            return self.json({"studio_meta": meta, "custom_models": cmodels, "hub_url": hub_url})
        except Exception as err:
            return self.json({"error": str(err), "hub_url": hub_url}, status_code=502)

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        domain_store = hass.data.get(DOMAIN, {})
        active = next((v for k, v in domain_store.items() if isinstance(v, dict) and "config" in v), None)
        hub_url = str((active or {}).get("config", {}).get("hub_url") or DEFAULT_HUB_URL).rstrip("/")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.post(f"{hub_url}/api/remotes/studio_meta", json=body) as resp:
                    res = await resp.json(content_type=None)
                if active and "remotes" in active:
                    live = await _fetch_or_heal_hub_remotes(hass, hub_url)
                    for rem in live:
                        hx = str(rem.get("hex_id") or rem.get("hex") or "").upper()
                        if hx:
                            rem["hex"] = rem.get("hex") or rem.get("hex_id") or hx
                            active["remotes"][hx] = {**active["remotes"].get(hx, {}), **rem}
            return self.json(res if isinstance(res, dict) else {"success": True})
        except Exception as err:
            return self.json({"error": str(err)}, status_code=502)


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
        # Real-time Smart Home Studio rule dispatch (Physical RF = single/analog only; Web Virtual = single/double/triple/long!)
        _srules = hass.data.get(DOMAIN, {}).get("_smart_rules") or []
        if _srules:
            _rmem = hass.data.setdefault(DOMAIN, {}).setdefault("_smart_runtime_mem", {})
            _ev_hx = str(_ev_data.get("hex") or "").upper()
            _ev_z = int(_ev_data.get("zone") or 0)
            _ev_act = str(_ev_data.get("action") or "").lower()
            _ev_base = str(_ev_data.get("base_action") or _ev_act).lower()
            _ev_gest = "long" if (_ev_act.endswith("_hold") or data.get("gesture") in ("long", "long_hold", "hold")) else ("double" if _ev_act.endswith("_double") else ("triple" if _ev_act.endswith("_triple") else "single"))
            if not is_ui and _ev_gest != "single":
                pass  # Physical 2.4 GHz hardware executes single-tap & analog tracks only!
            else:
                _ev_val = _ev_data.get("value")
                _ev_pct = float(_ev_val) if isinstance(_ev_val, (int, float)) else None
                for _sr in _srules:
                    if _sr.get("enabled") is False:
                        continue
                    if not is_ui and _sr.get("virtualOnly"):
                        continue
                    _rhx = str(_sr.get("remoteHex") or "*").upper()
                    if _rhx != "*" and _rhx != _ev_hx:
                        continue
                    _rz = _sr.get("zone", "*")
                    if _rz != "*" and int(_rz) != _ev_z:
                        continue
                    _rg = str(_sr.get("gesture") or "single")
                    if _rg != _ev_gest:
                        continue
                    _rc = str(_sr.get("control") or "*").lower()
                    if _rc in ("*", _ev_act, _ev_base):
                        hass.async_create_task(execute_ha_smart_rule(hass, http_session, _sr, _rmem, _ev_pct))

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
        try:
            zone = int(parts[-1])
        except ValueError:
            zone = int(data.get("group_id", 1))

        act = None
        val: Any = None
        if "hue" in data:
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
            act = "set_white" if cmd in ("white_mode", "set_white") else ("night_mode" if cmd == "night_mode" else cmd)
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
        hass.http.register_view(MilightPlumbingDoctorView())
        hass.http.register_view(MilightDownloadStageView())
        hass.http.register_view(MilightDownloadFetchView())
        fe_dir = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths([
            StaticPathConfig(f"/{DOMAIN}_static/panel.js", str(fe_dir / "panel.js"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/icon.png", str(fe_dir / "icon.png"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/miboxer_logo.svg", str(fe_dir / "miboxer_logo.svg"), cache_headers=False),
            StaticPathConfig(f"/{DOMAIN}_static/brand_icon.js", str(fe_dir / "brand_icon.js"), cache_headers=False),
        ])
        ver = 1795268156
        await panel_custom.async_register_panel(
            hass=hass,
            webcomponent_name="milight-remote-studio-panel",
            frontend_url_path=DOMAIN,
            sidebar_title="MiBoxer Studio",
            sidebar_icon="mdi:remote",
            module_url=f"/{DOMAIN}_static/panel.js?v=0.2.7.{int(time.time())}",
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
