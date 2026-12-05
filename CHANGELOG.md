# Changelog

## [1.15.0b1]

First beta of Zigbee Network Manager, the Zigbee2MQTT build of ZHA Bindings Manager, as a Home Assistant
integration. Includes card 1.15.0b1.

### Added

- The card on a **Zigbee Network** page in the sidebar, with its data kept in Home Assistant (shared storage).
- **Watch for lost bindings**, with Put back, per-device automatic put-back, nightly checks and checks on a battery
  device's next press. Optional: **Also watch bindings to the coordinator**.
- **Replace a device**: plan, copy and confirm bindings and group memberships, then clean up the old device.
- **Device settings backups** from Zigbee2MQTT's exposed settings: view, restore, or apply to another device.
- **Address changes and missed presses**, **messages per device**, **bindings on device pages**, **logbook
  attribution** and **notices when a removed device still has bindings to it**.
