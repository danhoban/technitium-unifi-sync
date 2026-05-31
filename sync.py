import logging
import time

import config
import technitium
import unifi

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("sync")


def sync_once(unifi_client: unifi.UnifiClient, dns: technitium.TechnitiumClient) -> None:
    clients = unifi_client.get_clients()

    desired: dict[str, dict[str, str]] = {}
    for c in clients:
        desired.setdefault(c.zone, {})[c.hostname] = c.ip

    # Always check every configured zone so records are cleaned up even when
    # no clients are currently mapped there (e.g. all aged out or renamed).
    zones_to_check: set[str] = set(config.NETWORK_ZONE_MAP.values())
    if config.DEFAULT_ZONE:
        zones_to_check.add(config.DEFAULT_ZONE)

    for zone in zones_to_check:
        existing = dns.get_managed_records(zone)
        want = desired.get(zone, {})

        to_add = want.keys() - existing.keys()
        to_delete = existing.keys() - want.keys()
        to_update = {h for h in want.keys() & existing.keys() if want[h] != existing[h]}

        for h in to_add:
            dns.add_record(h, zone, want[h])
        for h in to_delete:
            dns.delete_record(h, zone, existing[h])
        for h in to_update:
            dns.delete_record(h, zone, existing[h])
            dns.add_record(h, zone, want[h])

        if not (to_add or to_delete or to_update):
            logger.info("Zone %s: no changes (%d records)", zone, len(existing))


def main() -> None:
    if not config.UNIFI_VERIFY_SSL:
        logger.warning(
            "UNIFI_VERIFY_SSL is disabled — TLS certificates will not be verified. "
            "Set UNIFI_VERIFY_SSL=true if your controller has a valid certificate."
        )

    logger.info(
        "Starting unifi-technitium-sync (interval=%ds, zones=%s)",
        config.SYNC_INTERVAL,
        list(config.NETWORK_ZONE_MAP.values()),
    )
    unifi_client = unifi.UnifiClient()
    dns = technitium.TechnitiumClient()

    while True:
        try:
            sync_once(unifi_client, dns)
        except Exception:
            logger.exception("Sync cycle failed")
        time.sleep(config.SYNC_INTERVAL)


if __name__ == "__main__":
    main()
