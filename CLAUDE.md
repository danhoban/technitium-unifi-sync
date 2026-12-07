# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this project does

A Python daemon that syncs UniFi network clients into Technitium DNS as A records (and optional PTR records). It polls the UniFi controller on a configurable interval, compares live client state to what it previously wrote in Technitium, and adds/updates/deletes only the records it owns. Ownership is tracked via the `comments` field on each DNS record — records without the managed tag are never touched.

## Running locally

```bash
pip install -r requirements.txt
cp .env.example .env   # fill in your values
python sync.py
```

## Docker

```bash
docker compose up --build
```

## Architecture

Five files, no frameworks:

- **`config.py`** — reads env vars / `.env` at import time; fails fast with a clear message if required vars are missing. All other modules import from here.
- **`unifi.py`** — `UnifiClient` fetches all known clients, cross-references live IPs from `stat/sta`, maps each client's `network_id` to a zone via `NETWORK_ZONE_MAP`, and returns a list of `ClientRecord(hostname, ip, zone, mac)`.
- **`technitium.py`** — `TechnitiumClient` reads/writes Technitium DNS via its HTTP API. `get_managed_records(zone)` returns only records tagged with `MANAGED_COMMENT`; `add_record` / `delete_record` pass `ptr=true` so Technitium also maintains the reverse zone.
- **`sync.py`** — `sync_once()` groups desired state by zone, diffs against existing managed records, and applies adds/updates/deletes. `main()` loops this on `SYNC_INTERVAL`.

## Key design decisions

**Ownership via `comments` field**: Technitium's A record `comments` field stores a tag string (`managed-by-unifi-sync` by default). On each sync, only records with this exact tag are considered for deletion or update. Manually created records are invisible to the script.

**IP resolution order**: For each client, live IP from `stat/sta` beats `fixed_ip` beats `last_ip`. Clients with no resolvable IP are skipped (logged at DEBUG).

**UniFi auth**: API key (`X-API-KEY` header, no session) is preferred. If only username/password is provided, the script logs in and keeps the session cookie + `X-CSRF-Token`; on a 401/403 it logs in again and retries once.

**Controller path**: UniFi OS (UDM/UCG) uses `/proxy/network/api/s/{site}/`; legacy uses `/api/s/{site}/`. Set `UNIFI_CONTROLLER_TYPE=legacy` if needed.

**Hostname choice**: `HOSTNAME_SOURCE=alias` (default) uses the UniFi alias (`name`) and falls back to the device-reported `hostname`; `=hostname` reverses this. Many IoT devices report identical hostnames (e.g. every TP-Link plug reports `HS110`), which is why the alias comes first.

**Hostname sanitisation**: Only the first label of an FQDN-style name is kept (`sb.server.hoban.uk` → `sb`), then it is lowercased and non-`[a-z0-9-]` chars replaced with hyphens. Clients whose name reduces to empty are skipped.

**Duplicate names**: If several clients map to the same name in a zone, the connected (then most recently seen) one wins; a warning naming the others is logged once per collision.

**Logging**: At `INFO`, each cycle logs one summary line plus one line per add/update/remove. Conflicts with manual records and duplicate names are warned about once per process, not every cycle. Errors are single-line; tracebacks only at `DEBUG`.

## Environment variables

See `.env.example` for the full list. The most important:

| Variable | Notes |
|---|---|
| `UNIFI_HOST` | Full URL, e.g. `https://192.168.1.1` |
| `UNIFI_API_KEY` | Preferred over username/password |
| `TECHNITIUM_HOST` | e.g. `http://192.168.1.2:5380` |
| `TECHNITIUM_TOKEN` | Non-expiring token from Technitium UI |
| `NETWORK_ZONE_MAP` | JSON: `{"LAN": "lan.local", "IoT": "iot.local"}` — network names are case-sensitive and must match UniFi exactly |
