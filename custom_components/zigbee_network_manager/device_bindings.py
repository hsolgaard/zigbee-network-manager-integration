"""Bindings shown on each Zigbee2MQTT device's own page, and the binding
data every background feature works from (ported from ZHA Bindings Manager).

Each device that controls, or is controlled by, another device or a group
gets two entities on its normal Home Assistant device page:
  - "Bindings" (diagnostic sensor): what it controls and what controls it,
  - "Rescan bindings" (button): reads its binding table again.

Sources of binding data, newest per device wins:
  - the card's saved scan data (shared storage, per card instance),
  - reads done here (stored under zigbee_network_manager/scans).
Devices with only coordinator bindings get nothing, to keep the entity
count down.

Where ZHA Bindings Manager asked ZHA's gateway and zha-toolkit, this asks
Zigbee2MQTT through z2m.py: devices, groups and the coordinator from its
bridge topics, binding tables with a raw ZDO request. The method names are
kept from the ZHA version (zha_device = the Home Assistant device for an
address) so the shared modules port unchanged.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import storage
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .bindings import (
    BindsGetFailed,
    devices_with_bindings,
    guess_coordinator,
    norm_ieee,
    sanitize_stored_bindings,
    summarize,
)
from .const import DOMAIN, SIGNAL_BINDINGS_UPDATED
from .z2m import RequestFailed, get_bridge

_LOGGER = logging.getLogger(__name__)

SCANS_STORAGE_KEY = f"{DOMAIN}/scans"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def card_bindings(store_data: dict[str, Any]) -> dict[str, tuple[str, list[dict]]]:
    """{source_ieee: (read_at, bindings)} from every card instance's saved
    scan data; the most recently read copy wins for each device.

    read_at is when the card last read that device successfully (its
    per-device history, lastSuccessAt), not when it last saved: the card
    saves its whole scan data on every scan, so the save time would make an
    old copy of one device look newer than a device-page rescan."""
    out: dict[str, tuple[str, list[dict]]] = {}
    for entry in (store_data or {}).values():
        if not isinstance(entry, dict):
            continue
        state = entry.get("state") or {}
        last = ((state.get("scanState") or {}).get("last_complete")) or {}
        saved_at = last.get("savedAt") or entry.get("updated_at") or ""
        history = state.get("history") or {}
        clean, _dropped = sanitize_stored_bindings(last.get("bindings"))
        if not isinstance(history, dict):
            history = {}
        for key, lst in clean.items():
            h = history.get(key)
            read_at = h.get("lastSuccessAt") if isinstance(h, dict) else None
            read_at = read_at if isinstance(read_at, str) else saved_at if isinstance(saved_at, str) else ""
            if key not in out or read_at > out[key][0]:
                out[key] = (read_at, lst)
    return out


def merge_sources(card: dict[str, tuple[str, list]], scans: dict[str, dict]) -> dict[str, list[dict]]:
    """Newest per device of the card's data and rescans done here."""
    merged = {k: v[1] for k, v in card.items()}
    for ieee, scan in (scans or {}).items():
        if not isinstance(scan, dict):
            continue  # malformed entry: ignore rather than fail setup
        key = norm_ieee(ieee)
        if key not in card or (scan.get("at") or "") > card[key][0]:
            merged[key] = scan.get("bindings") or []
    return merged


class DeviceBindings:
    """Loads, merges and serves binding data."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._scans_store = storage.Store(hass, 1, SCANS_STORAGE_KEY)
        self.scans: dict[str, dict] = {}
        self.by_source: dict[str, list[dict]] = {}
        self.coordinator: str | None = None
        self.exposed: set[str] = set()
        self.card: dict[str, tuple[str, list[dict]]] = {}
        self.extra_exposed: Any = None

    @property
    def bridge(self):
        return get_bridge(self.hass)

    async def async_load(self) -> None:
        data = await self._scans_store.async_load()
        self.scans = data if isinstance(data, dict) else {}
        await self.async_refresh()

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Device list changes (a device joined, was renamed, removed) can
        change what's exposed."""
        bridge = self.bridge

        @callback
        def _changed() -> None:
            self.hass.async_create_task(self.async_refresh())

        if bridge is None:
            return lambda: None
        bridge.on_devices.append(_changed)
        return lambda: bridge.on_devices.remove(_changed) if _changed in bridge.on_devices else None

    async def async_refresh(self) -> None:
        from .websocket_api import _load  # local import: avoids a cycle

        card = card_bindings(await _load(self.hass))
        self.card = card
        self.by_source = merge_sources(card, self.scans)
        bridge = self.bridge
        self.coordinator = (bridge.coordinator() if bridge else None) or guess_coordinator(self.by_source) or self.coordinator
        exposed = devices_with_bindings(self.by_source, self.coordinator)
        if self.extra_exposed is not None:
            exposed |= set(self.extra_exposed())
        # Only devices Home Assistant has (from Zigbee2MQTT's discovery).
        self.exposed = {i for i in exposed if self.zha_device(i) is not None}
        async_dispatcher_send(self.hass, SIGNAL_BINDINGS_UPDATED)

    # --- lookups ---------------------------------------------------------------

    def zha_device(self, ieee: str) -> dr.DeviceEntry | None:
        """The Home Assistant device for this address (name kept from ZHA)."""
        bridge = self.bridge
        return bridge.ha_device(ieee) if bridge else None

    def names(self) -> dict[str, str]:
        """Home Assistant's name for each device, else Zigbee2MQTT's."""
        bridge = self.bridge
        if bridge is None:
            return {}
        out: dict[str, str] = {}
        for ieee, d in bridge.devices.items():
            dev = bridge.ha_device(ieee)
            out[ieee] = (dev and (dev.name_by_user or dev.name)) or d.get("friendly_name") or ieee
        return out

    def groups_known(self) -> tuple[dict[int, str], dict[int, set[str]]] | None:
        """Group names and members, or None when Zigbee2MQTT hasn't said."""
        bridge = self.bridge
        if bridge is None or not bridge.ready.is_set():
            return None
        return self.groups()

    def group_memberships(self, ieee: str) -> list[dict[str, Any]] | None:
        bridge = self.bridge
        if bridge is None or not bridge.ready.is_set():
            return None
        return bridge.memberships(ieee)

    def groups(self) -> tuple[dict[int, str], dict[int, set[str]]]:
        bridge = self.bridge
        if bridge is None:
            return {}, {}
        return bridge.group_names(), bridge.group_members()

    # --- per device ------------------------------------------------------------

    def summary(self, ieee: str) -> dict[str, Any]:
        group_names, group_members = self.groups()
        s = summarize(ieee, self.by_source, self.coordinator, self.names(), group_names, group_members)
        scan = self.scans.get(norm_ieee(ieee))
        s["last_rescanned"] = scan.get("at") if scan else None
        return s

    async def async_rescan(self, ieee: str) -> int:
        """Reads the device's binding table through Zigbee2MQTT. Returns the
        number of bindings read; raises BindsGetFailed."""
        bridge = self.bridge
        if bridge is None:
            raise BindsGetFailed("Zigbee2MQTT isn't connected")
        try:
            bindings, partial = await bridge.binding_table(ieee)
        except RequestFailed as err:
            raise BindsGetFailed(str(err)) from err
        self.scans[norm_ieee(ieee)] = {"at": _now_iso(), "bindings": bindings, "partial": partial}
        await self._scans_store.async_save(self.scans)
        await self.async_refresh()
        return len(bindings)


@callback
def get_device_bindings(hass: HomeAssistant) -> DeviceBindings | None:
    return hass.data.get(DOMAIN, {}).get("device_bindings")
