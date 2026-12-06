"""Constants for the Zigbee Network Manager integration.

Zigbee Network Manager is ZHA Bindings Manager for Zigbee2MQTT. This
integration ships its card, serves it with a sidebar page, keeps its data in
Home Assistant (so it's in Home Assistant's backups and the same in every
browser), and runs the background features: the lost-bindings watch,
device settings backups, messages per device, address changes and missed
presses, and logbook attribution. It talks to Zigbee2MQTT through Home
Assistant's MQTT integration (z2m.py).

Most of the code is ported from ZHA Bindings Manager's integration
(hsolgaard/zha-bindings-manager-integration), with the ZHA-specific parts
replaced; module docstrings say where.
"""

DOMAIN = "zigbee_network_manager"

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}/state"

# Kept equal to manifest.json "version" and to the bundled card's version.
BACKEND_VERSION = "1.16.0b1"

TITLE = "Zigbee Network Manager"
OLD_TITLE = None

# Frontend
CARD_FILENAME = "zigbee-network-manager.js"
CARD_URL = f"/{DOMAIN}/{CARD_FILENAME}"
PANEL_URL_PATH = "zigbee-network-manager"


def device_link_path(ieee: str) -> str:
    """The card's page opened on one device."""
    return f"/{PANEL_URL_PATH}?device={ieee}"


PANEL_COMPONENT = "zigbee-network-manager-panel"
PANEL_TITLE = "Zigbee Network"
PANEL_ICON = "mdi:graph-outline"
HACS_CARD_URL_FRAGMENT = "/hacsfiles/zigbee-network-manager/"

# Setup
CONF_BASE_TOPIC = "base_topic"
DEFAULT_BASE_TOPIC = "zigbee2mqtt"

# Options (Settings → Devices & services → Zigbee Network Manager → Configure)
OPT_SIDEBAR_PANEL = "sidebar_panel"
OPT_LOAD_EVERYWHERE = "load_card_everywhere"
OPT_SHARED_STORAGE = "shared_storage"
OPT_REMOVAL_NOTICES = "removal_notices"
OPT_DEVICE_PAGE = "device_page_bindings"
OPT_WATCH = "binding_watch"
OPT_WATCH_COORDINATOR = "watch_coordinator_bindings"
OPT_LOGBOOK = "logbook_attribution"
OPT_EXPERIMENTAL = "experimental_features"
OPT_EVIDENCE = "record_evidence"
OPT_LQI_GOOD = "lqi_good"
OPT_LQI_WEAK = "lqi_weak"
LQI_GOOD_DEFAULT = 150
LQI_WEAK_DEFAULT = 80
DEFAULT_OPTIONS = {
    OPT_SIDEBAR_PANEL: True,
    OPT_LOAD_EVERYWHERE: False,
    OPT_SHARED_STORAGE: True,
    OPT_REMOVAL_NOTICES: True,
    OPT_DEVICE_PAGE: True,
    OPT_WATCH: True,
    OPT_WATCH_COORDINATOR: False,
    OPT_LOGBOOK: False,
    # Messages per device (the Network tab); the tab itself needs no option.
    OPT_EXPERIMENTAL: True,
    OPT_EVIDENCE: True,
    OPT_LQI_GOOD: LQI_GOOD_DEFAULT,
    OPT_LQI_WEAK: LQI_WEAK_DEFAULT,
}

SIGNAL_BINDINGS_UPDATED = f"{DOMAIN}_bindings_updated"
PLATFORMS = ["sensor", "button"]

ISSUE_CARD_INSTALLED_TWICE = "card_installed_twice"
