"""Jarvis agent entry — GUI by default, headless CLI with ``--cli``."""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import memory
from auth_lock import lock as lock_system
from config import env_bool, load_config

_grounding_citation_sink: Callable[[list[dict[str, str]]], None] | None = None


def register_grounding_citation_sink(
    callback: Callable[[list[dict[str, str]]], None] | None,
) -> None:
    """GUI hook: push new grounding citations to the Multimodal Media Canvas."""
    global _grounding_citation_sink
    _grounding_citation_sink = callback


def voice_capture_max_seconds(fallback: float = 60.0) -> float:
    """Max mic duration for silence-terminated capture (GUI + CLI)."""
    from audio_handler import voice_capture_max_seconds as _cap

    return _cap(fallback)


def request_operational_abort(app: object) -> None:
    """Set abort flag and log — stops mic capture and Gemini streaming."""
    import telemetry

    if hasattr(app, "abort_current_task"):
        try:
            app.abort_current_task = True  # type: ignore[attr-defined]
        except Exception:
            setattr(app, "_abort_current_task", True)
    else:
        setattr(app, "abort_current_task", True)
    telemetry.log_activity("[SYSTEM] User aborted operational sequence.")
    append_activity = getattr(app, "_append_activity", None)
    if callable(append_activity):
        append_activity("[SYSTEM] User aborted operational sequence.")
    ui_queue = getattr(app, "_ui_queue", None)
    if ui_queue is not None:
        try:
            ui_queue.put(("task_aborted", None))
        except Exception:
            pass


def clear_operational_abort(app: object) -> None:
    lock = getattr(app, "_abort_lock", None)
    if lock is not None:
        with lock:
            setattr(app, "_abort_current_task", False)
    else:
        setattr(app, "abort_current_task", False)


def operational_abort_requested(app: object) -> bool:
    lock = getattr(app, "_abort_lock", None)
    if lock is not None:
        with lock:
            return bool(getattr(app, "_abort_current_task", False))
    return bool(getattr(app, "abort_current_task", False))


def _reset_registration_flag() -> None:
    memory.init_db()
    memory.ensure_security_defaults()
    memory.reset_user_registration()
    print("Jarvis registration cleared. Next launch opens 6-digit password setup.")


def _run_headless_cli() -> None:
    from main_cli import run_cli

    memory.init_db()
    memory.ensure_security_defaults()
    if not memory.has_registered_user():
        print(
            "JARVIS CLI: No 6-digit password on file — run the GUI once to register.",
            file=sys.stderr,
        )
        return

    from sync_monitor import start_offline_sync_monitor, stop_offline_sync_monitor

    start_offline_sync_monitor()
    try:
        run_cli()
    finally:
        stop_offline_sync_monitor()


def _run_desktop_gui() -> None:
    import telemetry

    from ui import run_gui

    telemetry.log_activity("[CAMERA] HUD ready — Wi-Fi camera nodes can attach to Media Canvas.")
    run_gui()


def _domain_label(domain: str | None, uri: str | None) -> str:
    if domain and domain.strip():
        label = domain.strip().lower()
        if label.startswith("www."):
            label = label[4:]
        return label
    if uri and uri.strip():
        host = urlparse(uri.strip()).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host or uri.strip()
    return ""


def iter_grounding_activity_lines(chunk: object) -> list[str]:
    """Parse Gemini ``grounding_metadata`` into Activity Log lines."""
    lines: list[str] = []
    candidates = getattr(chunk, "candidates", None) or []
    if not candidates:
        return lines
    metadata = getattr(candidates[0], "grounding_metadata", None)
    if metadata is None:
        return lines

    queries = getattr(metadata, "web_search_queries", None) or []
    for query in queries:
        text = str(query or "").strip()
        if text:
            lines.append(f"[SOURCE] Grounded search query: {text}")

    for grounding_chunk in getattr(metadata, "grounding_chunks", None) or []:
        web = getattr(grounding_chunk, "web", None)
        if web is None:
            continue
        label = _domain_label(
            getattr(web, "domain", None),
            getattr(web, "uri", None),
        )
        if label:
            lines.append(f"[SOURCE] Grounded via: {label}")

    return lines


def iter_grounding_citations(chunk: object) -> list[dict[str, str]]:
    """Structured citations for interactive canvas buttons."""
    cites: list[dict[str, str]] = []
    candidates = getattr(chunk, "candidates", None) or []
    if not candidates:
        return cites
    metadata = getattr(candidates[0], "grounding_metadata", None)
    if metadata is None:
        return cites

    for grounding_chunk in getattr(metadata, "grounding_chunks", None) or []:
        web = getattr(grounding_chunk, "web", None)
        if web is None:
            continue
        uri = (getattr(web, "uri", None) or "").strip()
        domain = _domain_label(getattr(web, "domain", None), uri)
        if not domain:
            continue
        if not uri:
            uri = f"https://{domain}"
        cites.append({"domain": domain, "url": uri})
    return cites


def record_grounding_sources(chunk: object, *, seen: set[str] | None = None) -> None:
    """Push deduplicated grounding citations to Activity Log + Media Canvas."""
    import telemetry

    dedupe = seen if seen is not None else set()
    new_citations: list[dict[str, str]] = []

    for cite in iter_grounding_citations(chunk):
        key = cite.get("url") or cite.get("domain") or ""
        if not key or key in dedupe:
            continue
        dedupe.add(key)
        domain = cite.get("domain", "source")
        telemetry.log_activity(f"[SOURCE] Grounded via: {domain}")
        new_citations.append(cite)

    for line in iter_grounding_activity_lines(chunk):
        if not line.startswith("[SOURCE] Grounded search query:"):
            continue
        if line in dedupe:
            continue
        dedupe.add(line)
        telemetry.log_activity(line)

    if new_citations and _grounding_citation_sink is not None:
        try:
            _grounding_citation_sink(new_citations)
        except Exception:
            pass


def spawn_wifi_camera_pipeline(
    *,
    source: str,
    on_started: Callable[[Any], None],
    on_frame: Callable[[bytes], None],
    on_error: Callable[[str], None],
) -> threading.Thread:
    """
    Dedicated OpenCV capture thread — isolated from Gemini streaming and console I/O.
    """
    import threading

    from tools import connect_to_camera_feed, run_camera_frame_loop

    def _pipeline() -> None:
        handle = connect_to_camera_feed(source)
        if not handle.active:
            on_error(handle.last_error or "Connection failed.")
            return
        on_started(handle)
        run_camera_frame_loop(handle, on_frame=on_frame, on_error=on_error)

    thread = threading.Thread(
        target=_pipeline,
        name="jarvis-wifi-camera",
        daemon=True,
    )
    thread.start()
    return thread


def orchestrate_dashboard_text_command(app: object, text: str) -> None:
    """
    Non-blocking GUI console path: activity log + Gemini streaming (no microphone).
    """
    command = (text or "").strip()
    if not command:
        return

    clear_operational_abort(app)

    preview = command.replace("\r", " ").replace("\n", " ")
    if len(preview) > 160:
        preview = preview[:157] + "..."

    append_activity = getattr(app, "_append_activity", None)
    append_log = getattr(app, "_append_log", None)
    if callable(append_activity):
        append_activity(f"[CONSOLE] Text command received: '{preview}'")
    if callable(append_log):
        append_log(f"### You (console)\n{command}")

    setattr(app, "_console_busy", True)
    refresh = getattr(app, "_refresh_console_controls", None)
    if callable(refresh):
        refresh()

    worker = getattr(app, "worker", None)
    if worker is None:
        if callable(append_activity):
            append_activity("[CONSOLE] Agent still booting — try again shortly.")
        setattr(app, "_console_busy", False)
        if callable(refresh):
            refresh()
        return

    submit = getattr(worker, "submit_text_command", None)
    if callable(submit):
        submit(command)

    touch = getattr(app, "_touch_idle_clock", None)
    if callable(touch):
        touch()


def main() -> None:
    load_config()
    lock_system()

    if "--reset-registration" in sys.argv:
        _reset_registration_flag()
        return

    if "--cli" in sys.argv or env_bool("JARVIS_CLI", False):
        _run_headless_cli()
        return

    _run_desktop_gui()


if __name__ == "__main__":
    main()
