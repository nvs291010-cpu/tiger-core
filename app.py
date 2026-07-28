"""
TIGER Hub — Streamlit SecOps workspace with automated remote viewing.

Polls logs/active_sessions.json for CONFIRMED sessions, then connects to the
host streamer (TCP 9999) after a HANDSHAKE_OK token and renders live JPEG frames.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any, Optional

import streamlit as st

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

for _folder in ("logs", "backend", "reports"):
    (_ROOT / _folder).mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("tiger.remote_view")

STREAM_PORT = 9999
CONNECT_TIMEOUT_SEC = 5.0
RECV_TIMEOUT_SEC = 8.0
CONSENT_WAIT_SEC = 35.0
MAX_FRAME_BYTES = 8 * 1024 * 1024
DEFAULT_VIEW_SECONDS = 20
MAX_HANDSHAKE_BYTES = 64
TOKEN_GRANTED = "HANDSHAKE_OK"
TOKEN_GRANTED_LEGACY = "CONSENT_GRANTED"
TOKEN_DENIED = "CONSENT_DENIED"
REFUSED_ALERT = (
    "❌ Connection Refused: The remote device declined or timed out the session request."
)
_GRANTED_TOKENS = frozenset({TOKEN_GRANTED, TOKEN_GRANTED_LEGACY})
_UNSAFE_CHARS = re.compile(r"[;&|`$<>\\\"'\n\r\t(){}\[\]!\s]")


def _inject_css() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Sora:wght@600;700;800&family=IBM+Plex+Sans:wght@400;500;600&display=swap');

        #MainMenu, header, footer {visibility: hidden;}

        .stApp {
            background:
                radial-gradient(ellipse 80% 45% at 50% -12%, rgba(234, 88, 12, 0.12), transparent 55%),
                linear-gradient(168deg, #f7f5f2 0%, #efece7 45%, #e8eeeb 100%);
            font-family: 'IBM Plex Sans', sans-serif;
            color: #1c1917;
        }

        .block-container {
            max-width: 880px;
            padding-top: 2.4rem;
            padding-bottom: 3rem;
            margin: 0 auto;
        }

        .tiger-hero {
            text-align: center;
            margin: 0 auto 1.6rem auto;
        }

        .tiger-hero h1 {
            font-family: 'Sora', sans-serif;
            font-size: clamp(1.7rem, 4vw, 2.35rem);
            font-weight: 800;
            letter-spacing: -0.03em;
            margin: 0 0 0.4rem 0;
            background: linear-gradient(110deg, #9a3412 0%, #c2410c 45%, #ea580c 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            background-clip: text;
        }

        .tiger-hero p {
            margin: 0 auto;
            max-width: 34rem;
            color: #57534e;
            line-height: 1.5;
            font-size: 0.98rem;
        }

        .search-shell {
            background: rgba(255, 255, 255, 0.92);
            border: 1px solid rgba(68, 64, 60, 0.14);
            border-radius: 999px;
            box-shadow: 0 10px 28px rgba(28, 25, 23, 0.06);
            padding: 0.35rem 0.55rem 0.35rem 1.1rem;
            margin-bottom: 0.85rem;
        }

        div[data-testid="stTextInput"] label { display: none; }

        div[data-testid="stTextInput"] input {
            border: none !important;
            background: transparent !important;
            font-size: 1.05rem !important;
            padding-left: 0.15rem !important;
            box-shadow: none !important;
        }

        .view-card {
            background: rgba(255, 255, 255, 0.9);
            border: 1px solid rgba(68, 64, 60, 0.12);
            border-radius: 18px;
            padding: 1rem 1.1rem 1.15rem;
            box-shadow: 0 14px 34px rgba(28, 25, 23, 0.06);
            margin-top: 0.75rem;
        }

        .view-card h3 {
            font-family: 'Sora', sans-serif;
            font-size: 1.05rem;
            margin: 0 0 0.35rem 0;
        }

        .view-meta {
            color: #78716c;
            font-size: 0.86rem;
            margin-bottom: 0.75rem;
        }

        .footer-note {
            text-align: center;
            color: #a8a29e;
            font-size: 0.82rem;
            margin-top: 1.4rem;
        }

        .stButton > button {
            width: 100%;
            border-radius: 999px !important;
            background: linear-gradient(120deg, #c2410c, #ea580c) !important;
            color: #fff !important;
            border: none !important;
            font-family: 'Sora', sans-serif !important;
            font-weight: 700 !important;
            padding: 0.65rem 1rem !important;
        }

        section[data-testid="stSidebar"] {
            background: #f8faf9;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def validate_host_ip(raw: str) -> tuple[bool, str, str]:
    value = (raw or "").strip()
    if not value:
        return False, "", "Enter the host IP address to connect."
    if len(value) > 45 or _UNSAFE_CHARS.search(value):
        return False, value, "IP address contains invalid or unsafe characters."
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError:
        return False, value, "Enter a valid IPv4 or IPv6 address (e.g. 127.0.0.1)."
    return True, str(parsed), "IP format verified."


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        try:
            chunk = sock.recv(remaining)
        except socket.timeout as exc:
            raise TimeoutError("Timed out waiting for frame data from host") from exc
        if not chunk:
            raise ConnectionError("Host closed the connection while reading frame data")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_handshake_token(sock: socket.socket, timeout_sec: float = CONSENT_WAIT_SEC) -> str:
    previous = sock.gettimeout()
    sock.settimeout(timeout_sec)
    buf = bytearray()
    try:
        while b"\n" not in buf:
            try:
                chunk = sock.recv(32)
            except socket.timeout as exc:
                raise TimeoutError("Timed out waiting for consent decision from host") from exc
            if not chunk:
                raise ConnectionError("Host closed the connection during consent handshake")
            buf.extend(chunk)
            if len(buf) > MAX_HANDSHAKE_BYTES:
                raise ValueError("Handshake token from host exceeded safe size limit")
    finally:
        try:
            sock.settimeout(previous if previous is not None else RECV_TIMEOUT_SEC)
        except OSError:
            pass

    line = buf.split(b"\n", 1)[0].decode("ascii", errors="replace").strip().upper()
    log.info("Received handshake token: %s", line)
    return line


def recv_jpeg_frame(sock: socket.socket) -> bytes:
    header = _recv_exact(sock, 4)
    (length,) = struct.unpack(">I", header)
    if length <= 0 or length > MAX_FRAME_BYTES:
        raise ValueError(f"Invalid JPEG frame length from host: {length}")
    payload = _recv_exact(sock, length)
    if not payload.startswith(b"\xff\xd8"):
        raise ValueError("Frame payload is not a valid JPEG (missing SOI marker)")
    return payload


def connect_host(ip: str, port: int = STREAM_PORT) -> socket.socket:
    log.info("Connecting to host streamer at %s:%d", ip, port)
    sock = socket.create_connection((ip, port), timeout=CONNECT_TIMEOUT_SEC)
    sock.settimeout(RECV_TIMEOUT_SEC)
    log.info("TCP connected to %s:%d — waiting for handshake", ip, port)
    return sock


def _safe_close(sock: Optional[socket.socket], ip: str) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass
    log.info("Socket to %s closed", ip)


def stream_live_view(
    ip: str,
    *,
    duration_sec: float = DEFAULT_VIEW_SECONDS,
    image_slot: Any = None,
    status_slot: Any = None,
) -> tuple[int, str]:
    slot = image_slot if image_slot is not None else st.empty()
    status = status_slot if status_slot is not None else st.empty()
    frames = 0
    message = "Disconnected"
    sock: Optional[socket.socket] = None

    try:
        sock = connect_host(ip)
        status.info("🔄 Waiting for remote device to accept the connection request...")
        log.info("Consent wait started for %s (timeout %.0fs)", ip, CONSENT_WAIT_SEC)

        try:
            token = recv_handshake_token(sock, CONSENT_WAIT_SEC)
        except TimeoutError:
            message = REFUSED_ALERT
            log.warning("Consent wait timed out for %s", ip)
            status.error(REFUSED_ALERT)
            return frames, message
        except (ConnectionError, BrokenPipeError, OSError) as exc:
            message = REFUSED_ALERT
            log.warning("Consent handshake connection issue for %s: %s", ip, exc)
            status.error(REFUSED_ALERT)
            return frames, message

        if token not in _GRANTED_TOKENS:
            message = REFUSED_ALERT
            log.warning("Host denied consent for %s (token=%s)", ip, token)
            status.error(REFUSED_ALERT)
            return frames, message

        status.success("Handshake OK — rendering live desktop…")
        log.info("%s from %s — beginning frame render loop", token, ip)
        sock.settimeout(RECV_TIMEOUT_SEC)
        deadline = time.time() + max(3.0, duration_sec)

        while time.time() < deadline:
            jpeg = recv_jpeg_frame(sock)
            frames += 1
            slot.image(jpeg, caption=f"Live view · {ip} · frame {frames}", use_column_width=True)
            if frames == 1 or frames % 10 == 0:
                log.info("Rendered frame #%d (%d bytes) from %s", frames, len(jpeg), ip)
            time.sleep(0.01)

        message = f"Live view ended after {frames} frame(s). Press Connect View to resume."
        log.info("View session complete: %d frames from %s", frames, ip)
        status.success(message)
    except TimeoutError as exc:
        if frames == 0:
            message = REFUSED_ALERT
            log.warning("Timeout before first frame from %s: %s", ip, exc)
            status.error(REFUSED_ALERT)
        else:
            message = f"Connection timed out: {exc}"
            log.warning("%s (%s)", message, ip)
            status.error(message)
    except ConnectionRefusedError:
        message = (
            f"Connection refused at {ip}:{STREAM_PORT}. "
            "Is `host_streamer.py` running on that machine?"
        )
        log.warning(message)
        status.error(message)
    except (ConnectionError, BrokenPipeError, OSError) as exc:
        message = f"Connection lost after {frames} frame(s): {exc}"
        log.warning(message)
        status.warning(message if frames else f"Could not stream from host: {exc}")
    except ValueError as exc:
        message = f"Invalid data from host: {exc}"
        log.error(message)
        status.error(message)
    finally:
        _safe_close(sock, ip)

    return frames, message


def main() -> None:
    st.set_page_config(
        page_title="TIGER Hub",
        page_icon="🐅",
        layout="centered",
        initial_sidebar_state="expanded",
    )
    _inject_css()

    from backend.tiger_engine import (
        STATUS_CONFIRMED,
        STATUS_PENDING,
        TigerEngine,
    )

    engine = TigerEngine(workspace=_ROOT)
    poll_seconds = 2.5

    if "auto_stream_done" not in st.session_state:
        st.session_state.auto_stream_done = set()
    if "automation_armed" not in st.session_state:
        st.session_state.automation_armed = True

    st.markdown(
        """
        <div class="tiger-hero">
          <h1>🐅 TIGER Hub</h1>
          <p>
            Automated assistance workspace. SMS session codes are tracked locally;
            when a host confirms, the live remote viewport opens without a manual Connect click.
          </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.markdown("### Session tracking")
        st.caption("Dispatch a simulated SMS invite, then confirm the host code.")
        invite_ip = st.text_input("Host IP for invite", value="127.0.0.1", key="invite_host_ip")
        invite_dest = st.text_input("Destination (optional)", value="", key="invite_dest")
        if st.button("Dispatch SMS invitation", use_container_width=True):
            result = engine.dispatch_sms_invitation(invite_ip, invite_dest)
            if result.get("ok"):
                sid = result["session"]["session_id"]
                st.success(f"Saved {sid} as {STATUS_PENDING}")
                st.code(sid)
            else:
                st.error(result.get("message", "Dispatch failed"))

        st.divider()
        confirm_code = st.text_input(
            "Host SMS response code",
            placeholder="TIGER-123456",
            key="host_confirm_code",
            help="Enter the code when the host responds to the SMS invitation.",
        )
        if st.button("Confirm host SMS code", use_container_width=True):
            confirmed = engine.confirm_session(confirm_code, confirm_code)
            if confirmed.get("ok"):
                st.success(confirmed["message"])
                st.session_state.automation_armed = True
            else:
                st.error(confirmed.get("message", "Confirm failed"))

        st.divider()
        st.checkbox("Auto-connect when CONFIRMED", key="automation_armed")
        sessions = engine.list_sessions()
        if sessions:
            st.markdown("#### Active sessions")
            for row in sessions[:8]:
                st.caption(
                    f"{row.get('session_id')} · {row.get('status')} · host {row.get('host_ip')}"
                )
        else:
            st.caption("No sessions in logs/active_sessions.json yet.")

    image_slot = st.empty()
    status_slot = st.empty()

    confirmed_rows = engine.list_sessions(status=STATUS_CONFIRMED)
    auto_target = None
    for row in confirmed_rows:
        sid = str(row.get("session_id") or "")
        if sid and sid not in st.session_state.auto_stream_done:
            auto_target = row
            break

    if st.session_state.automation_armed and auto_target:
        sid = str(auto_target["session_id"])
        host = str(auto_target.get("host_ip") or "")
        status_slot.info(
            f"Session `{sid}` is CONFIRMED — bypassing menus and opening remote viewport…"
        )
        engine.mark_session_streaming(sid)
        st.session_state.auto_stream_done.add(sid)
        ok, normalized, msg = validate_host_ip(host)
        if not ok:
            status_slot.error(msg)
        else:
            with st.spinner("Automated remote connection in progress…"):
                stream_live_view(
                    normalized,
                    duration_sec=float(DEFAULT_VIEW_SECONDS),
                    image_slot=image_slot,
                    status_slot=status_slot,
                )
        time.sleep(poll_seconds)
        st.rerun()

    show_manual = not (st.session_state.automation_armed and confirmed_rows)
    if show_manual:
        st.markdown('<div class="search-shell">', unsafe_allow_html=True)
        host_ip = st.text_input(
            "Host IP",
            value="127.0.0.1",
            placeholder="Search host IP address (e.g. 127.0.0.1)",
            label_visibility="collapsed",
            key="tiger_remote_host_ip",
        )
        st.markdown("</div>", unsafe_allow_html=True)

        cols = st.columns([2, 1])
        with cols[0]:
            duration = st.slider(
                "View session length (seconds)",
                min_value=5,
                max_value=60,
                value=DEFAULT_VIEW_SECONDS,
                help="Used for manual Connect View sessions.",
            )
        with cols[1]:
            connect = st.button("Connect View", type="primary", use_container_width=True)

        st.markdown(
            """
            <div class="view-card">
              <h3>Live desktop card</h3>
              <div class="view-meta">
                Automation watches <code>logs/active_sessions.json</code>. When status becomes
                <strong>CONFIRMED</strong>, TIGER opens the socket stream automatically.
                Manual Connect remains available while waiting.
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        if connect:
            ok, normalized, msg = validate_host_ip(host_ip)
            if not ok:
                log.warning("Rejected host input: %s", msg)
                status_slot.error(msg)
            else:
                with st.spinner(f"Connecting to {normalized}:{STREAM_PORT}…"):
                    stream_live_view(
                        normalized,
                        duration_sec=float(duration),
                        image_slot=image_slot,
                        status_slot=status_slot,
                    )
        else:
            pending = engine.list_sessions(status=STATUS_PENDING)
            if pending:
                status_slot.info(
                    f"🔄 Monitoring {len(pending)} PENDING invitation(s) in "
                    "`logs/active_sessions.json`…"
                )
            else:
                image_slot.info(
                    "Waiting for a CONFIRMED session or a manual Connect View. "
                    "Start `host_streamer.py` on the target host."
                )

    st.markdown(
        """
        <p class="footer-note">
          Desktop shortcut: <code>python create_desktop_icon.py</code> ·
          Host: <code>python host_streamer.py</code> · Port 9999 · Authorized use only
        </p>
        """,
        unsafe_allow_html=True,
    )

    if st.session_state.automation_armed and not auto_target:
        time.sleep(poll_seconds)
        st.rerun()


if __name__ == "__main__":
    main()
