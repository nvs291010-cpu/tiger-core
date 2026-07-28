"""Manual privacy / force-offline toggle (skips cloud inference)."""

from __future__ import annotations

import threading

_lock = threading.Lock()
_privacy_active: bool = False


def is_privacy_mode_active() -> bool:
    with _lock:
        return _privacy_active


def set_privacy_mode(active: bool) -> bool:
    """Enable or disable privacy mode; returns new state."""
    global _privacy_active
    with _lock:
        _privacy_active = bool(active)
        return _privacy_active


def toggle_privacy_mode() -> bool:
    with _lock:
        _privacy_active = not _privacy_active
        return _privacy_active
