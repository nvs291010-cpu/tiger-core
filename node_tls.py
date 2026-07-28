"""TLS credentials and stealth socket helpers for Jarvis remote nodes."""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

_TLS_DIR = Path(__file__).resolve().parent / "jarvis_node_tls"
_DEFAULT_CERT = _TLS_DIR / "node_server.crt"
_DEFAULT_KEY = _TLS_DIR / "node_server.key"


def tls_enabled() -> bool:
    return os.getenv("JARVIS_NODE_TLS", "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def stealth_drop(conn: socket.socket) -> None:
    """Close connection without sending data (stealth mode for scanners / bad auth)."""
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        conn.close()
    except OSError:
        pass


def _cert_paths() -> tuple[Path, Path]:
    cert = Path(os.getenv("JARVIS_NODE_CERT", str(_DEFAULT_CERT)))
    key = Path(os.getenv("JARVIS_NODE_KEY", str(_DEFAULT_KEY)))
    return cert, key


def _generate_self_signed_cert(cert_path: Path, key_path: Path) -> None:
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as exc:
        raise RuntimeError(
            "Install cryptography for auto TLS cert generation, or set "
            "JARVIS_NODE_CERT and JARVIS_NODE_KEY to existing PEM files."
        ) from exc

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Jarvis"),
            x509.NameAttribute(NameOID.COMMON_NAME, "jarvis-node-local"),
        ]
    )
    san_ips = [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    try:
        import socket as _socket

        host = _socket.gethostname()
        for info in _socket.getaddrinfo(host, None, family=_socket.AF_INET):
            san_ips.append(x509.IPAddress(ipaddress.ip_address(info[4][0])))
    except OSError:
        pass

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(san_ips), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _generate_with_openssl(cert_path: Path, key_path: Path) -> bool:
    openssl = os.getenv("OPENSSL_BIN", "openssl")
    try:
        cert_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                openssl,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-keyout",
                str(key_path),
                "-out",
                str(cert_path),
                "-days",
                "3650",
                "-nodes",
                "-subj",
                "/CN=jarvis-node-local/O=Jarvis",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return cert_path.is_file() and key_path.is_file()
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_tls_material() -> tuple[str, str]:
    """Return (certfile, keyfile) paths, generating a LAN self-signed cert if needed."""
    cert_path, key_path = _cert_paths()
    if not cert_path.is_file() or not key_path.is_file():
        if not _generate_with_openssl(cert_path, key_path):
            _generate_self_signed_cert(cert_path, key_path)
    return str(cert_path), str(key_path)


def create_server_ssl_context() -> ssl.SSLContext:
    certfile, keyfile = ensure_tls_material()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    ctx.options |= ssl.OP_NO_COMPRESSION
    return ctx


def create_client_ssl_context() -> ssl.SSLContext:
    ca_path = client_ca_path()
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cafile=str(ca_path))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def client_ca_path() -> Path:
    env = os.getenv("JARVIS_NODE_CA", "").strip()
    if env:
        path = Path(env)
        if path.is_file():
            return path
        raise FileNotFoundError(f"JARVIS_NODE_CA not found: {path}")
    bundled = _DEFAULT_CERT
    if bundled.is_file():
        return bundled
    raise FileNotFoundError(
        "No TLS trust anchor for Jarvis server. Copy jarvis_node_tls/node_server.crt "
        "from the Jarvis host to this device and set JARVIS_NODE_CA or place it at "
        f"{bundled}"
    )


def wrap_server_socket(conn: socket.socket) -> ssl.SSLSocket:
    return create_server_ssl_context().wrap_socket(conn, server_side=True)


def wrap_client_socket(conn: socket.socket, server_hostname: str) -> ssl.SSLSocket:
    return create_client_ssl_context().wrap_socket(
        conn, server_hostname=server_hostname or "jarvis-node-local"
    )
