# Technitium UniFi Sync

A self-hosted daemon that keeps Technitium DNS records in sync with devices on a UniFi network. It runs as a Docker container, polls the UniFi controller on a configurable interval, and automatically creates, updates, and removes DNS A records (and PTR records where a reverse zone exists) as devices appear and disappear from the network.

## Core Capabilities

The daemon maps UniFi network names to Technitium DNS zones, so devices on different VLANs are registered under separate domains (e.g. `lan.local`, `iot.local`). It tags every record it creates using Technitium's `comments` field, ensuring it never touches records created by hand. Each device is named from its UniFi alias (falling back to the hostname it reports), cut to the first label if it's a full domain name, and sanitised to be DNS-safe. If two devices in the same zone end up with the same name, the connected or most recently seen one wins and a warning names the others.

Only clients seen within a configurable window (default 48 hours) are registered — currently active clients always pass regardless of age. Network resolution uses a three-step fallback: live network name from the active client list, then `network_id` mapping from the network config, then subnet CIDR match against the IP address. This handles the common case where UniFi doesn't populate `network_id` on offline client profiles.

## Technical Requirements

- Technitium DNS Server with an API token
- UniFi controller (UDM, UCG, or legacy self-hosted)
- Docker, or Python 3.12+

## Setup

Create your `.env` file from the example and fill in your credentials:

```bash
cp .env.example .env
```

`NETWORK_ZONE_MAP` is a JSON object mapping UniFi network names to Technitium zone names. Network names must match exactly as shown in the UniFi UI (case-sensitive):

```
NETWORK_ZONE_MAP={"LAN": "lan.local", "IoT": "iot.local", "Servers": "servers.local"}
```

## Running with Docker (recommended)

A pre-built image is published to the GitHub Container Registry on every push to `main`.

**`docker-compose.yml`** (no clone required):
```yaml
services:
  unifi-sync:
    image: ghcr.io/danhoban/technitium-unifi-sync:latest
    restart: unless-stopped
    env_file: .env
```

```bash
docker compose up -d
```

To update to the latest version:
```bash
docker compose pull && docker compose up -d
```

To build locally from source instead:
```bash
# In docker-compose.yml, replace the image: line with:
#   build: .
docker compose up --build -d
```

## Running standalone

```bash
pip install -r requirements.txt
python sync.py
```

## Authentication

**UniFi:** For UniFi OS controllers (UDM/UCG), generate an API key under Settings → Control Plane and set `UNIFI_API_KEY`. For legacy self-hosted controllers, set `UNIFI_USERNAME` and `UNIFI_PASSWORD` with `UNIFI_CONTROLLER_TYPE=legacy`.

**Technitium:** Generate a non-expiring API token under Users & Authentication in the Technitium web UI and set `TECHNITIUM_TOKEN`.

## Security Notes

`UNIFI_VERIFY_SSL` defaults to `false` because most home UniFi setups use self-signed certificates. When disabled, a warning is logged on startup. If your controller has a valid certificate (e.g. via Let's Encrypt), set `UNIFI_VERIFY_SSL=true` to enable verification.

The Technitium API token is sent as a Bearer token over HTTP by default (port 5380). If your Technitium instance is accessible only on a trusted local network this is acceptable; if you've exposed it externally, configure HTTPS on the Technitium side.

## Configuration Reference

| Variable | Required | Default | Notes |
|---|---|---|---|
| `UNIFI_HOST` | Yes | — | e.g. `https://192.168.1.1` |
| `UNIFI_API_KEY` | Yes* | — | *Or use username + password |
| `UNIFI_USERNAME` | Yes* | — | *Legacy controllers |
| `UNIFI_PASSWORD` | Yes* | — | *Legacy controllers |
| `UNIFI_SITE` | No | `default` | UniFi site ID |
| `UNIFI_CONTROLLER_TYPE` | No | `unifi-os` | `unifi-os` or `legacy` |
| `UNIFI_VERIFY_SSL` | No | `false` | Set `true` for valid TLS certs |
| `TECHNITIUM_HOST` | Yes | — | e.g. `http://192.168.1.2:5380` |
| `TECHNITIUM_TOKEN` | Yes | — | Non-expiring API token |
| `TECHNITIUM_TTL` | No | `300` | TTL in seconds for created records |
| `NETWORK_ZONE_MAP` | Yes | — | JSON: `{"NetworkName": "zone.local"}` |
| `DEFAULT_ZONE` | No | — | Fallback zone for unmapped networks |
| `SYNC_INTERVAL` | No | `60` | Seconds between sync runs |
| `CLIENT_MAX_AGE_HOURS` | No | `48` | Ignore clients not seen within this window; `0` disables the filter |
| `MANAGED_COMMENT` | No | `managed-by-unifi-sync` | Tag written to DNS record comments |
| `HOSTNAME_SOURCE` | No | `alias` | `alias`: use the UniFi alias, falling back to the device hostname. `hostname`: the reverse |
| `LOG_LEVEL` | No | `INFO` | `INFO`: one summary line per cycle plus changes, conflicts and errors. `DEBUG`: per-client skip reasons and full tracebacks |

## Architecture

Four modules, no database:

- **`config.py`** — loads and validates all env vars at startup; exits immediately with a clear message if anything required is missing
- **`unifi.py`** — fetches all known clients and active sessions, resolves each client to a zone, and returns a filtered list of `ClientRecord(hostname, ip, zone)`
- **`technitium.py`** — reads and writes DNS records via the Technitium HTTP API; only operates on records tagged with `MANAGED_COMMENT`
- **`sync.py`** — diffs desired state against existing managed records per zone and applies adds, updates, and deletes; checks every configured zone on each cycle so orphaned records are removed even when no clients are currently mapped there

## Important Notes

PTR records are created automatically when a matching reverse zone exists in Technitium (e.g. `1.168.192.in-addr.arpa`). If no reverse zone exists, the A record is still created and its `Added` log line is marked `(no PTR: no reverse zone)` — no error is raised.

The application is designed for trusted local networks only.
