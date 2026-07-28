"""Ghost Mode — anonymized passive OSINT / web fetch routing."""

from __future__ import annotations

import threading

_lock = threading.Lock()
_ghost_active: bool = False


def is_ghost_mode_active() -> bool:
    with _lock:
        return _ghost_active


def set_ghost_mode(active: bool) -> bool:
    global _ghost_active
    with _lock:
        _ghost_active = bool(active)
        return _ghost_active


def toggle_ghost_mode() -> bool:
    with _lock:
        _ghost_active = not _ghost_active
        return _ghost_active
