import logging
import time
from dataclasses import dataclass

import config
import technitium
import unifi

# Compact, aligned format for `docker logs`: no module names, fixed-width level.
logging.basicConfig(
    level=config.LOG_LEVEL,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("sync")

# (zone, hostname) clashes with manual records already reported, so each is
# only warned about once per process rather than every cycle.
_warned_conflicts: set[tuple[str, str]] = set()


def _log_error(msg: str, *args: object) -> None:
    """Log an error in one line; include the traceback only at DEBUG level."""
    logger.error(msg, *args, exc_info=logger.isEnabledFor(logging.DEBUG))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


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
            return "ERROR, couldn't read zone"
        parts = [_plural(self.hosts, "host")]
        if self.added:
            parts.append(f"{self.added} added")
        if self.updated:
            parts.append(f"{self.updated} updated")
        if self.deleted:
            parts.append(f"{self.deleted} removed")
        if self.conflicts:
            parts.append(_plural(self.conflicts, "conflict"))
        if self.errors:
            parts.append(_plural(self.errors, "error"))
        return ", ".join(parts)


def _networks_for(zone: str) -> str:
    """Name a zone by the UniFi network(s) that map to it, falling back to the zone."""
    networks = [net for net, z in config.NETWORK_ZONE_MAP.items() if z == zone]
    if zone == config.DEFAULT_ZONE:
        networks.append("(default)")
    return "/".join(networks) or zone


def _sync_zone(dns: technitium.TechnitiumClient, zone: str, want: dict[str, str]) -> ZoneResult:
    result = ZoneResult(hosts=len(want))
    conflicts: list[str] = []
    try:
        existing = dns.get_managed_records(zone)
    except Exception as e:
        _log_error("Couldn't read zone %s: %s", zone, e)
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
            conflicts.append(h)
            continue
        note = "  (no PTR: no reverse zone)" if outcome == "added-no-ptr" else ""
        logger.info("Added     %s -> %s%s", fqdn, want[h], note)
        result.added += 1

    for h in sorted(to_delete):
        fqdn = f"{h}.{zone}"
        try:
            dns.delete_record(h, zone, existing[h])
        except Exception as e:
            _log_error("Failed to remove %s -> %s: %s", fqdn, existing[h], e)
            result.errors += 1
            continue
        logger.info("Removed   %s  (was %s)", fqdn, existing[h])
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
            conflicts.append(h)
            continue
        logger.info("Updated   %s  %s -> %s", fqdn, existing[h], want[h])
        result.updated += 1

    new_conflicts = sorted(h for h in conflicts if (zone, h) not in _warned_conflicts)
    if new_conflicts:
        _warned_conflicts.update((zone, h) for h in new_conflicts)
        names = ", ".join(new_conflicts)
        if len(new_conflicts) == 1:
            logger.warning("Conflict  %s: %s already has a manual record, leaving it alone", zone, names)
        else:
            logger.warning(
                "Conflict  %s: %d names already have manual records, leaving them alone: %s",
                zone, len(new_conflicts), names,
            )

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

    # One summary line per cycle, e.g.
    #   Sync OK (0.3s) | tilehouse-iot: 26 hosts, 6 added | tilehouse-lan: 11 hosts
    errors = sum(r.errors + r.read_failed for r in results.values())
    status = f"Sync finished with {_plural(errors, 'error')}" if errors else "Sync OK"
    summary = " | ".join(f"{_networks_for(z)}: {r.describe()}" for z, r in results.items())
    logger.log(
        logging.WARNING if errors else logging.INFO,
        "%s (%.1fs) | %s",
        status,
        time.monotonic() - started,
        summary,
    )


def main() -> None:
    zones = sorted(set(config.NETWORK_ZONE_MAP.values()) | ({config.DEFAULT_ZONE} - {""}))
    logger.info("Starting unifi-technitium-sync: every %ds, names from UniFi %s", config.SYNC_INTERVAL,
                "alias (hostname as fallback)" if config.HOSTNAME_SOURCE == "alias" else "device hostname (alias as fallback)")
    for zone in zones:
        logger.info("  %-20s -> %s", _networks_for(zone), zone)
    if not config.UNIFI_VERIFY_SSL:
        logger.warning("UNIFI_VERIFY_SSL is off, so the UniFi TLS certificate isn't checked")

    unifi_client = unifi.UnifiClient()
    dns = technitium.TechnitiumClient()

    while True:
        try:
            sync_once(unifi_client, dns)
        except Exception as e:
            _log_error("Sync failed: %s", e)
        time.sleep(config.SYNC_INTERVAL)


if __name__ == "__main__":
    main()
