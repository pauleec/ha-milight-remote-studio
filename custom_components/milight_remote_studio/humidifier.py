"""HUMIDIFIER platform for bulk-imported Alexa & Google Smart Home groups."""
from __future__ import annotations
from .folded_entities import async_setup_folded_platform

async def async_setup_entry(hass, entry, async_add_entities):
    await async_setup_folded_platform(hass, entry, async_add_entities, "humidifier")
