"""Zigbee Network Manager integration against Home Assistant's test harness,
with Home Assistant's MQTT mocked and Zigbee2MQTT's answers played in."""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.zigbee_network_manager.const import DOMAIN
from custom_components.zigbee_network_manager.settings_backup import settings_features
from custom_components.zigbee_network_manager.z2m import (
    PRESS_EVENT,
    binding_from_zdo,
    endpoint_of_unique_id,
    from_z2m,
    press_from_action,
    to_z2m,
)

PLUG = "a4:c1:38:00:00:00:00:02"
REMOTE = "a4:c1:38:00:00:00:00:03"
COORD = "00:12:4b:00:00:00:00:01"

DEVICES = [
    {"ieee_address": "0x00124b0000000001", "type": "Coordinator", "network_address": 0, "friendly_name": "Coordinator"},
    {
        "ieee_address": "0xa4c1380000000002",
        "type": "Router",
        "network_address": 34002,
        "friendly_name": "Desk plug",
        "power_source": "Mains (single phase)",
        "model_id": "S60ZBTPG",
        "manufacturer": "SONOFF",
        "software_build_id": "1.0.2",
        "definition": {
            "model": "S60ZBTPG",
            "exposes": [
                {"type": "switch", "features": [{"type": "binary", "name": "state", "property": "state", "access": 7}]},
                {"type": "enum", "name": "power_on_behavior", "property": "power_on_behavior", "access": 7, "category": "config", "values": ["off", "on", "previous"]},
                {"type": "binary", "name": "child_lock", "property": "child_lock", "access": 3, "category": "config"},
                {"type": "numeric", "name": "power", "property": "power", "access": 5},
            ],
        },
    },
    {"ieee_address": "0xa4c1380000000003", "type": "EndDevice", "network_address": 5000, "friendly_name": "Hall remote", "power_source": "Battery"},
]


def test_addresses_and_actions() -> None:
    assert from_z2m("0xA4C1380000000002") == PLUG
    assert to_z2m(PLUG) == "0xa4c1380000000002"
    assert press_from_action("toggle") == ("toggle", 6, None)
    assert press_from_action("on_l2") == ("on", 6, 2)
    assert press_from_action("brightness_move_up") == ("move_with_on_off", 8, None)
    assert press_from_action("off", {"action_endpoint": 3}) == ("off", 6, 3)
    assert press_from_action("single")[1] is None  # awake, but nothing to follow
    assert endpoint_of_unique_id("0xa4c1380000000002_light_l2_zigbee2mqtt") == 2
    assert endpoint_of_unique_id("0xa4c1380000000002_light_zigbee2mqtt") is None


def test_binding_from_zdo() -> None:
    b = binding_from_zdo(PLUG, {"sourceEui64": "0xa4c1380000000002", "sourceEndpoint": 1, "clusterId": 6, "destAddrMode": 3, "dest": "0x00124b0000000001", "destEndpoint": 1})
    assert b == {"sourceIeee": PLUG, "sourceEndpoint": 1, "clusterId": 6, "isGroup": False, "targetIeee": COORD, "targetEndpoint": 1}
    g = binding_from_zdo(PLUG, {"sourceEui64": "0xa4c1380000000002", "sourceEndpoint": 1, "clusterId": 6, "destAddrMode": 1, "dest": 5})
    assert g["isGroup"] and g["groupId"] == 5


def test_settings_features() -> None:
    feats = settings_features(DEVICES[1]["definition"])
    assert [f["property"] for f in feats] == ["power_on_behavior", "child_lock"]
    assert feats[0]["gettable"] and not feats[1]["gettable"]
    # Definitions without categories: writable outside a control counts.
    old = {"exposes": [{"type": "light", "features": [{"property": "brightness", "access": 7}]}, {"property": "led_indicator", "access": 7}]}
    assert [f["property"] for f in settings_features(old)] == ["led_indicator"]
    # A RODRET's only "config" feature is Identify, a write-only command.
    rodret = {"exposes": [{"type": "enum", "property": "identify", "access": 2, "category": "config", "values": ["identify"]}, {"type": "numeric", "property": "battery", "access": 5, "category": "diagnostic"}]}
    assert settings_features(rodret) == []


async def _setup(hass: HomeAssistant, mqtt_mock) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={"base_topic": "zigbee2mqtt"}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/devices", json.dumps(DEVICES))
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", json.dumps({"version": "2.14.4", "coordinator": {"ieee_address": "0x00124b0000000001", "type": "EmberZNet", "meta": {"revision": "9.1.1 [GA]"}}}))
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/groups", json.dumps([{"id": 5, "friendly_name": "Office", "members": [{"ieee_address": "0xa4c1380000000002", "endpoint": 1}]}]))
    await hass.async_block_till_done()
    return entry


async def test_setup_and_capabilities(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    await _setup(hass, mqtt_mock)
    bridge = hass.data[DOMAIN]["bridge"]
    assert bridge.coordinator() == COORD
    assert bridge.group_members() == {5: {PLUG}}
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/get_capabilities"})
    res = (await client.receive_json())["result"]
    assert res["available"] and res["system"] == "zigbee2mqtt"
    assert res["features"]["binding_watch"] and res["features"]["settings_backup"]
    assert res["features"]["replace"] is True and res["features"]["ota_server"] is False
    assert res["environment"] == {
        "system": "zigbee2mqtt",
        "ha_version": res["environment"]["ha_version"],
        "zigpy_version": "",
        "radio_type": "EmberZNet",
        "stack_version": "2.14.4",
        "coordinator_firmware": "9.1.1 [GA]",
    }
    assert len(res["installation_id"]) == 16


async def test_shared_storage_round_trip(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    await _setup(hass, mqtt_mock)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/save_state", "card_id": "znm", "state": {"filters": {"routers": True}}})
    saved = (await client.receive_json())["result"]
    await client.send_json({"id": 2, "type": f"{DOMAIN}/get_state", "card_id": "znm"})
    got = (await client.receive_json())["result"]
    assert got["updated_at"] == saved["updated_at"] and got["state"] == {"filters": {"routers": True}}


async def test_installation_id_follows_zha_bindings_manager(hass: HomeAssistant, mqtt_mock, hass_storage) -> None:
    hass_storage["zha_bindings_manager.installation"] = {"version": 1, "key": "zha_bindings_manager.installation", "data": {"id": "699535ec27245636"}}
    await _setup(hass, mqtt_mock)
    from custom_components.zigbee_network_manager.installation import async_installation_id

    assert await async_installation_id(hass) == "699535ec27245636"
    # ZHA Bindings Manager's ID is the home's already: the card can't swap it (1.20.3b1).
    from custom_components.zigbee_network_manager.installation import async_adopt_installation_id

    res = await async_adopt_installation_id(hass, "0123456789abcdef")
    assert res == {"adopted": False, "installation_id": "699535ec27245636", "reason": "in_use"}


async def test_a_new_install_takes_over_the_cards_id_once(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    await _setup(hass, mqtt_mock)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/get_capabilities"})
    caps = (await client.receive_json())["result"]
    assert caps["features"]["adopt_installation_id"] is True
    await client.send_json({"id": 2, "type": f"{DOMAIN}/adopt_installation_id", "installation_id": "0123456789abcdef"})
    assert (await client.receive_json())["result"] == {"adopted": True, "installation_id": "0123456789abcdef"}
    await client.send_json({"id": 3, "type": f"{DOMAIN}/adopt_installation_id", "installation_id": "fedcba9876543210"})
    assert (await client.receive_json())["result"]["reason"] == "in_use"


async def test_an_id_shared_under_is_kept(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    await _setup(hass, mqtt_mock)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/installation_id_shared"})
    assert (await client.receive_json())["success"]
    await client.send_json({"id": 2, "type": f"{DOMAIN}/adopt_installation_id", "installation_id": "0123456789abcdef"})
    assert (await client.receive_json())["result"]["adopted"] is False


async def test_action_becomes_a_press(hass: HomeAssistant, mqtt_mock) -> None:
    await _setup(hass, mqtt_mock)
    seen = []
    hass.bus.async_listen(PRESS_EVENT, lambda e: seen.append(dict(e.data)))
    async_fire_mqtt_message(hass, "zigbee2mqtt/Hall remote", json.dumps({"action": "toggle", "battery": 90}))
    async_fire_mqtt_message(hass, "zigbee2mqtt/Hall remote/availability", "online")
    await hass.async_block_till_done()
    assert seen == [{"device_ieee": REMOTE, "command": "toggle", "cluster_id": 6, "endpoint_id": None, "action": "toggle"}]
    # Messages per device count it too.
    snap = hass.data[DOMAIN]["activity"].snapshot()
    assert sum(snap["by_device"][REMOTE]["per_minute"]) == 1


def _answer(table: dict[str, list]):
    """Plays Zigbee2MQTT: answers each request published to it."""

    async def request(self, suffix, payload, timeout=30):
        table.setdefault("_sent", []).append((suffix, payload))
        handler = table.get(suffix)
        if callable(handler):
            return handler(payload)
        return handler

    return patch("custom_components.zigbee_network_manager.z2m.Z2MBridge.request", request)


async def test_rescan_and_put_back(hass: HomeAssistant, mqtt_mock) -> None:
    await _setup(hass, mqtt_mock)
    data = hass.data[DOMAIN]["device_bindings"]
    watch = hass.data[DOMAIN]["watch"]
    full = {"bindingTableEntries": 2, "startIndex": 0, "entryList": [
        {"sourceEui64": "0xa4c1380000000002", "sourceEndpoint": 1, "clusterId": 6, "destAddrMode": 3, "dest": "0x00124b0000000001", "destEndpoint": 1},
        {"sourceEui64": "0xa4c1380000000002", "sourceEndpoint": 1, "clusterId": 6, "destAddrMode": 1, "dest": 5},
    ]}
    lost_one = {"bindingTableEntries": 1, "startIndex": 0, "entryList": full["entryList"][:1]}
    state = {"table": full}
    table = {"action": lambda p: [0, state["table"]], "device/bind": lambda p: (state.__setitem__("table", full), {"failed": []})[1]}
    with _answer(table):
        assert await data.async_rescan(PLUG) == 2
        watch._apply_read(PLUG, __import__("custom_components.zigbee_network_manager.bindings", fromlist=["x"]).relationship_map(data.scans[PLUG]["bindings"], data.coordinator), "scan")
        state["table"] = lost_one
        lost = await watch.async_check_device(PLUG, "check")
        assert len(lost) == 1 and lost[0]["isGroup"] and lost[0]["groupId"] == 5
        res = await watch.async_put_back(PLUG)
    assert res["status"] == "put_back"
    bind = [p for s, p in table["_sent"] if s == "device/bind"][0]
    assert bind == {"from": "0xa4c1380000000002", "from_endpoint": 1, "to": 5, "clusters": [6]}


async def test_settings_backup_and_restore(hass: HomeAssistant, mqtt_mock) -> None:
    await _setup(hass, mqtt_mock)
    settings = hass.data[DOMAIN]["settings"]
    settings.read_wait = 0
    async_fire_mqtt_message(hass, "zigbee2mqtt/Desk plug", json.dumps({"state": "ON", "power_on_behavior": "previous", "child_lock": "UNLOCK", "power": 3}))
    await hass.async_block_till_done()
    snap = await settings.async_snapshot(PLUG)
    attrs = snap["endpoints"]["1"]["0x0000"]["attributes"]
    assert {a["property"]: a["value"] for a in attrs.values()} == {"power_on_behavior": "previous", "child_lock": "UNLOCK"}
    # The device is reset: power-on behaviour back to "on".
    async_fire_mqtt_message(hass, "zigbee2mqtt/Desk plug", json.dumps({"power_on_behavior": "on"}))
    await hass.async_block_till_done()
    plan = await settings.async_plan(snap, PLUG)
    rows = {r["property"]: r for r in plan["rows"]}
    assert rows["power_on_behavior"]["state"] == "differs" and rows["child_lock"]["state"] == "same"
    published = []

    async def fake_set(self, ieee, values):
        published.append((ieee, values))
        async_fire_mqtt_message(hass, "zigbee2mqtt/Desk plug", json.dumps(values))

    with patch("custom_components.zigbee_network_manager.z2m.Z2MBridge.set_values", fake_set):
        res = await settings.async_apply(PLUG, [{"endpoint": 1, "cluster": 0, "attribute": 0, "property": "power_on_behavior", "value": "previous"}])
    assert published == [(PLUG, {"power_on_behavior": "previous"})]
    assert res["results"][0]["result"] == "restored" and res["restored"] == 1


async def test_address_change_recorded(hass: HomeAssistant, mqtt_mock) -> None:
    await _setup(hass, mqtt_mock)
    ev = hass.data[DOMAIN]["evidence"]
    moved = [dict(d) for d in DEVICES]
    moved[1]["network_address"] = 0x1234
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/event", json.dumps({"type": "device_announce", "data": {"ieee_address": "0xa4c1380000000002"}}))
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/devices", json.dumps(moved))
    await hass.async_block_till_done()
    hist = ev.addresses[PLUG]
    assert [h["nwk"] for h in hist][-2:] == ["0x84d2", "0x1234"] and hist[-1]["seen"] == "joined"


async def test_config_flow_asks_base_topic(hass: HomeAssistant, mqtt_mock) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"base_topic": "/my-zigbee/"})
    assert result["type"] == "create_entry" and result["data"] == {"base_topic": "my-zigbee"}


async def test_bindings_on_the_device_page(hass: HomeAssistant, mqtt_mock) -> None:
    mqtt_entry = hass.config_entries.async_entries("mqtt")[0]
    reg = dr.async_get(hass)
    plug = reg.async_get_or_create(config_entry_id=mqtt_entry.entry_id, identifiers={("mqtt", "zigbee2mqtt_0xa4c1380000000002")}, name="Desk plug")
    reg.async_get_or_create(config_entry_id=mqtt_entry.entry_id, identifiers={("mqtt", "zigbee2mqtt_0xa4c1380000000003")}, name="Hall remote")
    await _setup(hass, mqtt_mock)
    data = hass.data[DOMAIN]["device_bindings"]
    table = {"action": lambda p: [0, {"bindingTableEntries": 1, "startIndex": 0, "entryList": [
        {"sourceEui64": "0xa4c1380000000003", "sourceEndpoint": 1, "clusterId": 6, "destAddrMode": 3, "dest": "0xa4c1380000000002", "destEndpoint": 1}]}]}
    with _answer(table):
        await data.async_rescan(REMOTE)
    await hass.async_block_till_done()
    assert data.exposed == {PLUG, REMOTE}
    from homeassistant.helpers import entity_registry as er

    ents = [e for e in er.async_entries_for_device(er.async_get(hass), plug.id) if e.platform == DOMAIN]
    assert {e.domain for e in ents} == {"sensor", "button"}
    state = hass.states.get(next(e.entity_id for e in ents if e.domain == "sensor"))
    assert state.attributes["controlled_by"] and state.attributes["shown_by"] == "Zigbee Network Manager"


NEW_PLUG = "a4:c1:38:00:00:00:00:04"


async def test_replace_a_device(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    await _setup(hass, mqtt_mock)
    eps_plug = {"1": {"clusters": {"input": ["genBasic", "genGroups", "genOnOff"], "output": ["genOta"]}}}
    devices = [dict(d) for d in DEVICES]
    devices[1]["endpoints"] = eps_plug
    devices[2]["endpoints"] = {"1": {"clusters": {"input": ["genBasic"], "output": ["genOnOff", "genLevelCtrl"]}}}
    devices.append({"ieee_address": "0xa4c1380000000004", "type": "Router", "network_address": 4000, "friendly_name": "New plug", "endpoints": eps_plug})
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/devices", json.dumps(devices))
    await hass.async_block_till_done()
    from custom_components.zigbee_network_manager.replace import clusters_from_z2m

    assert {"endpoint_id": 1, "id": 6, "type": "in"} in clusters_from_z2m(devices[1])
    data = hass.data[DOMAIN]["device_bindings"]
    remote_to_old = {"sourceIeee": REMOTE, "sourceEndpoint": 1, "clusterId": 6, "isGroup": False, "targetIeee": PLUG, "targetEndpoint": 1}
    data.scans[REMOTE] = {"at": "2026-12-05T00:00:00+00:00", "bindings": [remote_to_old]}
    await data.async_refresh()
    state = {"remote": [remote_to_old]}

    def table_for(payload):
        entries = [
            {"sourceEui64": to_z2m(b["sourceIeee"]), "sourceEndpoint": b["sourceEndpoint"], "clusterId": b["clusterId"], "destAddrMode": 3, "dest": to_z2m(b["targetIeee"]), "destEndpoint": b["targetEndpoint"]}
            for b in state["remote"]
        ]
        return [0, {"bindingTableEntries": len(entries), "startIndex": 0, "entryList": entries}]

    def bind(payload):
        state["remote"].append({**remote_to_old, "targetIeee": from_z2m(payload["to"])})
        return {"failed": []}

    def unbind(payload):
        state["remote"] = [b for b in state["remote"] if to_z2m(b["targetIeee"]) != payload["to"]]
        return {"failed": []}

    table = {"action": table_for, "device/bind": bind, "device/unbind": unbind}
    client = await hass_ws_client(hass)
    with _answer(table):
        await client.send_json({"id": 1, "type": f"{DOMAIN}/replace_plan", "old_ieee": PLUG, "new_ieee": NEW_PLUG})
        plan = (await client.receive_json())["result"]
        kinds = sorted(i["kind"] for i in plan["items"])
        assert kinds == ["controlled_by", "group"] and plan["verdict"] == "all" and plan["old_in_zha"]
        ids = [i["id"] for i in plan["items"]]
        await client.send_json({"id": 2, "type": f"{DOMAIN}/replace_run", "plan_id": plan["plan_id"], "items": ids})
        run = (await client.receive_json())["result"]
        binding_item = next(i["id"] for i in plan["items"] if i["kind"] == "controlled_by")
        assert run["results"] == {binding_item: "confirmed"}
        await client.send_json({"id": 3, "type": f"{DOMAIN}/replace_cleanup", "plan_id": plan["plan_id"], "unbind_old": True})
        done = (await client.receive_json())["result"]
    assert done == {"unbound": [REMOTE], "failed": []}
    sent = {s: p for s, p in table["_sent"] if s.startswith("device/")}
    assert sent["device/bind"]["to"] == "0xa4c1380000000004"
    assert sent["device/unbind"]["to"] == "0xa4c1380000000002" and sent["device/unbind"]["skip_disable_reporting"]
