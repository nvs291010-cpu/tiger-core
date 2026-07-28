"""Background loading of HUD media assets (images, HTML, video paths)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

import requests


def _load_image_bytes(url: str | None, path: str | None) -> bytes | None:
    if path:
        file_path = Path(path)
        if file_path.is_file():
            return file_path.read_bytes()
    if url:
        resp = requests.get(url, timeout=45, headers={"User-Agent": "Jarvis-HUD/1.0"})
        resp.raise_for_status()
        return resp.content
    return None


def _load_item(item: dict[str, Any]) -> dict[str, Any] | None:
    kind = item.get("type", "image")
    title = item.get("title") or kind.upper()
    base = {"type": kind, "title": title}

    if kind in ("image", "map"):
        data = _load_image_bytes(item.get("url"), item.get("path"))
        if not data:
            return None
        base["image_data"] = data
        return base

    if kind == "html":
        html = item.get("html")
        if html:
            base["html"] = html
            return base
        path = item.get("path")
        if path:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            base["html"] = text
            return base
        url = item.get("url")
        if url:
            resp = requests.get(url, timeout=45, headers={"User-Agent": "Jarvis-HUD/1.0"})
            resp.raise_for_status()
            base["html"] = resp.text
            base["source_url"] = url
            return base
        return None

    if kind == "video":
        url = item.get("url") or ""
        path = item.get("path") or ""
        source = url or path
        if not source:
            return None
        base["source"] = source
        base["local"] = bool(path) and not url
        return base

    return None


def load_media_batch_async(
    items: list[dict[str, Any]],
    *,
    on_item: Callable[[int, dict], None] | None = None,
    on_error: Callable[[str], None] | None = None,
    on_done: Callable[[], None] | None = None,
) -> threading.Thread:
    def run() -> None:
        for index, item in enumerate(items):
            try:
                payload = _load_item(item)
                if payload and on_item:
                    on_item(index, payload)
            except Exception as exc:
                if on_error:
                    on_error(f"Media load failed: {exc}")
        if on_done:
            on_done()

    thread = threading.Thread(target=run, name="media-render", daemon=True)
    thread.start()
    return thread
