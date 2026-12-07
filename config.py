import json
import os
import sys

from dotenv import load_dotenv

load_dotenv()


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        print(f"ERROR: Required environment variable {name} is not set.", file=sys.stderr)
        sys.exit(1)
    return value


def _optional(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in ("1", "true", "yes")


UNIFI_HOST = _require("UNIFI_HOST").rstrip("/")
UNIFI_API_KEY = _optional("UNIFI_API_KEY")
UNIFI_USERNAME = _optional("UNIFI_USERNAME")
UNIFI_PASSWORD = _optional("UNIFI_PASSWORD")
UNIFI_SITE = _optional("UNIFI_SITE", "default")
UNIFI_CONTROLLER_TYPE = _optional("UNIFI_CONTROLLER_TYPE", "unifi-os").lower()
UNIFI_VERIFY_SSL = _bool("UNIFI_VERIFY_SSL", False)

if not UNIFI_API_KEY and not (UNIFI_USERNAME and UNIFI_PASSWORD):
    print(
        "ERROR: Either UNIFI_API_KEY or both UNIFI_USERNAME and UNIFI_PASSWORD must be set.",
        file=sys.stderr,
    )
    sys.exit(1)

TECHNITIUM_HOST = _require("TECHNITIUM_HOST").rstrip("/")
TECHNITIUM_TOKEN = _require("TECHNITIUM_TOKEN")
TECHNITIUM_TTL = int(_optional("TECHNITIUM_TTL", "300"))

_zone_map_raw = _require("NETWORK_ZONE_MAP")
try:
    NETWORK_ZONE_MAP: dict[str, str] = json.loads(_zone_map_raw)
except json.JSONDecodeError as e:
    print(f"ERROR: NETWORK_ZONE_MAP is not valid JSON: {e}", file=sys.stderr)
    sys.exit(1)

DEFAULT_ZONE = _optional("DEFAULT_ZONE")
SYNC_INTERVAL = int(_optional("SYNC_INTERVAL", "60"))
MANAGED_COMMENT = _optional("MANAGED_COMMENT", "managed-by-unifi-sync")
CLIENT_MAX_AGE_HOURS = int(_optional("CLIENT_MAX_AGE_HOURS", "48"))

HOSTNAME_SOURCE = _optional("HOSTNAME_SOURCE", "alias").lower()
if HOSTNAME_SOURCE not in ("alias", "hostname"):
    print(f"ERROR: HOSTNAME_SOURCE must be 'alias' or 'hostname' (got {HOSTNAME_SOURCE!r}).", file=sys.stderr)
    sys.exit(1)

LOG_LEVEL = _optional("LOG_LEVEL", "INFO").upper()
if LOG_LEVEL not in ("DEBUG", "INFO", "WARNING", "ERROR"):
    print(f"ERROR: LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR (got {LOG_LEVEL!r}).", file=sys.stderr)
    sys.exit(1)
