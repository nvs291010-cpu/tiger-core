#!/usr/bin/env python3
"""
TIGER Host Streamer — authorized assistance endpoint.

Waits for a dashboard session in logs/active_sessions.json, asks the local
operator to authorize, marks the session CONFIRMED, then streams desktop
JPEG frames to 127.0.0.1:9999 after a HANDSHAKE_OK token.
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import sys
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Optional

try:
    from PIL import Image, ImageGrab
except ImportError as exc:  # pragma: no cover
    print("ERROR: Pillow is required. Install with: pip install Pillow", file=sys.stderr)
    raise SystemExit(1) from exc


WORKSPACE = Path(__file__).resolve().parent
LOGS_DIR = WORKSPACE / "logs"
SESSIONS_FILE = LOGS_DIR / "active_sessions.json"

BIND_HOST = "127.0.0.1"
BIND_PORT = 9999
POLL_INTERVAL_SEC = 2.0
FRAME_SLEEP_SEC = 0.1
JPEG_QUALITY = 50
FRAME_MAX_WIDTH = 1280
ACCEPT_TIMEOUT_SEC = 2.0
SEND_TIMEOUT_SEC = 10.0
HANDSHAKE_TOKEN = b"HANDSHAKE_OK\n"
STATUS_PENDING = "PENDING_CONFIRMATION"
STATUS_CONFIRMED = "CONFIRMED"


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("tiger.host_streamer")


# ---------------------------------------------------------------------------
# Directory / session file helpers
# ---------------------------------------------------------------------------

def ensure_logs_dir() -> None:
    """Check for or create the logs/ directory on boot."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    if not SESSIONS_FILE.is_file():
        _atomic_write_sessions({"sessions": {}})
        log.info("Initialized empty session store at %s", SESSIONS_FILE)
    else:
        log.info("Using session store %s", SESSIONS_FILE)


def _atomic_write_sessions(payload: dict[str, Any]) -> None:
    """Write sessions JSON atomically to reduce read/write collisions with app.py."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SESSIONS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(SESSIONS_FILE)


def read_sessions() -> dict[str, Any]:
    """Load active_sessions.json with collision-safe retries."""
    ensure_logs_dir()
    last_error: Optional[Exception] = None
    for attempt in range(5):
        try:
            raw = SESSIONS_FILE.read_text(encoding="utf-8")
            payload = json.loads(raw)
            sessions = payload.get("sessions")
            if not isinstance(payload, dict) or not isinstance(sessions, dict):
                return {"sessions": {}}
            return {"sessions": sessions}
        except (OSError, json.JSONDecodeError) as exc:
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    log.warning("Could not read sessions file cleanly: %s", last_error)
    return {"sessions": {}}


def find_pending_session(payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Return the newest PENDING_CONFIRMATION session, if any."""
    pending: list[dict[str, Any]] = []
    for record in payload.get("sessions", {}).values():
        if not isinstance(record, dict):
            continue
        if str(record.get("status") or "") == STATUS_PENDING:
            pending.append(record)
    if not pending:
        return None
    pending.sort(
        key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""),
        reverse=True,
    )
    return pending[0]


def wait_for_dashboard_session() -> dict[str, Any]:
    """
    Session tracking loop — poll every 2 seconds until a new PENDING session appears.
    """
    log.info(
        "Watching %s every %.0fs for a new TIGER dashboard session…",
        SESSIONS_FILE,
        POLL_INTERVAL_SEC,
    )
    print("Waiting for TIGER dashboard to generate a session ID…", flush=True)

    while True:
        try:
            payload = read_sessions()
            session = find_pending_session(payload)
            if session is not None:
                session_id = str(session.get("session_id") or "").strip()
                if session_id:
                    print(f"\n>>> New session token detected: {session_id}", flush=True)
                    log.info("New session found: %s", session_id)
                    return session
        except Exception as exc:  # noqa: BLE001 — keep watcher alive
            log.warning("Session poll error (will retry): %s", exc)

        time.sleep(POLL_INTERVAL_SEC)


def prompt_authorization(session_id: str) -> bool:
    """Explicit interactive handshake request for the local operator."""
    print(f"\nSession: {session_id}", flush=True)
    try:
        answer = input("Authorize remote administrator session? (Y/N): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nNo authorization received — closing.", flush=True)
        return False
    return answer.upper() == "Y"


def confirm_session_on_disk(session_id: str) -> bool:
    """
    Database state transition: set the session status to exactly \"CONFIRMED\".
    """
    for attempt in range(5):
        try:
            payload = read_sessions()
            record = payload["sessions"].get(session_id)
            if not isinstance(record, dict):
                # Fallback: match by code suffix
                for key, value in list(payload["sessions"].items()):
                    if isinstance(value, dict) and str(value.get("session_id")) == session_id:
                        record = value
                        session_id = key
                        break
            if not isinstance(record, dict):
                log.error("Session %s missing from active_sessions.json", session_id)
                return False

            now = datetime.now(timezone.utc).isoformat()
            record["status"] = STATUS_CONFIRMED
            record["updated_at"] = now
            record["confirmed_at"] = now
            payload["sessions"][session_id] = record
            _atomic_write_sessions(payload)
            log.info("Session %s status set to %s", session_id, STATUS_CONFIRMED)
            print(f">>> Session {session_id} marked CONFIRMED for TIGER dashboard.", flush=True)
            return True
        except OSError as exc:
            log.warning("File write collision updating session (attempt %d): %s", attempt + 1, exc)
            time.sleep(0.1 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            log.error("Failed to confirm session: %s", exc)
            return False
    return False


# ---------------------------------------------------------------------------
# Desktop capture + socket streaming
# ---------------------------------------------------------------------------

def grab_jpeg_frame() -> bytes:
    """Capture desktop via ImageGrab and compress as JPEG (quality 50)."""
    shot = ImageGrab.grab()
    if shot.mode not in ("RGB", "L"):
        shot = shot.convert("RGB")

    width, height = shot.size
    if width > FRAME_MAX_WIDTH:
        ratio = FRAME_MAX_WIDTH / float(width)
        new_size = (FRAME_MAX_WIDTH, max(1, int(height * ratio)))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        shot = shot.resize(new_size, resample)

    buffer = BytesIO()
    shot.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def send_frame(conn: socket.socket, jpeg_bytes: bytes) -> None:
    """Send 4-byte big-endian length prefix + raw JPEG bytes."""
    if not jpeg_bytes:
        raise ValueError("Empty JPEG frame")
    header = struct.pack(">I", len(jpeg_bytes))
    conn.sendall(header + jpeg_bytes)


def _close_socket(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def stream_to_client(conn: socket.socket, addr: tuple[str, int]) -> None:
    """Send HANDSHAKE_OK then continuously stream length-prefixed JPEG frames."""
    peer = f"{addr[0]}:{addr[1]}"
    frames = 0
    log.info("Viewer connected from %s", peer)

    try:
        conn.settimeout(SEND_TIMEOUT_SEC)
        conn.sendall(HANDSHAKE_TOKEN)
        log.info("Sent HANDSHAKE_OK to %s", peer)
        print(f">>> HANDSHAKE_OK sent to {peer} — streaming desktop…", flush=True)

        while True:
            try:
                jpeg = grab_jpeg_frame()
                send_frame(conn, jpeg)
                frames += 1
                if frames == 1 or frames % 50 == 0:
                    log.info("Streamed frame #%d (%d bytes) to %s", frames, len(jpeg), peer)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as exc:
                log.warning("Viewer disconnected (%s): %s", peer, exc)
                break
            except TimeoutError:
                log.warning("Send timed out for %s — ending stream", peer)
                break
            except OSError as exc:
                log.warning("Socket error with %s: %s", peer, exc)
                break
            except Exception as exc:  # noqa: BLE001 — keep stream resilient
                log.error("Frame capture/encode failed: %s", exc)
                time.sleep(FRAME_SLEEP_SEC)
                continue

            time.sleep(FRAME_SLEEP_SEC)
    finally:
        _close_socket(conn)
        log.info("Stream session with %s closed after %d frame(s)", peer, frames)
        print(f">>> Stream closed ({frames} frames). Waiting for next viewer…", flush=True)


def run_streaming_server() -> None:
    """
    Socket streaming engine on 127.0.0.1:9999.
    Accepts viewers one at a time; each gets HANDSHAKE_OK then the JPEG loop.
    """
    log.info("Starting TCP streamer on %s:%d", BIND_HOST, BIND_PORT)
    print(f"Listening for TIGER viewer on {BIND_HOST}:{BIND_PORT}…", flush=True)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            server.bind((BIND_HOST, BIND_PORT))
        except OSError as exc:
            log.error("Failed to bind %s:%d — %s", BIND_HOST, BIND_PORT, exc)
            print(f"ERROR: Could not bind {BIND_HOST}:{BIND_PORT}: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc

        server.listen(1)
        server.settimeout(ACCEPT_TIMEOUT_SEC)

        try:
            while True:
                try:
                    conn, addr = server.accept()
                except socket.timeout:
                    continue
                except OSError as exc:
                    log.error("Accept failed: %s", exc)
                    time.sleep(1.0)
                    continue

                try:
                    stream_to_client(conn, addr)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Unhandled stream error: %s", exc)
                    _close_socket(conn)
        except KeyboardInterrupt:
            print("\nShutting down host streamer.", flush=True)
            log.info("KeyboardInterrupt — shutting down")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> int:
    print("TIGER Host Streamer — authorized assistance mode", flush=True)
    ensure_logs_dir()

    session = wait_for_dashboard_session()
    session_id = str(session.get("session_id") or "").strip()
    if not session_id:
        print("ERROR: Session record missing session_id.", file=sys.stderr)
        return 1

    print(f"Session token: {session_id}", flush=True)

    if not prompt_authorization(session_id):
        print("Authorization declined — closing cleanly.", flush=True)
        log.info("Operator declined session %s", session_id)
        return 0

    if not confirm_session_on_disk(session_id):
        print("ERROR: Could not write CONFIRMED status to active_sessions.json.", file=sys.stderr)
        return 1

    run_streaming_server()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
