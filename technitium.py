import logging

import requests

import config

logger = logging.getLogger(__name__)


class TechnitiumClient:
    def __init__(self) -> None:
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {config.TECHNITIUM_TOKEN}"
        # Names we've already warned about clashing with an unmanaged record, so
        # the same clash isn't reported again every cycle.
        self._warned_conflicts: set[str] = set()

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = f"{config.TECHNITIUM_HOST}/{path}"
        resp = self._session.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "ok":
            raise RuntimeError(f"Technitium error on GET {path}: {data}")
        return data

    def _post(self, path: str, data: dict) -> dict:
        url = f"{config.TECHNITIUM_HOST}/{path}"
        resp = self._session.post(url, data=data, timeout=15)
        resp.raise_for_status()
        result = resp.json()
        if result.get("status") != "ok":
            msg = result.get("errorMessage") or str(result)
            raise RuntimeError(f"Technitium POST {path} failed: {msg}")
        return result

    def get_managed_records(self, zone: str) -> dict[str, str]:
        try:
            data = self._get("api/zones/records/get", {"domain": zone, "listZone": "true"})
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                logger.warning("Zone '%s' not found in Technitium — skipping", zone)
                return {}
            raise

        managed: dict[str, str] = {}
        for record in data.get("response", {}).get("records", []):
            if record.get("type") != "A":
                continue
            if record.get("comments", "") != config.MANAGED_COMMENT:
                continue
            name = record.get("name", "")
            ip = record.get("rData", {}).get("ipAddress", "")
            if name and ip:
                label = name.removesuffix(f".{zone}").removesuffix(".")
                if label:
                    managed[label] = ip
        return managed

    def _add_a_record(self, domain: str, zone: str, ip: str, ptr: bool) -> None:
        self._post(
            "api/zones/records/add",
            {
                "domain": domain,
                "zone": zone,
                "type": "A",
                "ipAddress": ip,
                "ttl": str(config.TECHNITIUM_TTL),
                "comments": config.MANAGED_COMMENT,
                "ptr": "true" if ptr else "false",
            },
        )

    def add_record(self, hostname: str, zone: str, ip: str) -> str:
        """Add a managed A record (with PTR where possible).

        Returns "added", "added-no-ptr" (no reverse zone exists), or "conflict"
        (an unmanaged record already exists, so it was left alone). Logging of
        successful changes is left to the caller.
        """
        domain = f"{hostname}.{zone}"
        try:
            self._add_a_record(domain, zone, ip, ptr=True)
            return "added"
        except RuntimeError as e:
            err = str(e).lower()
            if "record already exists" in err:
                if domain not in self._warned_conflicts:
                    self._warned_conflicts.add(domain)
                    logger.warning(
                        "%s -> %s already exists as an unmanaged record; leaving it alone "
                        "(won't warn again for this name)",
                        domain, ip,
                    )
                else:
                    logger.debug("Skipping %s -> %s: unmanaged record already exists", domain, ip)
                return "conflict"
            if "no reverse zone" in err:
                self._add_a_record(domain, zone, ip, ptr=False)
                return "added-no-ptr"
            raise

    def delete_record(self, hostname: str, zone: str, ip: str) -> None:
        domain = f"{hostname}.{zone}"
        try:
            self._post(
                "api/zones/records/delete",
                {"domain": domain, "zone": zone, "type": "A", "ipAddress": ip, "ptr": "true"},
            )
        except RuntimeError as e:
            if "no reverse zone" in str(e).lower():
                self._post(
                    "api/zones/records/delete",
                    {"domain": domain, "zone": zone, "type": "A", "ipAddress": ip, "ptr": "false"},
                )
            else:
                raise
