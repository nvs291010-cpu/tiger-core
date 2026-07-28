#!/usr/bin/env python3
"""Zero-dependency OSINT backend for the JARVIS Asset Intelligence Workspace."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class OSINTAgent:
    """Analyze a single target input using only Python's standard library."""

    EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    DOMAIN_RE = re.compile(
        r"^(?=.{1,253}$)(?!-)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[A-Za-z]{2,63}$"
    )

    def __init__(self) -> None:
        self.workspace_root = Path(__file__).resolve().parent.parent
        self.logs_dir = self.workspace_root / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def analyze_input(self, target_input: str) -> dict[str, Any]:
        """Identify the target type, run safe lookups, and persist a JSON report."""
        raw = (target_input or "").strip()
        result: dict[str, Any] = {
            "target": raw,
            "status": "error",
            "type": "unknown",
            "details": {},
        }

        if not raw:
            result["details"] = {"message": "No input was provided."}
            self._write_report(result)
            return result

        target_type = self._detect_type(raw)
        result["type"] = target_type

        try:
            if target_type == "ip":
                result["details"] = self._analyze_ip(raw)
                result["status"] = "ok"
            elif target_type == "domain":
                result["details"] = self._analyze_domain(raw)
                result["status"] = "ok"
            elif target_type == "email":
                result["details"] = self._analyze_email(raw)
                result["status"] = "ok"
            else:
                result["details"] = {
                    "message": "Input is not a valid IP address, domain, or email address."
                }
        except Exception as exc:
            result["details"] = {"message": f"Analysis failed: {exc}"}

        report_path = self._write_report(result)
        result["details"]["report_path"] = str(report_path)
        return result

    def _detect_type(self, value: str) -> str:
        try:
            ipaddress.ip_address(value)
            return "ip"
        except ValueError:
            pass

        lowered = value.lower().strip()
        if self.EMAIL_RE.match(lowered):
            return "email"
        if self.DOMAIN_RE.match(lowered.rstrip(".")):
            return "domain"
        return "unknown"

    def _analyze_ip(self, ip_text: str) -> dict[str, Any]:
        parsed = ipaddress.ip_address(ip_text)
        details: dict[str, Any] = {
            "version": parsed.version,
            "is_private": parsed.is_private,
            "is_global": parsed.is_global,
            "is_loopback": parsed.is_loopback,
            "reverse_dns": None,
            "reverse_dns_aliases": [],
            "forward_resolution_from_ptr": [],
            "resolution_notes": [],
            "generated_at": self._utc_now(),
        }
        try:
            hostname, aliases, addresses = socket.gethostbyaddr(ip_text)
            details["reverse_dns"] = hostname
            details["reverse_dns_aliases"] = aliases
            details["forward_resolution_from_ptr"] = addresses
        except socket.herror:
            details["resolution_notes"].append("No PTR record found for this IP address.")
        except OSError as exc:
            details["resolution_notes"].append(f"Reverse DNS lookup failed: {exc}")
        return details

    def _analyze_domain(self, domain_text: str) -> dict[str, Any]:
        domain = domain_text.lower().strip().rstrip(".")
        details: dict[str, Any] = {
            "fqdn": domain,
            "resolved_ip_addresses": [],
            "canonical_name": None,
            "address_count": 0,
            "resolution_notes": [],
            "generated_at": self._utc_now(),
        }
        try:
            infos = socket.getaddrinfo(domain, None, proto=socket.IPPROTO_TCP)
            addresses: list[str] = []
            for info in infos:
                sockaddr = info[4]
                if sockaddr:
                    address = sockaddr[0]
                    if address not in addresses:
                        addresses.append(address)
            details["resolved_ip_addresses"] = addresses
            details["address_count"] = len(addresses)
        except socket.gaierror as exc:
            details["resolution_notes"].append(f"Domain resolution failed: {exc}")
        except OSError as exc:
            details["resolution_notes"].append(f"Address lookup failed: {exc}")

        try:
            cname = socket.getfqdn(domain)
            if cname and cname.lower() != domain:
                details["canonical_name"] = cname
        except OSError as exc:
            details["resolution_notes"].append(f"Canonical name lookup failed: {exc}")
        return details

    def _analyze_email(self, email_text: str) -> dict[str, Any]:
        normalized = email_text.strip().lower()
        local_part, domain = normalized.split("@", 1)
        details: dict[str, Any] = {
            "normalized_email": normalized,
            "local_part": local_part,
            "domain": domain,
            "domain_resolution": self._analyze_domain(domain),
            "mx_lookup_supported": False,
            "generated_at": self._utc_now(),
        }
        details["notes"] = [
            "This zero-dependency workspace performs safe domain resolution only.",
            "MX inspection and breach intelligence are intentionally excluded to keep the runtime standard-library only.",
        ]
        return details

    def _write_report(self, payload: dict[str, Any]) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.logs_dir / f"osint_report_{stamp}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    @staticmethod
    def _utc_now() -> str:
        return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    agent = OSINTAgent()
    sample = agent.analyze_input("example.com")
    print(json.dumps(sample, indent=2))
