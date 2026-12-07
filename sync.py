import logging
import time
from dataclasses import dataclass

import config
import technitium
import unifi

logging.basicConfig(
    level=config.LOG_LEVEL,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("sync")


def _log_error(msg: str, *args: object) -> None:
    """Log an error in one line; include the traceback only at DEBUG level."""
    logger.error(msg, *args, exc_info=logger.isEnabledFor(logging.DEBUG))


@dataclass
class ZoneResult:
    hosts: int = 0
    added: int = 0
    updated: int = 0
    deleted: int = 0
    conflicts: int = 0
    errors: int = 0
    read_failed: bool = False

    def describe(self) -> str:
        if self.read_failed:
            return "ERROR reading zone"
        parts = [f"{self.hosts} host{'' if self.hosts == 1 else 's'}"]
        changes = [
            f"{n} {label}"
            for n, label in (
                (self.added, "added"),
                (self.updated, "updated"),
                (self.deleted, "deleted"),
                (self.conflicts, "conflicts"),
                (self.errors, "errors"),
            )
            if n
        ]
        parts.append(", ".join(changes) if changes else "no changes")
        return ": ".join(parts)


def _zone_label(zone: str) -> str:
    """Name a zone by the UniFi network(s) that map to it, e.g. 'LAN (lan.local)'."""
    networks = [net for net, z in config.NETWORK_ZONE_MAP.items() if z == zone]
    if zone == config.DEFAULT_ZONE:
        networks.append("default")
    return f"{'/'.join(networks)} ({zone})" if networks else zone


def _sync_zone(dns: technitium.TechnitiumClient, zone: str, want: dict[str, str]) -> ZoneResult:
    result = ZoneResult(hosts=len(want))
    try:
        existing = dns.get_managed_records(zone)
    except Exception as e:
        _log_error("%s: failed to read records: %s", zone, e)
        result.read_failed = True
        return result

    to_add = want.keys() - existing.keys()
    to_delete = existing.keys() - want.keys()
    to_update = {h for h in want.keys() & existing.keys() if want[h] != existing[h]}

    # Each record change is isolated so one failure doesn't block the rest.
    for h in sorted(to_add):
        fqdn = f"{h}.{zone}"
        try:
            outcome = dns.add_record(h, zone, want[h])
        except Exception as e:
            _log_error("Failed to add %s -> %s: %s", fqdn, want[h], e)
            result.errors += 1
            continue
        if outcome == "conflict":
            result.conflicts += 1
            continue
        note = " (no PTR: no reverse zone)" if outcome == "added-no-ptr" else ""
        logger.info("Added %s -> %s%s", fqdn, want[h], note)
        result.added += 1

    for h in sorted(to_delete):
        fqdn = f"{h}.{zone}"
        try:
            dns.delete_record(h, zone, existing[h])
        except Exception as e:
            _log_error("Failed to delete %s -> %s: %s", fqdn, existing[h], e)
            result.errors += 1
            continue
        logger.info("Deleted %s (was %s)", fqdn, existing[h])
        result.deleted += 1

    for h in sorted(to_update):
        fqdn = f"{h}.{zone}"
        try:
            dns.delete_record(h, zone, existing[h])
            outcome = dns.add_record(h, zone, want[h])
        except Exception as e:
            _log_error("Failed to update %s from %s to %s: %s", fqdn, existing[h], want[h], e)
            result.errors += 1
            continue
        if outcome == "conflict":
            result.conflicts += 1
            continue
        logger.info("Updated %s: %s -> %s", fqdn, existing[h], want[h])
        result.updated += 1

    return result


def sync_once(unifi_client: unifi.UnifiClient, dns: technitium.TechnitiumClient) -> None:
    started = time.monotonic()
    clients = unifi_client.get_clients()

    desired: dict[str, dict[str, str]] = {}
    for c in clients:
        desired.setdefault(c.zone, {})[c.hostname] = c.ip

    # Always check every configured zone so records are cleaned up even when
    # no clients are currently mapped there (e.g. all aged out or renamed).
    zones_to_check: set[str] = set(config.NETWORK_ZONE_MAP.values())
    if config.DEFAULT_ZONE:
        zones_to_check.add(config.DEFAULT_ZONE)

    results = {zone: _sync_zone(dns, zone, desired.get(zone, {})) for zone in sorted(zones_to_check)}

    # One summary line per cycle, covering every network/zone.
    summary = "; ".join(f"{_zone_label(z)} {r.describe()}" for z, r in results.items())
    had_errors = any(r.errors or r.read_failed for r in results.values())
    logger.log(
        logging.WARNING if had_errors else logging.INFO,
        "Sync done in %.1fs: %s",
        time.monotonic() - started,
        summary,
    )


def main() -> None:
    if not config.UNIFI_VERIFY_SSL:
        logger.warning(
            "UNIFI_VERIFY_SSL is disabled — TLS certificates will not be verified. "
            "Set UNIFI_VERIFY_SSL=true if your controller has a valid certificate."
        )

    logger.info(
        "Starting unifi-technitium-sync (interval=%ds, zones=%s)",
        config.SYNC_INTERVAL,
        ", ".join(_zone_label(z) for z in sorted(set(config.NETWORK_ZONE_MAP.values()))),
    )
    unifi_client = unifi.UnifiClient()
    dns = technitium.TechnitiumClient()

    while True:
        try:
            sync_once(unifi_client, dns)
        except Exception as e:
            _log_error("Sync cycle failed: %s", e)
        time.sleep(config.SYNC_INTERVAL)


if __name__ == "__main__":
    main()
