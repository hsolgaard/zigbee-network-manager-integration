"""How many messages each device sends to Home Assistant (ported from ZHA
Bindings Manager 1.7.0).

With ZHA this counts what zigpy receives. With Zigbee2MQTT it counts the
state messages Zigbee2MQTT publishes for each device (<base>/<name>), which
it does for each report or press it gets from the device. So a chatty device
still stands out, but the counts aren't one-for-one with radio messages:
Zigbee2MQTT may combine reports (debounce) or publish after a command from
Home Assistant, and it doesn't say which cluster a message was on.

Per device, counts per minute for the last 60 minutes. Memory only: counts
restart with Home Assistant. On by default ("Experimental features").
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .bindings import norm_ieee
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

WINDOW_MINUTES = 60
MAX_DEVICES = 1024
MAX_CLUSTERS = 16
MAX_COUNTERS = 64
REATTACH_EVERY = timedelta(seconds=60)


def _minute(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // 60)


class ActivityCounter:
    """Counts messages per device and minute. `by_device` maps a colon-hex
    IEEE address to {"nwk", "minutes": {minute: count}, "clusters": {id: count}}."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.by_device: dict[str, dict[str, Any]] = {}
        self.started_at = datetime.now(timezone.utc)
        self.dropped_devices = 0
        # The coordinator's own ZDO messages (see the module docstring)
        self.coordinator_zdo: dict[str, Any] = {"minutes": {}, "clusters": {}}
        self._bridge: Any = None

    @callback
    def handle_message(self, ieee: str, _payload: dict) -> None:
        """A state message from a device, from z2m.py."""
        try:
            nwk = self._bridge.nwk(ieee) if self._bridge is not None else None
            self.count(ieee, nwk, None)
        except Exception:  # never let counting break message handling
            _LOGGER.debug("Couldn't count a message", exc_info=True)

    def count(self, ieee: str, nwk: Any, cluster: int, now: float | None = None) -> None:
        ieee = norm_ieee(ieee)
        entry = self.by_device.get(ieee)
        if entry is None:
            if len(self.by_device) >= MAX_DEVICES:
                self.dropped_devices += 1
                return
            entry = self.by_device[ieee] = {"nwk": None, "minutes": {}, "clusters": {}}
        if nwk is not None:
            try:
                entry["nwk"] = int(nwk)
            except (TypeError, ValueError):
                pass
        self._tally(entry, cluster, now)

    @staticmethod
    def _tally(entry: dict[str, Any], cluster: int, now: float | None = None) -> None:
        minute = _minute(now)
        minutes = entry["minutes"]
        minutes[minute] = minutes.get(minute, 0) + 1
        if len(minutes) > WINDOW_MINUTES + 5:
            oldest = minute - WINDOW_MINUTES + 1
            for m in [m for m in minutes if m < oldest]:
                del minutes[m]
        if cluster is None:
            return
        clusters = entry["clusters"]
        cid = int(cluster)
        if cid in clusters or len(clusters) < MAX_CLUSTERS:
            clusters[cid] = clusters.get(cid, 0) + 1

    def _is_coordinator(self, ieee: str, nwk: Any) -> bool:
        coord = self._coordinator_ieee()
        if coord is not None:
            return norm_ieee(ieee) == coord
        try:
            return nwk is not None and int(nwk) == 0x0000
        except (TypeError, ValueError):
            return False

    # --- reading ----------------------------------------------------------------------

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        current = _minute(now)
        first = current - WINDOW_MINUTES + 1
        by_device = {}
        for ieee, entry in self.by_device.items():
            per_minute = [entry["minutes"].get(m, 0) for m in range(first, current + 1)]
            if not any(per_minute):
                continue
            by_device[ieee] = {
                "nwk": entry["nwk"],
                "per_minute": per_minute,
                "clusters": {f"0x{c:04x}": n for c, n in sorted(entry["clusters"].items(), key=lambda kv: -kv[1])},
            }
        return {
            "since": self.started_at.isoformat(),
            "window_minutes": WINDOW_MINUTES,
            "coordinator_ieee": self._coordinator_ieee(),
            "by_device": by_device,
            "coordinator_zdo": self._zdo_snapshot(first, current),
            "dropped_devices": self.dropped_devices,
            "coordinator_counters": self._counters(),
            "attached": self._bridge is not None,
        }

    def _zdo_snapshot(self, first: int, current: int) -> dict[str, Any]:
        entry = self.coordinator_zdo
        return {
            "per_minute": [entry["minutes"].get(m, 0) for m in range(first, current + 1)],
            "clusters": {f"0x{c:04x}": n for c, n in sorted(entry["clusters"].items(), key=lambda kv: -kv[1])},
        }

    def _coordinator_ieee(self) -> str | None:
        return self._bridge.coordinator() if self._bridge is not None else None

    def _counters(self) -> list[dict[str, Any]]:
        """Radio counters aren't published by Zigbee2MQTT."""
        return []

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        from .z2m import get_bridge

        self._bridge = get_bridge(self.hass)
        if self._bridge is not None:
            self._bridge.on_message.append(self.handle_message)

        @callback
        def stop() -> None:
            if self._bridge is not None and self.handle_message in self._bridge.on_message:
                self._bridge.on_message.remove(self.handle_message)
            self._bridge = None

        return stop


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/activity_get"})
@websocket_api.require_admin
@callback
def websocket_activity_get(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    counter: ActivityCounter | None = hass.data.get(DOMAIN, {}).get("activity")
    if counter is None:
        connection.send_error(msg["id"], "not_running", "The message counter isn't running. Reload the integration.")
        return
    connection.send_result(msg["id"], counter.snapshot())
