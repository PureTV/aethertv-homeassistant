"""Constants for the AetherTV Home Assistant integration (v1 Beta)."""

DOMAIN = "aethertv"

CONF_HOST = "host"
CONF_PORT = "port"
CONF_TOKEN = "token"
CONF_DEVICE_ID = "device_id"
CONF_REMOTE_ENTITY = "remote_entity"
CONF_PACKAGE_NAME = "package_name"

DEFAULT_PORT = 8765
DEFAULT_REMOTE_ENTITY = "remote.shield"
DEFAULT_PACKAGE_NAME = "com.aethertv.app"

HEADER_TOKEN = "X-Aether-Token"
STOP_RELEASE_DELAY_SEC = 0.4
PING_TIMEOUT_SEC = 1.5
REQUEST_TIMEOUT_SEC = 8.0
WAKE_POLL_MAX_SEC = 12.0
WAKE_POLL_INTERVAL_SEC = 0.5
