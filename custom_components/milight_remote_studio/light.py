"""LIGHT platform: Folded ASH/GSH lights + Synchronized & Custom Composed Hybrid/Nested Groups."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import aiohttp
from homeassistant.components import mqtt
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import color as color_util

from .const import CONF_HUB_URL, DEFAULT_HUB_URL, DOMAIN
from .folded_entities import async_setup_folded_platform

_LOGGER = logging.getLogger(__name__)

OUTDOOR_ZONE_RE = re.compile(r"fence|garden|outdoor|patio|yard|deck|garage|balcony|gate|pool", re.I)
SIGNAL_CUSTOM_GROUPS_UPDATED = f"{DOMAIN}_custom_groups_updated"


def _flatten_custom_group_keys(
    grp: dict[str, Any],
    all_groups: list[dict[str, Any]],
    visited: set[str] | None = None,
) -> list[str]:
    """Cycle-safe DAG flattener resolving nested `group:<id>` references into unique leaf keys."""
    seen = set(visited) if visited else set()
    gid = str(grp.get("id") or grp.get("name") or "").strip().lower()
    if gid:
        if gid in seen:
            return []
        seen.add(gid)

    out: list[str] = []
    added: set[str] = set()
    for raw_mk in (grp.get("member_keys") or []):
        s = str(raw_mk or "").strip()
        if not s:
            continue
        if s.lower().startswith("group:"):
            ref = s[6:].strip().lower()
            child = next(
                (
                    g for g in all_groups
                    if isinstance(g, dict)
                    and (str(g.get("id") or "").strip().lower() == ref or str(g.get("name") or "").strip().lower() == ref)
                ),
                None,
            )
            if child:
                for ck in _flatten_custom_group_keys(child, all_groups, seen):
                    if ck not in added:
                        added.add(ck)
                        out.append(ck)
        elif s not in added:
            added.add(s)
            out.append(s)
    return out


class MiLightSynchronizedGroupLight(LightEntity):
    """Paced, single-flight Hybrid + 2.4 GHz MiBoxer group entity supporting Nested Sub-Groups & External HA Lights."""

    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    _attr_min_color_temp_kelvin = 2700
    _attr_max_color_temp_kelvin = 6535

    def __init__(
        self,
        hass: HomeAssistant,
        hub_url: str,
        name: str,
        unique_id: str,
        entity_slug: str,
        zones: list[dict[str, Any]],
        external_entities: list[str] | None = None,
        use_group0_broadcast: bool = False,
        group_meta: dict[str, Any] | None = None,
    ) -> None:
        self.hass = hass
        self._hub_url = hub_url.rstrip("/")
        self._attr_name = name
        self._attr_unique_id = unique_id
        self.entity_id = f"light.{entity_slug}"
        self._zones = list(zones or [])
        self._external_entities = [e for e in (external_entities or []) if e != self.entity_id]
        self._use_group0 = use_group0_broadcast
        self._group_meta = dict(group_meta or {})
        self._cmd_lock = asyncio.Lock()
        self._ignore_echo_until = 0.0

        rf_all_on = (not self._zones) or all(z.get("init_on", False) for z in self._zones)
        ext_all_on = True
        for eid in self._external_entities:
            st = hass.states.get(eid)
            if st and st.state != "on":
                ext_all_on = False
        self._attr_is_on = bool(self._zones or self._external_entities) and rf_all_on and ext_all_on
        self._attr_brightness = 255
        self._attr_color_mode = ColorMode.COLOR_TEMP
        self._attr_color_temp_kelvin = 3000
        self._attr_hs_color = (0.0, 0.0)
        self._unsub_track = None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rf_names = [z.get("alias") for z in self._zones if z.get("alias")]
        return {
            "group_kind": "smart_mixed" if self._external_entities else "miboxer_24g_rf",
            "miboxer_rf_zones": rf_names,
            "external_ha_entities": list(self._external_entities),
            "total_lights": len(self._zones) + len(self._external_entities),
            "master_group0_broadcast": self._use_group0,
            "studio_group_id": self._group_meta.get("id"),
        }

    def update_group_definition(
        self,
        name: str,
        zones: list[dict[str, Any]],
        external_entities: list[str],
        use_group0_broadcast: bool,
        group_meta: dict[str, Any] | None = None,
    ) -> None:
        """Hot-update an existing composed group entity in place when edited in Studio."""
        self._attr_name = name
        self._zones = list(zones or [])
        self._external_entities = [e for e in (external_entities or []) if e != self.entity_id]
        self._use_group0 = use_group0_broadcast
        if group_meta is not None:
            self._group_meta = dict(group_meta)
        self._rebind_state_tracker()
        self._sync_from_member_states()
        if self.hass:
            self.async_write_ha_state()

    def _rebind_state_tracker(self) -> None:
        if self._unsub_track:
            self._unsub_track()
            self._unsub_track = None
        member_eids = [z["ha_entity"] for z in self._zones if z.get("ha_entity")]
        for eid in self._external_entities:
            if eid not in member_eids and eid != self.entity_id:
                member_eids.append(eid)
        if member_eids:
            self._unsub_track = async_track_state_change_event(
                self.hass, member_eids, self._on_member_state_change
            )

    async def async_added_to_hass(self) -> None:
        try:
            ent_reg = er.async_get(self.hass)
            area_reg = ar.async_get(self.hass)
            reg_entry = ent_reg.async_get(self.entity_id)
            if reg_entry and not reg_entry.area_id:
                lr_area = next(
                    (a for a in area_reg.async_list_areas() if a.name.strip().lower() == "living room" or a.id == "living_room"),
                    None,
                )
                if lr_area:
                    ent_reg.async_update_entity(self.entity_id, area_id=lr_area.id)
        except Exception as err:
            _LOGGER.debug("Area auto-assign skipped for %s: %s", self.entity_id, err)

        self._rebind_state_tracker()
        self._sync_from_member_states()

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_track:
            self._unsub_track()
            self._unsub_track = None

    @callback
    def _on_member_state_change(self, _event: Any) -> None:
        if time.monotonic() < self._ignore_echo_until:
            return
        self._sync_from_member_states()
        self.async_write_ha_state()

    @callback
    def _sync_from_member_states(self) -> None:
        tracked_ids = [z["ha_entity"] for z in self._zones if z.get("ha_entity")] + list(self._external_entities)
        states = [self.hass.states.get(eid) for eid in tracked_ids if eid and eid != self.entity_id]
        valid = [s for s in states if s and s.state not in ("unavailable", "unknown")]
        if not valid:
            return
        on_list = [s for s in valid if s.state == "on"]
        # Strict ALL-members-ON rule so voice/UI can always turn ON remaining off members
        self._attr_is_on = len(valid) > 0 and len(on_list) == len(valid)
        if on_list:
            bris = [int(s.attributes.get("brightness") or 255) for s in on_list]
            self._attr_brightness = max(1, min(255, round(sum(bris) / len(bris))))
            lead = on_list[0]
            cm = lead.attributes.get("color_mode")
            if cm in (ColorMode.HS, ColorMode.RGB, ColorMode.XY) and lead.attributes.get("hs_color"):
                self._attr_color_mode = ColorMode.HS
                self._attr_hs_color = tuple(lead.attributes["hs_color"])
            else:
                self._attr_color_mode = ColorMode.COLOR_TEMP
                k = lead.attributes.get("color_temp_kelvin")
                if isinstance(k, (int, float)) and k > 0:
                    self._attr_color_temp_kelvin = max(2700, min(6535, int(k)))

    async def _send_rf(
        self,
        session: aiohttp.ClientSession,
        hx: str,
        rtype: str,
        gid: int,
        payload: dict[str, Any],
        use_mqtt: bool,
        normalized: bool = False,
    ) -> None:
        if use_mqtt and not normalized:
            try:
                await mqtt.async_publish(
                    self.hass,
                    f"milight/commands/{hx}/{rtype}/{gid}",
                    json.dumps(payload),
                    qos=0,
                    retain=False,
                )
                return
            except Exception:
                pass
        qs = "?fmt=normalized" if normalized else ""
        url = f"{self._hub_url}/gateways/{hx}/{rtype}/{gid}{qs}"
        try:
            async with session.put(url, json=payload) as resp:
                await resp.read()
        except Exception as err:
            _LOGGER.warning("MiLight group PUT failed on %s/%s/%s: %s", hx, rtype, gid, err)

    async def _dispatch_external_turn_on(
        self,
        level_pct: int,
        is_ct_write: bool,
        kelvin_val: int,
        is_hs_write: bool,
        hs_tuple: tuple[float, float],
    ) -> None:
        if not self._external_entities:
            return

        async def _one(eid: str) -> None:
            st = self.hass.states.get(eid)
            sup = {str(m).lower() for m in ((st.attributes.get("supported_color_modes") if st else None) or [])}
            sup_color = bool(sup & {"hs", "rgb", "rgbw", "rgbww", "xy"})
            sup_cct = "color_temp" in sup
            sup_bri = bool(sup - {"onoff"}) or (not sup)
            data: dict[str, Any] = {"entity_id": eid}
            if sup_bri:
                data["brightness_pct"] = level_pct
            if is_ct_write:
                if sup_cct:
                    data["color_temp_kelvin"] = kelvin_val
                elif sup_color:
                    data["hs_color"] = [30.0, 12.0] if kelvin_val < 3500 else [210.0, 8.0]
            elif is_hs_write and sup_color:
                data["hs_color"] = [hs_tuple[0], hs_tuple[1]]
            try:
                await self.hass.services.async_call("light", "turn_on", data, blocking=True)
            except Exception as err:
                _LOGGER.warning("Hybrid group turn_on failed for %s: %s", eid, err)

        await asyncio.gather(*(_one(e) for e in self._external_entities))

    async def _dispatch_external_turn_off(self) -> None:
        if not self._external_entities:
            return
        try:
            await self.hass.services.async_call(
                "light", "turn_off", {"entity_id": list(self._external_entities)}, blocking=True
            )
        except Exception as err:
            _LOGGER.warning("Hybrid group turn_off failed: %s", err)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._ignore_echo_until = time.monotonic() + 4.8
        self._attr_is_on = True

        bri_255 = kwargs.get(ATTR_BRIGHTNESS)
        has_bri_kw = bri_255 is not None
        if has_bri_kw:
            self._attr_brightness = max(1, min(255, int(bri_255)))
        level_pct = max(1, min(100, round((self._attr_brightness or 255) * 100 / 255)))

        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        hs = kwargs.get(ATTR_HS_COLOR)

        is_ct_write = False
        is_hs_write = False
        mired_target = 250

        if kelvin is not None:
            k_clamped = max(2700, min(6535, int(kelvin)))
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_color_temp_kelvin = k_clamped
            self._attr_hs_color = (0.0, 0.0)
            mired_target = max(153, min(370, round(1000000 / k_clamped)))
            is_ct_write = True
        elif hs is not None:
            h_val, s_val = float(hs[0]), float(hs[1])
            if s_val <= 6.0:
                self._attr_color_mode = ColorMode.COLOR_TEMP
                self._attr_color_temp_kelvin = 4000
                self._attr_hs_color = (0.0, 0.0)
                mired_target = 250
                is_ct_write = True
            else:
                self._attr_color_mode = ColorMode.HS
                self._attr_hs_color = (h_val, s_val)
                is_hs_write = True

        self.async_write_ha_state()

        ext_fut = asyncio.create_task(
            self._dispatch_external_turn_on(
                level_pct,
                is_ct_write,
                self._attr_color_temp_kelvin or 3000,
                is_hs_write,
                self._attr_hs_color or (0.0, 0.0),
            )
        ) if self._external_entities else None

        if self._zones:
            use_mqtt = "mqtt" in self.hass.config.components
            step_gap = 0.080 if use_mqtt else 0.095
            async with self._cmd_lock:
                self._ignore_echo_until = time.monotonic() + 4.8
                timeout = aiohttp.ClientTimeout(total=6)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    if self._use_group0:
                        lead_z = self._zones[0]
                        if is_ct_write:
                            await self._send_rf(session, lead_z["hex"], lead_z["remote_type"], 0, {"state": "ON", "command": "set_white"}, use_mqtt)
                            await asyncio.sleep(0.16)
                            ct0: dict[str, Any] = {"color_temp": mired_target}
                            if has_bri_kw:
                                ct0["level"] = level_pct
                            await self._send_rf(session, lead_z["hex"], lead_z["remote_type"], 0, ct0, use_mqtt)
                            await asyncio.sleep(0.04)
                        elif is_hs_write:
                            hs0: dict[str, Any] = {
                                "state": "ON",
                                "hue": int(round(self._attr_hs_color[0])) % 360,
                                "saturation": max(0, min(100, int(round(self._attr_hs_color[1])))),
                            }
                            if has_bri_kw:
                                hs0["level"] = level_pct
                            await self._send_rf(session, lead_z["hex"], lead_z["remote_type"], 0, hs0, use_mqtt)
                            await asyncio.sleep(0.04)
                        else:
                            on0: dict[str, Any] = {"state": "ON"}
                            if has_bri_kw:
                                on0["level"] = level_pct
                            await self._send_rf(session, lead_z["hex"], lead_z["remote_type"], 0, on0, use_mqtt)
                            await asyncio.sleep(0.04)

                    if is_ct_write:
                        rgb_zones = []
                        for z in self._zones:
                            st_obj = self.hass.states.get(z.get("ha_entity", ""))
                            was_rgb = (not st_obj) or (st_obj.attributes.get("color_mode") != ColorMode.COLOR_TEMP)
                            if was_rgb and not self._use_group0:
                                rgb_zones.append(z)
                        for idx, z in enumerate(rgb_zones):
                            st_obj = self.hass.states.get(z.get("ha_entity", ""))
                            was_on = bool(st_obj and st_obj.state == "on")
                            w_cmd: dict[str, Any] = {"command": "set_white"}
                            if not was_on:
                                w_cmd["state"] = "ON"
                            await self._send_rf(session, z["hex"], z["remote_type"], z["group_id"], w_cmd, use_mqtt)
                            if idx < len(rgb_zones) - 1:
                                await asyncio.sleep(step_gap)
                        if rgb_zones:
                            await asyncio.sleep(0.14)

                    for idx, z in enumerate(self._zones):
                        hx, rtype, gid = z["hex"], z["remote_type"], z["group_id"]
                        st_obj = self.hass.states.get(z.get("ha_entity", ""))
                        was_on = bool(st_obj and st_obj.state == "on") or self._use_group0
                        if is_ct_write:
                            cmd: dict[str, Any] = {"color_temp": mired_target}
                            if not was_on:
                                cmd["state"] = "ON"
                            if has_bri_kw:
                                cmd["level"] = level_pct
                            await self._send_rf(session, hx, rtype, gid, cmd, use_mqtt)
                        elif is_hs_write:
                            cmd = {
                                "hue": int(round(self._attr_hs_color[0])) % 360,
                                "saturation": max(0, min(100, int(round(self._attr_hs_color[1])))),
                            }
                            if not was_on:
                                cmd["state"] = "ON"
                            if has_bri_kw:
                                cmd["level"] = level_pct
                            await self._send_rf(session, hx, rtype, gid, cmd, use_mqtt)
                        else:
                            cmd = {"state": "ON"}
                            if has_bri_kw or not was_on:
                                cmd["level"] = level_pct
                            await self._send_rf(session, hx, rtype, gid, cmd, use_mqtt)

                        if idx < len(self._zones) - 1:
                            await asyncio.sleep(step_gap)

                self._ignore_echo_until = time.monotonic() + 1.5

        if ext_fut is not None:
            await ext_fut

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._ignore_echo_until = time.monotonic() + 3.5
        self._attr_is_on = False
        self.async_write_ha_state()

        ext_fut = asyncio.create_task(self._dispatch_external_turn_off()) if self._external_entities else None

        if self._zones:
            use_mqtt = "mqtt" in self.hass.config.components
            step_gap = 0.080 if use_mqtt else 0.095
            async with self._cmd_lock:
                self._ignore_echo_until = time.monotonic() + 3.5
                timeout = aiohttp.ClientTimeout(total=5)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    if self._use_group0:
                        lead_z = self._zones[0]
                        await self._send_rf(session, lead_z["hex"], lead_z["remote_type"], 0, {"state": "OFF"}, use_mqtt)
                        await asyncio.sleep(0.04)
                    for idx, z in enumerate(self._zones):
                        await self._send_rf(session, z["hex"], z["remote_type"], z["group_id"], {"state": "OFF"}, use_mqtt)
                        if idx < len(self._zones) - 1:
                            await asyncio.sleep(step_gap)
                self._ignore_echo_until = time.monotonic() + 1.2

        if ext_fut is not None:
            await ext_fut


async def _fetch_hub_zones_and_custom_groups(hub_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    zones: list[dict[str, Any]] = []
    custom_groups: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    base = hub_url.rstrip("/")

    def _add_zone(alias_name: str, raw_id: Any, rtype: str, gid: int, init_on: bool = True) -> None:
        if not gid or gid <= 0:
            return
        if isinstance(raw_id, str) and raw_id.lower().startswith("0x"):
            did = int(raw_id[2:], 16)
        else:
            did = int(raw_id or 0)
        if did <= 0:
            return
        hx = f"0x{did:04X}"
        rt_low = rtype.lower()
        k = f"{hx}:{rt_low}:{gid}"
        if k in seen_keys:
            return
        seen_keys.add(k)
        clean_alias = alias_name.strip() or f"{hx} Zone {gid}"
        slug = re.sub(r"[^a-z0-9]+", "_", clean_alias.lower()).strip("_")
        zones.append({
            "alias": clean_alias,
            "device_id": did,
            "hex": hx,
            "remote_type": rt_low,
            "group_id": gid,
            "web_key": f"{rt_low}:{did}:{gid}",
            "ha_entity": f"light.milight_hub_{slug}",
            "is_outdoor": bool(OUTDOOR_ZONE_RE.search(clean_alias)),
            "init_on": init_on,
        })

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4.5)) as session:
            try:
                async with session.get(f"{base}/gateways") as gw_resp:
                    if gw_resp.status < 400:
                        gw_data = await gw_resp.json(content_type=None)
                        gw_list = gw_data if isinstance(gw_data, list) else (gw_data.get("gateways") if isinstance(gw_data, dict) else [])
                        for item in (gw_list or []):
                            if not isinstance(item, dict):
                                continue
                            dev = item.get("device") if isinstance(item.get("device"), dict) else item
                            st = item.get("state") if isinstance(item.get("state"), dict) else {}
                            _add_zone(
                                str(dev.get("alias") or ""),
                                dev.get("device_id"),
                                str(dev.get("device_type") or dev.get("remote_type") or "fut089"),
                                int(dev.get("group_id") or 0),
                                str(st.get("state") or "ON").upper() == "ON",
                            )
            except Exception as gw_err:
                _LOGGER.debug("Hub /gateways probe fallback: %s", gw_err)

            if not zones:
                try:
                    async with session.get(f"{base}/settings") as st_resp:
                        if st_resp.status < 400:
                            st = await st_resp.json(content_type=None)
                            aliases = st.get("group_id_aliases") if isinstance(st, dict) else None
                            if isinstance(aliases, dict):
                                for alias_name, info in aliases.items():
                                    if isinstance(info, list) and len(info) >= 3:
                                        _add_zone(alias_name, info[1], str(info[0]), int(info[2]))
                except Exception:
                    pass

            try:
                async with session.get(f"{base}/api/remotes/studio_meta") as sm_resp:
                    if sm_resp.status < 400:
                        sm = await sm_resp.json(content_type=None)
                        if isinstance(sm, dict):
                            house = sm.get("_house_org") if isinstance(sm.get("_house_org"), dict) else {}
                            cgs = house.get("custom_groups")
                            if isinstance(cgs, list):
                                custom_groups = [g for g in cgs if isinstance(g, dict)]
            except Exception as sm_err:
                _LOGGER.debug("Hub studio_meta custom_groups fetch skipped: %s", sm_err)
    except Exception as err:
        _LOGGER.warning("Could not fetch Mi-Light Hub data for light groups: %s", err)

    zones.sort(key=lambda z: (z["hex"], z["group_id"]))
    return zones, custom_groups


def _resolve_group_targets(
    grp: dict[str, Any],
    all_groups: list[dict[str, Any]],
    zones: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Resolve flattened RF zone dicts, external HA light entity_ids, and Group-0 broadcast eligibility."""
    flat_keys = _flatten_custom_group_keys(grp, all_groups)
    matched_zones: list[dict[str, Any]] = []
    ext_eids: list[str] = []
    seen_zk: set[str] = set()

    for mk in flat_keys:
        s = str(mk or "").strip()
        if s.lower().startswith("entity:"):
            eid = s[7:].strip()
            if eid.startswith("light.") and eid not in ext_eids:
                ext_eids.append(eid)
            continue
        parts = s.split(":")
        if len(parts) == 3:
            try:
                did = int(parts[1], 16) if parts[1].lower().startswith("0x") else int(parts[1])
                gid = int(parts[2])
            except Exception:
                continue
            hit = next((z for z in zones if z["device_id"] == did and z["group_id"] == gid), None)
            if hit and hit["web_key"] not in seen_zk:
                seen_zk.add(hit["web_key"])
                matched_zones.append(hit)

    # Full-remote broadcast eligibility (e.g. all 8 paired slots of 0x125C fut089)
    use_g0 = False
    if matched_zones:
        lead_did = matched_zones[0]["device_id"]
        lead_rt = matched_zones[0]["remote_type"]
        if all(z["device_id"] == lead_did and z["remote_type"] == lead_rt for z in matched_zones):
            paired_on_dev = sum(1 for z in zones if z["device_id"] == lead_did)
            max_slots = 8 if ("fut089" in lead_rt or "b8" in lead_rt) else (4 if any(x in lead_rt for x in ("rgb_cct", "fut092", "fut096", "cct", "rgbw", "b4", "t4")) else 0)
            gids = {int(z['group_id']) for z in matched_zones}
            if max_slots > 0 and all(s in gids for s in range(1, max_slots + 1)):
                use_g0 = True

    return matched_zones, ext_eids, use_g0


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: Any) -> None:
    await async_setup_folded_platform(hass, entry, async_add_entities, "light")
    hub_url = str(entry.options.get(CONF_HUB_URL, entry.data.get(CONF_HUB_URL, DEFAULT_HUB_URL)))

    zones, raw_custom_groups = await _fetch_hub_zones_and_custom_groups(hub_url)
    _LOGGER.info(
        "Discovered %d Mi-Light Hub bulb zones and %d Studio custom groups",
        len(zones),
        len(raw_custom_groups),
    )

    # Synthesize complete group list (including auto All Lights & Indoor Lights if not customized)
    def _with_auto_groups(cgs: list[dict[str, Any]], z_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        names = {str(g.get("name") or "").strip().lower() for g in cgs if isinstance(g, dict)}
        pre: list[dict[str, Any]] = []
        if len(z_list) >= 2:
            all_mks = [z["web_key"] for z in z_list]
            in_mks = [z["web_key"] for z in z_list if not z["is_outdoor"]]
            if len(in_mks) >= 2 and "indoor lights" not in names:
                pre.append({"id": "sync_indoor_lights", "name": "Indoor Lights", "member_keys": in_mks})
            if len(all_mks) >= 2 and "all lights" not in names:
                pre.append({"id": "sync_all_lights", "name": "All Lights", "member_keys": all_mks})
        return pre + list(cgs)

    managed_entities: dict[str, MiLightSynchronizedGroupLight] = {}

    def _uid_and_slug_for_group(grp: dict[str, Any]) -> tuple[str, str]:
        gid = str(grp.get("id") or "").strip()
        nm = str(grp.get("name") or "Group").strip()
        nm_low = nm.lower()
        if gid == "sync_all_lights" or nm_low == "all lights":
            return "milight_studio_sync_all_lights", "all_lights"
        if gid == "sync_indoor_lights" or nm_low == "indoor lights":
            return "milight_studio_sync_indoor_lights", "indoor_lights"
        clean_id = re.sub(r"[^a-z0-9]+", "_", (gid or nm_low).lower()).strip("_") or "custom_group"
        clean_slug = re.sub(r"[^a-z0-9]+", "_", nm_low).strip("_") or clean_id
        # Avoid colliding with single-zone entity IDs
        if hass.states.get(f"light.{clean_slug}") and f"milight_studio_grp_{clean_id}" not in managed_entities:
            ent_reg = er.async_get(hass)
            existing_reg = ent_reg.async_get(f"light.{clean_slug}")
            if existing_reg and existing_reg.unique_id != f"milight_studio_grp_{clean_id}":
                clean_slug = f"studio_{clean_slug}"
        return f"milight_studio_grp_{clean_id}", clean_slug

    async def _reconcile_groups(custom_list: list[dict[str, Any]] | None = None) -> None:
        nonlocal zones
        if custom_list is None or not zones:
            fetched_zones, fetched_cgs = await _fetch_hub_zones_and_custom_groups(hub_url)
            if fetched_zones:
                zones = fetched_zones
            if custom_list is None:
                custom_list = fetched_cgs

        full_groups = _with_auto_groups(custom_list or [], zones)
        active_uids: set[str] = set()
        new_entities: list[MiLightSynchronizedGroupLight] = []

        for grp in full_groups:
            if not isinstance(grp, dict) or not str(grp.get("name") or "").strip():
                continue
            m_zones, ext_eids, use_g0 = _resolve_group_targets(grp, full_groups, zones)
            if not m_zones and not ext_eids:
                continue
            uid, slug = _uid_and_slug_for_group(grp)
            active_uids.add(uid)
            g_name = str(grp.get("name")).strip()

            if uid in managed_entities:
                managed_entities[uid].update_group_definition(
                    name=g_name,
                    zones=m_zones,
                    external_entities=ext_eids,
                    use_group0_broadcast=use_g0,
                    group_meta=grp,
                )
            else:
                ent = MiLightSynchronizedGroupLight(
                    hass=hass,
                    hub_url=hub_url,
                    name=g_name,
                    unique_id=uid,
                    entity_slug=slug,
                    zones=m_zones,
                    external_entities=ext_eids,
                    use_group0_broadcast=use_g0,
                    group_meta=grp,
                )
                managed_entities[uid] = ent
                new_entities.append(ent)

        if new_entities:
            async_add_entities(new_entities)
            _LOGGER.info(
                "Registered %d Studio composed group light entities: %s",
                len(new_entities),
                [e.entity_id for e in new_entities],
            )

        # Remove any deleted custom groups live from HA + Entity Registry
        stale_uids = [u for u in list(managed_entities.keys()) if u not in active_uids]
        if stale_uids:
            ent_reg = er.async_get(hass)
            for u in stale_uids:
                stale_ent = managed_entities.pop(u)
                eid = stale_ent.entity_id
                await stale_ent.async_remove(force_remove=True)
                if ent_reg.async_get(eid):
                    ent_reg.async_remove(eid)
                _LOGGER.info("Removed deleted Studio group light entity: %s", eid)

    await _reconcile_groups(raw_custom_groups)

    @callback
    def _handle_groups_updated_signal(updated_cgs: list[dict[str, Any]] | None = None) -> None:
        hass.async_create_task(_reconcile_groups(updated_cgs))

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_CUSTOM_GROUPS_UPDATED, _handle_groups_updated_signal)
    )
