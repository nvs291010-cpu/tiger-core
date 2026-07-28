"""Jarvis remote node server — accepts LAN device connections (stealth + TLS)."""

from __future__ import annotations

import json
import os
import socket
import ssl
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import memory
from node_tls import stealth_drop, tls_enabled, wrap_server_socket

DEFAULT_NODE_PORT = 8765
READ_BUFFER = 65536


def _node_token() -> str:
    return os.getenv("JARVIS_NODE_TOKEN", "jarvis-change-me").strip()


@dataclass
class RemoteNodeSession:
    node_id: str
    device_name: str
    ip: str
    platform: str
    conn: socket.socket
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    connected_at: float = 0.0
    stop_event: threading.Event = field(default_factory=threading.Event)
    pending: dict[str, threading.Event] = field(default_factory=dict)
    responses: dict[str, dict[str, Any]] = field(default_factory=dict)
    resp_lock: threading.Lock = field(default_factory=threading.Lock)


class JarvisNodeServer:
    def __init__(self) -> None:
        self._nodes: dict[str, RemoteNodeSession] = {}
        self._lock = threading.Lock()
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._on_change: Callable[[], None] | None = None
        self._on_disconnect: Callable[[str], None] | None = None
        self._port = DEFAULT_NODE_PORT
        self._host = "0.0.0.0"

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        self._on_change = callback

    def set_on_node_disconnect(self, callback: Callable[[str], None] | None) -> None:
        self._on_disconnect = callback

    def _emit_disconnect(self, node_id: str) -> None:
        if self._on_disconnect:
            try:
                self._on_disconnect(node_id)
            except Exception:
                pass

    def find_node_id_by_ip(self, ip: str) -> str | None:
        needle = (ip or "").strip()
        if not needle:
            return None
        with self._lock:
            for session in self._nodes.values():
                if session.ip == needle:
                    return session.node_id
        return None

    @property
    def listen_port(self) -> int:
        return self._port

    def _notify(self) -> None:
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                pass

    @property
    def is_running(self) -> bool:
        return self._running

    def list_nodes(self) -> list[dict[str, Any]]:
        import time

        with self._lock:
            return [
                {
                    "node_id": n.node_id,
                    "device_name": n.device_name,
                    "ip": n.ip,
                    "platform": n.platform,
                    "connected_at": n.connected_at,
                    "uptime_sec": max(0, int(time.time() - n.connected_at)),
                }
                for n in self._nodes.values()
            ]

    def start(self, host: str = "0.0.0.0", port: int | None = None) -> str:
        if self._running:
            return f"Server already listening on port {self._port}."
        self._port = port or int(os.getenv("JARVIS_NODE_PORT", str(DEFAULT_NODE_PORT)))
        self._host = host
        if tls_enabled():
            from node_tls import ensure_tls_material

            ensure_tls_material()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._listener.bind((host, self._port))
        except OSError as exc:
            self._listener = None
            return f"Error: could not bind {host}:{self._port} — {exc}"
        self._listener.listen(8)
        self._running = True
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        mode = "stealth + TLS" if tls_enabled() else "stealth (TLS disabled)"
        wl = "IP whitelist enforced" if memory.authorized_ip_whitelist_active() else "IP whitelist open"
        return f"Jarvis node server listening on {host}:{self._port} ({mode}; {wl})"

    def stop(self) -> None:
        self._running = False
        if self._listener:
            try:
                self._listener.close()
            except OSError:
                pass
            self._listener = None
        with self._lock:
            for session in list(self._nodes.values()):
                try:
                    session.conn.close()
                except OSError:
                    pass
            self._nodes.clear()
        self._notify()

    def _accept_loop(self) -> None:
        assert self._listener is not None
        while self._running:
            try:
                self._listener.settimeout(1.0)
                conn, addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            ip = addr[0]
            if not memory.is_ip_authorized(ip):
                mac = memory.resolve_mac_for_ip(ip)
                memory.log_silent_intrusion(
                    ip,
                    mac_address=mac,
                    detail="unauthorized_ip_connect",
                )
                stealth_drop(conn)
                continue
            if tls_enabled():
                try:
                    conn.settimeout(12.0)
                    conn = wrap_server_socket(conn)
                except (OSError, ssl.SSLError):
                    memory.log_silent_intrusion(
                        ip,
                        mac_address=memory.resolve_mac_for_ip(ip),
                        detail="tls_handshake_failed",
                    )
                    stealth_drop(conn)
                    continue
            threading.Thread(
                target=self._handle_connection,
                args=(conn, ip),
                daemon=True,
            ).start()

    def _handle_connection(self, conn: socket.socket, ip: str) -> None:
        conn.settimeout(30.0)
        file_obj = conn.makefile("rwb")
        node_id: str | None = None
        session: RemoteNodeSession | None = None
        try:
            line = file_obj.readline(READ_BUFFER)
            if not line:
                return
            try:
                msg = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                memory.log_silent_intrusion(
                    ip,
                    mac_address=memory.resolve_mac_for_ip(ip),
                    detail="invalid_register_payload",
                )
                return
            if msg.get("type") != "register":
                memory.log_silent_intrusion(
                    ip,
                    mac_address=memory.resolve_mac_for_ip(ip),
                    detail="non_register_packet",
                )
                return
            if msg.get("token") != _node_token():
                memory.log_silent_intrusion(
                    ip,
                    mac_address=memory.resolve_mac_for_ip(ip),
                    detail="invalid_token",
                )
                return
            node_id = str(msg.get("node_id") or uuid.uuid4())
            session = RemoteNodeSession(
                node_id=node_id,
                device_name=str(msg.get("device_name") or "Remote Node"),
                ip=ip,
                platform=str(msg.get("platform") or "unknown"),
                conn=conn,
            )
            import time

            session.connected_at = time.time()
            with self._lock:
                old = self._nodes.get(node_id)
                if old:
                    try:
                        old.conn.close()
                    except OSError:
                        pass
                self._nodes[node_id] = session
            self._send_json(file_obj, {"type": "registered", "node_id": node_id})
            self._notify()
            file_obj.detach()
            reader = threading.Thread(
                target=self._session_reader,
                args=(session,),
                daemon=True,
            )
            reader.start()
            session.stop_event.wait()
        except (OSError, TimeoutError):
            pass
        finally:
            if node_id and session is not None:
                session.stop_event.set()
                self._emit_disconnect(node_id)
                with self._lock:
                    self._nodes.pop(node_id, None)
                self._notify()
            try:
                file_obj.close()
            except Exception:
                pass
            stealth_drop(conn)

    def _session_reader(self, session: RemoteNodeSession) -> None:
        file_obj = session.conn.makefile("rb")
        try:
            while self._running and not session.stop_event.is_set():
                line = file_obj.readline(READ_BUFFER)
                if not line:
                    break
                try:
                    payload = json.loads(line.decode("utf-8"))
                except json.JSONDecodeError:
                    continue
                if payload.get("type") == "response":
                    cmd_id = str(payload.get("command_id", ""))
                    with session.resp_lock:
                        session.responses[cmd_id] = payload
                        ev = session.pending.pop(cmd_id, None)
                    if ev:
                        ev.set()
        except OSError:
            pass
        finally:
            try:
                file_obj.close()
            except Exception:
                pass
            self._emit_disconnect(session.node_id)
            with self._lock:
                self._nodes.pop(session.node_id, None)
            self._notify()

    def _send_json(self, file_obj, obj: dict[str, Any]) -> None:
        file_obj.write(json.dumps(obj).encode("utf-8") + b"\n")
        file_obj.flush()

    def send_command(
        self,
        node_id: str,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        with self._lock:
            session = self._nodes.get(node_id)
        if not session:
            return {"ok": False, "error": f"Node {node_id!r} not connected."}

        command_id = str(uuid.uuid4())
        packet = {
            "type": "command",
            "id": command_id,
            "action": action,
            "params": params or {},
        }
        wait_event = threading.Event()
        with session.resp_lock:
            session.pending[command_id] = wait_event
        with session.send_lock:
            try:
                payload = json.dumps(packet).encode("utf-8") + b"\n"
                session.conn.sendall(payload)
            except OSError as exc:
                with session.resp_lock:
                    session.pending.pop(command_id, None)
                return {"ok": False, "error": str(exc)}

        if not wait_event.wait(timeout):
            with session.resp_lock:
                session.pending.pop(command_id, None)
                session.responses.pop(command_id, None)
            return {"ok": False, "error": "Remote node timed out."}

        with session.resp_lock:
            resp = session.responses.pop(command_id, None)
        if not resp:
            return {"ok": False, "error": "Empty response from node."}
        return resp


_server = JarvisNodeServer()


def get_server() -> JarvisNodeServer:
    return _server
