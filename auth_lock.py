"""Jarvis lock state and 6-digit password verification."""

from __future__ import annotations

import re
import threading

import memory

_state_lock = threading.Lock()
_locked = True


def is_locked() -> bool:
    with _state_lock:
        return _locked


def unlock() -> None:
    global _locked
    with _state_lock:
        _locked = False


def lock() -> None:
    global _locked
    with _state_lock:
        _locked = True


def _six_digits_from_text(text: str) -> str:
    digits = "".join(ch for ch in (text or "") if ch.isdigit())
    return digits if len(digits) == 6 else ""


def verify_jarvis_pin(pin: str) -> bool:
    return memory.verify_jarvis_pin(pin)


def verify_spoken_passphrase(spoken: str) -> bool:
    """Unlock when STT yields the 6-digit password (digits only)."""
    direct = _six_digits_from_text(spoken)
    if direct and verify_jarvis_pin(direct):
        return True
    # Allow spaced digits: "1 2 3 4 5 6"
    compact = re.sub(r"\D", "", spoken or "")
    if len(compact) == 6:
        return verify_jarvis_pin(compact)
    return False


def verify_typed_passphrase(text: str) -> bool:
    return verify_jarvis_pin(text)


def verify_backup_pin(pin: str) -> bool:
    return verify_jarvis_pin(pin)
