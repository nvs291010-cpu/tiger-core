"""Jarvis agent entry — GUI by default, headless CLI with ``--cli``."""

from __future__ import annotations

print("[DEBUG] main.py loading")

import sys
import threading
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


def register_remote_target_hooks(app: object) -> None:
    """Wire remote_node.py camera frames and disconnect alerts into the dashboard queue."""
    from tools import TARGET_NODE_OFFLINE_MSG, configure_remote_target_callbacks

    ui_queue = getattr(app, "_ui_queue", None)
    if ui_queue is None:
        return

    configure_remote_target_callbacks(
        on_frame=lambda jpeg: ui_queue.put(("camera_frame", jpeg)),
        on_disconnect=lambda: ui_queue.put(("remote_target_offline", TARGET_NODE_OFFLINE_MSG)),
        on_activity=lambda line: ui_queue.put(("activity", str(line))),
    )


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
    import threading

    print("[DEBUG] _run_desktop_gui() — launching GUI on primary thread")
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Jarvis GUI must start from the primary thread.")

    import telemetry

    from ui import run_gui

    telemetry.log_activity("[CAMERA] HUD ready — Wi-Fi camera nodes can attach to Media Canvas.")
    run_gui()
    print("[DEBUG] run_gui() returned")


def _grounding_chip_title(web: object, domain: str) -> str:
    """Prefer Gemini web title, else a friendly site name."""
    from overview_formatter import domain_to_chip_title

    raw_title = (getattr(web, "title", None) or "").strip()
    if raw_title:
        return raw_title[:80]
    return domain_to_chip_title(domain)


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
        cites.append(
            {
                "domain": domain,
                "url": uri,
                "title": _grounding_chip_title(web, domain),
            }
        )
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


def push_holographic_diagnostic(ui_queue: Any, markdown: str) -> None:
    """Render a failure/diagnostic block in the Results (AI Overview) panel."""
    body = (markdown or "").strip()
    if not body:
        return
    ui_queue.put(("stream_start", None))
    step = 64
    for offset in range(0, len(body), step):
        ui_queue.put(("stream_chunk", body[offset : offset + step]))
    ui_queue.put(("stream_end", body))


def prepare_command_off_main_thread(
    ui_queue: Any,
    adapter: TorRoutingUiAdapter,
    text: str,
) -> str:
    """Tor/Ghost prep on a worker thread (never blocks Tk mainloop)."""
    ui_queue.put(
        (
            "universe_op",
            {"active": True, "progress": 0.08, "label": "Secure routing / Tor prep"},
        )
    )
    try:
        return prepare_agent_command_with_tor(adapter, text)
    except Exception as exc:
        from tools import format_network_diagnostic

        push_holographic_diagnostic(
            ui_queue, format_network_diagnostic("Tor/Ghost proxy prep", exc)
        )
        return text
    finally:
        ui_queue.put(("universe_op", {"active": False, "progress": 1.0}))


def schedule_async_agent_command(
    ui_queue: Any,
    adapter: TorRoutingUiAdapter,
    text: str,
    *,
    final: bool = False,
) -> None:
    """Decouple network-heavy command prep from the UI thread."""

    def work() -> None:
        prepared = prepare_command_off_main_thread(ui_queue, adapter, text)
        ui_queue.put(("agent_prepared", {"text": prepared, "final": final}))

    threading.Thread(target=work, name="jarvis-agent-prep", daemon=True).start()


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

    schedule_async_agent_command(
        getattr(app, "_ui_queue"),
        TorRoutingUiAdapter(getattr(app, "_ui_queue")),
        command,
        final=False,
    )

    touch = getattr(app, "_touch_idle_clock", None)
    if callable(touch):
        touch()


class TorRoutingUiAdapter:
    """Minimal app surface for Tor prefetch → overview panel routing."""

    def __init__(self, ui_queue: Any) -> None:
        self._ui_queue = ui_queue

    def _append_activity(self, line: str) -> None:
        self._ui_queue.put(("activity", str(line)))


def push_ai_overview_to_panel(app: object, markdown: str) -> None:
    """Stream markdown into the Results panel AI Overview renderer."""
    q = getattr(app, "_ui_queue", None)
    if q is None:
        return
    body = markdown or ""
    q.put(("stream_start", None))
    step = 96
    for offset in range(0, len(body), step):
        q.put(("stream_chunk", body[offset : offset + step]))
    q.put(("stream_end", body))


def prepare_agent_command_with_tor(app: object | None, text: str) -> str:
    """
    When Ghost Mode targets .onion or deep-security leak OSINT, arm Tor routing,
    prefetch URLs into the overview panel, and augment the agent prompt.
    """
    import ghost_mode
    from tools import (
        arm_tor_intel_routing,
        extract_tor_fetch_url,
        should_route_command_via_tor,
        tor_fetch_page_text,
    )

    command = (text or "").strip()
    if not command or not ghost_mode.is_ghost_mode_active():
        return command
    if not should_route_command_via_tor(command):
        return command

    arm_tor_intel_routing()
    append = getattr(app, "_append_activity", None) if app is not None else None
    if callable(append):
        append("[GHOST MODE] Tor OSINT routing engaged for this request.")

    url = extract_tor_fetch_url(command)
    if url and app is not None:
        extracted = tor_fetch_page_text(url)
        overview = f"## Tor intelligence extract\n\n**Source:** `{url}`\n\n{extracted}"
        push_ai_overview_to_panel(app, overview)
        if not extracted.startswith("Error"):
            command = (
                f"{command}\n\n---\n"
                "Tor SOCKS5 prefetch (see AI Overview above). "
                "Summarize for the operator and support follow-up questions:\n\n"
                f"{extracted[:6000]}"
            )
    return command


def main() -> None:
    print("[DEBUG] main() start")
    load_config()
    print("[DEBUG] config loaded")
    lock_system()
    print("[DEBUG] auth lock initialized")

    if "--reset-registration" in sys.argv:
        _reset_registration_flag()
        return

    if "--cli" in sys.argv or env_bool("JARVIS_CLI", False):
        _run_headless_cli()
        return

    _run_desktop_gui()
    print("[DEBUG] main() finished (GUI closed)")


if __name__ == "__main__":
    print("[DEBUG] __main__ invoking main()")
    main()
