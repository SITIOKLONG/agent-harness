"""Stable physical seat IDs. The short slot name remains a display label."""
from urllib.parse import quote


def seat_id(project: str, name: str) -> str:
    return f"{quote(project, safe='')}/{quote(name, safe='')}"
