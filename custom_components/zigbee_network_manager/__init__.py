"""Zigbee Network Manager: the integration (Zigbee2MQTT).

Includes the Zigbee Network Manager card and adds, each switchable in
Configure:
  - a "Zigbee Network" sidebar page (admins only) running the card,
  - loading the card on every page, for use on your own dashboards,
  - shared storage, so the card's data is the same in every browser and is
    part of Home Assistant's backups,
  - a notice when a removed device still has bindings pointing to it,
  - bindings on each bound device's own page: a "Bindings" sensor and a
    "Rescan bindings" button,
  - watching for lost bindings, with Put back (automatically per device if
    chosen), in the card and in Repairs,
  - logbook entries naming the remote that switched a light over a direct
    binding (off by default),
  - device settings backups: each device's Zigbee2MQTT settings saved,
    viewable, restorable after a re-pair and applicable to another device,
  - address changes and missed presses, and messages per device.

Everything goes through Home Assistant's MQTT connection to Zigbee2MQTT
(z2m.py). Removing this integration doesn't delete anything the card saved
in a browser.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .card_frontend import async_setup_frontend, async_unload_frontend
from .const import (
    CONF_BASE_TOPIC,
    DEFAULT_BASE_TOPIC,
    DOMAIN,
    OPT_DEVICE_PAGE,
    OPT_EVIDENCE,
    OPT_EXPERIMENTAL,
    OPT_LOGBOOK,
    OPT_REMOVAL_NOTICES,
    OPT_WATCH, OPT_WATCH_COORDINATOR,
    PLATFORMS,
)
from .device_bindings import DeviceBindings
from .options import options_from
from .removal_watch import async_setup_removal_watch
from .websocket_api import async_register_websocket_commands
from .z2m import RequestFailed, Z2MBridge

_LOGGER = logging.getLogger(__name__)
FEATURES = ("device_bindings", "replacer", "settings", "evidence", "watch", "attribution", "activity")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Zigbee Network Manager from a config entry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if not domain_data.get("ws_registered"):
        async_register_websocket_commands(hass)
        domain_data["ws_registered"] = True

    bridge = Z2MBridge(hass, entry.data.get(CONF_BASE_TOPIC) or DEFAULT_BASE_TOPIC)
    try:
        await bridge.async_start()
    except RequestFailed as err:
        raise ConfigEntryNotReady(str(err)) from err
    domain_data["bridge"] = bridge
    entry.async_on_unload(bridge.async_stop)

    options = options_from(entry)
    await async_setup_frontend(hass, options)

    if options[OPT_REMOVAL_NOTICES]:
        entry.async_on_unload(async_setup_removal_watch(hass))

    for key in FEATURES:
        domain_data.pop(key, None)
    domain_data["platforms_loaded"] = False
    if options[OPT_EXPERIMENTAL]:
        from .activity import ActivityCounter

        activity = ActivityCounter(hass)
        domain_data["activity"] = activity
        entry.async_on_unload(activity.async_start())
    if options[OPT_DEVICE_PAGE] or options[OPT_WATCH] or options[OPT_LOGBOOK] or options[OPT_EVIDENCE]:
        device_bindings = DeviceBindings(hass)
        domain_data["device_bindings"] = device_bindings
        await device_bindings.async_load()
        entry.async_on_unload(device_bindings.async_start())
        from .replace import Replacer
        from .settings_backup import SettingsBackup

        domain_data["replacer"] = Replacer(hass, device_bindings)

        settings = SettingsBackup(hass, device_bindings)
        await settings.async_load()
        domain_data["settings"] = settings
        entry.async_on_unload(settings.async_start())
        if options[OPT_WATCH]:
            from .watch import BindingWatch

            watch = BindingWatch(hass, device_bindings)
            watch.watch_coordinator = bool(options[OPT_WATCH_COORDINATOR])
            await watch.async_load()
            domain_data["watch"] = watch
            entry.async_on_unload(watch.async_start())
        if options[OPT_EVIDENCE]:
            from .evidence import Evidence

            evidence = Evidence(hass, device_bindings)
            await evidence.async_load()
            domain_data["evidence"] = evidence
            entry.async_on_unload(evidence.async_start())
        if options[OPT_LOGBOOK]:
            from .attribution import BindingAttribution

            attribution = BindingAttribution(hass, device_bindings)
            domain_data["attribution"] = attribution
            entry.async_on_unload(attribution.async_start())
        if options[OPT_DEVICE_PAGE]:
            await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
            domain_data["platforms_loaded"] = True

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry. Websocket commands and the static file path
    stay registered for the life of the process (Home Assistant can't
    unregister either)."""
    async_unload_frontend(hass)
    domain_data = hass.data.get(DOMAIN, {})
    for key in FEATURES:
        domain_data.pop(key, None)
    domain_data.pop("bridge", None)
    if domain_data.pop("platforms_loaded", False):
        return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    return True
