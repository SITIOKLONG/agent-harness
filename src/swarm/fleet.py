"""Explicit, read-only registry of independently managed instance endpoints."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx


async def read_fleet(registry: Path) -> list[dict]:
    entries = json.loads(registry.read_text())
    if not isinstance(entries, list):
        raise ValueError("Fleet registry must be a JSON list")
    ids = set()
    for entry in entries:
        if not isinstance(entry, dict) or any(
            not isinstance(entry.get(key), str) or not entry[key]
            for key in ("instance_id", "url", "token_env")
        ):
            raise ValueError("each Fleet entry needs instance_id, url and token_env")
        try:
            url = httpx.URL(entry["url"])
        except httpx.InvalidURL as exc:
            raise ValueError("invalid Fleet dashboard URL") from exc
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo
                or url.query or url.fragment):
            raise ValueError("Fleet URL must be an HTTP(S) dashboard URL without credentials")
        if entry["instance_id"] in ids:
            raise ValueError("duplicate Fleet instance ID")
        aliases = entry.get("project_aliases", {})
        if not isinstance(aliases, dict) or any(
            not isinstance(part, str) or not part.strip() or len(part) > 120
            for pair in aliases.items() for part in pair
        ):
            raise ValueError("project_aliases must map profile names to display names")
        if "label" in entry and not isinstance(entry["label"], str):
            raise ValueError("Fleet label must be a string")
        ids.add(entry["instance_id"])

    async with httpx.AsyncClient(timeout=3, trust_env=False, follow_redirects=False) as client:
        async def read(entry):
            instance_id = entry["instance_id"]
            url = entry["url"].rstrip("/")
            row = {"instance_id": instance_id, "dashboard_url": url + "/", "status": "offline"}
            for key in ("label", "project_aliases"):
                if key in entry:
                    row[key] = entry[key]
            token = os.getenv(entry["token_env"])
            if not token:
                return row
            try:
                async with asyncio.timeout(4):
                    response = await client.get(
                        url + "/api/fleet/snapshot", headers={"Authorization": f"Bearer {token}"},
                    )
                    response.raise_for_status()
                    data = response.json()
                    if (data["instance_id"] == instance_id and data["health"]["ok"] is True
                            and isinstance(data["activity"], list)
                            and isinstance(data["handoffs"], list)):
                        row.update(status="online", health=data["health"], activity=data["activity"],
                                   handoffs=data["handoffs"])
                        for key, expected in (("active_runs", list), ("work_orders", list),
                                              ("slots", list), ("capacities", dict), ("projects", list)):
                            if isinstance(data.get(key), expected):
                                row[key] = data[key]
            except (TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError):
                pass
            return row

        return await asyncio.gather(*(read(entry) for entry in entries))
