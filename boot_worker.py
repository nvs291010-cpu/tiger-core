"""Non-blocking startup: DB, connectivity, config, sync monitor."""

from __future__ import annotations

import threading
from typing import Callable


def start_boot_async(
    *,
    on_ready: Callable[[dict], None],
    on_failed: Callable[[str], None],
    on_log: Callable[[str], None] | None = None,
) -> threading.Thread:
    def run() -> None:
        try:
            import memory

            memory.init_db()
            memory.ensure_security_defaults()
            if on_log:
                on_log("SQLite memory online")

            _probe_tor_gateway(on_log)

            from brain import is_internet_available

            online = is_internet_available()
            if on_log:
                on_log(
                    f"Connectivity: {'ONLINE' if online else 'OFFLINE / privacy path'}"
                )

            from sync_monitor import start_offline_sync_monitor

            start_offline_sync_monitor()

            from config import jarvis_env_config

            cfg = jarvis_env_config(require_api_key=False)
            if not (cfg.get("api_key") or "").strip():
                on_failed(
                    "GEMINI_API_KEY not set — add to .env (offline/Ollama may still work)."
                )
                return
            cfg["boot_online"] = online
            on_ready(cfg)
        except Exception as exc:
            on_failed(str(exc))

    thread = threading.Thread(target=run, name="jarvis-boot", daemon=True)
    thread.start()
    return thread


def _probe_tor_gateway(on_log: Callable[[str], None] | None) -> None:
    """Non-blocking Tor SOCKS probe (boot thread only — never touches Tk layout)."""
    import socket

    host = "127.0.0.1"
    port = 9050
    try:
        override = __import__("os").getenv("JARVIS_GHOST_TOR", "").strip()
        if override and "://" in override:
            from urllib.parse import urlparse

            parsed = urlparse(override)
            if parsed.hostname:
                host = parsed.hostname
            if parsed.port:
                port = parsed.port
    except Exception:
        pass
    try:
        with socket.create_connection((host, port), timeout=1.5):
            if on_log:
                on_log(f"[TOR] Local SOCKS5 gateway reachable at {host}:{port}")
    except OSError:
        if on_log:
            on_log(
                f"[TOR] Gateway offline ({host}:{port}) — start Tor for Ghost .onion routes"
            )
