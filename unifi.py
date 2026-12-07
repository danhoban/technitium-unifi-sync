import ipaddress
import logging
import re
import time
from dataclasses import dataclass

import requests
import urllib3

import config

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)


@dataclass
class ClientRecord:
    hostname: str
    ip: str
    zone: str
    mac: str = ""


def _sanitise_hostname(raw: str) -> str | None:
    # A device that reports a full domain name (e.g. "sb.server.hoban.uk")
    # keeps only its first label ("sb").
    first = raw.strip().split(".", 1)[0]
    label = re.sub(r"[^a-z0-9-]", "-", first.lower()).strip("-")
    return label[:63].rstrip("-") or None


def _pick_hostname(client: dict) -> tuple[str | None, str]:
    """Choose the DNS label for a client.

    With HOSTNAME_SOURCE=alias (default) the alias set in UniFi wins and the
    device-reported hostname is the fallback; with =hostname it's the reverse.
    Returns (label or None, raw value considered).
    """
    alias = client.get("name") or ""
    reported = client.get("hostname") or ""
    order = (alias, reported) if config.HOSTNAME_SOURCE == "alias" else (reported, alias)
    for raw in order:
        if raw and (label := _sanitise_hostname(raw)):
            return label, raw
    return None, order[0] or order[1]


class UnifiClient:
    _PAGE_SIZE = 200
    _MAX_PAGES = 100  # hard stop so a misbehaving endpoint can never loop forever

    def __init__(self) -> None:
        self._session = requests.Session()
        self._session.verify = config.UNIFI_VERIFY_SSL

        if config.UNIFI_CONTROLLER_TYPE == "unifi-os":
            self._base = f"{config.UNIFI_HOST}/proxy/network/api/s/{config.UNIFI_SITE}"
            self._login_url = f"{config.UNIFI_HOST}/api/auth/login"
        else:
            self._base = f"{config.UNIFI_HOST}/api/s/{config.UNIFI_SITE}"
            self._login_url = f"{config.UNIFI_HOST}/api/login"

        self._authenticated = False
        # Name collisions already reported, so each is only warned about once.
        self._warned_duplicates: set[tuple[str, ...]] = set()

    def _ensure_auth(self) -> None:
        if self._authenticated:
            return
        if config.UNIFI_API_KEY:
            self._session.headers["X-API-KEY"] = config.UNIFI_API_KEY
            self._authenticated = True
            return

        resp = self._session.post(
            self._login_url,
            json={"username": config.UNIFI_USERNAME, "password": config.UNIFI_PASSWORD},
            timeout=10,
        )
        resp.raise_for_status()
        csrf = resp.headers.get("X-CSRF-Token")
        if csrf:
            self._session.headers["X-CSRF-Token"] = csrf
        self._authenticated = True
        logger.debug("Authenticated with UniFi controller via username/password")

    def _reset_auth(self) -> None:
        self._authenticated = False
        self._session.cookies.clear()
        self._session.headers.pop("X-CSRF-Token", None)

    def _request_page(self, path: str, params: dict | None) -> list[dict]:
        self._ensure_auth()
        url = f"{self._base}/{path}"
        resp = self._session.get(url, params=params, timeout=15)

        # Session cookies expire; with username/password auth, log in again and retry once.
        if resp.status_code in (401, 403) and not config.UNIFI_API_KEY:
            logger.debug("UniFi session rejected (HTTP %d) — re-authenticating", resp.status_code)
            self._reset_auth()
            self._ensure_auth()
            resp = self._session.get(url, params=params, timeout=15)

        resp.raise_for_status()

        # UniFi OS may rotate the CSRF token on any response.
        if updated := resp.headers.get("X-Updated-CSRF-Token"):
            self._session.headers["X-CSRF-Token"] = updated

        data = resp.json()
        if data.get("meta", {}).get("rc") != "ok":
            raise RuntimeError(f"UniFi API error on {path}: {data}")
        return data["data"]

    def _get(self, path: str, paginate: bool = False) -> list[dict]:
        if not paginate:
            return self._request_page(path, None)

        results: list[dict] = []
        seen: set[str] = set()
        start = 0
        for _ in range(self._MAX_PAGES):
            page = self._request_page(path, {"_limit": self._PAGE_SIZE, "_start": start})

            # A page larger than requested means the endpoint ignored _limit and
            # returned everything in one go.
            if len(page) > self._PAGE_SIZE:
                results = page
                break

            # Guard against endpoints that ignore _start and keep returning the
            # same page: stop as soon as a page brings nothing new.
            new_items = []
            for item in page:
                key = item.get("_id") or item.get("mac")
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                new_items.append(item)
            if not new_items:
                break

            results.extend(new_items)
            start += len(page)
            if len(page) < self._PAGE_SIZE:
                break
        else:
            logger.warning(
                "Stopped paging %s after %d pages (%d items); results may be incomplete",
                path, self._MAX_PAGES, len(results),
            )

        logger.debug("Fetched %d items from %s", len(results), path)
        return results

    def get_clients(self) -> list[ClientRecord]:
        netconf = self._get("rest/networkconf")
        network_map = {n["_id"]: n["name"] for n in netconf}

        subnet_map: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, str]] = []
        for n in netconf:
            if raw := n.get("ip_subnet", ""):
                try:
                    subnet_map.append((ipaddress.ip_network(raw, strict=False), n["name"]))
                except ValueError:
                    pass

        def _network_from_ip(ip: str) -> str:
            try:
                addr = ipaddress.ip_address(ip)
                for net, name in subnet_map:
                    if addr in net:
                        return name
            except ValueError:
                pass
            return ""

        known = self._get("rest/user", paginate=True)
        active_clients = self._get("stat/sta", paginate=True)
        active_ips: dict[str, str] = {c["mac"]: c["ip"] for c in active_clients if "ip" in c}
        active_network: dict[str, str] = {c["mac"]: c["network"] for c in active_clients if "network" in c}

        cutoff = (time.time() - config.CLIENT_MAX_AGE_HOURS * 3600) if config.CLIENT_MAX_AGE_HOURS > 0 else 0

        # (zone, hostname) -> candidates as (record, is_active, last_seen)
        candidates: dict[tuple[str, str], list[tuple[ClientRecord, bool, int]]] = {}
        for client in known:
            mac = client.get("mac", "")

            hostname, hostname_raw = _pick_hostname(client)
            if not hostname_raw:
                logger.debug("Skipping %s: no alias or hostname", mac)
                continue
            if not hostname:
                logger.debug("Skipping %s: name '%s' is not DNS-safe", mac, hostname_raw)
                continue

            is_active = mac in active_ips
            if not is_active and cutoff > 0:
                last_seen = client.get("last_seen", 0)
                if last_seen < cutoff:
                    logger.debug(
                        "Skipping %s (%s): last seen %dh ago (limit %dh)",
                        mac, hostname, int(time.time() - last_seen) // 3600, config.CLIENT_MAX_AGE_HOURS,
                    )
                    continue

            ip = active_ips.get(mac) or client.get("fixed_ip") or client.get("last_ip", "")
            if not ip:
                logger.debug("Skipping %s (%s): no IP available", mac, hostname)
                continue

            # Resolve network name: live stat/sta → network_id map → subnet CIDR match
            network_name = (
                active_network.get(mac)
                or network_map.get(client.get("network_id", ""), "")
                or _network_from_ip(ip)
            )
            zone = config.NETWORK_ZONE_MAP.get(network_name) or config.DEFAULT_ZONE
            if not zone:
                logger.debug("Skipping %s (%s): network '%s' not mapped to a zone", mac, hostname, network_name)
                continue

            record = ClientRecord(hostname=hostname, ip=ip, zone=zone, mac=mac)
            candidates.setdefault((zone, hostname), []).append(
                (record, is_active, client.get("last_seen", 0) or 0)
            )

        return [self._resolve_duplicates(zone, hostname, group) for (zone, hostname), group in candidates.items()]

    def _resolve_duplicates(
        self, zone: str, hostname: str, group: list[tuple[ClientRecord, bool, int]]
    ) -> ClientRecord:
        """Pick one client when several end up with the same name in a zone.

        Prefers a currently connected client, then the most recently seen one,
        and warns (once per collision) so the user can give the others an alias.
        """
        winner = max(group, key=lambda c: (c[1], c[2]))[0]
        if len(group) > 1:
            key = (zone, hostname, *sorted(c[0].mac for c in group))
            others = ", ".join(f"{c[0].mac} ({c[0].ip})" for c in group if c[0] is not winner)
            if key not in self._warned_duplicates:
                self._warned_duplicates.add(key)
                logger.warning(
                    "Duplicate name %s.%s: %d clients share it. Using %s (%s); skipping %s. "
                    "Give them unique aliases in UniFi to sync them all.",
                    hostname, zone, len(group), winner.mac, winner.ip, others,
                )
            else:
                logger.debug("Duplicate name %s.%s: still skipping %s", hostname, zone, others)
        return winner
