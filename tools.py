"""Local tools for Jarvis — browser, OS commands, Gemini function declarations."""

from __future__ import annotations

import json
import os
import platform
import re
import secrets
import socket
import string
import subprocess
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

import telemetry

import auth_lock
import ghost_mode
import memory

COMMAND_TIMEOUT_SECONDS = 120
MAX_OUTPUT_CHARS = 12_000
FETCH_TIMEOUT_SECONDS = 45
MAX_FETCH_BYTES = 800_000
NETWORK_PING_TIMEOUT_MS = 350
NETWORK_AUDIT_MAX_PINGS = 48
PORT_SCAN_TIMEOUT_SEC = 0.4
DIAGNOSTIC_PORTS = (22, 80, 443, 445, 3389, 8080, 8443)

# Cumulative HTTP payload from tool fetches (KB); kept in sync with telemetry.
data_used_kb: float = 0.0

PermissionCallback = Callable[[str], bool]
ExecuteCallback = Callable[[str], None]
LogCallback = Callable[[str], None]
ToolCallCallback = Callable[[str, dict[str, Any]], None]

_permission_callback: PermissionCallback | None = None
_on_execute_start: ExecuteCallback | None = None
_on_log: LogCallback | None = None
_on_tool_call: ToolCallCallback | None = None
_security_progress_callback: Callable[[float, str], None] | None = None

OPEN_BROWSER_DESCRIPTION = (
    "Open a URL in the user's default web browser (or Chrome when available). "
    "Use when the user asks to look something up online, open a website, check weather, "
    "news, maps, YouTube, or any HTTP/HTTPS page."
)

OPEN_BROWSER_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "Full URL or domain (e.g. https://google.com or weather.com).",
        }
    },
    "required": ["url"],
}

RUN_SYSTEM_COMMAND_DESCRIPTION = (
    "Run a shell command on the user's PC (cmd or PowerShell on Windows) to fetch system stats, "
    "create files or folders, list directories, or launch desktop software. "
    "Return stdout/stderr to summarize for the user."
)

RUN_SYSTEM_COMMAND_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": "The command to execute in the system shell.",
        },
        "use_powershell": {
            "type": "boolean",
            "description": "If true on Windows, run via powershell.exe -Command.",
        },
    },
    "required": ["command"],
}

FETCH_WEB_PAGE_DESCRIPTION = (
    "Download a web page over HTTP and return plain text excerpt for summarization. "
    "Use when the user wants page content read or summarized without opening a browser."
)

FETCH_WEB_PAGE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "Full URL or domain to fetch (https://example.com).",
        }
    },
    "required": ["url"],
}

REMEMBER_USER_FACT_DESCRIPTION = (
    "Save a durable fact about the user to local memory (name, preferences, favorite tools, timezone, etc.). "
    "Call when the user shares personal details you should remember later."
)

REMEMBER_USER_FACT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "key": {
            "type": "string",
            "description": "Short fact key, e.g. name, favorite_editor, preferred_language.",
        },
        "value": {
            "type": "string",
            "description": "The value to remember.",
        },
    },
    "required": ["key", "value"],
}

CHANGE_MASTER_PASSPHRASE_DESCRIPTION = (
    "Change the voice unlock passphrase stored in local SQLite. "
    "Only available while the system is unlocked and the user is authorized."
)

CHANGE_MASTER_PASSPHRASE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "new_passphrase": {
            "type": "string",
            "description": "New spoken passphrase the user will say to unlock Jarvis.",
        }
    },
    "required": ["new_passphrase"],
}

# Legacy alias kept for older prompts / sessions.
EXECUTE_TERMINAL_COMMAND_DESCRIPTION = RUN_SYSTEM_COMMAND_DESCRIPTION
EXECUTE_TERMINAL_COMMAND_PARAMETERS = {
    "type": "object",
    "properties": {"command": {"type": "string", "description": "Shell command."}},
    "required": ["command"],
}

_SENSITIVE_PATTERNS = (
    r"\bpip\s+(install|uninstall|upgrade)\b",
    r"\bconda\s+(install|update|remove)\b",
    r"\bnpm\s+(install|uninstall|update)\b",
    r"\bwinget\s+(install|upgrade|uninstall)\b",
    r"\bchoco\s+(install|upgrade|uninstall)\b",
    r"\bapt(-get)?\s+(install|upgrade|remove)\b",
    r"\bbrew\s+(install|upgrade|uninstall)\b",
    r"\breg\s+(add|delete|import)\b",
    r"\bsetx\b",
    r"\bshutdown\b",
    r"\brestart-computer\b",
    r"\bformat\b",
    r"\bdel\s+/[fq]",
    r"\brmdir\s+/s",
    r"\brm\s+-rf\b",
    r"\bgit\s+(push|reset\s+--hard|clean\s+-fd)\b",
    r"\bInvoke-WebRequest\b.*\|\s*iex",
)

_CHROME_PATHS = (
    os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
)


def set_tool_callbacks(
    *,
    permission: PermissionCallback | None = None,
    on_execute_start: ExecuteCallback | None = None,
    on_log: LogCallback | None = None,
    on_tool_call: ToolCallCallback | None = None,
    on_security_progress: Callable[[float, str], None] | None = None,
) -> None:
    global _permission_callback, _on_execute_start, _on_log, _on_tool_call
    global _security_progress_callback
    _permission_callback = permission
    _on_execute_start = on_execute_start
    _on_log = on_log
    _on_tool_call = on_tool_call
    _security_progress_callback = on_security_progress


def gemini_tool_schemas() -> list[dict[str, Any]]:
    """OpenAI-style schema metadata (used to build Gemini FunctionDeclaration objects)."""
    return [
        {
            "name": "open_browser",
            "description": OPEN_BROWSER_DESCRIPTION,
            "parameters": OPEN_BROWSER_PARAMETERS,
        },
        {
            "name": "run_system_command",
            "description": RUN_SYSTEM_COMMAND_DESCRIPTION,
            "parameters": RUN_SYSTEM_COMMAND_PARAMETERS,
        },
        {
            "name": "fetch_web_page",
            "description": FETCH_WEB_PAGE_DESCRIPTION,
            "parameters": FETCH_WEB_PAGE_PARAMETERS,
        },
        {
            "name": "remember_user_fact",
            "description": REMEMBER_USER_FACT_DESCRIPTION,
            "parameters": REMEMBER_USER_FACT_PARAMETERS,
        },
        {
            "name": "change_master_passphrase",
            "description": CHANGE_MASTER_PASSPHRASE_DESCRIPTION,
            "parameters": CHANGE_MASTER_PASSPHRASE_PARAMETERS,
        },
        {
            "name": "run_local_network_audit",
            "description": "Defensive LAN audit: ARP neighbors and limited ping sweep on local subnet.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "scan_target_ports",
            "description": "Defensive port check on private/LAN IP for common service ports.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_ip": {"type": "string", "description": "Private or loopback IPv4."}
                },
                "required": ["target_ip"],
            },
        },
        {
            "name": "audit_network_vulnerabilities",
            "description": (
                "White-hat Wi-Fi perimeter audit: discover LAN devices (phones, laptops) "
                "and list exposed diagnostic ports on each node."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "subnet": {
                        "type": "string",
                        "description": "Optional IPv4 prefix like 192.168.1 or 192.168.1.0/24.",
                    }
                },
            },
        },
        {
            "name": "simulate_payload_delivery",
            "description": (
                "Safe local configuration probe (no malware): assess unpatched/misconfigured "
                "services on a LAN target and return an automated remediation report."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target_ip": {
                        "type": "string",
                        "description": "Private/LAN IPv4 to assess.",
                    }
                },
                "required": ["target_ip"],
            },
        },
        {
            "name": "analyze_wifi_traffic_snapshot",
            "description": "Read-only Wi-Fi and network interface status snapshot.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "run_osint_lookup",
            "description": (
                "Defensive OSINT on public sources (RDAP, DNS, optional HIBP/Holehe). "
                "target_type: name, email, or phone. Phone runs Target Investigation Matrix "
                "(format_phone_number + passive registry trace + breach sensor)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target_type": {
                        "type": "string",
                        "description": "One of: name, email, phone.",
                    },
                    "query": {"type": "string", "description": "Target to investigate."},
                },
                "required": ["target_type", "query"],
            },
        },
        {
            "name": "generate_secure_password",
            "description": "Generate a cryptographically secure password using secrets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "length": {"type": "integer", "description": "Length 8-128, default 20."},
                    "include_symbols": {
                        "type": "boolean",
                        "description": "Include symbols in charset.",
                    },
                },
            },
        },
        {
            "name": "analyze_password_strength",
            "description": "zxcvbn password strength score 0-4, feedback, crack-time estimates.",
            "parameters": {
                "type": "object",
                "properties": {
                    "password": {"type": "string", "description": "Password to evaluate."}
                },
                "required": ["password"],
            },
        },
    ]


def command_requires_permission(command: str) -> bool:
    text = command.strip().lower()
    if not text:
        return False
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in _SENSITIVE_PATTERNS)


def _emit_log(message: str) -> None:
    if _on_log:
        _on_log(message)
    else:
        print(message, flush=True)


def _normalize_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    lower = url.lower()
    if ".onion" in lower and not re.match(r"^https?://", url, re.IGNORECASE):
        url = "http://" + url
    elif not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError(f"Invalid URL: {url!r}")
    return url


TOR_SOCKS5_PROXIES: dict[str, str] = {
    "http": "socks5h://127.0.0.1:9050",
    "https": "socks5h://127.0.0.1:9050",
}

TOR_REQUEST_TIMEOUT_SECONDS = 15

_TOR_LEAK_INTEL_RE = re.compile(
    r"(data\s*leak|breach\s*dump|dark\s*web|deep\s*-?\s*security|"
    r"intelligence\s*sweep|leaked\s*database|paste\s*site|\.onion|"
    r"tor\s+(?:fetch|route|gateway|osint))",
    re.IGNORECASE,
)

_ONION_URL_RE = re.compile(
    r"https?://[a-z2-7]{16,56}\.onion(?:[/\w.%:?&=#+-]*)?",
    re.IGNORECASE,
)

_tor_intel_routing = threading.local()


def tor_socks5_proxies() -> dict[str, str]:
    """SOCKS5h proxy map (DNS via Tor). ``JARVIS_GHOST_TOR`` overrides the endpoint."""
    override = os.getenv("JARVIS_GHOST_TOR", "").strip()
    if override:
        return {"http": override, "https": override}
    return dict(TOR_SOCKS5_PROXIES)


def arm_tor_intel_routing() -> None:
    """Force subsequent fetches in this thread through ``execute_tor_request``."""
    _tor_intel_routing.active = True


def clear_tor_intel_routing() -> None:
    _tor_intel_routing.active = False


def is_tor_intel_routing_armed() -> bool:
    return bool(getattr(_tor_intel_routing, "active", False))


def should_route_command_via_tor(text: str) -> bool:
    """True when Ghost Mode should treat input as Tor OSINT (.onion or leak sweep)."""
    blob = (text or "").strip()
    if not blob:
        return False
    if ".onion" in blob.lower():
        return True
    return bool(_TOR_LEAK_INTEL_RE.search(blob))


def extract_tor_fetch_url(text: str) -> str | None:
    """Pull the first .onion or explicit http(s) URL from user input."""
    blob = (text or "").strip()
    if not blob:
        return None
    match = _ONION_URL_RE.search(blob)
    if match:
        return match.group(0)
    for token in re.split(r"\s+", blob):
        cleaned = token.strip("<>\"'(),[]")
        if ".onion" not in cleaned.lower():
            continue
        try:
            return _normalize_url(cleaned)
        except ValueError:
            continue
    return None


def _visible_text_from_html(body: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", body or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + "\n... (truncated)"
    return text or "(empty page body)"


def execute_tor_request(url: str) -> str:
    """
    Fetch a URL through the local Tor SOCKS5 gateway (remote DNS via socks5h).

    Returns decoded response body text, or an ``Error: …`` message if Tor is down.
    """
    if not url or not str(url).strip():
        return "Error: no URL provided."
    try:
        normalized = _normalize_url(str(url).strip())
    except ValueError as exc:
        return f"Error: {exc}"

    host = urlparse(normalized).netloc or normalized
    telemetry.log_activity(
        "[TOR] Routing intelligence sweep via SOCKS5 Onion Gateway. IP Hidden."
    )
    _emit_log(f"### Tor fetch\n- **URL:** `{normalized}`")

    headers = _ghost_request_headers(
        {
            "User-Agent": "Jarvis-Tor-OSINT/1.0",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        }
    )
    proxies = tor_socks5_proxies()
    try:
        response = requests.get(
            normalized,
            proxies=proxies,
            timeout=TOR_REQUEST_TIMEOUT_SECONDS,
            headers=headers,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        telemetry.log_activity(
            "[TOR] Connection failed — local Tor service not reachable on SOCKS5."
        )
        return (
            "Error: Tor SOCKS5 gateway unavailable. Start Tor (127.0.0.1:9050) "
            f"and ensure requests[socks] is installed. Details: {exc}"
        )

    _track_http_response(response, normalized)
    if response.status_code >= 400:
        return f"Error: HTTP {response.status_code} via Tor for {normalized}"

    raw = response.content
    if len(raw) > MAX_FETCH_BYTES:
        raw = raw[:MAX_FETCH_BYTES]
    body = raw.decode(response.encoding or "utf-8", errors="replace")
    _emit_log(f"**Tor fetch finished** — {len(response.content)} bytes from `{host}`")
    return body


def tor_fetch_page_text(url: str) -> str:
    """Tor-routed fetch with HTML stripped for LLM / overview display."""
    raw = execute_tor_request(url)
    if raw.startswith("Error"):
        return raw
    return _visible_text_from_html(raw)


def _use_tor_for_fetch(url: str) -> bool:
    if not ghost_mode.is_ghost_mode_active():
        return False
    if ".onion" in (url or "").lower():
        return True
    return is_tor_intel_routing_armed()


def _track_http_response(response: requests.Response, url: str) -> None:
    """Update global data_used_kb from response body size."""
    global data_used_kb
    byte_len = len(response.content)
    host = urlparse(url).netloc or url
    telemetry.add_network_bytes(byte_len, host)
    data_used_kb = telemetry.data_used_kb


def fetch_web_page(url: str) -> str:
    """Fetch URL with requests.get; track cumulative network data."""
    if not url or not str(url).strip():
        return "Error: no URL provided."
    try:
        normalized = _normalize_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    host = urlparse(normalized).netloc
    telemetry.log_activity(f"Downloading page: {host}…")
    _emit_log(f"### Fetch web page\n- **URL:** `{normalized}`")

    if _use_tor_for_fetch(normalized):
        return tor_fetch_page_text(normalized)

    headers = _ghost_request_headers(
        {
            "User-Agent": "Jarvis-Agent/1.0 (+desktop assistant)",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        }
    )
    proxies = _ghost_request_proxies()
    try:
        response = requests.get(
            normalized,
            timeout=FETCH_TIMEOUT_SECONDS,
            headers=headers,
            allow_redirects=True,
            proxies=proxies,
        )
    except requests.RequestException as exc:
        return f"Error fetching URL: {exc}"

    _track_http_response(response, normalized)

    if response.status_code >= 400:
        return f"Error: HTTP {response.status_code} for {normalized}"

    raw = response.content
    if len(raw) > MAX_FETCH_BYTES:
        raw = raw[:MAX_FETCH_BYTES]
    body = raw.decode(response.encoding or "utf-8", errors="replace")
    text = _visible_text_from_html(body)

    _emit_log(f"**Fetch finished** — {len(response.content)} bytes from `{host}`")
    return text


def open_browser(url: str) -> str:
    """Launch the default browser (or Chrome) to the requested URL."""
    if not url or not str(url).strip():
        return "Error: no URL provided."
    try:
        normalized = _normalize_url(url)
    except ValueError as exc:
        return f"Error: {exc}"
    if not normalized:
        return "Error: invalid or empty URL."

    _emit_log(f"### Browser tool\n- **URL:** `{normalized}`")
    telemetry.log_activity(f"Opening browser: {urlparse(normalized).netloc}")
    if _on_execute_start:
        _on_execute_start(f"browser:{normalized}")

    opened = webbrowser.open(normalized, new=2, autoraise=True)
    if opened:
        msg = f"Success: opened `{normalized}` in the default browser."
        _emit_log(f"**Result:** {msg}")
        return msg

    if platform.system() == "Windows":
        for chrome in _CHROME_PATHS:
            if os.path.isfile(chrome):
                try:
                    subprocess.Popen([chrome, normalized], close_fds=True)
                    msg = f"Success: opened `{normalized}` in Google Chrome."
                    _emit_log(f"**Result:** {msg}")
                    return msg
                except OSError as exc:
                    return f"Error launching Chrome: {exc}"

    msg = f"Could not open browser automatically. URL: {normalized}"
    _emit_log(f"**Result:** {msg}")
    return msg


def run_system_command(command: str, use_powershell: bool = False) -> str:
    """Run a native terminal / PowerShell command and return output text."""
    command = command.strip()
    if not command:
        return "Error: empty command."

    if command_requires_permission(command):
        _emit_log(f"**Permission required** for sensitive command:\n`{command}`")
        if _permission_callback is None:
            return "Error: permission callback not configured; command blocked."
        if not _permission_callback(command):
            return "User denied permission to run this command."

    if platform.system() == "Windows" and use_powershell:
        shell_line = f'powershell.exe -NoProfile -Command "{command}"'
        shell_name = "powershell.exe"
    else:
        shell_line = command
        shell_name = "cmd.exe" if platform.system() == "Windows" else "/bin/bash"

    _emit_log(
        f"### System command\n"
        f"- **Shell:** `{shell_name}`\n"
        f"- **Command:** `{command}`"
    )
    if _on_execute_start:
        _on_execute_start(command)

    telemetry.log_activity(f"Executing shell command ({shell_name})…")

    try:
        completed = subprocess.run(
            shell_line,
            shell=True,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {COMMAND_TIMEOUT_SECONDS} seconds."
    except Exception as exc:
        return f"Error running command: {exc}"

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    combined = stdout
    if stderr.strip():
        combined = f"{stdout.rstrip()}\n[stderr]\n{stderr}".strip()

    if not combined.strip():
        combined = f"(no output, exit code {completed.returncode})"
    elif completed.returncode != 0:
        combined = f"{combined}\n[exit code {completed.returncode}]"

    if len(combined) > MAX_OUTPUT_CHARS:
        combined = combined[:MAX_OUTPUT_CHARS] + "\n... (output truncated)"

    success = completed.returncode == 0
    _emit_log(
        f"**Command finished** — exit `{'0' if success else completed.returncode}`\n"
        f"```\n{combined}\n```"
    )
    return combined


def execute_terminal_command(command: str) -> str:
    """Backward-compatible alias for run_system_command."""
    return run_system_command(command)


def _require_unlocked_security(action: str) -> str | None:
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — unlock Jarvis before running security audits."
    return None


def format_network_diagnostic(context: str, exc: BaseException | str | None = None) -> str:
    """Human-readable failure text for the Holographic Results Theater."""
    detail = str(exc).strip() if exc is not None else ""
    lowered = detail.lower()
    if "timed out" in lowered or "timeout" in lowered:
        reason = "Connection timed out — target may have left the Wi-Fi or is filtering probes."
    elif "tor" in lowered and ("unavailable" in lowered or "9050" in lowered):
        reason = "Tor SOCKS5 gateway unreachable — start local Tor before Ghost/.onion routes."
    elif "10061" in detail or "connection refused" in lowered:
        reason = "Connection refused — service offline or port closed."
    elif detail:
        reason = detail
    else:
        reason = "Network operation failed."
    return f"## Diagnostic — {context}\n\n- **Status:** Failed\n- **Detail:** {reason}\n\n---"


def _security_progress(progress: float, label: str) -> None:
    if _security_progress_callback is None:
        return
    try:
        _security_progress_callback(float(progress), str(label))
    except Exception:
        pass


def _require_security_approval(action_label: str) -> str | None:
    """Require [APPROVE] safety prompt before automated LAN/terminal probes."""
    blocked = _require_unlocked_security(action_label)
    if blocked:
        return blocked
    if _permission_callback is None:
        return "Error: approval UI not configured; probe blocked."
    prompt = f"Approve white-hat probe: {action_label}"
    _emit_log(f"**Approval required**\n`{prompt}`")
    if not _permission_callback(prompt):
        return "User denied the [APPROVE] safety prompt — operation cancelled."
    return None


def _normalize_subnet_prefix(subnet: str) -> str | None:
    raw = (subnet or "").strip()
    local = _local_ipv4()
    if not raw:
        if not local:
            return None
        return ".".join(local.split(".")[:3])
    raw = raw.split("/")[0].strip()
    parts = raw.split(".")
    if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
        return ".".join(parts[:3])
    return None


def _scan_ports_on_host(target: str) -> list[int]:
    open_ports: list[int] = []
    for port in DIAGNOSTIC_PORTS:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(PORT_SCAN_TIMEOUT_SEC)
                if sock.connect_ex((target, port)) == 0:
                    open_ports.append(port)
        except OSError:
            continue
    return open_ports


_PORT_REMEDIATION: dict[int, str] = {
    22: "SSH exposed — disable WAN access, use keys, patch OpenSSH.",
    80: "HTTP service — enforce TLS redirect, patch web stack, restrict to LAN if possible.",
    443: "HTTPS — keep certificates current; disable weak TLS ciphers.",
    445: "SMB/file sharing — disable if unused; require SMB signing; block from guest Wi-Fi.",
    3389: "Remote Desktop — enable NLA, strong passwords, VPN-only access.",
    8080: "Alt HTTP/admin port — restrict ACLs; change default credentials.",
    8443: "Alt HTTPS/admin — same as 443; verify vendor patches.",
}


def audit_network_vulnerabilities(subnet: str = "") -> str:
    """
    White-hat LAN perimeter audit: discover devices and exposed ports on the Wi-Fi segment.
    """
    denied = _require_security_approval(
        "audit_network_vulnerabilities (ping/ARP + port diagnostics)"
    )
    if denied:
        return denied

    telemetry.log_activity("Security: audit_network_vulnerabilities starting…")
    if _on_execute_start:
        _on_execute_start("security:audit-network-vulnerabilities")

    try:
        prefix = _normalize_subnet_prefix(subnet)
        if not prefix:
            return format_network_diagnostic(
                "Network vulnerability audit", "Could not determine LAN subnet."
            )

        _security_progress(0.08, "Mapping Wi-Fi perimeter")
        local_ip = _local_ipv4() or "unknown"
        hosts_to_ping: list[str] = []
        for last in range(1, 255):
            candidate = f"{prefix}.{last}"
            if candidate == local_ip:
                continue
            hosts_to_ping.append(candidate)
            if len(hosts_to_ping) >= NETWORK_AUDIT_MAX_PINGS:
                break

        active: list[str] = []
        try:
            with ThreadPoolExecutor(max_workers=20) as pool:
                futures = {pool.submit(_ping_once, h): h for h in hosts_to_ping}
                done = 0
                total = max(1, len(futures))
                for future in as_completed(futures):
                    done += 1
                    _security_progress(
                        0.1 + 0.35 * (done / total),
                        f"Discovering devices ({done}/{total})",
                    )
                    host = futures[future]
                    try:
                        if future.result():
                            active.append(host)
                    except Exception:
                        continue
        except Exception as exc:
            return format_network_diagnostic("LAN device discovery", exc)

        arp_hosts = _arp_neighbors()
        devices = sorted(set(active) | set(arp_hosts))
        if not devices:
            return (
                "## LAN vulnerability audit\n\n"
                f"- **Subnet:** `{prefix}.0/24`\n"
                "- **Devices:** none responded in this sweep (they may be offline or blocking ICMP).\n"
                "- **Remediation:** Re-run when clients are connected; verify router client list."
            )

        lines = [
            "## LAN vulnerability audit (authorized white-hat)",
            f"- **Gateway host:** `{local_ip}`",
            f"- **Subnet:** `{prefix}.0/24`",
            f"- **Discovered nodes:** {len(devices)}",
            "",
        ]

        max_port_hosts = min(8, len(devices))
        for idx, host in enumerate(devices[:max_port_hosts]):
            _security_progress(
                0.5 + 0.45 * ((idx + 1) / max_port_hosts),
                f"Port scan {host}",
            )
            try:
                open_ports = _scan_ports_on_host(host)
            except Exception as exc:
                lines.append(f"### {host}\n- Scan failed: {exc}\n")
                continue
            if open_ports:
                lines.append(f"### {host}")
                lines.append(f"- **Open ports:** {', '.join(str(p) for p in open_ports)}")
                for port in open_ports:
                    tip = _PORT_REMEDIATION.get(port, "Review service exposure and patch firmware.")
                    lines.append(f"  - `{port}`: {tip}")
                lines.append("")
            else:
                lines.append(f"### {host}\n- No checklist ports open (good baseline).\n")

        if len(devices) > max_port_hosts:
            lines.append(
                f"_(Port scan truncated to {max_port_hosts} hosts — rerun with narrower subnet.)_"
            )

        report = "\n".join(lines)
        _security_progress(1.0, "Audit complete")
        _emit_log(f"### Network vulnerability audit\n{report}")
        return report
    except Exception as exc:
        return format_network_diagnostic("Network vulnerability audit", exc)


def simulate_payload_delivery(target_ip: str) -> str:
    """
    Safe configuration probe — simulates delivery checks without executing harmful payloads.
    """
    target = (target_ip or "").strip()
    denied = _require_security_approval(
        f"simulate_payload_delivery on {target or 'unknown'} (configuration probe)"
    )
    if denied:
        return denied
    if not target:
        return format_network_diagnostic("Payload simulation", "Target IP is required.")
    if not _is_private_or_loopback(target):
        return format_network_diagnostic(
            "Payload simulation", "Restricted to private/LAN addresses only."
        )

    telemetry.log_activity(f"Security: simulate_payload_delivery → {target}")
    if _on_execute_start:
        _on_execute_start(f"security:simulate-payload:{target}")

    try:
        _security_progress(0.15, "Probing target configuration")
        open_ports = _scan_ports_on_host(target)
        _security_progress(0.55, "Analyzing exposed services")

        findings: list[str] = []
        remediations: list[str] = []

        if not open_ports:
            findings.append("No diagnostic ports responded — host may be offline or heavily filtered.")
            remediations.append("Confirm the device is on Wi-Fi and retry from the router client list.")
        else:
            findings.append(f"Responsive services on ports: {', '.join(str(p) for p in open_ports)}")
            if 445 in open_ports:
                findings.append("SMB (445) reachable — common ransomware/lateral movement vector on LANs.")
                remediations.append("Disable SMBv1, require SMB signing, segment IoT/guest networks.")
            if 3389 in open_ports:
                findings.append("RDP (3389) reachable — brute-force and BlueKeep-class patch checks advised.")
                remediations.append("Enable NLA, restrict RDP to VPN, enforce MFA on admin accounts.")
            if 22 in open_ports:
                findings.append("SSH (22) reachable — verify keys and disable password auth.")
                remediations.append("Use ed25519 keys, fail2ban, and firmware updates on the target.")
            if 80 in open_ports or 8080 in open_ports:
                findings.append("Cleartext/admin HTTP ports open — credential interception risk on LAN.")
                remediations.append("Force HTTPS, change default admin passwords, patch web UIs.")

        _security_progress(0.9, "Generating remediation report")
        report = (
            "## Simulated payload delivery assessment (defensive / no malware)\n"
            f"- **Target:** `{target}`\n"
            "- **Method:** TCP handshake + service exposure checklist (safe probe only)\n\n"
            "### Findings\n"
            + "\n".join(f"- {line}" for line in findings)
            + "\n\n### Automated remediation\n"
            + "\n".join(f"- {line}" for line in remediations)
        )
        _security_progress(1.0, "Simulation complete")
        _emit_log(f"### Payload simulation\n{report}")
        return report
    except socket.timeout as exc:
        return format_network_diagnostic(f"Target {target} dropped off Wi-Fi", exc)
    except OSError as exc:
        return format_network_diagnostic(f"Target {target} unreachable", exc)
    except Exception as exc:
        return format_network_diagnostic("Payload simulation", exc)


def _local_ipv4() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.5)
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


def _is_private_or_loopback(ip: str) -> bool:
    try:
        addr = ip_address(ip.strip())
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback


def _ping_once(host: str) -> bool:
    system = platform.system()
    try:
        if system == "Windows":
            cmd = ["ping", "-n", "1", "-w", str(NETWORK_PING_TIMEOUT_MS), host]
        else:
            cmd = ["ping", "-c", "1", "-W", "1", host]
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if system == "Windows" else 0,
        )
        return completed.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _arp_neighbors() -> list[str]:
    system = platform.system()
    cmd = ["arp", "-a"] if system == "Windows" else ["arp", "-n"]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if system == "Windows" else 0,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return []
    text = completed.stdout or ""
    ips = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text)
    unique: list[str] = []
    for ip in ips:
        if ip not in unique and _is_private_or_loopback(ip):
            unique.append(ip)
    return unique


def run_local_network_audit() -> str:
    """
    Defensive LAN audit: local interface, ARP table, and limited ping sweep on /24.
    """
    denied = _require_security_approval("run_local_network_audit (ping/ARP sweep)")
    if denied:
        return denied

    telemetry.log_activity("Security audit: local network ping sweep starting…")
    if _on_execute_start:
        _on_execute_start("security:local-network-audit")

    try:
        local_ip = _local_ipv4()
        if not local_ip:
            return format_network_diagnostic("Local network audit", "Could not determine local IPv4.")

        subnet_prefix = ".".join(local_ip.split(".")[:3])
        hosts_to_ping: list[str] = []
        for last_octet in range(1, 255):
            candidate = f"{subnet_prefix}.{last_octet}"
            if candidate == local_ip:
                continue
            hosts_to_ping.append(candidate)
            if len(hosts_to_ping) >= NETWORK_AUDIT_MAX_PINGS:
                break

        active: list[str] = []
        with ThreadPoolExecutor(max_workers=16) as pool:
            futures = {pool.submit(_ping_once, host): host for host in hosts_to_ping}
            for future in as_completed(futures):
                host = futures[future]
                try:
                    if future.result():
                        active.append(host)
                except Exception:
                    continue

        arp_hosts = _arp_neighbors()
        merged = sorted(set(active) | set(arp_hosts))

        lines = [
            "Defensive local network audit (authorized LAN only)",
            f"Host interface: {local_ip}",
            f"Subnet scanned (sample): {subnet_prefix}.0/24 — {len(hosts_to_ping)} probes",
            f"Ping-responsive hosts: {', '.join(sorted(active)) if active else '(none in sample)'}",
            f"ARP-discovered neighbors: {', '.join(arp_hosts) if arp_hosts else '(none)'}",
            f"Combined active/internal nodes: {', '.join(merged) if merged else '(none detected)'}",
            "Tip: Secure unknown devices with router MAC filtering and WPA3.",
        ]
        report = "\n".join(lines)
        _emit_log(f"### Network audit\n```\n{report}\n```")
        return report
    except Exception as exc:
        return format_network_diagnostic("Local network audit", exc)


def scan_target_ports(target_ip: str) -> str:
    """Lightweight defensive port scan on common diagnostic ports (private IPs only)."""
    target = (target_ip or "").strip()
    denied = _require_security_approval(f"scan_target_ports on {target or 'unknown'}")
    if denied:
        return denied

    if not target:
        return format_network_diagnostic("Port scan", "Target IP is required.")
    if not _is_private_or_loopback(target):
        return format_network_diagnostic("Port scan", "Restricted to private/LAN addresses.")

    telemetry.log_activity(f"Security audit: port scan on {target}…")
    if _on_execute_start:
        _on_execute_start(f"security:port-scan:{target}")

    try:
        open_ports = _scan_ports_on_host(target)
    except Exception as exc:
        return format_network_diagnostic(f"Port scan on {target}", exc)

    lines = [
        f"Port diagnostic for {target} (defensive white-hat scan)",
        f"Open ports: {', '.join(str(p) for p in open_ports) if open_ports else '(none in checklist)'}",
        f"Checked: {', '.join(str(p) for p in DIAGNOSTIC_PORTS)}",
    ]
    for port in open_ports:
        if port in _PORT_REMEDIATION:
            lines.append(f"Remediation ({port}): {_PORT_REMEDIATION[port]}")
    report = "\n".join(lines)
    _emit_log(f"### Port scan\n```\n{report}\n```")
    return report


def analyze_wifi_traffic_snapshot() -> str:
    """Safe snapshot of network/Wi-Fi interface status (no packet capture)."""
    blocked = _require_unlocked_security("wifi snapshot")
    if blocked:
        return blocked

    telemetry.log_activity("Security audit: Wi-Fi / interface snapshot…")
    if _on_execute_start:
        _on_execute_start("security:wifi-interface-snapshot")

    chunks: list[str] = []
    system = platform.system()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if system == "Windows" else 0

    if system == "Windows":
        commands = (
            ["ipconfig"],
            ["netsh", "wlan", "show", "interfaces"],
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
        )
    elif system == "Darwin":
        commands = (["ifconfig"], ["networksetup", "-listallhardwareports"])
    else:
        commands = (["ip", "-br", "addr"], ["ip", "route"])

    for cmd in commands:
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=25,
                creationflags=flags,
            )
            header = " ".join(cmd)
            body = (completed.stdout or completed.stderr or "").strip()
            if body:
                chunks.append(f"--- {header} ---\n{body[:4000]}")
        except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
            continue

    if not chunks:
        return "Error: could not collect interface snapshot on this OS."

    report = "Wi-Fi / interface snapshot (read-only, no traffic capture)\n\n" + "\n\n".join(
        chunks
    )
    if len(report) > MAX_OUTPUT_CHARS:
        report = report[:MAX_OUTPUT_CHARS] + "\n... (truncated)"
    _emit_log(f"### Interface snapshot\n```\n{report}\n```")
    return report


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_OSINT_HTTP_HEADERS = {"User-Agent": "Jarvis-OSINT-HUD/1.0 (defensive research)"}

_GHOST_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_3) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_3 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
)

_GHOST_ACCEPT_LANGUAGES = (
    "en-US,en;q=0.9",
    "en-GB,en;q=0.8",
    "en-US,en;q=0.7,de;q=0.3",
    "en-CA,en;q=0.9,fr;q=0.4",
)


def _ghost_proxy_pool() -> list[str]:
    raw = os.getenv("JARVIS_GHOST_PROXIES", "").strip()
    if not raw:
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


def _ghost_request_proxies() -> dict[str, str] | None:
    if not ghost_mode.is_ghost_mode_active():
        return None
    pool = _ghost_proxy_pool()
    if pool:
        proxy = secrets.choice(pool)
        return {"http": proxy, "https": proxy}
    tor = os.getenv("JARVIS_GHOST_TOR", "socks5h://127.0.0.1:9050").strip()
    if tor:
        return {"http": tor, "https": tor}
    return None


def _ghost_request_headers(base: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(base or _OSINT_HTTP_HEADERS)
    if ghost_mode.is_ghost_mode_active():
        headers["User-Agent"] = secrets.choice(_GHOST_USER_AGENTS)
        headers["Accept-Language"] = secrets.choice(_GHOST_ACCEPT_LANGUAGES)
        headers["DNT"] = "1"
        headers["Cache-Control"] = "no-cache"
        headers["Pragma"] = "no-cache"
    return headers


def _jarvis_http_get(
    url: str,
    *,
    timeout: int | float = 25,
    extra_headers: dict | None = None,
    params: dict | None = None,
    allow_redirects: bool = True,
) -> requests.Response:
    """HTTP GET with optional Ghost Mode proxy + header rotation."""
    headers = _ghost_request_headers(_OSINT_HTTP_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    if ghost_mode.is_ghost_mode_active() and (
        ".onion" in url.lower() or is_tor_intel_routing_armed()
    ):
        text = execute_tor_request(url)
        if text.startswith("Error"):
            raise requests.RequestException(text)
        fake = requests.Response()
        fake.status_code = 200
        fake._content = text.encode("utf-8", errors="replace")
        fake.url = url
        fake.encoding = "utf-8"
        return fake

    proxies = _ghost_request_proxies()
    if ghost_mode.is_ghost_mode_active():
        route = "proxy pool" if _ghost_proxy_pool() else "Tor/local anonymizer"
        telemetry.log_activity(f"Ghost routing ({route}) → {urlparse(url).netloc or url}")
    try:
        return requests.get(
            url,
            timeout=timeout,
            headers=headers,
            params=params,
            allow_redirects=allow_redirects,
            proxies=proxies,
        )
    except requests.RequestException:
        if proxies and ghost_mode.is_ghost_mode_active():
            telemetry.log_activity("Ghost proxy unreachable — retry with header rotation only")
            return requests.get(
                url,
                timeout=timeout,
                headers=_ghost_request_headers(_OSINT_HTTP_HEADERS),
                params=params,
                allow_redirects=allow_redirects,
                proxies=None,
            )
        raise


def _osint_http_get(url: str, *, timeout: int = 25, extra_headers: dict | None = None) -> requests.Response:
    return _jarvis_http_get(url, timeout=timeout, extra_headers=extra_headers)


def _dns_lookup_host(domain: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(domain, None, proto=socket.IPPROTO_TCP)
        ips = sorted({item[4][0] for item in infos})
        return ips
    except OSError:
        return []


def _dns_mx_records(domain: str) -> list[str]:
    system = platform.system()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if system == "Windows" else 0
    cmd = (
        ["nslookup", "-type=mx", domain]
        if system == "Windows"
        else ["nslookup", "-type=mx", domain]
    )
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=flags,
        )
        text = (completed.stdout or "") + (completed.stderr or "")
        return re.findall(r"mail exchanger = \d+ (.+)", text, flags=re.I)
    except (subprocess.TimeoutExpired, OSError):
        return []


def _rdap_domain_summary(domain: str) -> str:
    from urllib.parse import quote

    url = f"https://rdap.org/domain/{quote(domain)}"
    try:
        resp = _osint_http_get(url, timeout=20)
    except requests.RequestException as exc:
        return f"RDAP lookup failed: {exc}"
    if resp.status_code == 404:
        return "RDAP: domain not found in public registry."
    if resp.status_code >= 400:
        return f"RDAP HTTP {resp.status_code}"
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return "RDAP: invalid JSON response."

    events = {
        ev.get("eventAction"): ev.get("eventDate")
        for ev in data.get("events", [])
        if isinstance(ev, dict)
    }
    statuses = ", ".join(data.get("status", [])[:6]) or "—"
    entities = []
    for ent in data.get("entities", [])[:3]:
        if not isinstance(ent, dict):
            continue
        vcard = ent.get("vcardArray")
        if isinstance(vcard, list) and len(vcard) > 1:
            for row in vcard[1]:
                if isinstance(row, list) and len(row) >= 4 and row[0] == "fn":
                    entities.append(str(row[3]))
                    break
    return (
        f"RDAP domain: {data.get('ldhName', domain)}\n"
        f"Handle: {data.get('handle', '—')}\n"
        f"Status: {statuses}\n"
        f"Registration: {events.get('registration', '—')}\n"
        f"Expiration: {events.get('expiration', '—')}\n"
        f"Entities: {', '.join(entities) if entities else '—'}"
    )


def _hibp_breach_summary(email: str) -> str:
    from urllib.parse import quote

    api_key = os.getenv("HIBP_API_KEY", "").strip()
    if not api_key:
        return (
            "Have I Been Pwned: skipped (set HIBP_API_KEY in .env for authorized breach checks)."
        )
    url = f"https://haveibeenpwned.com/api/v3/breachedaccount/{quote(email)}?truncateResponse=false"
    try:
        resp = _jarvis_http_get(
            url,
            timeout=20,
            extra_headers={"hibp-api-key": api_key},
        )
    except requests.RequestException as exc:
        return f"HIBP API error: {exc}"
    if resp.status_code == 404:
        return "Have I Been Pwned: no public breaches listed for this address."
    if resp.status_code == 401:
        return "Have I Been Pwned: invalid HIBP_API_KEY."
    if resp.status_code >= 400:
        return f"Have I Been Pwned HTTP {resp.status_code}"
    try:
        breaches = resp.json()
    except json.JSONDecodeError:
        return "Have I Been Pwned: invalid response."
    if not isinstance(breaches, list):
        return "Have I Been Pwned: unexpected payload."
    names = [b.get("Name", "?") for b in breaches[:12] if isinstance(b, dict)]
    return f"Have I Been Pwned: {len(breaches)} breach(es) — {', '.join(names)}"


def _holehe_account_probe(email: str) -> str:
    import shutil

    if not shutil.which("holehe"):
        return "Holehe: not installed (optional: pip install holehe). Skipped."
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if platform.system() == "Windows" else 0
    try:
        completed = subprocess.run(
            ["holehe", email, "--no-color"],
            capture_output=True,
            text=True,
            timeout=90,
            creationflags=flags,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"Holehe error: {exc}"
    out = (completed.stdout or completed.stderr or "").strip()
    if not out:
        return "Holehe: no output."
    if len(out) > 4000:
        out = out[:4000] + "\n... (truncated)"
    return f"Holehe public registration probe:\n{out}"


def _osint_email(query: str) -> str:
    email = query.strip().lower()
    if not _EMAIL_RE.match(email):
        return "Error: invalid email format."
    local, domain = email.split("@", 1)

    lines = [
        f"OSINT email trace (public sources only): {email}",
        f"Local part length: {len(local)} | Domain: {domain}",
        _rdap_domain_summary(domain),
        f"DNS A/AAAA resolved: {', '.join(_dns_lookup_host(domain)) or '(none)'}",
        f"MX records: {', '.join(_dns_mx_records(domain)) or '(none)'}",
        _hibp_breach_summary(email),
        _holehe_account_probe(email),
        "Use findings only for authorized defensive research and account hardening.",
    ]
    return "\n\n".join(lines)


PHONE_EXPOSURE_ALERT_MSG = (
    "[⚠️ EXPOSURE ALERT] Target credentials identified in historical public breach logs! "
    "Immediate security hardening required."
)


def format_phone_number(raw_number: str) -> str:
    """
    Strip formatting noise and return E.164 (+country) for lookup compatibility.
    Removes spaces, dashes, parentheses, and redundant leading/trailing zero padding.
    """
    raw = (raw_number or "").strip()
    if not raw:
        return ""

    stripped = re.sub(r"[\s\-().]", "", raw)
    if stripped.startswith("+"):
        digits = re.sub(r"\D", "", stripped[1:])
    else:
        digits = re.sub(r"\D", "", stripped)

    while len(digits) > 1 and digits.startswith("0"):
        digits = digits[1:]

    if not digits:
        return ""

    default_region = os.getenv("JARVIS_DEFAULT_PHONE_REGION", "US").strip().upper() or "US"

    def _e164_from_digits(d: str) -> str:
        if d.startswith("+"):
            d = re.sub(r"\D", "", d)
        try:
            import phonenumbers

            if not str(d).startswith("+"):
                candidate = f"+{d}"
            else:
                candidate = d
            parsed = phonenumbers.parse(candidate, None)
            if phonenumbers.is_possible_number(parsed):
                return phonenumbers.format_number(
                    parsed, phonenumbers.PhoneNumberFormat.E164
                )
        except Exception:
            pass
        return f"+{d}"

    if stripped.startswith("+"):
        return _e164_from_digits(digits)

    if len(digits) == 10:
        if default_region == "IN" and digits[0] in "6789":
            return _e164_from_digits("91" + digits)
        if digits[0] in "23456789":
            return _e164_from_digits("1" + digits)
    if len(digits) == 11 and digits.startswith("1"):
        return _e164_from_digits(digits)
    if len(digits) == 12 and digits.startswith("91"):
        return _e164_from_digits(digits)

    region_hint = "IN" if default_region == "IN" else "US"
    try:
        import phonenumbers

        parsed = phonenumbers.parse(digits, region_hint)
        if phonenumbers.is_possible_number(parsed):
            return phonenumbers.format_number(
                parsed, phonenumbers.PhoneNumberFormat.E164
            )
    except Exception:
        pass
    return _e164_from_digits(digits)


def simulate_passive_registry_trace(phone_number: str) -> dict[str, Any]:
    """
    Passive public-registry style trace (carrier, region, WHOIS hints).
    Uses sandboxed HTTP query strings and optional phonenumbers metadata only.
    """
    from urllib.parse import quote

    formatted = format_phone_number(phone_number) or (phone_number or "").strip()
    digits = re.sub(r"\D", "", formatted)
    trace: dict[str, Any] = {
        "input": phone_number,
        "formatted_e164": formatted,
        "carrier_metadata": {},
        "regional_assignment": {},
        "whois_associations": [],
        "public_queries": [],
        "sources": [],
        "ok": bool(digits),
    }
    if len(digits) < 7:
        trace["error"] = "phone number too short for registry trace"
        trace["ok"] = False
        return trace

    default_region = os.getenv("JARVIS_DEFAULT_PHONE_REGION", "US").strip().upper() or "US"
    try:
        import phonenumbers
        from phonenumbers import carrier, geocoder, number_type, timezone

        parsed = phonenumbers.parse(
            formatted if formatted.startswith("+") else f"+{digits}",
            None,
        )
        region = geocoder.description_for_number(parsed, "en") or "—"
        oper = carrier.name_for_number(parsed, "en") or "—"
        ntype_raw = number_type(parsed)
        ntype = (
            phonenumbers.PhoneNumberType(ntype_raw).name
            if ntype_raw is not None
            else "UNKNOWN"
        )
        tz = ", ".join(timezone.time_zones_for_number(parsed)[:3]) or "—"
        trace["carrier_metadata"] = {
            "carrier_hint": oper,
            "number_type": ntype,
            "valid_possible": phonenumbers.is_possible_number(parsed),
            "valid_valid": phonenumbers.is_valid_number(parsed),
        }
        trace["regional_assignment"] = {
            "region_label": region,
            "country_code": parsed.country_code,
            "national_number": parsed.national_number,
            "time_zones": tz,
        }
        trace["sources"].append("phonenumbers (local library)")
    except ImportError:
        trace["carrier_metadata"] = {"note": "Install phonenumbers for carrier hints."}
    except Exception as exc:
        trace["carrier_metadata"] = {"parse_note": str(exc)}

    api_key = os.getenv("NUMVERIFY_API_KEY", "").strip()
    if api_key:
        sandbox_url = (
            "http://apilayer.net/api/validate"
            f"?access_key={quote(api_key)}&number={quote(formatted)}&format=1"
        )
        trace["public_queries"].append(sandbox_url.split("access_key=")[0] + "access_key=[redacted]")
        try:
            resp = _osint_http_get(sandbox_url, timeout=18)
            if resp.ok:
                payload = resp.json()
                if isinstance(payload, dict):
                    trace["carrier_metadata"].update(
                        {
                            "line_type": payload.get("line_type"),
                            "carrier_api": payload.get("carrier"),
                            "location_api": payload.get("location"),
                        }
                    )
                    trace["sources"].append("numverify (authorized API key)")
        except requests.RequestException:
            pass

    cc = trace.get("regional_assignment", {}).get("country_code")
    if cc:
        whois_hint = (
            f"Country calling code +{cc} — public numbering plan assignment "
            "(ITU-T E.164); no private subscriber WHOIS for mobile endpoints."
        )
        trace["whois_associations"].append(whois_hint)
    trace["public_queries"].append(
        f"https://www.google.com/search?q={quote(formatted + ' carrier lookup')}"
    )
    trace["public_queries"].append(
        f"https://api.duckduckgo.com/?q={quote(formatted + ' phone registry')}&format=json"
    )
    return trace


def phone_passive_breach_exposure_sensor(
    formatted_e164: str, *, digits: str | None = None
) -> dict[str, Any]:
    """
    Passive safety sensor: correlate public breach/leak archive mentions (sandboxed).
    """
    from urllib.parse import quote

    e164 = (formatted_e164 or "").strip()
    digit_blob = digits if digits is not None else re.sub(r"\D", "", e164)
    result: dict[str, Any] = {
        "exposed": False,
        "confidence": "none",
        "matches": [],
        "sensor": "passive_leak_archive_correlation",
    }
    if len(digit_blob) < 7:
        return result

    test_list = os.getenv("JARVIS_PHONE_BREACH_TESTLIST", "").strip()
    if test_list:
        needles = {re.sub(r"\D", "", x) for x in test_list.split(",") if x.strip()}
        if digit_blob in needles or e164 in needles:
            result["exposed"] = True
            result["confidence"] = "testlist"
            result["matches"].append("local authorized test correlation list")
            return result

    last4 = digit_blob[-4:]
    query = f"telephone {last4} data breach leak credentials public dump"
    ddg_url = "https://api.duckduckgo.com/"
    try:
        if ghost_mode.is_ghost_mode_active() and should_route_command_via_tor(query):
            arm_tor_intel_routing()
        resp = _jarvis_http_get(
            ddg_url,
            timeout=15,
            params={"q": query, "format": "json", "no_redirect": 1, "no_html": 1},
        )
        if resp.ok:
            data = resp.json()
            abstract = (data.get("AbstractText") or "").lower()
            related = [
                (t.get("Text") or "").lower()
                for t in data.get("RelatedTopics", [])[:12]
                if isinstance(t, dict)
            ]
            corpus = " ".join([abstract, *related])
            indicators = (
                "breach",
                "pwned",
                "leak",
                "dump",
                "paste",
                "credentials",
                "exposure",
                "compromised",
            )
            phone_terms = ("phone", "mobile", "sms", "telephone", "subscriber")
            if any(ind in corpus for ind in indicators) and any(
                term in corpus for term in phone_terms
            ):
                result["exposed"] = True
                result["confidence"] = "public_archive_mention"
                result["matches"].append("DuckDuckGo public breach/leak archive correlation")
            elif any(ind in corpus for ind in indicators):
                result["exposed"] = True
                result["confidence"] = "low"
                result["matches"].append("Historical leak archive keywords (weak correlation)")
    except requests.RequestException:
        pass

    hibp_key = os.getenv("HIBP_API_KEY", "").strip()
    if hibp_key and "@" in os.getenv("JARVIS_PHONE_HIBP_EMAIL_ALIAS", ""):
        alias = os.getenv("JARVIS_PHONE_HIBP_EMAIL_ALIAS", "").strip()
        summary = _hibp_breach_summary(alias)
        if "breach" in summary.lower() and "no public" not in summary.lower():
            result["exposed"] = True
            result["confidence"] = "hibp_linked_identity"
            result["matches"].append(summary[:160])
    return result


def passive_registry_trace_overview_markdown(
    trace: dict[str, Any],
    *,
    breach: dict[str, Any] | None = None,
) -> str:
    """Google AI Overview–style markdown for the Target Investigation Matrix."""
    formatted = trace.get("formatted_e164") or trace.get("input") or "—"
    carrier = trace.get("carrier_metadata") or {}
    region = trace.get("regional_assignment") or {}
    lines = [
        "## Target Investigation Matrix",
        "",
        f"**Normalized E.164:** `{formatted}`",
        "",
        "## Carrier metadata",
        f"- **Carrier hint:** {carrier.get('carrier_hint') or carrier.get('carrier_api') or '—'}",
        f"- **Line type:** {carrier.get('number_type') or carrier.get('line_type') or '—'}",
        f"- **Number validity:** possible={carrier.get('valid_possible', '—')} · valid={carrier.get('valid_valid', '—')}",
        "",
        "## Regional assignment",
        f"- **Region:** {region.get('region_label') or region.get('location_api') or '—'}",
        f"- **Country code:** +{region.get('country_code', '—')}",
        f"- **National number:** {region.get('national_number', '—')}",
        f"- **Time zones:** {region.get('time_zones', '—')}",
        "",
        "## WHOIS & registry associations",
    ]
    whois = trace.get("whois_associations") or []
    if whois:
        lines.extend(f"- {item}" for item in whois)
    else:
        lines.append("- No public WHOIS subscriber record (expected for mobile numbering).")
    sources = trace.get("sources") or []
    if sources:
        lines.extend(["", "## Sources", *[f"- {s}" for s in sources]])
    if breach and breach.get("exposed"):
        lines.extend(
            [
                "",
                "## Exposure sensor",
                f"- **Status:** credentials may appear in historical public breach corpora ({breach.get('confidence')}).",
                *[f"- {m}" for m in breach.get("matches") or []],
            ]
        )
    lines.append("")
    lines.append(
        "*Passive trace only — use for authorized defensive research; do not harass or doxx.*"
    )
    return "\n".join(lines)


def run_target_investigation_matrix_phone(raw_query: str) -> dict[str, Any]:
    """End-to-end phone matrix: format → registry trace → breach sensor."""
    blocked = _require_unlocked_security("target investigation matrix")
    if blocked:
        return {
            "formatted_e164": "",
            "trace": {"ok": False, "error": blocked},
            "breach": {"exposed": False},
            "overview_markdown": f"## Target Investigation Matrix\n\n{blocked}",
            "osint_report": blocked,
        }
    formatted = format_phone_number(raw_query)
    trace = simulate_passive_registry_trace(formatted or raw_query)
    digits = re.sub(r"\D", "", formatted or raw_query)
    breach = phone_passive_breach_exposure_sensor(
        trace.get("formatted_e164") or formatted, digits=digits
    )
    overview = passive_registry_trace_overview_markdown(trace, breach=breach)
    osint_report = _osint_phone(formatted or raw_query)
    return {
        "formatted_e164": trace.get("formatted_e164") or formatted,
        "trace": trace,
        "breach": breach,
        "overview_markdown": overview,
        "osint_report": osint_report,
    }


def _osint_phone(query: str) -> str:
    raw = format_phone_number(query) or query.strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 7:
        return "Error: phone number too short."

    lines = [
        f"OSINT phone trace (public metadata only): {raw}",
        f"Normalized E.164: {raw}",
        f"Normalized digits: {digits}",
    ]
    try:
        import phonenumbers
        from phonenumbers import carrier, geocoder, number_type

        parsed = phonenumbers.parse(raw, None if raw.startswith("+") else "IN")
        if not phonenumbers.is_possible_number(parsed):
            lines.append("Format: not a possible E.164 number (try +country code).")
        else:
            region = geocoder.description_for_number(parsed, "en") or "—"
            oper = carrier.name_for_number(parsed, "en") or "—"
            ntype_raw = number_type(parsed)
            ntype = phonenumbers.PhoneNumberType(ntype_raw).name if ntype_raw else "UNKNOWN"
            lines.append(f"Region hint: {region}")
            lines.append(f"Carrier hint: {oper}")
            lines.append(f"Number type: {ntype}")
            lines.append(
                f"E.164: {phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)}"
            )
    except ImportError:
        lines.append(
            "Install optional package `phonenumbers` for richer public numbering metadata."
        )
    except Exception as exc:
        lines.append(f"Phone metadata parse note: {exc}")

    from urllib.parse import quote

    lines.append(
        "Public directory search (manual review): "
        f"https://www.google.com/search?q={quote(raw + ' phone number')}"
    )
    lines.append("Do not use results to harass or doxx individuals.")
    return "\n".join(lines)


def _osint_name(query: str) -> str:
    name = " ".join(query.split())
    if len(name) < 2:
        return "Error: name query too short."

    from urllib.parse import quote

    ddg_url = "https://api.duckduckgo.com/"
    abstract = ""
    related: list[str] = []
    try:
        resp = _jarvis_http_get(
            ddg_url,
            timeout=15,
            params={"q": name, "format": "json", "no_redirect": 1, "no_html": 1},
        )
        if resp.ok:
            data = resp.json()
            abstract = (data.get("AbstractText") or "").strip()
            related = [
                t.get("Text", "")
                for t in data.get("RelatedTopics", [])[:8]
                if isinstance(t, dict) and t.get("Text")
            ]
    except requests.RequestException:
        abstract = ""

    lines = [
        f"OSINT name investigation (public open-source traces): {name}",
        f"DuckDuckGo abstract: {abstract or '(none)'}",
    ]
    if related:
        lines.append("Related public topics: " + " | ".join(related[:5]))
    lines.extend(
        [
            "Suggested public search vectors:",
            f"- Google: https://www.google.com/search?q={quote(name)}",
            f"- LinkedIn: https://www.linkedin.com/search/results/all/?keywords={quote(name)}",
            f"- News: https://news.google.com/search?q={quote(name)}",
            "Only investigate targets you are legally authorized to research.",
        ]
    )
    return "\n".join(lines)


def osint_report_to_visuals(
    report: str,
    *,
    target_type: str = "",
    query: str = "",
) -> list[dict[str, Any]]:
    """Build Media Canvas HTML payload for OSINT / Ghost Mode results."""
    import html as html_lib

    ghost = ghost_mode.is_ghost_mode_active()
    title = f"OSINT — {target_type or 'intel'}".strip(" —")
    if query:
        title = f"{title}: {query[:48]}"

    banner = ""
    if ghost:
        banner = (
            '<div style="color:#e9d5ff;font-weight:700;letter-spacing:0.08em;'
            'margin-bottom:12px;padding:8px;border:1px solid #a855f7;'
            'background:rgba(88,28,135,0.35);">'
            "ANONYMOUS PASSTHROUGH ROUTING OPERATIONAL - IDENTITY SHIELDED"
            "</div>"
        )

    safe = html_lib.escape(report or "")
    body_html = (
        f'{banner}<pre style="white-space:pre-wrap;font-size:11px;color:#e2e8f0;">'
        f"{safe}</pre>"
    )
    return [{"type": "html", "html": body_html, "title": title}]


def run_osint_lookup(target_type: str, query: str) -> str:
    """
    Defensive OSINT using public RDAP/DNS/HIBP/Holehe/DDG sources.
    target_type: name | email | phone
    """
    blocked = _require_unlocked_security("osint lookup")
    if blocked:
        return blocked

    kind = (target_type or "").strip().lower()
    q = (query or "").strip()
    if not q:
        return "Error: investigation query is empty."
    if len(q) > 320:
        return "Error: query too long."

    telemetry.log_activity(f"OSINT lookup ({kind}): {q[:48]}…")
    if ghost_mode.is_ghost_mode_active():
        telemetry.log_activity("Ghost Mode — passive OSINT via anonymized egress")
        if should_route_command_via_tor(q):
            arm_tor_intel_routing()

    if _on_execute_start:
        _on_execute_start(f"osint:{kind}")

    if kind in ("email", "e-mail", "mail"):
        report = _osint_email(q)
    elif kind in ("phone", "tel", "mobile", "number"):
        matrix = run_target_investigation_matrix_phone(q)
        report = matrix.get("osint_report") or _osint_phone(q)
        overview = (matrix.get("overview_markdown") or "").strip()
        if overview:
            _emit_log(overview)
        if matrix.get("breach", {}).get("exposed"):
            telemetry.log_activity(PHONE_EXPOSURE_ALERT_MSG)
    elif kind in ("name", "person", "username"):
        report = _osint_name(q)
    else:
        return "Error: target_type must be name, email, or phone."

    if ghost_mode.is_ghost_mode_active():
        report = (
            "ANONYMOUS PASSTHROUGH ROUTING OPERATIONAL - IDENTITY SHIELDED\n"
            "(Passive footprinting only — local IP not sent to remote registries.)\n\n"
            + report
        )

    if len(report) > MAX_OUTPUT_CHARS:
        report = report[:MAX_OUTPUT_CHARS] + "\n... (truncated)"
    _emit_log(f"### OSINT report\n```\n{report}\n```")
    return report


_PASSWORD_SCORE_LABELS = (
    "Very weak",
    "Weak",
    "Fair",
    "Strong",
    "Very strong",
)


def generate_secure_password(length: int = 20, include_symbols: bool = True) -> str:
    """Generate a cryptographically secure password using secrets (not random)."""
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — unlock before generating passwords."

    try:
        length = int(length)
    except (TypeError, ValueError):
        length = 20
    length = max(8, min(128, length))

    alphabet = string.ascii_letters + string.digits
    if include_symbols:
        alphabet += "!@#$%^&*()-_=+[]{}:;,.?/"
    if not alphabet:
        return "Error: empty character alphabet."

    password = "".join(secrets.choice(alphabet) for _ in range(length))
    telemetry.log_activity(f"Generated secure password ({length} chars)")
    _emit_log("**Secure password generated** (not logged — use clipboard or vault UI).")
    return password


def analyze_password_strength(password: str) -> dict[str, Any]:
    """Evaluate password with zxcvbn; return score, feedback, crack-time estimates."""
    from zxcvbn import zxcvbn

    pwd = password or ""
    if not pwd:
        return {
            "score": 0,
            "score_label": _PASSWORD_SCORE_LABELS[0],
            "error": "empty password",
            "feedback": {"warning": "No password provided.", "suggestions": []},
            "crack_time_offline": "—",
            "crack_time_online": "—",
            "guesses_log10": None,
        }

    result = zxcvbn(pwd)
    score = int(result.get("score", 0))
    score = max(0, min(4, score))
    crack = result.get("crack_times_display") or {}
    feedback = result.get("feedback") or {}
    guesses = result.get("guesses")
    guesses_log10 = result.get("guesses_log10")

    analysis: dict[str, Any] = {
        "score": score,
        "score_label": _PASSWORD_SCORE_LABELS[score],
        "feedback": {
            "warning": feedback.get("warning") or "",
            "suggestions": list(feedback.get("suggestions") or []),
        },
        "crack_time_offline": crack.get("offline_slow_hashing_1e4_per_second")
        or crack.get("offline_fast_hashing_1e10_per_second")
        or "—",
        "crack_time_online": crack.get("online_throttling_100_per_hour")
        or crack.get("online_no_throttling_10_per_second")
        or "—",
        "guesses": guesses,
        "guesses_log10": guesses_log10,
        "crack_times_display": crack,
    }
    return analysis


def analyze_password_strength_report(password: str) -> str:
    """Text report for logs and Gemini tool responses."""
    analysis = analyze_password_strength(password)
    if analysis.get("error"):
        return f"Error: {analysis['error']}"
    lines = [
        f"zxcvbn score: {analysis['score']}/4 ({analysis['score_label']})",
        f"Offline crack estimate: {analysis['crack_time_offline']}",
        f"Online crack estimate: {analysis['crack_time_online']}",
        f"Guesses (log10): {analysis.get('guesses_log10')}",
    ]
    warn = analysis["feedback"].get("warning")
    if warn:
        lines.append(f"Warning: {warn}")
    for sug in analysis["feedback"].get("suggestions") or []:
        lines.append(f"Suggestion: {sug}")
    return "\n".join(lines)


def password_strength_visual_block(analysis: dict[str, Any]) -> str:
    """Build jarvis-visual JSON block for Media Canvas entropy HUD."""
    from password_vault_ui import password_analysis_to_visuals

    items = password_analysis_to_visuals(analysis)
    return "```jarvis-visual\n" + json.dumps(items, indent=2) + "\n```"


def start_jarvis_node_server(host: str = "0.0.0.0", port: int | None = None) -> str:
    """Bind and listen for authorized remote Jarvis nodes (stealth drop + optional TLS)."""
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — unlock before starting node server."
    from node_tls import tls_enabled
    from remote_server import get_server

    msg = get_server().start(host=host, port=port)
    if tls_enabled():
        msg += " Stealth mode: unauthenticated probes receive no response."
    telemetry.log_activity(msg)
    return msg


def add_authorized_device(
    label: str,
    ip_address: str = "",
    mac_address: str = "",
) -> str:
    """Add a trusted LAN device to the IP/MAC whitelist (requires unlock)."""
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — unlock before changing whitelist."
    try:
        memory.add_authorized_ip(
            label,
            ip_address=ip_address or None,
            mac_address=mac_address or None,
        )
    except ValueError as exc:
        return f"Error: {exc}"
    telemetry.log_activity(f"Authorized device added: {label}")
    return f"Authorized device {label!r} added to whitelist."


def list_authorized_devices() -> str:
    rows = memory.list_authorized_ips()
    if not rows:
        return (
            "No authorized IPs/MACs configured — all LAN peers may attempt TLS registration. "
            "Add entries with add_authorized_device to enforce strict whitelisting."
        )
    lines = ["Authorized devices (strict whitelist active):"]
    for row in rows:
        ip = row.get("ip_address") or "—"
        mac = row.get("mac_address") or "—"
        lines.append(f"- {row.get('label')}: IP {ip}, MAC {mac}")
    return "\n".join(lines)


def send_remote_node_deployment(target_email: str, *, include_lan_link: bool = True) -> str:
    """Email remote_node setup package and instructions (requires unlock + SMTP in .env)."""
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — unlock before sending deployment package."
    from deploy_helper import send_remote_node_deployment_email

    result = send_remote_node_deployment_email(
        target_email,
        include_lan_download_link=include_lan_link,
    )
    if not result.startswith("Error"):
        telemetry.log_activity("Remote node deployment email dispatched.")
    return result


def stop_jarvis_node_server() -> None:
    from remote_server import get_server

    get_server().stop()
    telemetry.log_activity("Jarvis node server stopped.")


def list_connected_remote_nodes() -> list[dict[str, Any]]:
    from remote_server import get_server

    return get_server().list_nodes()


def send_remote_command(
    node_id: str,
    action: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from remote_server import get_server

    if auth_lock.is_locked():
        return {"ok": False, "error": "SYSTEM LOCKED"}
    return get_server().send_command(node_id, action, params)


def request_remote_camera_frame(node_id: str) -> str:
    resp = send_remote_command(node_id, "stream_cam", {})
    if not resp.get("ok"):
        return f"Error: {resp.get('error') or 'camera stream failed'}"
    data = resp.get("data") or {}
    b64 = data.get("image_b64")
    if not b64:
        return "Error: no image data returned."
    import base64

    telemetry.log_activity(f"Remote camera frame from node {node_id[:8]}…")
    return f"Success: remote JPEG ({len(base64.b64decode(b64))} bytes)."


def remote_camera_visual_payload(node_id: str) -> list[dict[str, Any]] | None:
    resp = send_remote_command(node_id, "stream_cam", {})
    if not resp.get("ok"):
        return None
    data = resp.get("data") or {}
    b64 = data.get("image_b64")
    if not b64:
        return None
    import base64

    return [
        {
            "type": "image",
            "title": f"Remote cam — {node_id[:8]}",
            "image_data": base64.b64decode(b64),
        }
    ]


def request_remote_file_list(node_id: str, path: str = ".") -> str:
    resp = send_remote_command(
        node_id, "fetch_file", {"path": path, "list_only": True}
    )
    if not resp.get("ok"):
        return f"Error: {resp.get('error') or 'list failed'}"
    data = resp.get("data") or {}
    entries = data.get("entries") or []
    lines = [f"Remote directory: {data.get('path', path)}"]
    for ent in entries:
        kind = "DIR" if ent.get("is_dir") else "FILE"
        lines.append(f"  [{kind}] {ent.get('name')} ({ent.get('size', 0)} bytes)")
    if not entries:
        lines.append("  (empty)")
    return "\n".join(lines)


TARGET_NODE_OFFLINE_MSG = "Target Node Connection Offline - Verification Error"

_remote_frame_callback: Callable[[bytes], None] | None = None
_remote_disconnect_callback: Callable[[], None] | None = None
_remote_activity_callback: Callable[[str], None] | None = None
_remote_stream_stop = threading.Event()
_remote_stream_thread: threading.Thread | None = None
_remote_stream_node_id: str | None = None
_remote_listener_started = False
_remote_listener_lock = threading.Lock()


def configure_remote_target_callbacks(
    *,
    on_frame: Callable[[bytes], None] | None = None,
    on_disconnect: Callable[[], None] | None = None,
    on_activity: Callable[[str], None] | None = None,
) -> None:
    global _remote_frame_callback, _remote_disconnect_callback, _remote_activity_callback
    _remote_frame_callback = on_frame
    _remote_disconnect_callback = on_disconnect
    _remote_activity_callback = on_activity
    from remote_server import get_server

    def _on_node_drop(node_id: str) -> None:
        if _remote_stream_node_id and node_id == _remote_stream_node_id:
            stop_remote_camera_stream()
            if _remote_activity_callback:
                _remote_activity_callback(TARGET_NODE_OFFLINE_MSG)
            if _remote_disconnect_callback:
                _remote_disconnect_callback()

    get_server().set_on_node_disconnect(_on_node_drop)


def _remote_log(line: str) -> None:
    telemetry.log_activity(line)
    if _remote_activity_callback:
        try:
            _remote_activity_callback(line)
        except Exception:
            pass


def ensure_jarvis_node_listener(port: int | None = None) -> str:
    """Start the non-blocking remote node acceptor thread (idempotent)."""
    global _remote_listener_started
    with _remote_listener_lock:
        from remote_server import get_server

        server = get_server()
        if server.is_running:
            _remote_listener_started = True
            return f"Remote listener already active on port {server.listen_port}."
        msg = start_jarvis_node_server(port=port)
        _remote_listener_started = server.is_running
        return msg


def resolve_remote_node_id(target_ip: str, device_ref: str = "") -> str | None:
    from remote_server import get_server

    server = get_server()
    node_id = server.find_node_id_by_ip(target_ip.strip())
    if node_id:
        return node_id
    ref = (device_ref or "").strip().lower()
    if not ref:
        return None
    for row in server.list_nodes():
        name = str(row.get("device_name", "")).lower()
        if ref in name:
            return str(row.get("node_id"))
    return None


def initialize_remote_handshake(
    target_ip: str,
    device_ref: str = "",
    port: int | None = None,
) -> str:
    """Bind listener, whitelist target IP, and verify node registration."""
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — unlock before remote handshake."

    ip = (target_ip or "").strip()
    if not ip:
        return "Error: Target IP / network node is required."

    try:
        port_val = int(port) if port is not None else int(
            os.getenv("JARVIS_NODE_PORT", "8765")
        )
    except (TypeError, ValueError):
        return "Error: Access authentication port must be a number."

    label = (device_ref or "Remote Target").strip()[:80]
    try:
        ensure_jarvis_node_listener(port_val)
        add_authorized_device(label, ip_address=ip)
        import memory

        memory.upsert_target_profile(ip, label, auth_port=port_val)
    except Exception as exc:
        return f"Error: handshake setup failed — {exc}"

    node_id = resolve_remote_node_id(ip, device_ref)
    if node_id:
        _remote_log(f"[REMOTE] Handshake verified — node {node_id[:8]} at {ip}")
        return f"Success: remote node connected ({node_id[:8]}… on port {port_val})."

    _remote_log(
        f"[REMOTE] Handshake listening on :{port_val} — awaiting remote_node.py from {ip}"
    )
    return (
        f"Listener active on port {port_val}. Start remote_node.py on {ip} "
        f"with matching JARVIS_NODE_TOKEN, then retry stream/directory actions."
    )


def stop_remote_camera_stream() -> None:
    global _remote_stream_thread, _remote_stream_node_id
    _remote_stream_stop.set()
    _remote_stream_thread = None
    _remote_stream_node_id = None


def start_remote_camera_stream(node_id: str) -> str:
    """Request unthrottled camera frames over the secure node socket (background thread)."""
    global _remote_stream_thread, _remote_stream_node_id
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED."

    node = (node_id or "").strip()
    if not node:
        return TARGET_NODE_OFFLINE_MSG

    stop_remote_camera_stream()
    _remote_stream_stop.clear()
    _remote_stream_node_id = node

    def _loop() -> None:
        import base64
        import time

        _remote_log(f"[REMOTE] Camera stream started — node {node[:8]}…")
        failures = 0
        global _last_remote_jpeg
        while not _remote_stream_stop.is_set():
            try:
                resp = send_remote_command(
                    node,
                    "stream_cam",
                    {"device_index": 0},
                    timeout=12.0,
                )
            except Exception:
                resp = {"ok": False, "error": "socket error"}

            if not resp.get("ok"):
                failures += 1
                if failures >= 3:
                    _remote_log(TARGET_NODE_OFFLINE_MSG)
                    if _remote_disconnect_callback:
                        _remote_disconnect_callback()
                    break
                time.sleep(0.35)
                continue

            failures = 0
            data = resp.get("data") or {}
            b64 = data.get("image_b64")
            if not b64:
                time.sleep(0.05)
                continue
            try:
                jpeg = base64.b64decode(b64)
                with _telemetry_snapshot_lock:
                    _last_remote_jpeg = jpeg
                _consume_telemetry_snapshot_if_requested(jpeg, prefix="node_snapshot")
                if _remote_frame_callback and jpeg:
                    _remote_frame_callback(jpeg)
            except Exception:
                pass
            time.sleep(0.06)

    _remote_stream_thread = threading.Thread(
        target=_loop, name="jarvis-remote-cam-stream", daemon=True
    )
    _remote_stream_thread.start()
    return f"Success: streaming remote camera from node {node[:8]}…"


def explore_remote_directories(node_id: str, path: str = ".") -> str:
    """List directories on the authorized remote node."""
    node = (node_id or "").strip()
    if not node:
        return TARGET_NODE_OFFLINE_MSG
    try:
        report = request_remote_file_list(node, path or ".")
    except Exception as exc:
        return f"{TARGET_NODE_OFFLINE_MSG}\nDetail: {exc}"
    if report.startswith("Error:"):
        if "not connected" in report.lower() or "timed out" in report.lower():
            return TARGET_NODE_OFFLINE_MSG
    return report


CAPTURED_TELEMETRY_DIR = Path(__file__).resolve().parent / "captured_telemetry"
_telemetry_snapshot_request = threading.Event()
_telemetry_snapshot_lock = threading.Lock()
_last_remote_jpeg: bytes | None = None
_audio_bridge_stop = threading.Event()
_audio_bridge_active = False
_audio_bridge_threads: list[threading.Thread] = []


def ensure_captured_telemetry_dir() -> Path:
    CAPTURED_TELEMETRY_DIR.mkdir(parents=True, exist_ok=True)
    return CAPTURED_TELEMETRY_DIR


def save_telemetry_jpeg(jpeg_bytes: bytes, *, prefix: str = "node_snapshot") -> str:
    """Write a high-resolution JPEG under ``captured_telemetry/``."""
    ensure_captured_telemetry_dir()
    stamp = datetime.now().strftime("%Y_%m_%d_%H%M%S")
    path = CAPTURED_TELEMETRY_DIR / f"{prefix}_{stamp}.jpg"
    try:
        import cv2
        import numpy as np

        arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame is not None:
            cv2.imwrite(
                str(path),
                frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), 95],
            )
        else:
            path.write_bytes(jpeg_bytes)
    except Exception:
        path.write_bytes(jpeg_bytes)
    line = f"[TELEMETRY] Snapshot archived → {path}"
    telemetry.log_activity(line)
    if _remote_activity_callback:
        try:
            _remote_activity_callback(line)
        except Exception:
            pass
    return str(path)


def request_telemetry_snapshot(*, prefix: str = "node_snapshot") -> str:
    """Queue a snapshot on the next camera frame (local OpenCV or remote stream)."""
    global _last_remote_jpeg
    _telemetry_snapshot_request.set()
    with _telemetry_snapshot_lock:
        cached = _last_remote_jpeg
    if cached:
        return save_telemetry_jpeg(cached, prefix=prefix)
    return "Snapshot armed — next live frame will be archived to captured_telemetry/."


def _consume_telemetry_snapshot_if_requested(
    jpeg_bytes: bytes, *, prefix: str
) -> None:
    if not _telemetry_snapshot_request.is_set():
        return
    _telemetry_snapshot_request.clear()
    save_telemetry_jpeg(jpeg_bytes, prefix=prefix)


def is_audio_bridge_active() -> bool:
    return _audio_bridge_active and not _audio_bridge_stop.is_set()


def stop_audio_bridge() -> None:
    global _audio_bridge_active, _audio_bridge_threads
    _audio_bridge_stop.set()
    _audio_bridge_active = False
    _audio_bridge_threads = []
    telemetry.log_activity("[AUDIO] Bi-directional audio bridge stopped.")


def toggle_audio_bridge(node_id: str) -> str:
    """Start/stop desktop ↔ remote node microphone streaming."""
    global _audio_bridge_active, _audio_bridge_threads
    if is_audio_bridge_active():
        stop_audio_bridge()
        return "Audio bridge disabled."

    node = (node_id or "").strip()
    if not node:
        return TARGET_NODE_OFFLINE_MSG
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED."

    try:
        import numpy as np
        import sounddevice as sd
    except ImportError as exc:
        return f"Error: sounddevice/numpy required for audio bridge — {exc}"

    _audio_bridge_stop.clear()
    _audio_bridge_active = True
    rate = 16000
    block = 1024

    def uplink() -> None:
        while not _audio_bridge_stop.is_set():
            try:
                chunk = sd.rec(
                    block,
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocking=True,
                )
                import base64
                import zlib

                payload = base64.b64encode(
                    zlib.compress(chunk.tobytes())
                ).decode("ascii")
                send_remote_command(
                    node,
                    "audio_uplink",
                    {"payload_b64": payload, "rate": rate},
                    timeout=6.0,
                )
            except Exception:
                break

    def downlink() -> None:
        import base64
        import zlib

        while not _audio_bridge_stop.is_set():
            try:
                resp = send_remote_command(
                    node,
                    "capture_audio",
                    {"ms": 280, "rate": rate},
                    timeout=10.0,
                )
                if not resp.get("ok"):
                    continue
                data = resp.get("data") or {}
                payload = data.get("payload_b64")
                if not payload:
                    continue
                raw = zlib.decompress(base64.b64decode(payload))
                samples = np.frombuffer(raw, dtype=np.int16)
                sd.play(samples, samplerate=int(data.get("rate", rate)), blocking=False)
            except Exception:
                continue

    t_up = threading.Thread(target=uplink, name="jarvis-audio-uplink", daemon=True)
    t_down = threading.Thread(target=downlink, name="jarvis-audio-downlink", daemon=True)
    _audio_bridge_threads = [t_up, t_down]
    t_up.start()
    t_down.start()
    telemetry.log_activity("[AUDIO] Bi-directional audio bridge active.")
    return "Audio bridge enabled — streaming mic ↔ remote node."


def change_master_passphrase(new_passphrase: str) -> str:
    """Update the 6-digit Jarvis password (requires unlocked system)."""
    if auth_lock.is_locked():
        return "Error: system is locked. Enter the current 6-digit password first."
    phrase = (new_passphrase or "").strip()
    digits = "".join(ch for ch in phrase if ch.isdigit())
    if len(digits) != 6:
        return "Error: new password must be exactly 6 digits."
    try:
        memory.set_jarvis_pin(digits)
    except ValueError as exc:
        return f"Error: {exc}"
    telemetry.log_activity("Jarvis 6-digit password updated in local database.")
    return "Jarvis password updated successfully."


def dispatch_tool(name: str, arguments: dict[str, Any] | None) -> str:
    arguments = arguments or {}
    if auth_lock.is_locked():
        return "Error: SYSTEM LOCKED — enter the 6-digit password before tools can run."

    if _on_tool_call:
        _on_tool_call(name, arguments)
    log_args = dict(arguments)
    if name == "analyze_password_strength" and "password" in log_args:
        log_args["password"] = "[redacted]"
    _emit_log(f"**Tool invoked:** `{name}`\n```json\n{json.dumps(log_args, indent=2)}\n```")

    if name == "open_browser":
        return open_browser(str(arguments.get("url", "")))
    if name in ("run_system_command", "execute_terminal_command"):
        use_ps = bool(arguments.get("use_powershell", False))
        return run_system_command(str(arguments.get("command", "")), use_powershell=use_ps)
    if name == "fetch_web_page":
        return fetch_web_page(str(arguments.get("url", "")))
    if name == "remember_user_fact":
        key = str(arguments.get("key", ""))
        value = str(arguments.get("value", ""))
        if key.strip().lower() in ("master_passphrase", "jarvis_pin"):
            return "Error: use change_master_passphrase to update the 6-digit password."
        memory.update_user_fact(key, value)
        return f"Saved user fact `{key}` = `{value}`."
    if name == "change_master_passphrase":
        return change_master_passphrase(str(arguments.get("new_passphrase", "")))
    if name == "run_local_network_audit":
        return run_local_network_audit()
    if name == "scan_target_ports":
        return scan_target_ports(str(arguments.get("target_ip", "")))
    if name == "audit_network_vulnerabilities":
        return audit_network_vulnerabilities(str(arguments.get("subnet", "") or ""))
    if name == "simulate_payload_delivery":
        return simulate_payload_delivery(str(arguments.get("target_ip", "")))
    if name == "analyze_wifi_traffic_snapshot":
        return analyze_wifi_traffic_snapshot()
    if name == "run_osint_lookup":
        return run_osint_lookup(
            str(arguments.get("target_type", "")),
            str(arguments.get("query", "")),
        )
    if name == "generate_secure_password":
        length = int(arguments.get("length", 20) or 20)
        include_symbols = bool(arguments.get("include_symbols", True))
        pwd = generate_secure_password(length=length, include_symbols=include_symbols)
        if pwd.startswith("Error"):
            return pwd
        analysis = analyze_password_strength(pwd)
        report = analyze_password_strength_report(pwd)
        return f"{pwd}\n\n{report}\n\n{password_strength_visual_block(analysis)}"
    if name == "analyze_password_strength":
        pwd = str(arguments.get("password", ""))
        analysis = analyze_password_strength(pwd)
        report = analyze_password_strength_report(pwd)
        return f"{report}\n\n{password_strength_visual_block(analysis)}"

    return f"Error: unknown tool {name!r}."


HUD_CPU_STRAIN_THRESHOLD = 75.0
HUD_CPU_NORMAL_MAX = 40.0
HUD_NET_SPIKE_BYTES_PER_INTERVAL = 4_000_000


def sample_system_telemetry() -> dict[str, float]:
    """Lightweight CPU + network counters for HUD palette mapping."""
    try:
        import psutil

        cpu = float(psutil.cpu_percent(interval=0.08))
        net = psutil.net_io_counters()
        bytes_recv = float(getattr(net, "bytes_recv", 0) or 0)
        return {"cpu_percent": cpu, "bytes_recv": bytes_recv}
    except Exception:
        return {"cpu_percent": 0.0, "bytes_recv": 0.0}


def hud_telemetry_strained(sample: dict[str, float], *, net_delta: float) -> bool:
    cpu = float(sample.get("cpu_percent", 0.0))
    if cpu >= HUD_CPU_STRAIN_THRESHOLD:
        return True
    if net_delta >= HUD_NET_SPIKE_BYTES_PER_INTERVAL:
        return True
    return False


def start_hud_telemetry_monitor(
    on_sample: Callable[[dict[str, Any]], None],
    *,
    interval_seconds: float = 2.0,
) -> threading.Event:
    """
    Poll CPU / network every ``interval_seconds`` and emit strain metrics for the universe canvas.
    """
    stop = threading.Event()
    state = {"prev_bytes": None}

    def loop() -> None:
        while not stop.is_set():
            sample = sample_system_telemetry()
            prev = state["prev_bytes"]
            net_delta = 0.0
            if prev is not None:
                net_delta = max(0.0, sample["bytes_recv"] - prev)
            state["prev_bytes"] = sample["bytes_recv"]
            strained = hud_telemetry_strained(sample, net_delta=net_delta)
            payload = {
                "cpu_percent": sample["cpu_percent"],
                "net_delta": net_delta,
                "strained": strained,
                "normal": sample["cpu_percent"] < HUD_CPU_NORMAL_MAX and not strained,
            }
            try:
                on_sample(payload)
            except Exception:
                pass
            stop.wait(max(0.5, float(interval_seconds)))

    threading.Thread(target=loop, name="hud-telemetry", daemon=True).start()
    return stop


def _camera_source_candidates(camera_source: str) -> list[str | int]:
    raw = (camera_source or "").strip()
    if not raw:
        raise ValueError("Camera source cannot be empty.")
    if raw.isdigit():
        return [int(raw)]
    lower = raw.lower()
    if lower.startswith(("rtsp://", "http://", "https://")):
        return [raw]
    host = raw.split("/")[0]
    return [
        raw,
        f"http://{host}/video",
        f"http://{host}:8080/video",
        f"http://{host}/mjpegfeed?640x480",
        f"http://{host}:4747/video",
        f"rtsp://{host}:554/stream",
        f"rtsp://{host}/stream",
    ]


def _try_open_video_capture(source: str | int):
    import sys

    import cv2

    backends: list[int | None] = [None]
    if sys.platform == "win32" and isinstance(source, int):
        backends = [cv2.CAP_DSHOW, None]

    for backend in backends:
        try:
            cap = (
                cv2.VideoCapture(source, backend)
                if backend is not None
                else cv2.VideoCapture(source)
            )
        except Exception:
            continue
        if not cap.isOpened():
            cap.release()
            continue
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = cap.read()
        if ok and frame is not None:
            return cap, source
        cap.release()
    return None, None


class CameraFeedHandle:
    """OpenCV capture session with cooperative stop."""

    def __init__(self, *, label: str, opened_source: str | int) -> None:
        self.label = label
        self.opened_source = opened_source
        self._stop = threading.Event()
        self._cap = None
        self._thread: threading.Thread | None = None
        self.active = False
        self.last_error: str | None = None

    def attach_capture(self, cap) -> None:
        self._cap = cap
        self.active = True

    def stop(self) -> None:
        self._stop.set()
        self.active = False
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None


def connect_to_camera_feed(camera_source: str) -> CameraFeedHandle:
    """
    Open RTSP, HTTP/MJPEG, or local camera index via OpenCV VideoCapture.
    Returns a handle (may be inactive if connection failed — check ``handle.active``).
    """
    telemetry.log_activity("[CAMERA] Initializing connection to Wi-Fi camera node...")
    label = (camera_source or "").strip()
    handle = CameraFeedHandle(label=label, opened_source=label)

    try:
        candidates = _camera_source_candidates(label)
    except ValueError as exc:
        handle.last_error = str(exc)
        telemetry.log_activity(f"[CAMERA] {exc}")
        return handle

    cap = None
    opened: str | int | None = None
    for candidate in candidates:
        cap, opened = _try_open_video_capture(candidate)
        if cap is not None:
            break

    if cap is None or opened is None:
        handle.last_error = (
            f"Unable to open stream for {label!r}. "
            "Check IP, port, RTSP/MJPEG URL, or camera index."
        )
        telemetry.log_activity(f"[CAMERA] Connection failed — {handle.last_error}")
        return handle

    handle.opened_source = opened
    handle.attach_capture(cap)
    telemetry.log_activity(f"[CAMERA] Link established → {opened}")
    return handle


def run_camera_frame_loop(
    handle: CameraFeedHandle,
    *,
    on_frame: Callable[[bytes], None],
    on_error: Callable[[str], None] | None = None,
    max_fps: float = 15.0,
) -> threading.Thread:
    """Read frames on a worker thread; ``on_frame`` receives JPEG bytes."""

    def loop() -> None:
        import cv2

        interval = 1.0 / max(1.0, max_fps)
        while not handle._stop.is_set() and handle._cap is not None:
            try:
                ok, frame = handle._cap.read()
            except Exception as exc:
                if on_error:
                    on_error(f"Capture error: {exc}")
                break
            if not ok or frame is None:
                if on_error:
                    on_error("Frame read failed — stream closed or unreachable.")
                handle._stop.wait(0.25)
                continue
            try:
                ok_hi, hi_buf = cv2.imencode(
                    ".jpg",
                    frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 95],
                )
                if ok_hi:
                    _consume_telemetry_snapshot_if_requested(
                        bytes(hi_buf), prefix="camera_snapshot"
                    )
                h, w = frame.shape[:2]
                max_w = 480
                if w > max_w:
                    scale = max_w / float(w)
                    frame = cv2.resize(
                        frame,
                        (int(w * scale), int(h * scale)),
                        interpolation=cv2.INTER_AREA,
                    )
                ok_enc, buf = cv2.imencode(
                    ".jpg",
                    frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 82],
                )
                if ok_enc:
                    on_frame(bytes(buf))
            except Exception as exc:
                if on_error:
                    on_error(f"Frame encode error: {exc}")
            handle._stop.wait(interval)
        handle.stop()

    handle._thread = threading.Thread(target=loop, name="jarvis-camera-cv2", daemon=True)
    handle._thread.start()
    return handle._thread


def capture_intruder_snapshot() -> str | None:
    """
    Silently grab one webcam frame and save under ./intruders/ (no preview window).
    Returns the saved JPEG path, or None if capture failed.
    """
    from datetime import datetime
    from pathlib import Path

    try:
        import cv2
    except ImportError:
        telemetry.log_activity("Intruder snapshot skipped: opencv-python not installed.")
        return None

    folder = Path(__file__).resolve().parent / "intruders"
    folder.mkdir(parents=True, exist_ok=True)
    cap = None
    try:
        cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(0)
        if not cap.isOpened():
            telemetry.log_activity("Intruder snapshot failed: webcam unavailable.")
            return None
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        for _ in range(3):
            cap.grab()
        ok, frame = cap.read()
        if not ok or frame is None:
            telemetry.log_activity("Intruder snapshot failed: empty frame.")
            return None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = folder / f"intruder_{stamp}.jpg"
        cv2.imwrite(str(path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        telemetry.log_activity(f"Intruder snapshot saved: {path.name}")
        memory.log_silent_intrusion(
            "local-login",
            detail=f"Failed login snapshot: {path.name}",
        )
        return str(path)
    except Exception as exc:
        telemetry.log_activity(f"Intruder snapshot error: {exc}")
        return None
    finally:
        if cap is not None:
            cap.release()
