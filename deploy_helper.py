"""Deploy remote_node.py to secondary devices via email and optional LAN download."""

from __future__ import annotations

import email.utils
import io
import os
import secrets
import smtplib
import socket
import threading
import time
import zipfile
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Callable

_PROJECT_ROOT = Path(__file__).resolve().parent
_REMOTE_NODE = _PROJECT_ROOT / "remote_node.py"
_NODE_TLS = _PROJECT_ROOT / "node_tls.py"
_TLS_CERT = _PROJECT_ROOT / "jarvis_node_tls" / "node_server.crt"

_lan_server_thread: threading.Thread | None = None
_lan_server_httpd = None
_lan_server_token: str | None = None
_lan_server_lock = threading.Lock()


def _validate_email(address: str) -> str:
    addr = (address or "").strip()
    if "@" not in addr or addr.startswith("@") or addr.endswith("@"):
        raise ValueError("Invalid email address.")
    return addr


def get_local_lan_ip() -> str:
    """Best-effort primary LAN IPv4 for download links."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def build_setup_instructions(
    *,
    server_host: str | None = None,
    port: int | None = None,
    lan_download_url: str | None = None,
) -> str:
    host = (server_host or os.getenv("JARVIS_SERVER_HOST") or get_local_lan_ip()).strip()
    node_port = port or int(os.getenv("JARVIS_NODE_PORT", "8765"))
    token_note = (
        "Use the same JARVIS_NODE_TOKEN you configured in Jarvis .env "
        "(never share it in public email — prefer telling the device owner in person)."
    )
    lines = [
        "JARVIS REMOTE NODE — SETUP INSTRUCTIONS",
        "=" * 50,
        "",
        "1. Save the attached files (or download from your home LAN link below).",
        "2. Install Python 3.10+ on the secondary device.",
        "3. Optional: pip install opencv-python for camera streaming.",
        "4. Copy jarvis_node_tls/node_server.crt from the Jarvis PC if using TLS.",
        "",
        "Run from the folder containing remote_node.py:",
        "",
        f'  python remote_node.py --server {host} --port {node_port} --name "My-Device"',
        "",
        "When prompted, confirm setup and enable Camera, Files, and Location",
        "in your operating system privacy settings (Jarvis will show reminders).",
        "",
        token_note,
        "",
    ]
    if lan_download_url:
        lines.extend(
            [
                "Internal network download (same Wi‑Fi/LAN only):",
                f"  {lan_download_url}",
                "",
                "This link works only while Jarvis is running the temporary",
                "deployment server on your local network. It does not expose",
                "your node to the public internet.",
                "",
            ]
        )
    lines.append(
        "Compliance: you must manually approve all permissions. "
        "Jarvis does not hide processes or bypass OS authorization screens."
    )
    return "\n".join(lines)


def create_deployment_zip() -> bytes:
    """Zip remote_node.py and required helpers for a secondary device."""
    if not _REMOTE_NODE.is_file():
        raise FileNotFoundError(f"Missing {_REMOTE_NODE}")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(_REMOTE_NODE, arcname="remote_node.py")
        if _NODE_TLS.is_file():
            zf.write(_NODE_TLS, arcname="node_tls.py")
        if _TLS_CERT.is_file():
            zf.writestr(
                "jarvis_node_tls/README.txt",
                "Place node_server.crt here and run remote_node.py with:\n"
                "  --ca jarvis_node_tls/node_server.crt\n",
            )
            zf.write(_TLS_CERT, arcname="jarvis_node_tls/node_server.crt")
        zf.writestr(
            "SETUP.txt",
            build_setup_instructions(lan_download_url=None),
        )
    return buf.getvalue()


def _make_download_handler(token: str, zip_bytes: bytes):
    from http.server import BaseHTTPRequestHandler

    prefix = f"/dl/{token}/"
    node_path = _REMOTE_NODE

    class DeployDownloadHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if not self.path.startswith(prefix):
                self.send_response(404)
                self.end_headers()
                return
            name = self.path[len(prefix) :].lstrip("/") or "jarvis_remote_node.zip"
            if name not in ("jarvis_remote_node.zip", "remote_node.py"):
                self.send_response(404)
                self.end_headers()
                return
            if name == "remote_node.py" and node_path.is_file():
                body = node_path.read_bytes()
                ctype = "text/x-python"
                fname = "remote_node.py"
            else:
                body = zip_bytes
                ctype = "application/zip"
                fname = "jarvis_remote_node.zip"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{fname}"',
            )
            self.end_headers()
            self.wfile.write(body)

    return DeployDownloadHandler


def start_lan_download_server(
    *,
    duration_sec: int = 900,
    bind_port: int | None = None,
    on_started: Callable[[str], None] | None = None,
) -> str:
    """
    Start a short-lived HTTP server on the local LAN to download the deployment zip.
    Returns the full download URL (internal network only).
    """
    global _lan_server_thread, _lan_server_httpd, _lan_server_token

    from http.server import ThreadingHTTPServer

    port = bind_port or int(os.getenv("JARVIS_DEPLOY_PORT", "8877"))
    token = secrets.token_urlsafe(24)
    zip_bytes = create_deployment_zip()
    handler_cls = _make_download_handler(token, zip_bytes)

    with _lan_server_lock:
        stop_lan_download_server()
        httpd = ThreadingHTTPServer(("0.0.0.0", port), handler_cls)
        httpd.daemon_threads = True
        _lan_server_httpd = httpd
        _lan_server_token = token

        def _serve() -> None:
            def _shutdown_later() -> None:
                time.sleep(max(60, duration_sec))
                try:
                    httpd.shutdown()
                except Exception:
                    pass

            threading.Thread(target=_shutdown_later, daemon=True).start()
            httpd.serve_forever()

        _lan_server_thread = threading.Thread(target=_serve, daemon=True)
        _lan_server_thread.start()

    lan_ip = get_local_lan_ip()
    url = f"http://{lan_ip}:{port}/dl/{token}/jarvis_remote_node.zip"
    if on_started:
        on_started(url)
    return url


def stop_lan_download_server() -> None:
    global _lan_server_thread, _lan_server_httpd, _lan_server_token
    with _lan_server_lock:
        if _lan_server_httpd is not None:
            try:
                _lan_server_httpd.shutdown()
            except Exception:
                pass
            try:
                _lan_server_httpd.server_close()
            except Exception:
                pass
        _lan_server_httpd = None
        _lan_server_token = None
        _lan_server_thread = None


def send_remote_node_deployment_email(
    target_email: str,
    *,
    include_lan_download_link: bool = True,
    lan_duration_sec: int = 900,
) -> str:
    """
    Email remote_node deployment package and setup instructions to target_email.
    Uses SMTP settings from environment (JARVIS_SMTP_*).
    """
    to_addr = _validate_email(target_email)

    smtp_host = os.getenv("JARVIS_SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("JARVIS_SMTP_PORT", "587"))
    smtp_user = os.getenv("JARVIS_SMTP_USER", "").strip()
    smtp_password = os.getenv("JARVIS_SMTP_PASSWORD", "").strip()
    from_addr = os.getenv("JARVIS_SMTP_FROM", smtp_user).strip()

    if not smtp_host or not smtp_user or not smtp_password:
        return (
            "Error: SMTP not configured. Set JARVIS_SMTP_HOST, JARVIS_SMTP_USER, "
            "and JARVIS_SMTP_PASSWORD in .env (optional: JARVIS_SMTP_PORT, JARVIS_SMTP_FROM)."
        )

    lan_url: str | None = None
    if include_lan_download_link:
        try:
            lan_url = start_lan_download_server(duration_sec=lan_duration_sec)
        except OSError as exc:
            return f"Error: could not start LAN download server — {exc}"

    body_text = build_setup_instructions(lan_download_url=lan_url)
    zip_bytes = create_deployment_zip()

    msg = MIMEMultipart()
    msg["Subject"] = "Jarvis Remote Node — setup package (authorized device)"
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg.attach(MIMEText(body_text, "plain", "utf-8"))

    attach_zip = MIMEApplication(zip_bytes, _subtype="zip")
    attach_zip.add_header(
        "Content-Disposition",
        "attachment",
        filename="jarvis_remote_node.zip",
    )
    msg.attach(attach_zip)

    if _REMOTE_NODE.is_file():
        py_part = MIMEApplication(
            _REMOTE_NODE.read_bytes(),
            _subtype="octet-stream",
        )
        py_part.add_header(
            "Content-Disposition",
            "attachment",
            filename="remote_node.py",
        )
        msg.attach(py_part)

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=60) as smtp:
            smtp.ehlo()
            if smtp.has_extn("STARTTLS"):
                smtp.starttls()
                smtp.ehlo()
            smtp.login(smtp_user, smtp_password)
            smtp.sendmail(from_addr, [to_addr], msg.as_string())
    except smtplib.SMTPException as exc:
        return f"Error: email send failed — {exc}"

    parts = [f"Deployment email sent to {to_addr}."]
    if lan_url:
        parts.append(f"LAN download active ~{lan_duration_sec // 60} min: {lan_url}")
    return " ".join(parts)


def main() -> None:
    import argparse

    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description="Jarvis remote node deployment helper")
    parser.add_argument("email", help="Recipient email address")
    parser.add_argument(
        "--no-lan-link",
        action="store_true",
        help="Do not start temporary LAN download server",
    )
    args = parser.parse_args()
    result = send_remote_node_deployment_email(
        args.email,
        include_lan_download_link=not args.no_lan_link,
    )
    print(result)


if __name__ == "__main__":
    main()
