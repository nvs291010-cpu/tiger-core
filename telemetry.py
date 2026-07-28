"""Session activity log and resource telemetry for the Jarvis dashboard."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Callable
from urllib.parse import urlparse

_lock = threading.Lock()

# Cumulative network payload tracked from HTTP tool responses (KB).
data_used_kb: float = 0.0
target_domain: str = "—"
prompt_token_estimate: int = 0
_last_transfer_kb: float = 0.0

_on_activity: Callable[[str], None] | None = None
_on_telemetry: Callable[[], None] | None = None


def set_activity_callback(callback: Callable[[str], None] | None) -> None:
    global _on_activity
    _on_activity = callback


def set_telemetry_callback(callback: Callable[[], None] | None) -> None:
    global _on_telemetry
    _on_telemetry = callback


def _notify_telemetry() -> None:
    if _on_telemetry:
        _on_telemetry()


def log_activity(message: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    if _on_activity:
        _on_activity(line)
    else:
        print(line, flush=True)


def format_data_size(kb: float) -> str:
    if kb >= 1024:
        return f"{kb / 1024:.2f} MB"
    if kb >= 1:
        return f"{kb:.1f} KB"
    return f"{kb * 1024:.0f} B"


def friendly_domain(url_or_host: str) -> str:
    raw = (url_or_host or "").strip()
    if not raw:
        return "—"
    if "://" in raw:
        host = urlparse(raw).netloc
    else:
        host = raw.split("/")[0]
    host = host.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]

    if "generativelanguage" in host or host.endswith("googleapis.com"):
        return "Gemini API"
    if "google" in host:
        return "Google Search"
    if "wikipedia" in host:
        return "Wikipedia"
    if "github" in host:
        return "GitHub"
    if "youtube" in host or "youtu.be" in host:
        return "YouTube"
    return host or "—"


def add_network_bytes(byte_count: int, domain_hint: str) -> None:
    """Add response body size to cumulative data_used_kb and set target domain."""
    global data_used_kb, target_domain, _last_transfer_kb
    kb = max(0.0, byte_count / 1024)
    with _lock:
        _last_transfer_kb = kb
        data_used_kb += kb
        target_domain = friendly_domain(domain_hint)
    log_activity(f"Network +{format_data_size(kb)} → {target_domain}")
    _notify_telemetry()


def set_prompt_tokens(count: int) -> None:
    global prompt_token_estimate
    with _lock:
        prompt_token_estimate = max(0, int(count))
    _notify_telemetry()


def add_prompt_tokens(count: int) -> None:
    global prompt_token_estimate
    with _lock:
        prompt_token_estimate += max(0, int(count))
    _notify_telemetry()


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def record_gemini_usage(response: object, *, fallback_prompt_text: str = "") -> None:
    """Read usage_metadata from a Gemini response when present."""
    global target_domain
    um = getattr(response, "usage_metadata", None)
    if um is not None:
        prompt = getattr(um, "prompt_token_count", None)
        total = getattr(um, "total_token_count", None)
        if prompt is not None:
            add_prompt_tokens(int(prompt))
        elif total is not None:
            add_prompt_tokens(int(total))
        with _lock:
            target_domain = "Gemini API"
        _notify_telemetry()
        return
    if fallback_prompt_text:
        add_prompt_tokens(estimate_tokens(fallback_prompt_text))
        with _lock:
            target_domain = "Gemini API"
        _notify_telemetry()


def snapshot() -> dict[str, str | float | int]:
    with _lock:
        kb = data_used_kb
        domain = target_domain
        tokens = prompt_token_estimate
        last_kb = _last_transfer_kb
    return {
        "data_used_kb": kb,
        "data_display": format_data_size(kb),
        "last_transfer_display": format_data_size(last_kb),
        "target_domain": domain,
        "prompt_tokens": tokens,
    }
