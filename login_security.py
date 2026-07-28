"""Legacy login lockout hooks (disabled — single 6-digit password gate)."""

from __future__ import annotations

LOGIN_FAILURE_INTRUDER_SNAPSHOT = 3
LOGIN_FAILURE_LOCKDOWN_THRESHOLD = 5
LOGIN_LOCKOUT_MINUTES = 30


def login_lockout_remaining_seconds() -> int:
    return 0


def login_lockout_is_active() -> bool:
    return False


def activate_login_lockout_penalty() -> None:
    return None


def format_login_lockout_countdown() -> str:
    return "Lockout disabled."
