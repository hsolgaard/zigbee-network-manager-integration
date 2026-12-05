"""Device settings backup for Zigbee2MQTT (the ZHA Bindings Manager feature,
reworked for Zigbee2MQTT).

Saves a device's settings so they can be viewed, restored after a re-pair
(removing a device resets it), or applied to another device. With ZHA these
are writable Zigbee attributes; with Zigbee2MQTT they're the device's
settings as Zigbee2MQTT exposes them: the features its definition marks as
configuration (power-on behaviour, LED indicator, detach relay …) that can
be written. Values come from the device's state messages, asking the device
(<name>/get) for any that haven't been seen; they're written back the way
Zigbee2MQTT's own frontend does (<name>/set) and read back to check.

The backups have the same shape as ZHA Bindings Manager's, so the card shows
them the same way: endpoints → one "Settings" group → one row per setting,
each also carrying its Zigbee2MQTT name ("property").

What isn't saved: controls (on/off, brightness, colour, position,
setpoints), which aren't settings, and features that can't be written.
Nothing is ever written without a plan the user has seen.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import storage
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .bindings import norm_ieee, relationship_map
from .const import DOMAIN, SIGNAL_BINDINGS_UPDATED
from .z2m import get_bridge

_LOGGER = logging.getLogger(__name__)

SETTINGS_STORAGE_KEY = f"{DOMAIN}/settings"
KEEP = 5
AUTO_AFTER = timedelta(days=7)
READ_WAIT = 3.0  # seconds for a device to answer <name>/get
PAUSE_BETWEEN_DEVICES = 2.0
ACCESS_STATE = 0b001
ACCESS_SET = 0b010
ACCESS_GET = 0b100
GROUP_KEY = "0x0000"
GROUP_NAME = "Settings"
# Composite features that are controls, not settings.
CONTROL_TYPES = {"light", "switch", "cover", "lock", "climate", "fan"}
CONTROL_PROPERTIES = {"state", "brightness", "color", "color_temp", "position", "tilt"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _endpoint_number(name: Any) -> int:
    m = re.fullmatch(r"(?:l|ep)?(\d{1,3})", str(name or ""))
    return int(m.group(1)) if m else 1


def settings_features(definition: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The writable configuration features of a device, flattened:
    [{property, name, endpoint, values?, unit?, gettable}]. Features marked
    category "config" count; on definitions that don't mark categories,
    writable features outside a control (light, switch …) count."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def walk(features: list[Any], in_control: bool) -> None:
        for f in features or []:
            if not isinstance(f, dict):
                continue
            if f.get("features"):
                walk(f["features"], in_control or f.get("type") in CONTROL_TYPES)
                continue
            prop = f.get("property")
            access = int(f.get("access") or 0)
            if not prop or prop in seen or not access & ACCESS_SET:
                continue
            # Write-only features (Identify, for example) are commands, not
            # settings: the device can neither report nor be asked for them.
            if not access & (ACCESS_STATE | ACCESS_GET):
                continue
            category = f.get("category")
            if category is not None:
                if category != "config":
                    continue
            elif in_control or prop in CONTROL_PROPERTIES:
                continue
            seen.add(prop)
            out.append(
                {
                    "property": prop,
                    "name": f.get("label") or f.get("name") or prop,
                    "endpoint": _endpoint_number(f.get("endpoint")),
                    "gettable": bool(access & ACCESS_GET),
                    **({"values": f["values"]} if isinstance(f.get("values"), list) else {}),
                    **({"unit": f["unit"]} if f.get("unit") else {}),
                }
            )

    walk(((definition or {}).get("exposes")) or [], False)
    return out


def same_value(a: Any, b: Any) -> bool:
    return a == b or str(a).lower() == str(b).lower()


class SettingsBackup:
    def __init__(self, hass: HomeAssistant, data: Any) -> None:
        self.hass = hass
        self.data = data  # DeviceBindings: names, groups, scans
        self._store = storage.Store(hass, 1, SETTINGS_STORAGE_KEY)
        self.saved: dict[str, dict[str, Any]] = {}
        self._busy: set[str] = set()
        self._auto_queue: list[str] = []
        self._auto_running = False
        self.pause = PAUSE_BETWEEN_DEVICES
        self.read_wait = READ_WAIT

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        self.saved = stored if isinstance(stored, dict) else {}

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self.saved, 1)

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        return async_dispatcher_connect(self.hass, SIGNAL_BINDINGS_UPDATED, self._after_scans)

    # --- reading ---------------------------------------------------------------

    async def _current(self, ieee: str, features: list[dict[str, Any]]) -> dict[str, Any]:
        """{property: value} as the device has them now. Asks the device for
        those not seen in a state message yet (or all, when fresh=True)."""
        bridge = get_bridge(self.hass)
        state = bridge.states.get(ieee, {}) if bridge else {}
        missing = [f["property"] for f in features if f["property"] not in state and f["gettable"]]
        if bridge is not None and missing:
            try:
                await bridge.get_values(ieee, missing)
                await asyncio.sleep(self.read_wait)
            except Exception:  # noqa: BLE001 - what answered is used
                _LOGGER.debug("Asking %s for %s failed", ieee, missing, exc_info=True)
            state = bridge.states.get(ieee, {})
        return {f["property"]: state[f["property"]] for f in features if f["property"] in state}

    def _features(self, ieee: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        bridge = get_bridge(self.hass)
        dev = bridge.devices.get(norm_ieee(ieee)) if bridge else None
        return dev, settings_features((dev or {}).get("definition"))

    async def async_snapshot(self, ieee: str, reason: str = "manual") -> dict[str, Any]:
        """Reads the device's settings and saves them. Returns the backup, or
        {"error": ...}."""
        ieee = norm_ieee(ieee)
        if get_bridge(self.hass) is None:
            return {"error": "z2m_unavailable"}
        dev, features = self._features(ieee)
        if dev is None:
            return {"error": "not_in_z2m"}
        if not features:
            return {"error": "no_settings"}
        if ieee in self._busy:
            return {"error": "busy"}
        self._busy.add(ieee)
        try:
            values = await self._current(ieee, features)
            if not values:
                return {"error": "no_answer"}
            endpoints: dict[str, Any] = {}
            for i, f in enumerate(features):
                if f["property"] not in values:
                    continue
                group = endpoints.setdefault(str(f["endpoint"]), {}).setdefault(GROUP_KEY, {"name": GROUP_NAME, "attributes": {}})
                group["attributes"][f"0x{i:04x}"] = {"name": f["property"], "value": values[f["property"]], "property": f["property"]}
            snap = {
                "id": _now().isoformat(),
                "taken_at": _now().isoformat(),
                "reason": reason,
                "model": dev.get("model_id") or ((dev.get("definition") or {}).get("model")),
                "manufacturer": dev.get("manufacturer"),
                "firmware": {k: v for k, v in {"sw_build_id": dev.get("software_build_id")}.items() if v},
                "endpoints": endpoints,
                "groups": self.data.group_memberships(ieee) or [],
                "bindings": list(relationship_map(self._bindings_of(ieee), self.data.coordinator).values()),
                "unread": len(features) - len(values),
                "system": "zigbee2mqtt",
            }
            self._keep(ieee, snap)
            return snap
        finally:
            self._busy.discard(ieee)

    def _bindings_of(self, ieee: str) -> list[dict]:
        scan = (getattr(self.data, "scans", {}) or {}).get(ieee)
        if scan and scan.get("bindings") is not None:
            return scan.get("bindings") or []
        return (getattr(self.data, "by_source", {}) or {}).get(ieee) or []

    def _keep(self, ieee: str, snap: dict[str, Any]) -> None:
        entry = self.saved.setdefault(ieee, {"snapshots": []})
        if snap.get("reason") == "after_reset":
            entry["after_reset"] = snap
        else:
            entry["snapshots"] = [snap, *[s for s in entry.get("snapshots") or [] if s.get("id") != snap.get("id")]][:KEEP]
        self._save()

    # --- automatic backups ------------------------------------------------------

    @callback
    def _after_scans(self) -> None:
        """After the card saved a scan: back up mains devices that have no
        backup from the last 7 days, one at a time in the background."""
        for ieee in list((getattr(self.data, "card", {}) or {}).keys()):
            if self.is_due(ieee) and ieee not in self._auto_queue:
                self._auto_queue.append(ieee)
        if self._auto_queue and not self._auto_running:
            self.hass.async_create_background_task(self._run_auto(), f"{DOMAIN} settings backup")

    def is_due(self, ieee: str) -> bool:
        ieee = norm_ieee(ieee)
        if ieee == norm_ieee(self.data.coordinator or ""):
            return False
        w = (getattr(self.hass.data.get(DOMAIN, {}).get("watch"), "tracked", {}) or {}).get(ieee) or {}
        if w.get("repaired") or w.get("removed_at"):
            return False
        snaps = (self.saved.get(ieee) or {}).get("snapshots") or []
        if snaps:
            try:
                if _now() - datetime.fromisoformat(snaps[0]["taken_at"]) < AUTO_AFTER:
                    return False
            except (KeyError, ValueError):
                pass
        dev, features = self._features(ieee)
        return bool(dev and features and "mains" in str(dev.get("power_source") or "").lower())

    async def _run_auto(self) -> None:
        self._auto_running = True
        try:
            while self._auto_queue:
                ieee = self._auto_queue.pop(0)
                if not self.is_due(ieee):
                    continue
                res = await self.async_snapshot(ieee, "auto")
                if res.get("error"):
                    _LOGGER.debug("Automatic settings backup of %s: %s", ieee, res["error"])
                if self.pause:
                    await asyncio.sleep(self.pause)
        finally:
            self._auto_running = False

    # --- what's saved -----------------------------------------------------------

    def get(self, ieee: str) -> dict[str, Any]:
        entry = self.saved.get(norm_ieee(ieee)) or {}
        return {"snapshots": entry.get("snapshots") or [], "after_reset": entry.get("after_reset")}

    def find(self, ieee: str, snapshot_id: str | None = None, before: str | None = None) -> dict[str, Any] | None:
        entry = self.saved.get(norm_ieee(ieee)) or {}
        if snapshot_id == "after_reset":
            return entry.get("after_reset")
        for snap in entry.get("snapshots") or []:
            if snapshot_id and snap.get("id") != snapshot_id:
                continue
            if before and str(snap.get("taken_at") or "") >= before:
                continue
            return snap
        return None

    def import_snapshot(self, ieee: str, snap: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(snap.get("endpoints"), dict):
            raise ValueError("not a settings backup")
        clean = {**snap, "reason": "import", "id": _now().isoformat(), "imported_at": _now().isoformat()}
        clean.setdefault("taken_at", clean["id"])
        self._keep(norm_ieee(ieee), clean)
        return clean

    # --- writing ------------------------------------------------------------------

    async def async_plan(self, snap: dict[str, Any], target_ieee: str, endpoint_map: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compares a backup with what the target device has now. One row per
        saved setting: state "differs" | "same" | "not_on_device" | "not_read"."""
        target_ieee = norm_ieee(target_ieee)
        if get_bridge(self.hass) is None:
            return {"error": "z2m_unavailable"}
        dev, features = self._features(target_ieee)
        if dev is None:
            return {"error": "not_in_z2m"}
        by_prop = {f["property"]: f for f in features}
        current = await self._current(target_ieee, features)
        rows: list[dict[str, Any]] = []
        for ep_key, groups in sorted((snap.get("endpoints") or {}).items(), key=lambda kv: int(kv[0])):
            for _g_key, gdata in sorted((groups or {}).items()):
                for a_key, a in sorted((gdata.get("attributes") or {}).items()):
                    prop = a.get("property") or a.get("name")
                    row = {
                        "endpoint": int(ep_key),
                        "saved_endpoint": int(ep_key),
                        "cluster": 0,
                        "cluster_name": gdata.get("name") or GROUP_NAME,
                        "attribute": int(a_key, 16),
                        "name": prop,
                        "property": prop,
                        "saved": a.get("value"),
                    }
                    if prop not in by_prop:
                        rows.append({**row, "state": "not_on_device"})
                    elif prop not in current:
                        rows.append({**row, "state": "not_read"})
                    else:
                        now = current[prop]
                        rows.append({**row, "current": now, "state": "same" if same_value(now, a.get("value")) else "differs"})
        if features and not current:
            return {"error": "no_answer", "rows": rows}
        snap_fw = snap.get("firmware") or {}
        now_fw = {k: v for k, v in {"sw_build_id": dev.get("software_build_id")}.items() if v}
        return {
            "target": target_ieee,
            "snapshot_id": snap.get("id"),
            "taken_at": snap.get("taken_at"),
            "same_model": (snap.get("model") or None) == (dev.get("model_id") or None),
            "firmware_differs": bool(snap_fw and now_fw and snap_fw != now_fw),
            "firmware": {"saved": snap_fw, "now": now_fw},
            "rows": rows,
        }

    async def async_apply(self, target_ieee: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Writes each item's value and reads it back."""
        target_ieee = norm_ieee(target_ieee)
        bridge = get_bridge(self.hass)
        if bridge is None:
            return {"error": "z2m_unavailable"}
        dev, features = self._features(target_ieee)
        if dev is None:
            return {"error": "not_in_z2m"}
        by_prop = {f["property"]: f for f in features}
        writes = {i["property"]: i["value"] for i in items if i.get("property") in by_prop}
        if writes:
            await bridge.set_values(target_ieee, writes)
            await asyncio.sleep(self.read_wait)
        after = await self._current(target_ieee, [by_prop[p] for p in writes]) if writes else {}
        results = []
        for item in items:
            prop = item.get("property")
            base = {k: item.get(k) for k in ("endpoint", "cluster", "attribute")} | {"property": prop}
            if prop not in by_prop:
                results.append({**base, "result": "not_on_device"})
            elif prop not in after:
                results.append({**base, "result": "no_answer"})
            elif same_value(after[prop], item.get("value")):
                results.append({**base, "result": "restored"})
            else:
                results.append({**base, "result": "didnt_stick", "now": after[prop]})
        done = sum(1 for r in results if r["result"] == "restored")
        return {"target": target_ieee, "results": results, "restored": done, "total": len(results)}


@callback
def get_settings(hass: HomeAssistant) -> SettingsBackup | None:
    return hass.data.get(DOMAIN, {}).get("settings")
