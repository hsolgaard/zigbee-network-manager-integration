"""Zigbee2MQTT, as seen from Home Assistant's own MQTT connection.

Everything this integration knows about the Zigbee network comes through
here, so the rest of the code (ported from ZHA Bindings Manager's
integration) doesn't need to know it's Zigbee2MQTT:

- bridge/devices, bridge/groups and bridge/info (retained) give the devices
  with their addresses, the groups and the coordinator.
- bridge/request/<x> is answered on bridge/response/<x> with the request's
  "transaction" echoed, which matches replies to requests.
- Every device's state message (<base>/<friendly name>) is seen: it counts
  as a message from that device (Messages to Home Assistant), its writable
  settings are kept (device settings backup), and an "action" in it is a
  press. Presses are fired on Home Assistant's event bus as PRESS_EVENT with
  the same fields ZHA's zha_event has (device_ieee, command, cluster_id,
  endpoint_id), so the lost-bindings watch, the fallback, the press records
  and the logbook attribution work as they do with ZHA.
- Binding tables are read with a raw ZDO Binding Table Request (0x0033), and
  bindings are made and removed through Zigbee2MQTT's own device/bind and
  device/unbind, with a raw ZDO Bind/Unbind request when Zigbee2MQTT
  refuses (a target or group it doesn't know).
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from typing import Any, Callable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .bindings import norm_ieee

_LOGGER = logging.getLogger(__name__)

PRESS_EVENT = "zigbee_network_manager_press"
REQUEST_TIMEOUT = 30

ZDO_PROFILE = 0
ZDO_BIND = 0x0021
ZDO_UNBIND = 0x0022
ZDO_BINDING_TABLE = 0x0033
ADDR_GROUP = 1
ADDR_IEEE = 3
ZDO_STATUS = {0x00: "SUCCESS", 0x82: "INVALID_EP", 0x84: "NOT_SUPPORTED", 0x88: "NO_ENTRY", 0x8C: "TABLE_FULL", 0x8D: "NOT_AUTHORIZED"}

# A press in a device's state message ("action": "on", "toggle_l2" …), as
# (command, cluster) the way ZHA's zha_event names them. Anything else is
# still a sign the device is awake, with no cluster.
ACTIONS: dict[str, tuple[str, int]] = {
    "on": ("on", 0x0006),
    "off": ("off", 0x0006),
    "toggle": ("toggle", 0x0006),
    "brightness_move_up": ("move_with_on_off", 0x0008),
    "brightness_move_down": ("move", 0x0008),
    "brightness_step_up": ("step_with_on_off", 0x0008),
    "brightness_step_down": ("step", 0x0008),
    "brightness_stop": ("stop", 0x0008),
    "color_temperature_move": ("move_color_temp", 0x0300),
    "color_temperature_step_up": ("step_color_temp", 0x0300),
    "color_temperature_step_down": ("step_color_temp", 0x0300),
    "recall": ("recall", 0x0005),
}
_ENDPOINT_SUFFIX = re.compile(r"^(.*?)_(?:l|ep|button_?)?(\d{1,3})$")


def to_z2m(ieee: str) -> str:
    """aa:bb:… → 0xaabb…"""
    return "0x" + re.sub(r"[^0-9a-f]", "", str(ieee or "").lower().removeprefix("0x"))


def from_z2m(addr: Any) -> str:
    """0xaabb… → aa:bb:… (already colon form: unchanged)."""
    text = str(addr or "").strip().lower()
    hexpart = re.sub(r"[^0-9a-f]", "", text.removeprefix("0x"))
    if len(hexpart) == 16 and ":" not in text:
        return ":".join(hexpart[i : i + 2] for i in range(0, 16, 2))
    return norm_ieee(text)


def press_from_action(action: Any, payload: dict[str, Any] | None = None) -> tuple[str, int | None, int | None]:
    """(command, cluster_id or None, endpoint or None) for one action."""
    text = str(action or "").strip().lower()
    endpoint: int | None = None
    ep_field = (payload or {}).get("action_endpoint")
    if isinstance(ep_field, int):
        endpoint = ep_field
    elif isinstance(ep_field, str) and ep_field.isdigit():
        endpoint = int(ep_field)
    base = text
    if text not in ACTIONS:
        m = _ENDPOINT_SUFFIX.match(text)
        if m and m.group(1) in ACTIONS:
            base = m.group(1)
            endpoint = endpoint if endpoint is not None else int(m.group(2))
    hit = ACTIONS.get(base)
    if hit is None:
        return text, None, endpoint
    return hit[0], hit[1], endpoint


def binding_from_zdo(source_ieee: str, entry: dict[str, Any]) -> dict[str, Any]:
    """One Binding Table Response entry → a stored binding (bindings.py shape)."""
    is_group = int(entry.get("destAddrMode", 0)) == ADDR_GROUP
    src = from_z2m(entry.get("sourceEui64")) or norm_ieee(source_ieee)
    out = {
        "sourceIeee": src,
        "sourceEndpoint": int(entry.get("sourceEndpoint", 1)),
        "clusterId": int(entry.get("clusterId", 0)),
        "isGroup": is_group,
    }
    if is_group:
        out["groupId"] = int(entry.get("dest", 0))
    else:
        out["targetIeee"] = from_z2m(entry.get("dest"))
        out["targetEndpoint"] = int(entry.get("destEndpoint", 1))
    return out


def endpoint_of_unique_id(unique_id: str) -> int | None:
    """The endpoint in a Zigbee2MQTT entity's unique id, if it names one.
    Zigbee2MQTT's unique ids are "<0xieee>_<object id>_<base topic>", and a
    multi-endpoint device's entities carry the endpoint's name in the object
    id ("0x…_light_l2_zigbee2mqtt"). Names like l2 or ep2 give the number;
    names like "left" don't, so None."""
    parts = str(unique_id or "").lower().split("_")
    for token in parts[1:-1]:
        m = re.fullmatch(r"(?:l|ep)(\d{1,3})", token)
        if m:
            return int(m.group(1))
    return None


def entity_matches_endpoint(unique_id: str, endpoint: Any) -> bool:
    """An entity belongs to this endpoint, or names none (single endpoint)."""
    if endpoint is None:
        return True
    ep = endpoint_of_unique_id(unique_id)
    return ep is None or ep == int(endpoint)


class RequestFailed(Exception):
    """Zigbee2MQTT answered with an error, or didn't answer."""


class Z2MBridge:
    """One Zigbee2MQTT instance, by its base topic."""

    def __init__(self, hass: HomeAssistant, base_topic: str = "zigbee2mqtt") -> None:
        self.hass = hass
        self.base = (base_topic or "zigbee2mqtt").rstrip("/")
        self.devices: dict[str, dict[str, Any]] = {}  # ieee → bridge/devices entry
        self.by_name: dict[str, str] = {}  # friendly name → ieee
        self.groups: dict[int, dict[str, Any]] = {}  # id → bridge/groups entry
        self.info: dict[str, Any] = {}
        self.states: dict[str, dict[str, Any]] = {}  # ieee → latest state message
        self._pending: dict[str, asyncio.Future] = {}
        self._counter = itertools.count()
        self._unsubs: list[Callable[[], None]] = []
        self.ready = asyncio.Event()
        # Listeners set by the features that use them.
        self.on_message: list[Callable[[str, dict[str, Any]], None]] = []  # every device message
        self.on_devices: list[Callable[[], None]] = []  # bridge/devices changed
        self.on_event: list[Callable[[str, str], None]] = []  # (type, ieee) from bridge/event

    # --- connection -----------------------------------------------------------------

    async def async_start(self) -> None:
        from homeassistant.components import mqtt

        if not await mqtt.async_wait_for_mqtt_client(self.hass):
            raise RequestFailed("Home Assistant's MQTT integration isn't connected")
        b = self.base
        self._unsubs = [
            await mqtt.async_subscribe(self.hass, f"{b}/bridge/devices", self._on_devices),
            await mqtt.async_subscribe(self.hass, f"{b}/bridge/groups", self._on_groups),
            await mqtt.async_subscribe(self.hass, f"{b}/bridge/info", self._on_info),
            await mqtt.async_subscribe(self.hass, f"{b}/bridge/event", self._on_bridge_event),
            await mqtt.async_subscribe(self.hass, f"{b}/bridge/response/#", self._on_response),
            await mqtt.async_subscribe(self.hass, f"{b}/#", self._on_any),
        ]

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    @staticmethod
    def _json(payload: Any) -> Any:
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        try:
            return json.loads(payload) if isinstance(payload, str) and payload else payload
        except ValueError:
            return payload

    @callback
    def _on_devices(self, msg: Any) -> None:
        data = self._json(msg.payload)
        if not isinstance(data, list):
            return
        self.devices = {from_z2m(d["ieee_address"]): d for d in data if isinstance(d, dict) and d.get("ieee_address")}
        self.by_name = {d.get("friendly_name"): ieee for ieee, d in self.devices.items() if d.get("friendly_name")}
        self.ready.set()
        for cb in list(self.on_devices):
            cb()

    @callback
    def _on_groups(self, msg: Any) -> None:
        data = self._json(msg.payload)
        if isinstance(data, list):
            self.groups = {int(g["id"]): g for g in data if isinstance(g, dict) and "id" in g}

    @callback
    def _on_info(self, msg: Any) -> None:
        data = self._json(msg.payload)
        if isinstance(data, dict):
            self.info = data

    @callback
    def _on_bridge_event(self, msg: Any) -> None:
        data = self._json(msg.payload)
        if not isinstance(data, dict):
            return
        ieee = from_z2m(((data.get("data") or {}).get("ieee_address")) or "")
        if ieee:
            for cb in list(self.on_event):
                cb(str(data.get("type") or ""), ieee)

    @callback
    def _on_response(self, msg: Any) -> None:
        data = self._json(msg.payload)
        if isinstance(data, dict):
            fut = self._pending.pop(str(data.get("transaction")), None)
            if fut is not None and not fut.done():
                fut.set_result(data)

    @callback
    def _on_any(self, msg: Any) -> None:
        topic = str(msg.topic)
        prefix = f"{self.base}/"
        if not topic.startswith(prefix):
            return
        name = topic[len(prefix) :]
        if name.startswith("bridge/") or name.endswith(("/set", "/get", "/availability")) or "/set/" in name:
            return
        ieee = self.by_name.get(name)
        if ieee is None:
            return
        data = self._json(msg.payload)
        if not isinstance(data, dict):
            return
        self.states[ieee] = {**self.states.get(ieee, {}), **{k: v for k, v in data.items() if k != "action"}}
        for cb in list(self.on_message):
            cb(ieee, data)
        action = data.get("action")
        if action:
            command, cluster, endpoint = press_from_action(action, data)
            self.hass.bus.async_fire(
                PRESS_EVENT,
                {"device_ieee": ieee, "command": command, "cluster_id": cluster, "endpoint_id": endpoint, "action": str(action)},
            )

    # --- what's known ---------------------------------------------------------------

    def coordinator(self) -> str | None:
        ieee = ((self.info.get("coordinator") or {}).get("ieee_address")) or next(
            (d.get("ieee_address") for d in self.devices.values() if d.get("type") == "Coordinator"), None
        )
        return from_z2m(ieee) if ieee else None

    def group_names(self) -> dict[int, str]:
        return {gid: g.get("friendly_name") or f"group {gid}" for gid, g in self.groups.items()}

    def group_members(self) -> dict[int, set[str]]:
        return {gid: {from_z2m(m.get("ieee_address")) for m in g.get("members") or []} for gid, g in self.groups.items()}

    def memberships(self, ieee: str) -> list[dict[str, Any]]:
        ieee = norm_ieee(ieee)
        out = []
        for gid, g in self.groups.items():
            for m in g.get("members") or []:
                if from_z2m(m.get("ieee_address")) == ieee:
                    out.append({"group_id": gid, "endpoint_id": int(m.get("endpoint") or 1), "name": g.get("friendly_name") or f"group {gid}"})
        return sorted(out, key=lambda g: (g["group_id"], g["endpoint_id"]))

    def nwk(self, ieee: str) -> int | None:
        d = self.devices.get(norm_ieee(ieee))
        n = d.get("network_address") if d else None
        return int(n) if isinstance(n, int) else None

    def name_of(self, ieee: str) -> str | None:
        d = self.devices.get(norm_ieee(ieee))
        return d.get("friendly_name") if d else None

    def ha_device(self, ieee: str) -> dr.DeviceEntry | None:
        """The Home Assistant device Zigbee2MQTT's discovery made for this address."""
        z = to_z2m(ieee)
        wanted = {("mqtt", f"zigbee2mqtt_{z}"), ("mqtt", f"zigbee2mqtt_bridge_{z}")}
        registry = dr.async_get(self.hass)
        for ident in wanted:
            if hasattr(registry, "async_get_device_by_identifier"):
                for entry in self.hass.config_entries.async_entries("mqtt"):
                    device = registry.async_get_device_by_identifier(ident, entry.entry_id)
                    if device is not None:
                        return device
            device = registry.async_get_device(identifiers={ident})
            if device is not None:
                return device
        return None

    # --- requests -------------------------------------------------------------------

    async def request(self, suffix: str, payload: dict[str, Any], timeout: float = REQUEST_TIMEOUT) -> Any:
        from homeassistant.components import mqtt

        transaction = f"znmi-{next(self._counter)}"
        fut: asyncio.Future = self.hass.loop.create_future()
        self._pending[transaction] = fut
        try:
            await mqtt.async_publish(self.hass, f"{self.base}/bridge/request/{suffix}", json.dumps({**payload, "transaction": transaction}))
            reply = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as err:
            raise RequestFailed(f"Zigbee2MQTT didn't answer {suffix}") from err
        finally:
            self._pending.pop(transaction, None)
        if reply.get("status") != "ok":
            raise RequestFailed(str(reply.get("error") or f"Zigbee2MQTT refused {suffix}"))
        return reply.get("data")

    async def zdo(self, ieee: str, cluster: int, params: list[Any], timeout: float = 20) -> tuple[Any, Any]:
        nwk = self.nwk(ieee)
        if nwk is None:
            raise RequestFailed(f"Zigbee2MQTT doesn't know {ieee}")
        data = await self.request(
            "action",
            {"action": "raw", "params": {"ieee_address": to_z2m(ieee), "network_address": nwk, "profile_id": ZDO_PROFILE, "cluster_key": cluster, "zdo_params": params}},
            timeout,
        )
        return (data[0], data[1] if len(data) > 1 else None) if isinstance(data, list) and data else (None, None)

    async def binding_table(self, ieee: str) -> tuple[list[dict[str, Any]], bool]:
        """(bindings, partial) read from the device itself."""
        out: list[dict[str, Any]] = []
        start, total = 0, None
        for _page in range(20):
            try:
                status, payload = await self.zdo(ieee, ZDO_BINDING_TABLE, [start])
            except RequestFailed:
                if not out:
                    raise
                return out, True
            if status != 0 or not isinstance(payload, dict):
                if not out:
                    raise RequestFailed(f"the device answered {ZDO_STATUS.get(status, status)}")
                return out, True
            total = payload.get("bindingTableEntries", 0)
            entries = payload.get("entryList") or []
            out.extend(binding_from_zdo(ieee, e) for e in entries)
            start += len(entries)
            if not entries or start >= total:
                break
        return out, False

    async def zdo_bind(self, unbind: bool, binding: dict[str, Any]) -> None:
        """A raw ZDO Bind/Unbind request, for targets Zigbee2MQTT doesn't know."""
        group = binding.get("groupId") if binding.get("isGroup") else None
        status, _ = await self.zdo(
            binding["sourceIeee"],
            ZDO_UNBIND if unbind else ZDO_BIND,
            [
                to_z2m(binding["sourceIeee"]),
                int(binding.get("sourceEndpoint") or 1),
                int(binding["clusterId"]),
                ADDR_GROUP if group is not None else ADDR_IEEE,
                "0x0000000000000000" if group is not None else to_z2m(binding.get("targetIeee")),
                int(group) if group is not None else 0,
                0 if group is not None else int(binding.get("targetEndpoint") or 1),
            ],
        )
        if status != 0:
            raise RequestFailed(f"the device answered {ZDO_STATUS.get(status, status)}")

    async def bind(self, binding: dict[str, Any], unbind: bool = False) -> None:
        """Through Zigbee2MQTT (so its own records stay right), or directly
        when it refuses because it doesn't know the target."""
        body: dict[str, Any] = {
            "from": to_z2m(binding["sourceIeee"]),
            "from_endpoint": int(binding.get("sourceEndpoint") or 1),
            "to": int(binding["groupId"]) if binding.get("isGroup") else to_z2m(binding.get("targetIeee")),
            "clusters": [int(binding["clusterId"])],
        }
        if not binding.get("isGroup") and binding.get("targetEndpoint") is not None:
            body["to_endpoint"] = int(binding["targetEndpoint"])
        if unbind:
            body["skip_disable_reporting"] = True
        try:
            data = await self.request("device/unbind" if unbind else "device/bind", body)
            if isinstance(data, dict) and data.get("failed"):
                raise RequestFailed(f"Zigbee2MQTT reported {'unbind' if unbind else 'bind'} failed")
        except RequestFailed as err:
            if re.search(r"does not exist|Nothing to (un)?bind|does not have endpoint", str(err), re.I):
                await self.zdo_bind(unbind, binding)
            else:
                raise

    async def set_values(self, ieee: str, values: dict[str, Any]) -> None:
        """Writes settings the way Zigbee2MQTT's frontend does: <name>/set."""
        from homeassistant.components import mqtt

        name = self.name_of(ieee)
        if not name:
            raise RequestFailed(f"Zigbee2MQTT doesn't know {ieee}")
        await mqtt.async_publish(self.hass, f"{self.base}/{name}/set", json.dumps(values))

    async def get_values(self, ieee: str, keys: list[str]) -> None:
        """Asks for current values (<name>/get); answers arrive as state messages."""
        from homeassistant.components import mqtt

        name = self.name_of(ieee)
        if name and keys:
            await mqtt.async_publish(self.hass, f"{self.base}/{name}/get", json.dumps({k: "" for k in keys}))


@callback
def get_bridge(hass: HomeAssistant) -> Z2MBridge | None:
    from .const import DOMAIN

    return hass.data.get(DOMAIN, {}).get("bridge")
