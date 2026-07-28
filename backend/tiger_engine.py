"""
TIGER Engine — authorized local security testing helpers.

All methods accept only validated IP/domain inputs. No shell commands are used.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# Strict patterns — reject anything that could be treated as a shell metacharacter payload.
_IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|[01]?\d?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|[01]?\d?\d)$"
)
_IPV6_RE = re.compile(
    r"^(?:[0-9a-fA-F]{1,4}:){1,7}[0-9a-fA-F]{1,4}$|"
    r"^(?:[0-9a-fA-F]{1,4}:){1,7}:$|"
    r"^:(?::[0-9a-fA-F]{1,4}){1,7}$|"
    r"^(?:[0-9a-fA-F]{1,4}:){1,6}:[0-9a-fA-F]{1,4}$|"
    r"^::1$|"
    r"^::$"
)
# Labels: alphanumeric + hyphen, no leading/trailing hyphen; TLD at least 2 letters.
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)"
    r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
    r"[a-zA-Z]{2,63}$"
)
_UNSAFE_CHARS_RE = re.compile(r"[;&|`$<>\\\"'\n\r\t(){}\[\]!#]")

_COMMON_PORTS = (80, 443, 22, 8080)
_CONNECT_TIMEOUT = 2.0
_DOH_ENDPOINT = "https://cloudflare-dns.com/dns-query"

STATUS_PENDING = "PENDING_CONFIRMATION"
STATUS_CONFIRMED = "CONFIRMED"
STATUS_STREAMING = "STREAMING"
STATUS_CLOSED = "CLOSED"
_SESSION_ID_RE = re.compile(r"^TIGER-(\d{6})$")
_PHONE_SAFE_RE = re.compile(r"^\+?[0-9\-\s()]{7,20}$")


class TigerEngine:
    """Safe, stdlib-first engine for authorized local security checks."""

    def __init__(self, workspace: Path | str | None = None) -> None:
        self.workspace = Path(workspace) if workspace else Path(__file__).resolve().parent.parent
        self.logs_dir = self.workspace / "logs"
        self.reports_dir = self.workspace / "reports"
        self.sessions_file = self.logs_dir / "active_sessions.json"
        self._ensure_directories()
        self._ensure_sessions_file()
        self._logger = self._build_logger()

    def _ensure_directories(self) -> None:
        """Create required workspace folders if they are missing."""
        for path in (self.logs_dir, self.reports_dir, self.workspace / "backend"):
            path.mkdir(parents=True, exist_ok=True)

    def _ensure_sessions_file(self) -> None:
        """Initialize active_sessions.json when missing or corrupt."""
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        if not self.sessions_file.is_file():
            self._write_sessions({"sessions": {}})
            return
        try:
            payload = json.loads(self.sessions_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or "sessions" not in payload:
                self._write_sessions({"sessions": {}})
        except (json.JSONDecodeError, OSError):
            self._write_sessions({"sessions": {}})

    def _read_sessions(self) -> dict[str, Any]:
        self._ensure_sessions_file()
        try:
            payload = json.loads(self.sessions_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            if hasattr(self, "_logger"):
                self._logger.warning("Failed reading sessions file: %s", exc)
            return {"sessions": {}}
        sessions = payload.get("sessions")
        if not isinstance(sessions, dict):
            return {"sessions": {}}
        return {"sessions": sessions}

    def _write_sessions(self, payload: dict[str, Any]) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.sessions_file.with_suffix(".json.tmp")
        data = json.dumps(payload, indent=2, default=str)
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(self.sessions_file)

    def _build_logger(self) -> logging.Logger:
        logger = logging.getLogger("tiger_engine")
        if not logger.handlers:
            logger.setLevel(logging.INFO)
            handler = logging.FileHandler(self.logs_dir / "tiger_engine.log", encoding="utf-8")
            handler.setFormatter(
                logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
            )
            logger.addHandler(handler)
        return logger

    # ------------------------------------------------------------------
    # SMS invitation / session tracking
    # ------------------------------------------------------------------

    def dispatch_sms_invitation(
        self,
        host_ip: str,
        destination: str = "",
        *,
        note: str = "",
    ) -> dict[str, Any]:
        """
        Simulate dispatching an SMS invitation and persist a PENDING session.

        Stores an active 6-digit session code as TIGER-###### in
        logs/active_sessions.json with status PENDING_CONFIRMATION.
        Does not send real SMS traffic — records a local invitation receipt only.
        """
        parsed = self.parse_format_inputs(host_ip)
        if not parsed["valid"] or parsed["kind"] != "ip":
            return {
                "ok": False,
                "message": parsed["message"] or "A valid host IP is required for the invitation.",
                "session": None,
            }

        dest = (destination or "").strip()
        if dest and (len(dest) > 32 or not _PHONE_SAFE_RE.match(dest)):
            return {
                "ok": False,
                "message": "Destination must be empty or a safe phone-like value.",
                "session": None,
            }

        code = f"{secrets.randbelow(1_000_000):06d}"
        session_id = f"TIGER-{code}"
        now = datetime.now(timezone.utc).isoformat()
        record = {
            "session_id": session_id,
            "code": code,
            "status": STATUS_PENDING,
            "host_ip": parsed["value"],
            "destination": dest,
            "note": (note or "")[:120],
            "created_at": now,
            "updated_at": now,
            "confirmed_at": None,
            "dispatch": {
                "channel": "sms_simulated",
                "message": (
                    f"TIGER assistance invite. Session code {session_id}. "
                    "Confirm on the host device to start the secure view."
                ),
            },
        }

        payload = self._read_sessions()
        payload["sessions"][session_id] = record
        self._write_sessions(payload)
        self._logger.info(
            "SMS invitation dispatched session=%s host=%s status=%s",
            session_id,
            parsed["value"],
            STATUS_PENDING,
        )
        return {
            "ok": True,
            "message": f"Invitation recorded. Share code {session_id} with the host operator.",
            "session": record,
        }

    def confirm_session(self, session_id: str, code: str | None = None) -> dict[str, Any]:
        """
        Mark a pending session as CONFIRMED after the host responds to the SMS code.

        `code` may be the 6-digit segment or the full TIGER-###### id.
        """
        sid = self._normalize_session_id(session_id)
        if not sid:
            return {"ok": False, "message": "Invalid session id. Expected TIGER-123456.", "session": None}

        expected_code = sid.split("-", 1)[1]
        if code is not None:
            supplied = re.sub(r"\D", "", str(code))
            if supplied != expected_code and str(code).strip().upper() != sid:
                return {"ok": False, "message": "Session code does not match.", "session": None}

        payload = self._read_sessions()
        record = payload["sessions"].get(sid)
        if not isinstance(record, dict):
            return {"ok": False, "message": f"Session {sid} was not found.", "session": None}

        now = datetime.now(timezone.utc).isoformat()
        record["status"] = STATUS_CONFIRMED
        record["updated_at"] = now
        record["confirmed_at"] = now
        payload["sessions"][sid] = record
        self._write_sessions(payload)
        self._logger.info("Session confirmed session=%s", sid)
        return {"ok": True, "message": f"{sid} is CONFIRMED.", "session": record}

    def check_session_status(self, session_id: str) -> dict[str, Any]:
        """Read logs/active_sessions.json and return the status for `session_id`."""
        sid = self._normalize_session_id(session_id)
        if not sid:
            return {
                "ok": False,
                "session_id": session_id,
                "status": None,
                "message": "Invalid session id. Expected TIGER-123456.",
                "session": None,
            }

        payload = self._read_sessions()
        record = payload["sessions"].get(sid)
        if not isinstance(record, dict):
            return {
                "ok": False,
                "session_id": sid,
                "status": None,
                "message": f"Session {sid} not found.",
                "session": None,
            }

        return {
            "ok": True,
            "session_id": sid,
            "status": record.get("status"),
            "message": f"Session {sid} is {record.get('status')}.",
            "session": record,
        }

    def list_sessions(self, *, status: str | None = None) -> list[dict[str, Any]]:
        payload = self._read_sessions()
        rows = [r for r in payload["sessions"].values() if isinstance(r, dict)]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        rows.sort(key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True)
        return rows

    def mark_session_streaming(self, session_id: str) -> dict[str, Any]:
        """Mark a confirmed session as STREAMING after auto-connect begins."""
        sid = self._normalize_session_id(session_id)
        if not sid:
            return {"ok": False, "message": "Invalid session id.", "session": None}
        payload = self._read_sessions()
        record = payload["sessions"].get(sid)
        if not isinstance(record, dict):
            return {"ok": False, "message": f"Session {sid} not found.", "session": None}
        record["status"] = STATUS_STREAMING
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        payload["sessions"][sid] = record
        self._write_sessions(payload)
        return {"ok": True, "message": f"{sid} marked STREAMING.", "session": record}

    @staticmethod
    def _normalize_session_id(session_id: str) -> str | None:
        raw = (session_id or "").strip().upper()
        if _SESSION_ID_RE.match(raw):
            return raw
        digits = re.sub(r"\D", "", raw)
        if len(digits) == 6:
            return f"TIGER-{digits}"
        return None

    # ------------------------------------------------------------------
    # Input validation
    # ------------------------------------------------------------------

    def parse_format_inputs(self, input_data: str) -> dict[str, Any]:
        """
        Validate an input string with regex before any execution loop.

        Returns a structured dict:
          { valid, kind ("ip"|"domain"|"invalid"), value, message }
        """
        raw = "" if input_data is None else str(input_data).strip()

        if not raw:
            return {
                "valid": False,
                "kind": "invalid",
                "value": "",
                "message": "Please enter an IP address or domain name.",
            }

        if len(raw) > 253:
            return {
                "valid": False,
                "kind": "invalid",
                "value": raw[:253],
                "message": "Input is too long. Maximum length is 253 characters.",
            }

        if _UNSAFE_CHARS_RE.search(raw) or any(ord(ch) < 32 for ch in raw):
            return {
                "valid": False,
                "kind": "invalid",
                "value": raw,
                "message": "Input contains unsafe or unsupported characters.",
            }

        # Strip accidental scheme / path / port wrappers for domain-like input.
        cleaned = raw
        if "://" in cleaned:
            cleaned = cleaned.split("://", 1)[1]
        cleaned = cleaned.split("/", 1)[0].split("?", 1)[0].rstrip(".")
        # Drop trailing :port only for hostnames (not IPv6 with brackets).
        if cleaned.startswith("[") and "]" in cleaned:
            cleaned = cleaned[1 : cleaned.index("]")]
        elif cleaned.count(":") == 1 and not cleaned.replace(".", "").replace(":", "").isdigit():
            host, maybe_port = cleaned.rsplit(":", 1)
            if maybe_port.isdigit():
                cleaned = host

        cleaned = cleaned.strip().lower() if not self._looks_like_ip(cleaned) else cleaned.strip()

        if self._is_valid_ip(cleaned):
            return {
                "valid": True,
                "kind": "ip",
                "value": cleaned,
                "message": "IP address format verified.",
            }

        if _DOMAIN_RE.match(cleaned):
            return {
                "valid": True,
                "kind": "domain",
                "value": cleaned.lower(),
                "message": "Domain format verified.",
            }

        return {
            "valid": False,
            "kind": "invalid",
            "value": cleaned,
            "message": "Input must be a valid IPv4/IPv6 address or fully qualified domain name.",
        }

    @staticmethod
    def _looks_like_ip(value: str) -> bool:
        return bool(_IPV4_RE.match(value) or ":" in value)

    @staticmethod
    def _is_valid_ip(value: str) -> bool:
        try:
            ipaddress.ip_address(value)
            return True
        except ValueError:
            return bool(_IPV4_RE.match(value) or _IPV6_RE.match(value))

    # ------------------------------------------------------------------
    # Network audit
    # ------------------------------------------------------------------

    def verify_local_ip(self, target_ip: str) -> dict[str, Any]:
        """
        Resolve the hostname for a target IP and probe local connectivity
        with short, safe TCP connect attempts (no payloads, no scanning sweeps).
        """
        parsed = self.parse_format_inputs(target_ip)
        if not parsed["valid"] or parsed["kind"] != "ip":
            return self._result(
                status="attention",
                title="Invalid IP address",
                summary=parsed["message"],
                details={"input": target_ip},
            )

        ip_value = parsed["value"]
        self._logger.info("verify_local_ip start target=%s", ip_value)

        hostname = "Unresolved"
        reverse_ok = False
        try:
            hostname, _, _ = socket.gethostbyaddr(ip_value)
            reverse_ok = True
        except (socket.herror, socket.gaierror, OSError) as exc:
            hostname = f"No reverse DNS record ({exc.__class__.__name__})"

        reachable_ports: list[int] = []
        closed_or_filtered: list[int] = []
        for port in _COMMON_PORTS:
            if self._safe_tcp_probe(ip_value, port):
                reachable_ports.append(port)
            else:
                closed_or_filtered.append(port)

        try:
            ip_obj = ipaddress.ip_address(ip_value)
            scope = {
                "version": ip_obj.version,
                "is_private": ip_obj.is_private,
                "is_loopback": ip_obj.is_loopback,
                "is_link_local": ip_obj.is_link_local,
            }
        except ValueError:
            scope = {"version": None, "is_private": None, "is_loopback": None, "is_link_local": None}

        connected = bool(reachable_ports) or reverse_ok
        if reachable_ports:
            status = "verified"
            summary = (
                f"{ip_value} responded on {len(reachable_ports)} common service port(s). "
                "Hostname lookup completed."
                if reverse_ok
                else f"{ip_value} responded on {len(reachable_ports)} common service port(s)."
            )
        elif reverse_ok:
            status = "verified"
            summary = (
                f"Hostname resolved to `{hostname}`, but no common service ports "
                "accepted a connection within the timeout."
            )
        else:
            status = "attention"
            summary = (
                f"Could not confirm connectivity to {ip_value}. "
                "No reverse DNS and no open common ports detected."
            )

        details = {
            "ip": ip_value,
            "hostname": hostname,
            "reverse_dns_ok": reverse_ok,
            "reachable_ports": reachable_ports,
            "checked_ports": list(_COMMON_PORTS),
            "closed_or_filtered_ports": closed_or_filtered,
            "scope": scope,
            "connected": connected,
        }
        report_path = self._write_report("network_audit", details)
        details["report_path"] = str(report_path)
        self._logger.info("verify_local_ip done status=%s target=%s", status, ip_value)
        return self._result(
            status=status,
            title="Network audit complete",
            summary=summary,
            details=details,
        )

    def _safe_tcp_probe(self, ip_value: str, port: int) -> bool:
        """Attempt a non-destructive TCP connect; never send application data."""
        family = socket.AF_INET6 if ":" in ip_value else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(_CONNECT_TIMEOUT)
                return sock.connect_ex((ip_value, port)) == 0
        except OSError:
            return False

    # ------------------------------------------------------------------
    # Domain DNS security audit
    # ------------------------------------------------------------------

    def audit_domain_dns(self, domain: str) -> dict[str, Any]:
        """Query public DNS TXT records and report SPF / DMARC presence."""
        parsed = self.parse_format_inputs(domain)
        if not parsed["valid"] or parsed["kind"] != "domain":
            return self._result(
                status="attention",
                title="Invalid domain",
                summary=parsed["message"],
                details={"input": domain},
            )

        fqdn = parsed["value"]
        self._logger.info("audit_domain_dns start domain=%s", fqdn)

        txt_records = self._query_txt(fqdn)
        dmarc_records = self._query_txt(f"_dmarc.{fqdn}")

        spf_records = [r for r in txt_records if r.lower().startswith("v=spf1")]
        dmarc_found = [r for r in dmarc_records if "v=dmarc1" in r.lower()]

        mx_ok = self._has_mx(fqdn)
        a_records = self._resolve_a(fqdn)

        missing: list[str] = []
        if not spf_records:
            missing.append("SPF")
        if not dmarc_found:
            missing.append("DMARC")

        if not missing and (a_records or mx_ok):
            status = "verified"
            summary = (
                f"`{fqdn}` publishes both SPF and DMARC records. "
                "Email authentication frameworks look present."
            )
        elif not missing:
            status = "verified"
            summary = (
                f"`{fqdn}` has SPF and DMARC TXT records, but no A/MX hosts were resolved. "
                "Review DNS completeness."
            )
        elif len(missing) == 1:
            status = "attention"
            summary = (
                f"`{fqdn}` is missing {missing[0]}. "
                "Add the missing email authentication record to harden spoofing defenses."
            )
        else:
            status = "attention"
            summary = (
                f"`{fqdn}` is missing SPF and DMARC. "
                "These frameworks help receivers verify legitimate mail."
            )

        details = {
            "domain": fqdn,
            "spf_present": bool(spf_records),
            "dmarc_present": bool(dmarc_found),
            "spf_records": spf_records,
            "dmarc_records": dmarc_found,
            "txt_records": txt_records,
            "a_records": a_records,
            "mx_detected": mx_ok,
            "missing_frameworks": missing,
        }
        report_path = self._write_report("domain_dns_audit", details)
        details["report_path"] = str(report_path)
        self._logger.info("audit_domain_dns done status=%s domain=%s", status, fqdn)
        return self._result(
            status=status,
            title="Domain security check complete",
            summary=summary,
            details=details,
        )

    def _query_txt(self, name: str) -> list[str]:
        """Fetch TXT records via DNS-over-HTTPS (no shell, no untrusted parsers)."""
        if _UNSAFE_CHARS_RE.search(name) or not re.match(r"^[a-zA-Z0-9._-]+$", name):
            return []

        params = urllib.parse.urlencode({"name": name, "type": "TXT"})
        url = f"{_DOH_ENDPOINT}?{params}"
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/dns-json", "User-Agent": "TIGER-Security-Hub/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            self._logger.warning("DoH TXT query failed for %s: %s", name, exc)
            return []

        answers = payload.get("Answer") or []
        records: list[str] = []
        for answer in answers:
            if int(answer.get("type", 0)) != 16:
                continue
            data = str(answer.get("data", "")).strip().strip('"')
            # Cloudflare may return quoted chunks; normalize spaces.
            data = data.replace('" "', "").replace('"', "")
            if data:
                records.append(data)
        return records

    def _resolve_a(self, domain: str) -> list[str]:
        try:
            infos = socket.getaddrinfo(domain, None)
            addresses = sorted({item[4][0] for item in infos})
            return addresses
        except socket.gaierror:
            return []

    def _has_mx(self, domain: str) -> bool:
        """Best-effort MX presence via DoH."""
        if _UNSAFE_CHARS_RE.search(domain):
            return False
        params = urllib.parse.urlencode({"name": domain, "type": "MX"})
        url = f"{_DOH_ENDPOINT}?{params}"
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/dns-json", "User-Agent": "TIGER-Security-Hub/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
            answers = payload.get("Answer") or []
            return any(int(a.get("type", 0)) == 15 for a in answers)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            return False

    # ------------------------------------------------------------------
    # Reporting helpers
    # ------------------------------------------------------------------

    def _write_report(self, prefix: str, details: dict[str, Any]) -> Path:
        self._ensure_directories()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", prefix)[:48]
        path = self.reports_dir / f"tiger_{safe_prefix}_{stamp}.json"
        payload = {
            "generated_at": stamp,
            "engine": "TigerEngine",
            "details": details,
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    @staticmethod
    def _result(
        status: str,
        title: str,
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "status": status,  # "verified" | "attention"
            "title": title,
            "summary": summary,
            "details": details or {},
        }
