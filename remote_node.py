#!/usr/bin/env python3
"""
Jarvis Remote Node — run on a secondary device on the same Wi-Fi/LAN.

Connects to the main Jarvis server and executes commands (camera, files, audio).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import socket
import sys
import time
import uuid
from pathlib import Path

PERMISSIONS_FILE = Path(__file__).resolve().parent / "jarvis_node_permissions.json"
DEFAULT_PORT = 8765
READ_BUFFER = 65536


def load_permissions() -> dict:
    if not PERMISSIONS_FILE.is_file():
        return {}
    try:
        return json.loads(PERMISSIONS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_permissions(perms: dict) -> None:
    PERMISSIONS_FILE.write_text(json.dumps(perms, indent=2), encoding="utf-8")


def _prompt_yes_no(prompt: str) -> bool:
    while True:
        answer = input(f"\n>>> {prompt} [y/N]: ").strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no", ""):
            return False
        print("    Please answer y or n.")


def print_startup_banner() -> None:
    banner = """
╔══════════════════════════════════════════════════════════════════╗
║           JARVIS REMOTE NODE — DEVICE OWNER NOTICE               ║
╠══════════════════════════════════════════════════════════════════╣
║  This program connects YOUR device to YOUR Jarvis assistant      ║
║  on your local network. You must explicitly approve setup and    ║
║  enable OS privacy permissions yourself.                         ║
║                                                                  ║
║  Jarvis does NOT run hidden, bypass system dialogs, or delete      ║
║  mail on your behalf. Keep this terminal window visible.         ║
╚══════════════════════════════════════════════════════════════════╝
"""
    print(banner)


def print_os_permission_checklist() -> None:
    system = platform.system()
    print("\n" + "─" * 66)
    print("ACTION REQUIRED: Enable permissions in your OS settings")
    print("─" * 66)
    if system == "Windows":
        print("  • Camera:  Settings → Privacy & security → Camera → allow Python")
        print("  • Files:   Settings → Privacy → File system (or allow folder access)")
        print("  • Location: Settings → Privacy & security → Location → allow Python")
        print("  • Microphone (optional audio): Privacy → Microphone")
    elif system == "Darwin":
        print("  • System Settings → Privacy & Security → Camera / Files / Location")
    else:
        print("  • Use your desktop environment privacy controls for Camera,")
        print("    Files, Location, and Microphone for this Python process.")
    print("─" * 66)
    input("\nPress ENTER after you have reviewed (or opened) OS privacy settings… ")


def ensure_permissions_once() -> dict:
    perms = load_permissions()
    print_startup_banner()

    if not perms.get("setup_confirmed"):
        print("\n*** SETUP CONFIRMATION ***")
        print(
            "You are about to register this device as an authorized Jarvis remote node.\n"
            "Only continue if YOU initiated this setup on equipment you own."
        )
        if not _prompt_yes_no("I confirm I want to set up Jarvis Remote Node on this device"):
            print("Setup cancelled. Exiting.")
            sys.exit(0)
        print_os_permission_checklist()
        perms["setup_confirmed"] = True
        save_permissions(perms)

    if not perms.get("granted"):
        print("\n*** IN-APP PERMISSION TOGGLES (manual) ***")
        print("Enable each capability below. You can decline any item.")

        files_ok = _prompt_yes_no("Allow Jarvis to access FILES on this device when commanded")
        camera_ok = _prompt_yes_no("Allow Jarvis to access CAMERA on this device when commanded")
        location_ok = _prompt_yes_no(
            "Allow Jarvis LOCATION context on this device when commanded"
        )
        mic_ok = _prompt_yes_no("Allow Jarvis AUDIO playback / microphone-related actions")

        if not any((files_ok, camera_ok, location_ok, mic_ok)):
            print("No permissions granted. Exiting.")
            sys.exit(1)

        perms = {
            "granted": True,
            "setup_confirmed": True,
            "files": files_ok,
            "camera": camera_ok,
            "location": location_ok,
            "mic": mic_ok,
            "granted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        save_permissions(perms)
        print("\nPermissions saved to", PERMISSIONS_FILE)
        print_os_permission_checklist()
    else:
        print(
            "\nPermissions already configured. To change them, delete:\n  ",
            PERMISSIONS_FILE,
        )
    return perms


def send_json(sock: socket.socket, obj: dict) -> None:
    sock.sendall(json.dumps(obj).encode("utf-8") + b"\n")


def recv_json(sock: socket.socket) -> dict | None:
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            return None
        buf += chunk
    line, _rest = buf.split(b"\n", 1)
    return json.loads(line.decode("utf-8"))


def cmd_stream_cam(params: dict) -> dict:
    perms = load_permissions()
    if not perms.get("camera"):
        return {"ok": False, "error": "Camera permission not granted."}
    try:
        import cv2
    except ImportError:
        return {"ok": False, "error": "opencv-python (cv2) not installed on this node."}

    index = int(params.get("device_index", 0))
    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        return {"ok": False, "error": "Could not open camera."}
    ok, frame = cap.read()
    cap.release()
    if not ok:
        return {"ok": False, "error": "Camera read failed."}
    ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    if not ok:
        return {"ok": False, "error": "JPEG encode failed."}
    b64 = base64.b64encode(encoded.tobytes()).decode("ascii")
    return {"ok": True, "data": {"image_b64": b64, "format": "jpeg"}}


def cmd_fetch_file(params: dict) -> dict:
    perms = load_permissions()
    if not perms.get("files"):
        return {"ok": False, "error": "File permission not granted."}

    path = params.get("path") or "."
    list_only = bool(params.get("list_only", True))
    target = Path(path).expanduser().resolve()

    if list_only:
        if not target.is_dir():
            return {"ok": False, "error": f"Not a directory: {target}"}
        entries = []
        for child in sorted(target.iterdir())[:200]:
            try:
                stat = child.stat()
                entries.append(
                    {
                        "name": child.name,
                        "is_dir": child.is_dir(),
                        "size": stat.st_size,
                    }
                )
            except OSError:
                continue
        return {"ok": True, "data": {"path": str(target), "entries": entries}}

    if not target.is_file():
        return {"ok": False, "error": "File not found."}
    if target.stat().st_size > 2_000_000:
        return {"ok": False, "error": "File too large (>2MB)."}
    data = base64.b64encode(target.read_bytes()).decode("ascii")
    return {
        "ok": True,
        "data": {"path": str(target), "content_b64": data, "name": target.name},
    }


def cmd_audio_uplink(params: dict) -> dict:
    """Play compressed PCM received from the Jarvis desktop (speaker on this node)."""
    perms = load_permissions()
    if not perms.get("mic"):
        return {"ok": False, "error": "Audio permission not granted on node."}
    payload = params.get("payload_b64")
    if not payload:
        return {"ok": False, "error": "payload_b64 required."}
    try:
        import zlib

        import numpy as np
        import sounddevice as sd

        raw = zlib.decompress(base64.b64decode(payload))
        rate = int(params.get("rate", 16000))
        samples = np.frombuffer(raw, dtype=np.int16)
        sd.play(samples, samplerate=rate, blocking=False)
        count = int(samples.size)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "data": {"played_samples": count}}


def cmd_capture_audio(params: dict) -> dict:
    """Capture a short mic chunk on this node for the Jarvis desktop playback."""
    perms = load_permissions()
    if not perms.get("mic"):
        return {"ok": False, "error": "Audio permission not granted on node."}
    try:
        import zlib

        import numpy as np
        import sounddevice as sd

        rate = int(params.get("rate", 16000))
        ms = max(80, min(500, int(params.get("ms", 250))))
        frames = int(rate * ms / 1000)
        rec = sd.rec(frames, samplerate=rate, channels=1, dtype="int16")
        sd.wait()
        blob = zlib.compress(rec.tobytes())
        b64 = base64.b64encode(blob).decode("ascii")
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "data": {
            "payload_b64": b64,
            "rate": rate,
            "codec": "zlib-int16",
        },
    }


def cmd_play_audio(params: dict) -> dict:
    perms = load_permissions()
    if not perms.get("mic"):
        return {"ok": False, "error": "Audio permission not granted on node."}

    path = params.get("path")
    if not path:
        return {"ok": False, "error": "path required."}
    target = Path(path).expanduser()
    if not target.is_file():
        return {"ok": False, "error": "Audio file not found."}

    if platform.system() == "Windows":
        import winsound

        winsound.PlaySound(str(target), winsound.SND_FILENAME | winsound.SND_ASYNC)
    else:
        import subprocess

        subprocess.Popen(
            ["ffplay", "-nodisp", "-autoexit", str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return {"ok": True, "data": {"played": str(target)}}


def dispatch_command(action: str, params: dict) -> dict:
    if action == "stream_cam":
        return cmd_stream_cam(params)
    if action == "fetch_file":
        return cmd_fetch_file(params)
    if action == "play_audio":
        return cmd_play_audio(params)
    if action == "audio_uplink":
        return cmd_audio_uplink(params)
    if action == "capture_audio":
        return cmd_capture_audio(params)
    if action == "ping":
        return {"ok": True, "data": {"pong": True, "time": time.time()}}
    return {"ok": False, "error": f"Unknown action {action!r}."}


def run_client(host: str, port: int, token: str, device_name: str) -> None:
    from node_tls import tls_enabled, wrap_client_socket

    node_id = str(uuid.uuid4())
    while True:
        sock: socket.socket | None = None
        try:
            print(f"Connecting to Jarvis server {host}:{port}…")
            raw = socket.create_connection((host, port), timeout=15)
            if tls_enabled():
                sock = wrap_client_socket(raw, host)
            else:
                sock = raw
            register = {
                "type": "register",
                "token": token,
                "node_id": node_id,
                "device_name": device_name,
                "platform": platform.platform(),
            }
            send_json(sock, register)
            sock.settimeout(20.0)
            ack = recv_json(sock)
            if not ack or ack.get("type") != "registered":
                print("Registration failed (stealth server — no details). Retrying…")
                time.sleep(5)
                continue
            node_id = str(ack.get("node_id") or node_id)
            print("Registered as node", node_id)
            sock.settimeout(None)

            buf = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("Server closed connection.")
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    msg = json.loads(line.decode("utf-8"))
                    if msg.get("type") != "command":
                        continue
                    cmd_id = msg.get("id")
                    action = msg.get("action", "")
                    params = msg.get("params") or {}
                    result = dispatch_command(action, params)
                    send_json(
                        sock,
                        {
                            "type": "response",
                            "command_id": cmd_id,
                            "ok": bool(result.get("ok")),
                            "data": result.get("data"),
                            "error": result.get("error"),
                        },
                    )
        except FileNotFoundError as exc:
            print(exc)
            sys.exit(1)
        except (ConnectionError, OSError, json.JSONDecodeError) as exc:
            print("Connection lost:", exc, "— retrying in 5s…")
            time.sleep(5)
        finally:
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Jarvis Remote Node client")
    parser.add_argument(
        "--server",
        default=os.getenv("JARVIS_SERVER_HOST", "127.0.0.1"),
        help="Jarvis server IP address",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("JARVIS_NODE_PORT", str(DEFAULT_PORT))),
    )
    parser.add_argument(
        "--token",
        default=os.getenv("JARVIS_NODE_TOKEN", "jarvis-change-me"),
    )
    parser.add_argument(
        "--name",
        default=os.getenv("JARVIS_NODE_NAME", platform.node()),
        help="Device display name",
    )
    parser.add_argument(
        "--ca",
        default=os.getenv("JARVIS_NODE_CA", ""),
        help="Path to Jarvis server TLS certificate (jarvis_node_tls/node_server.crt)",
    )
    args = parser.parse_args()

    if args.ca:
        os.environ["JARVIS_NODE_CA"] = args.ca

    ensure_permissions_once()
    run_client(args.server, args.port, args.token.strip(), args.name)


if __name__ == "__main__":
    main()
