"""Parse Jarvis holographic visual metadata blocks from Gemini replies."""

from __future__ import annotations

import json
import re
from typing import Any

_VISUAL_BLOCK = re.compile(
    r"```jarvis-visual\s*(\{[\s\S]*?\}|\[[\s\S]*?\])\s*```",
    re.IGNORECASE,
)


def _normalize_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("type") or raw.get("kind") or "image").lower().strip()
    item: dict[str, Any] = {
        "type": kind,
        "title": str(raw.get("title") or "").strip(),
        "url": str(raw.get("url") or "").strip(),
        "path": str(raw.get("path") or raw.get("file") or "").strip(),
        "html": str(raw.get("html") or "").strip(),
    }
    if kind == "map" and not item["url"]:
        lat = raw.get("lat")
        lng = raw.get("lng")
        if lat is not None and lng is not None:
            item["url"] = (
                f"https://staticmap.openstreetmap.de/staticmap?"
                f"center={lat},{lng}&zoom=12&size=640x360&markers={lat},{lng},red"
            )
    if kind in ("image", "map") and not item["url"] and not item["path"]:
        return None
    if kind == "html" and not item["url"] and not item["path"] and not item["html"]:
        return None
    if kind == "video" and not item["url"] and not item["path"]:
        return None
    return item


def parse_jarvis_visuals(text: str) -> tuple[str, list[dict[str, Any]]]:
    """
    Extract ```jarvis-visual``` JSON blocks from reply text.

    Returns (text_for_display_and_tts, list_of_visual_items).
    """
    items: list[dict[str, Any]] = []

    def _collect(match: re.Match[str]) -> str:
        blob = match.group(1).strip()
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            return match.group(0)
        rows = data if isinstance(data, list) else [data]
        for row in rows:
            if isinstance(row, dict):
                normalized = _normalize_item(row)
                if normalized:
                    items.append(normalized)
        return ""

    clean = _VISUAL_BLOCK.sub(_collect, text or "")
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, items
