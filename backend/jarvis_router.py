"""
JarvisRouter — master routing layer for TIGER Core.

Routes single-click SecOps UI actions to the correct JARVIS / TIGER asset checks
and returns high-level status summaries suitable for operator-facing cards.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agents.osint_service import OSINTAgent
from backend.tiger_engine import TigerEngine

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,63}$")
_UNSAFE_CHARS_RE = re.compile(r"[;&|`$<>\\\"'\n\r\t(){}\[\]!#]")

# Canonical input_type values accepted from the Streamlit cards.
INPUT_NETWORK = "network"
INPUT_DOMAIN = "domain"
INPUT_IDENTITY = "identity"

_ALIASES = {
    "network": INPUT_NETWORK,
    "ip": INPUT_NETWORK,
    "network_infrastructure": INPUT_NETWORK,
    "network_infrastructure_analyzer": INPUT_NETWORK,
    "domain": INPUT_DOMAIN,
    "dns": INPUT_DOMAIN,
    "domain_security": INPUT_DOMAIN,
    "domain_security_auditor": INPUT_DOMAIN,
    "identity": INPUT_IDENTITY,
    "email": INPUT_IDENTITY,
    "breach": INPUT_IDENTITY,
    "identity_exposure": INPUT_IDENTITY,
    "identity_exposure_verifier": INPUT_IDENTITY,
}


class JarvisRouter:
    """Core engine that dispatches TIGER requests to JARVIS asset checks."""

    def __init__(self, workspace: Path | str | None = None) -> None:
        self.workspace = Path(workspace) if workspace else _ROOT
        self.logs_dir = self.workspace / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        (self.workspace / "reports").mkdir(parents=True, exist_ok=True)
        (self.workspace / "backend").mkdir(parents=True, exist_ok=True)

        self.tiger = TigerEngine(workspace=self.workspace)
        self.osint = OSINTAgent()

    def process_tiger_request(self, input_type: str, target: str) -> dict[str, Any]:
        """
        Route a UI action to the matching JARVIS / TIGER capability.

        Parameters
        ----------
        input_type:
            Capability key from the UI card (network | domain | identity).
        target:
            Operator-supplied target string (IP, domain, or email).

        Returns a high-level summary payload:
          status, title, summary, highlights, agent, log_path, details
        """
        kind = _ALIASES.get((input_type or "").strip().lower())
        cleaned_target = (target or "").strip()
        started = datetime.now(timezone.utc).isoformat()

        if not kind:
            result = self._summary(
                status="attention",
                title="Unknown capability",
                summary=(
                    f"'{input_type}' is not a supported TIGER operation. "
                    "Choose Network, Domain, or Identity diagnostics."
                ),
                agent="JarvisRouter",
                highlights=["Supported: network, domain, identity"],
                details={"input_type": input_type, "target": cleaned_target},
            )
            return self._persist(result, input_type=input_type, target=cleaned_target, started=started)

        if not cleaned_target:
            result = self._summary(
                status="attention",
                title="Target required",
                summary="Enter a target before running diagnostics.",
                agent="JarvisRouter",
                highlights=[],
                details={"input_type": kind},
            )
            return self._persist(result, input_type=kind, target=cleaned_target, started=started)

        if _UNSAFE_CHARS_RE.search(cleaned_target) or any(ord(ch) < 32 for ch in cleaned_target):
            result = self._summary(
                status="attention",
                title="Input rejected",
                summary="The target contains unsafe characters and was blocked before execution.",
                agent="JarvisRouter",
                highlights=["Input validation failed"],
                details={"input_type": kind},
            )
            return self._persist(result, input_type=kind, target=cleaned_target, started=started)

        try:
            if kind == INPUT_NETWORK:
                result = self._route_network(cleaned_target)
            elif kind == INPUT_DOMAIN:
                result = self._route_domain(cleaned_target)
            else:
                result = self._route_identity(cleaned_target)
        except Exception as exc:  # noqa: BLE001 — surface operator-friendly failure
            result = self._summary(
                status="attention",
                title="Diagnostics interrupted",
                summary=f"JARVIS could not complete this check: {exc.__class__.__name__}.",
                agent="JarvisRouter",
                highlights=[str(exc)[:160]],
                details={"error": str(exc), "input_type": kind, "target": cleaned_target},
            )

        return self._persist(result, input_type=kind, target=cleaned_target, started=started)

    # ------------------------------------------------------------------
    # Capability routes
    # ------------------------------------------------------------------

    def _route_network(self, target: str) -> dict[str, Any]:
        """IP verification via TigerEngine + JARVIS OSINT enrichment."""
        parsed = self.tiger.parse_format_inputs(target)
        if not parsed["valid"] or parsed["kind"] != "ip":
            return self._summary(
                status="attention",
                title="Invalid network target",
                summary=parsed["message"],
                agent="TigerEngine + OSINTAgent",
                highlights=["Expected an IPv4 or IPv6 address"],
                details={"validation": parsed},
            )

        tiger_result = self.tiger.verify_local_ip(parsed["value"])
        osint_result = self.osint.analyze_input(parsed["value"])

        details = tiger_result.get("details") or {}
        osint_details = osint_result.get("details") or {}
        reachable = details.get("reachable_ports") or []
        hostname = details.get("hostname") or osint_details.get("reverse_dns") or "Unresolved"

        highlights = [
            f"Hostname: {hostname}",
            f"Reachable ports: {', '.join(map(str, reachable)) if reachable else 'none'}",
            f"Private IP: {'yes' if (details.get('scope') or {}).get('is_private') else 'no'}",
        ]

        status = "verified" if tiger_result.get("status") == "verified" else "attention"
        return self._summary(
            status=status,
            title="Network infrastructure check complete",
            summary=str(tiger_result.get("summary") or "Network diagnostics finished."),
            agent="TigerEngine + OSINTAgent",
            highlights=highlights,
            details={
                "tiger": tiger_result,
                "osint": {
                    "status": osint_result.get("status"),
                    "type": osint_result.get("type"),
                    "reverse_dns": osint_details.get("reverse_dns"),
                    "is_private": osint_details.get("is_private"),
                    "is_loopback": osint_details.get("is_loopback"),
                },
            },
        )

    def _route_domain(self, target: str) -> dict[str, Any]:
        """DNS security audit (SPF/DMARC) via TigerEngine + OSINT resolution."""
        parsed = self.tiger.parse_format_inputs(target)
        if not parsed["valid"] or parsed["kind"] != "domain":
            return self._summary(
                status="attention",
                title="Invalid domain target",
                summary=parsed["message"],
                agent="TigerEngine + OSINTAgent",
                highlights=["Expected a fully qualified domain name"],
                details={"validation": parsed},
            )

        tiger_result = self.tiger.audit_domain_dns(parsed["value"])
        osint_result = self.osint.analyze_input(parsed["value"])
        details = tiger_result.get("details") or {}
        osint_details = osint_result.get("details") or {}
        addresses = osint_details.get("resolved_ip_addresses") or details.get("a_records") or []
        missing = details.get("missing_frameworks") or []

        highlights = [
            f"SPF: {'present' if details.get('spf_present') else 'missing'}",
            f"DMARC: {'present' if details.get('dmarc_present') else 'missing'}",
            f"Resolved hosts: {len(addresses)}",
            f"Gaps: {', '.join(missing) if missing else 'none'}",
        ]

        status = "verified" if tiger_result.get("status") == "verified" else "attention"
        return self._summary(
            status=status,
            title="Domain security audit complete",
            summary=str(tiger_result.get("summary") or "Domain diagnostics finished."),
            agent="TigerEngine + OSINTAgent",
            highlights=highlights,
            details={
                "tiger": tiger_result,
                "osint": {
                    "status": osint_result.get("status"),
                    "resolved_ip_addresses": addresses,
                    "canonical_name": osint_details.get("canonical_name"),
                },
            },
        )

    def _route_identity(self, target: str) -> dict[str, Any]:
        """
        Mock identity exposure verifier.

        Performs safe email/domain validation via JARVIS OSINT, then applies a
        deterministic simulated breach signal for lab/demo awareness — never a
        live third-party breach dump query.
        """
        email = target.strip().lower()
        if not _EMAIL_RE.match(email) or len(email) > 254:
            return self._summary(
                status="attention",
                title="Invalid identity target",
                summary="Enter a valid email address (name@domain.tld) for identity diagnostics.",
                agent="OSINTAgent + MockBreach",
                highlights=["Expected an email address"],
                details={"target": target},
            )

        osint_result = self.osint.analyze_input(email)
        osint_details = osint_result.get("details") or {}
        domain = osint_details.get("domain") or email.split("@", 1)[-1]
        domain_resolution = osint_details.get("domain_resolution") or {}
        address_count = int(domain_resolution.get("address_count") or 0)

        # Deterministic mock signal from email hash — lab simulation only.
        digest = hashlib.sha256(email.encode("utf-8")).hexdigest()
        mock_score = int(digest[:2], 16)  # 0–255
        simulated_hits = mock_score % 4  # 0–3 fictional exposure events
        risk_bucket = (
            "low" if simulated_hits == 0 else "moderate" if simulated_hits == 1 else "elevated"
        )

        if osint_result.get("status") != "ok":
            return self._summary(
                status="attention",
                title="Identity check incomplete",
                summary="JARVIS could not validate the mailbox domain. Review the email format and try again.",
                agent="OSINTAgent + MockBreach",
                highlights=["Mailbox domain resolution failed"],
                details={"osint": osint_result, "mock_breach": {"simulated": True}},
            )

        if simulated_hits == 0 and address_count > 0:
            status = "verified"
            summary = (
                f"No simulated exposure signals for `{email}`. "
                f"Mailbox domain `{domain}` resolves cleanly ({address_count} host(s)). "
                "This is a lab mock — not a live breach-database query."
            )
        else:
            status = "attention"
            summary = (
                f"Simulated exposure risk is {risk_bucket} for `{email}` "
                f"({simulated_hits} mock hit(s)). "
                f"Mailbox domain `{domain}` resolved to {address_count} host(s). "
                "Rotate credentials and enable MFA if this were a real finding."
            )

        highlights = [
            f"Mailbox domain: {domain}",
            f"Domain hosts resolved: {address_count}",
            f"Simulated breach hits: {simulated_hits}",
            f"Risk bucket: {risk_bucket}",
            "Mode: mock / lab only",
        ]
        return self._summary(
            status=status,
            title="Identity exposure check complete",
            summary=summary,
            agent="OSINTAgent + MockBreach",
            highlights=highlights,
            details={
                "osint": osint_result,
                "mock_breach": {
                    "simulated": True,
                    "hits": simulated_hits,
                    "risk_bucket": risk_bucket,
                    "digest_prefix": digest[:8],
                },
            },
        )

    # ------------------------------------------------------------------
    # Formatting & audit trail
    # ------------------------------------------------------------------

    @staticmethod
    def _summary(
        status: str,
        title: str,
        summary: str,
        agent: str,
        highlights: list[str],
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "status": status,  # verified | attention
            "title": title,
            "summary": summary,
            "agent": agent,
            "highlights": highlights,
            "details": details or {},
            "log_path": None,
        }

    def _persist(
        self,
        result: dict[str, Any],
        *,
        input_type: str,
        target: str,
        started: str,
    ) -> dict[str, Any]:
        """Write a JSON audit record for every routed action."""
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_type = re.sub(r"[^a-zA-Z0-9_-]", "_", (input_type or "unknown").lower())[:40]
        path = self.logs_dir / f"tiger_action_{safe_type}_{stamp}.json"

        record = {
            "platform": "TIGER Core",
            "engine": "JarvisRouter",
            "started_at": started,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "input_type": input_type,
            "target": target,
            "status": result.get("status"),
            "title": result.get("title"),
            "summary": result.get("summary"),
            "agent": result.get("agent"),
            "highlights": result.get("highlights"),
            "details": result.get("details"),
        }
        path.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
        result["log_path"] = str(path)
        return result
