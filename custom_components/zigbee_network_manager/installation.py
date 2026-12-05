"""Installation ID and environment for community submissions (1.14.0).

The card adds these to everything a user chooses to share with the
zigbee-capabilities database (submission schema 2), so the database can
count homes rather than submissions and see what each result ran on.

The installation ID is random: 16 hex characters made once and kept in
Home Assistant's storage. It isn't derived from any address, so it only
links one home's submissions together and can't identify the home.
"""
from __future__ import annotations

from importlib import metadata
import secrets
from typing import Any

from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import storage

from .const import DOMAIN

STORE_KEY = f"{DOMAIN}.installation"
STORE_VERSION = 1


def new_id() -> str:
    return secrets.token_hex(8)


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 16 and all(c in "0123456789abcdef" for c in value)


# ZHA Bindings Manager's: the ID belongs to the home, not the Zigbee system,
# so a home running both counts once in the database.
ZBM_STORE_KEY = "zha_bindings_manager.installation"


async def async_installation_id(hass: HomeAssistant) -> str:
    """The installation ID: ZHA Bindings Manager's if it made one already,
    else this integration's own, made and saved the first time."""
    data = hass.data.setdefault(DOMAIN, {})
    if valid_id(data.get("installation_id")):
        return data["installation_id"]
    store = storage.Store(hass, STORE_VERSION, STORE_KEY)
    saved = await store.async_load()
    value = saved.get("id") if isinstance(saved, dict) else None
    if not valid_id(value):
        zbm = await storage.Store(hass, STORE_VERSION, ZBM_STORE_KEY).async_load()
        value = zbm.get("id") if isinstance(zbm, dict) and valid_id(zbm.get("id")) else new_id()
        await store.async_save({"id": value})
    data["installation_id"] = value
    return value


def _package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


async def async_environment(hass: HomeAssistant) -> dict[str, str]:
    """What shared submissions say this system runs on, from Zigbee2MQTT's
    bridge/info: its version, the adapter type and the adapter's firmware."""
    return environment(hass)


def environment(hass: HomeAssistant) -> dict[str, str]:
    from homeassistant.const import __version__ as ha_version

    from .z2m import get_bridge

    bridge = get_bridge(hass)
    info = (bridge.info if bridge else None) or {}
    coord = info.get("coordinator") or {}
    meta = coord.get("meta") or {}
    firmware = meta.get("revision")
    if firmware is None:
        firmware = ".".join(str(meta[k]) for k in ("majorrel", "minorrel", "maintrel") if meta.get(k) is not None)
    return {
        "system": "zigbee2mqtt",
        "ha_version": ha_version,
        "zigpy_version": "",
        "radio_type": str(coord.get("type") or ""),
        "stack_version": str(info.get("version") or ""),
        "coordinator_firmware": str(firmware or ""),
    }
