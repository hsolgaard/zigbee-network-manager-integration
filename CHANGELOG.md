# Changelog

## [1.20.3b1]

### Changed

- **Moving from the card on its own to the integration keeps your home as one home.** A newly installed integration
  that hasn't been shared under yet takes over, once, the installation ID the card kept in your browser before, so the
  Zigbee Capabilities Database doesn't count your earlier and later shares as two homes. An ID taken from ZHA Bindings
  Manager, made before 1.20.3b1, or already shared under, is never swapped. Bundles card 1.20.3b1.

## [1.20.2b1]

### Fixed

- Bundles card 1.20.2b1: "You could help the Zigbee community" recognises your own home's results when Home Assistant
  is opened over plain http (for example `http://<LAN IP>:8123`), so it no longer asks you to confirm what you already
  shared; and a request for a binding you already have says to check it and share, not to set it up.

## [1.20.1b1]

### Fixed

- Includes card 1.20.1b1: sharing a technical binding (Identify, firmware updates or poll control only) no longer asks
  "Does it work?". It's shared as accepted, and the community database doesn't count it as working. A testing
  request whose *what to test* repeats its question is shown once.

## [1.20.0b1]

### Added

- Includes card 1.20.0b1: *You could help the Zigbee community* on the Devices tab. Testing requests from the
  community database (a pair that works in only one home, a binding nobody has tried, results that disagree, a
  manufacturer's promised change) are matched against your own devices, firmware and bindings, in your browser,
  leaving out anything your home already counts towards or that would need a device you don't have. Your device list
  and installation ID aren't sent anywhere.

## [1.19.0b1]

### Changed

- Includes card 1.19.0b1: sharing to the community database no longer needs pasting. Big scans, binding reports and
  network reports are compressed to fit in the pre-filled GitHub link. Every share shows *What's shared*: a summary made
  from the data, what's never included, and *Show full data* with the exact JSON. When it's compressed, it says so, and
  zigbee.solgaard.uk/check.html shows what any compressed block contains.

## [1.18.7b1]

### Fixed

- Includes card 1.18.7b1: Zigbee2MQTT's own version ("Zigbee2MQTT 2.14.4"), which it reports for devices that don't
  report a firmware version of their own, is no longer shown or shared as the device's firmware.

## [1.18.6b1]

### Fixed

- Includes card 1.18.6b1: when sharing bindings, each answer lines up with its binding.

## [1.18.5b1]

### Added

- Includes card 1.18.5b1: the Devices tab and the share banner say when the community database is missing a device's
  model or firmware, with a Scan… that checks and shares it without leaving the tab.

## [1.18.3b1]

### Fixed

- Includes card 1.18.3b1: sharing bindings takes one click on Review, long reports are copied reliably (copy, then open
  the issue), and the finished screen can copy the report again.

## [1.18.2b1]

### Fixed

- Includes card 1.18.2b1: settings shared with a binding now carry the relay or button they belong to, so a device with a
  setting per relay (such as a SONOFF ZBM5-3C) is recorded correctly.

## [1.18.1b1]

### Changed

- Includes card 1.18.1b1: share a scan of devices not in the database without leaving the binding share, coloured answers when
  sharing bindings, and a clearer warning when an answer and lost-binding watching disagree (including devices bound
  to themselves).

## [1.18.0b1]

### Changed

- Includes card 1.18.0b1: sharing a binding now records each device's setup (quirk and settings such as detach relay), shared
  bindings can be changed or removed, there's no default answer, and a summary and a check against what was watched
  come before sharing.

## [1.17.1b1]

### Changed

- Includes card 1.17.1b1: firmware shown by name where a maker's numbering is known (SONOFF's 0x00001100 is 1.1.0), and a clearer
  result when checking the supported commands of a remote's button endpoints.

## [1.17.0b1]

### Changed

- Includes card 1.17.0b1: share your bindings with the community database (whether each device accepted the binding,
  and whether it works, for both devices), refused binds, Install… for firmware updates, "Not offered yet", a
  clearer Update column, and the Devices tab's chosen columns surviving a refresh.

## [1.16.0b1]

### Changed

- Includes card 1.16.0b1: firmware updates, should I install it? When Home Assistant offers a firmware update for a
  device (Zigbee2MQTT's update entities), the card says so (a notice, an Update column on the Devices tab, the
  device's side panel and the endpoints view) and shows what the community database found the update changes, from
  scans of both versions, plus what Zigbee2MQTT says it adds, marked as not yet confirmed by an owner.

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
