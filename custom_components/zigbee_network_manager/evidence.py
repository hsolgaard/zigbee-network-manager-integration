"""Address changes and missed presses: evidence, not a fix (ported from ZHA
Bindings Manager 1.14.0).

HarvsG's TRÅDFRI switches stop controlling a light although the binding is
still in their table, and removing and re-adding it fixes it. One theory: the
light's short (network) address changed, and the battery remote, which never
hears the light's announcement, keeps sending to the old one. This records
what's needed to prove or disprove that on any network. Read-only: it sends
nothing to any device.

- Short addresses: every device's current address is read from Zigbee2MQTT's
  device list (bridge/devices, no radio traffic) every 5 minutes and
  whenever Zigbee2MQTT publishes it again, and straight away when it reports
  a device announcing itself or joining. Only changes are
  stored: {ieee: [{"nwk": "0x1a2b", "from": iso, "seen": "snapshot"|"joined"}]}.
- Presses: when a remote sends On, Off or Toggle (Zigbee2MQTT's "action",
  fired as PRESS_EVENT by z2m.py: most remotes are also bound to the
  coordinator) each light it's bound to directly is
  checked after PRESS_WAIT seconds: followed, already as wanted, missed, or
  unknown (no state). Per remote and light: counts, and the last press that
  worked with the light's address at that moment. Each missed press is
  logged with the light's address now and at the last press that worked, and
  whether the binding was still in the remote's last read table.
- Kept in .storage/zigbee_network_manager/evidence: 90 days of address changes
  (always the latest), the last MAX_MISSES missed presses.
- 1.14.0: each pair also counts presses_after_change (the light's address
  differed from when it last followed a press) and missed_after_change.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import storage
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .bindings import norm_ieee
from .const import DOMAIN
from .z2m import PRESS_EVENT
from .fallback import CHANGED_SLACK, COMMANDS, ON_OFF, direct_targets, entity_for, wanted_state

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}/evidence"
SNAPSHOT_EVERY = timedelta(minutes=5)
KEEP = timedelta(days=90)
MAX_PER_DEVICE = 50
MAX_MISSES = 300
PRESS_WAIT = 2.0


def nwk_hex(nwk: Any) -> str | None:
    try:
        return f"0x{int(nwk):04x}"
    except (TypeError, ValueError):
        return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def record_address(history: dict[str, list[dict]], ieee: str, nwk: str | None, seen: str, at: str) -> bool:
    """Adds an entry when the address differs from the last one. True if added."""
    if not ieee or not nwk:
        return False
    lst = history.setdefault(ieee, [])
    if lst and lst[-1].get("nwk") == nwk:
        return False
    lst.append({"nwk": nwk, "from": at, "seen": seen})
    del lst[:-MAX_PER_DEVICE]
    return True


def prune(history: dict[str, list[dict]], now: datetime) -> None:
    """Drops entries older than KEEP, always keeping each device's latest."""
    cutoff = (now - KEEP).isoformat()
    for ieee, lst in history.items():
        keep = [e for e in lst[:-1] if e.get("from", "") >= cutoff]
        history[ieee] = keep + lst[-1:]


def address_at(history: list[dict] | None, at: str | None) -> str | None:
    """The address a device had at a moment (the last entry from before it)."""
    if not history:
        return None
    if not at:
        return history[-1].get("nwk")
    best = None
    for e in history:
        if e.get("from", "") <= at:
            best = e.get("nwk")
    return best or history[0].get("nwk")


def changes_between(history: list[dict] | None, since: str | None, until: str) -> list[dict]:
    return [e for e in (history or []) if since and since < e.get("from", "") <= until]


def outcome(wanted: str, state: Any, pressed_at: datetime) -> str:
    """followed | already | missed | unknown for one light after a press."""
    if state is None or state.state not in ("on", "off"):
        return "unknown"
    if state.last_changed >= pressed_at - CHANGED_SLACK:
        return "followed"
    return "already" if state.state == wanted else "missed"


class Evidence:
    def __init__(self, hass: HomeAssistant, data: Any) -> None:
        self.hass = hass
        self.data = data
        self._store = storage.Store(hass, 1, STORAGE_KEY)
        self.addresses: dict[str, list[dict]] = {}
        self.pairs: dict[str, dict] = {}  # "remote|light|ep" -> counts and last press that worked
        self.misses: list[dict] = []
        self.started_at = _now().isoformat()
        self.wait = PRESS_WAIT
        self._recheck = False
        self._running: set[str] = set()

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        self.addresses = stored.get("addresses") or {}
        self.pairs = stored.get("pairs") or {}
        self.misses = stored.get("misses") or []
        self.started_at = stored.get("started_at") or self.started_at

    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {"addresses": self.addresses, "pairs": self.pairs, "misses": self.misses, "started_at": self.started_at}, 5
        )

    # --- short addresses -------------------------------------------------------------

    def zigpy_devices(self) -> dict[str, Any]:
        """{ieee: network address} from Zigbee2MQTT (name kept from ZHA)."""
        from .z2m import get_bridge

        bridge = get_bridge(self.hass)
        if bridge is None:
            return {}
        return {ieee: d.get("network_address") for ieee, d in bridge.devices.items()}

    @callback
    def snapshot(self, _now_dt: Any = None) -> None:
        at = _now().isoformat()
        changed = False
        for ieee, nwk in self.zigpy_devices().items():
            changed |= record_address(self.addresses, ieee, nwk_hex(nwk), "snapshot", at)
        if changed:
            prune(self.addresses, _now())
            self._save()

    @callback
    def device_joined(self, event_type: str, ieee: str) -> None:
        """Zigbee2MQTT reported a device announcing itself or joining; its
        new address arrives with the next bridge/devices."""
        if event_type in ("device_announce", "device_joined"):
            self._recheck = True

    @callback
    def _devices_changed(self) -> None:
        at = _now().isoformat()
        seen = "joined" if getattr(self, "_recheck", False) else "snapshot"
        self._recheck = False
        changed = False
        for ieee, nwk in self.zigpy_devices().items():
            changed |= record_address(self.addresses, ieee, nwk_hex(nwk), seen, at)
        if changed:
            prune(self.addresses, _now())
            self._save()

    def _current_nwk(self, ieee: str) -> str | None:
        lst = self.addresses.get(ieee)
        if lst:
            return lst[-1].get("nwk")
        return nwk_hex(self.zigpy_devices().get(ieee))

    # --- presses --------------------------------------------------------------------

    @callback
    def _on_zha_event(self, event: Event) -> None:
        ieee = norm_ieee(event.data.get("device_ieee") or "")
        command = str(event.data.get("command") or "").lower()
        try:
            cluster = int(event.data.get("cluster_id"))
        except (TypeError, ValueError):
            return
        if not ieee or cluster != ON_OFF or command not in COMMANDS or ieee in self._running:
            return
        bindings = self.data.by_source.get(ieee) or []
        coord = norm_ieee(self.data.coordinator or "")
        ep = event.data.get("endpoint_id")
        targets = [t for t in direct_targets({str(i): b for i, b in enumerate(bindings)}, int(ep) if ep is not None else None) if t[0] != coord]
        if not targets:
            return
        self._running.add(ieee)
        self.hass.async_create_task(self._check_press(ieee, command, targets, ep))

    async def _check_press(self, remote: str, command: str, targets: list[tuple[str, int]], ep: Any) -> None:
        try:
            pressed_at = dt_util.utcnow()
            lights = []
            for t_ieee, t_ep in targets:
                dev = self.data.zha_device(t_ieee)
                eid = entity_for(self.hass, dev.id if dev else None, t_ieee, t_ep)
                if eid:
                    lights.append((t_ieee, t_ep, eid))
            if not lights:
                return
            before = []
            for _i, _e, eid in lights:
                st = self.hass.states.get(eid)
                before.append((st is not None and st.last_changed >= pressed_at - CHANGED_SLACK, st.state if st else "unknown"))
            wanted = wanted_state(command, before)
            await asyncio.sleep(self.wait)
            if wanted is None:
                return  # Toggle with lights that didn't agree: nothing to judge
            at = pressed_at.isoformat()
            names = self.data.names()
            for t_ieee, t_ep, eid in lights:
                result = outcome(wanted, self.hass.states.get(eid), pressed_at)
                key = f"{remote}|{t_ieee}|{t_ep}"
                pair = self.pairs.setdefault(key, {"presses": 0, "followed": 0, "missed": 0, "last_ok_at": None, "last_ok_nwk": None})
                pair.setdefault("presses_after_change", 0)
                pair.setdefault("missed_after_change", 0)
                pair["presses"] += 1
                # 1.14.0: was the light's address different from when it last
                # followed a press? Counting every such press, not only the
                # missed ones, gives misses after a change a denominator.
                nwk_check = self._current_nwk(t_ieee)
                after_change = bool(pair.get("last_ok_nwk") and nwk_check and pair["last_ok_nwk"] != nwk_check)
                if after_change:
                    pair["presses_after_change"] += 1
                    if result == "missed":
                        pair["missed_after_change"] += 1
                if result == "followed":
                    pair["followed"] += 1
                    pair["last_ok_at"], pair["last_ok_nwk"] = at, self._current_nwk(t_ieee)
                elif result == "missed":
                    pair["missed"] += 1
                    hist = self.addresses.get(t_ieee)
                    nwk_now = self._current_nwk(t_ieee)
                    still_bound = any(
                        not b.get("isGroup") and norm_ieee(b.get("targetIeee")) == t_ieee and int(b.get("clusterId", -1)) == ON_OFF
                        for b in self.data.by_source.get(remote) or []
                    )
                    self.misses.append(
                        {
                            "at": at,
                            "remote": remote,
                            "remote_name": names.get(remote, remote),
                            "endpoint": ep,
                            "command": command,
                            "light": t_ieee,
                            "light_name": names.get(t_ieee, t_ieee),
                            "light_endpoint": t_ep,
                            "nwk_now": nwk_now,
                            "nwk_at_last_ok": pair.get("last_ok_nwk"),
                            "last_ok_at": pair.get("last_ok_at"),
                            "address_changed_since_last_ok": bool(pair.get("last_ok_nwk") and nwk_now and pair["last_ok_nwk"] != nwk_now),
                            "changes_since_last_ok": changes_between(hist, pair.get("last_ok_at"), at),
                            "binding_in_last_read": still_bound,
                        }
                    )
                    del self.misses[:-MAX_MISSES]
            self._save()
        except Exception:  # noqa: BLE001 - never break event handling
            _LOGGER.debug("Couldn't check a press from %s", remote, exc_info=True)
        finally:
            self._running.discard(remote)

    # --- start/stop and reading --------------------------------------------------------

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        self.snapshot()
        unsubs = [
            async_track_time_interval(self.hass, self.snapshot, SNAPSHOT_EVERY),
            self.hass.bus.async_listen(PRESS_EVENT, self._on_zha_event),
        ]

        from .z2m import get_bridge

        bridge = get_bridge(self.hass)
        if bridge is not None:
            bridge.on_devices.append(self._devices_changed)
            bridge.on_event.append(self.device_joined)

        @callback
        def stop() -> None:
            for u in unsubs:
                u()
            if bridge is not None:
                for lst, fn in ((bridge.on_devices, self._devices_changed), (bridge.on_event, self.device_joined)):
                    if fn in lst:
                        lst.remove(fn)

        return stop

    def result(self) -> dict[str, Any]:
        names = self.data.names()
        changed = {i: h for i, h in self.addresses.items() if len(h) > 1}
        return {
            "since": self.started_at,
            "names": {i: names.get(i, i) for i in set(self.addresses) | {p.split("|")[0] for p in self.pairs} | {p.split("|")[1] for p in self.pairs}},
            "addresses": self.addresses,
            "changed": sorted(changed),
            "pairs": self.pairs,
            "misses": self.misses,
        }


@callback
def get_evidence(hass: HomeAssistant) -> Evidence | None:
    return hass.data.get(DOMAIN, {}).get("evidence")
