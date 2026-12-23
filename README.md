# Zigbee Network Manager (integration)

Zigbee Network Manager for **Zigbee2MQTT**, as a Home Assistant integration: the card, a sidebar page, and the features that need to run in the background.

> 📖 **[Guide](https://lab.solgaard.uk/zigbee-network-manager/)**

> **Beta.** Built from [ZHA Bindings Manager](https://github.com/hsolgaard/zha-bindings-manager-integration), which does the same for ZHA. Tell me what works and what doesn't in [Issues](https://github.com/hsolgaard/zigbee-network-manager-integration/issues).

## Why this exists

Zigbee is a really useful standard, but a lot of devices don't implement it fully, and binding is where it shows most: one remote works with a light directly, another accepts the binding and ignores it, a third only works through a group. This project is three connected parts, with three aims:

1. **Make binding easy.** [ZHA Bindings Manager](https://github.com/hsolgaard/zha-bindings-manager-integration) (ZHA) and [Zigbee Network Manager](https://github.com/hsolgaard/zigbee-network-manager-integration) (Zigbee2MQTT) let you create and see bindings, and spot problems in your network, without needing to know the Zigbee internals.
2. **Pool what owners find.** The [Zigbee Capabilities Database](https://zigbee.solgaard.uk) collects what happens in real homes, so you can see which devices actually work together before you buy or bind them. The [Zigbee Capabilities Scanner](https://github.com/hsolgaard/zigbee-capabilities-scanner) lets you contribute without either manager.
3. **Give manufacturers clear evidence.** When many homes report the same problem, it's hard to ignore. More in the [Guide](https://zigbee.solgaard.uk/guide.html#why).

## What it adds

Each one can be switched off under **Settings → Devices & services → Zigbee Network Manager → Configure**.

- **A Zigbee Network page in the sidebar** (admins only), running the card. No resource to add, and no stale browser copies after an update.
- **Shared storage.** The card's data (scans, floor plan, settings) is kept in Home Assistant: the same in every browser and on your phone, and included in Home Assistant's backups.
- **Watch for lost bindings.** Every read of a device's binding table is compared with what it had. A binding that disappears (a reset, a re-pair, a firmware update) is reported in the card and in Repairs, with a button to put it back. Per device you can have them put back automatically. Devices are checked every night, and battery devices on their next button press.
- **Replace a device.** Swapping a device for a new one: checks the new device can do the same job, copies the bindings to and from it and its group memberships, confirms each by reading it back, and then removes what still points at the old one. A sleeping remote gets its bindings at its next button press.
- **Device settings backups.** Each device's settings as Zigbee2MQTT lists them (power-on behaviour, LED indicator, detach relay …) are saved, can be viewed, restored after a re-pair, or applied to a replacement.
- **Address changes and missed presses.** A history of each device's network address, and a note when a remote's press doesn't reach a light it's bound to, to see whether address changes explain bindings that stop working.
- **Messages per device.** How many messages each device sends, so a device flooding the network stands out (Network tab).
- **Bindings on each device's page:** a Bindings sensor and a Rescan bindings button.
- **Also watch bindings to the coordinator** (off by default): also tells you when a device's bindings to the coordinator, the ones that send its readings to Home Assistant, go missing.
- **Logbook attribution** (off by default): "turned on by Hall remote (direct binding)".
- **A notice** when you remove a device that others are still bound to.

## What you need

- Zigbee2MQTT, connected to Home Assistant through Home Assistant's **MQTT integration**.
- Nothing else: everything goes through Home Assistant's MQTT connection.

## Install

1. HACS → ⋮ → **Custom repositories**. Add `https://github.com/hsolgaard/zigbee-network-manager-integration`, type **Integration**.
2. Download **Zigbee Network Manager** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Zigbee Network Manager**. Enter Zigbee2MQTT's base topic if you changed it (`zigbee2mqtt` otherwise).
4. Open **Zigbee Network** in the sidebar.

If you also installed the Zigbee Network Manager card from HACS, remove it: the integration includes the card. To use the card on your own dashboards, turn on **Load the card on every page** under Configure.

## How it works with Zigbee2MQTT

- Devices, groups and the coordinator come from Zigbee2MQTT's bridge topics.
- Binding tables are read from the devices themselves (a raw ZDO request through Zigbee2MQTT's `bridge/request/action`).
- Bindings are made and removed through Zigbee2MQTT's own `device/bind` and `device/unbind`, so its frontend stays in step. Where Zigbee2MQTT refuses (a target it no longer knows), the request goes to the device directly.
- A remote's `action` is how a press is seen: `on`, `off`, `toggle` (with `_l1`, `_l2` … or `action_endpoint` for the endpoint), and brightness and colour-temperature actions.
- Message counts are Zigbee2MQTT's state messages per device, not radio messages: Zigbee2MQTT may combine reports, and doesn't say which cluster a message was on.

## Licence

Released under the [GNU Affero General Public License v3.0](LICENSE). Copyright © 2026 Hans Solgaard.
