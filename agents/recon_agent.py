#!/usr/bin/env python3
"""
Localized recon helper for the ethical hacking lab.

This script is intended for authorized scanning inside the Docker lab created by
docker-compose.yml. It runs safe discovery commands against the OWASP Juice Shop
container and writes timestamped evidence to ./logs.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path


DEFAULT_TARGET_HOST = "juice-shop"
DEFAULT_TARGET_PORT = 3000
DEFAULT_WORDLISTS = (
    "/usr/share/wordlists/dirb/common.txt",
    "/usr/share/wordlists/dirbuster/directory-list-2.3-small.txt",
)


def workspace_root() -> Path:
    return Path(__file__).resolve().parent.parent


def ensure_workspace_dirs() -> tuple[Path, Path]:
    root = workspace_root()
    logs_dir = root / "logs"
    reports_dir = root / "reports"
    logs_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir, reports_dir


def timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def run_command(command: list[str], log_path: Path) -> int:
    with log_path.open("w", encoding="utf-8", errors="replace") as handle:
        handle.write(f"$ {' '.join(command)}\n\n")
        handle.flush()
        process = subprocess.run(
            command,
            stdout=handle,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
    return process.returncode


def find_gobuster_wordlist(explicit: str | None) -> str | None:
    if explicit:
        return explicit if Path(explicit).exists() else None
    for candidate in DEFAULT_WORDLISTS:
        if Path(candidate).exists():
            return candidate
    return None


def require_binary(name: str) -> None:
    if shutil.which(name):
        return
    raise RuntimeError(
        f"Required binary '{name}' was not found in PATH. "
        "Run this script from the Kali container after package installation."
    )


def build_summary(
    *,
    target: str,
    port: int,
    nmap_log: Path,
    gobuster_log: Path | None,
    gobuster_rc: int | None,
    summary_path: Path,
) -> None:
    lines = [
        "# Recon Summary",
        "",
        f"- Target: `{target}`",
        f"- Port: `{port}`",
        f"- Nmap log: `{nmap_log}`",
    ]
    if gobuster_log is not None:
        status = "completed" if gobuster_rc == 0 else f"completed with exit code {gobuster_rc}"
        lines.append(f"- Gobuster log: `{gobuster_log}` ({status})")
    else:
        lines.append("- Gobuster log: skipped")
    lines.extend(
        [
            "",
            "## Recommended next steps",
            "",
            "- Review the Nmap service fingerprint and confirm exposed HTTP behavior.",
            "- Inspect Gobuster hits for hidden routes, backup files, admin panels, and API paths.",
            "- Map findings back to OWASP Top 10 risks before any manual validation.",
        ]
    )
    summary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run safe lab recon against the OWASP Juice Shop container."
    )
    parser.add_argument("--target", default=DEFAULT_TARGET_HOST, help="Target hostname or IP.")
    parser.add_argument("--port", type=int, default=DEFAULT_TARGET_PORT, help="Target TCP port.")
    parser.add_argument(
        "--wordlist",
        default=None,
        help="Optional Gobuster wordlist path inside the container.",
    )
    parser.add_argument(
        "--scheme",
        default="http",
        choices=("http", "https"),
        help="URL scheme for content enumeration.",
    )
    args = parser.parse_args()

    logs_dir, reports_dir = ensure_workspace_dirs()
    stamp = timestamp()

    try:
        require_binary("nmap")
        require_binary("gobuster")
    except RuntimeError as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 2

    target_url = f"{args.scheme}://{args.target}:{args.port}"
    nmap_log = logs_dir / f"nmap_{args.target}_{args.port}_{stamp}.log"
    gobuster_log = logs_dir / f"gobuster_{args.target}_{args.port}_{stamp}.log"
    summary_path = reports_dir / f"recon_summary_{args.target}_{args.port}_{stamp}.md"

    print(f"[+] Workspace: {workspace_root()}")
    print(f"[+] Target URL: {target_url}")
    print(f"[+] Writing Nmap log to: {nmap_log}")

    nmap_cmd = [
        "nmap",
        "-Pn",
        "-sV",
        "-T4",
        "-p",
        str(args.port),
        args.target,
    ]
    nmap_rc = run_command(nmap_cmd, nmap_log)
    print(f"[+] Nmap completed with exit code {nmap_rc}")

    chosen_wordlist = find_gobuster_wordlist(args.wordlist)
    gobuster_rc: int | None = None
    if chosen_wordlist:
        print(f"[+] Writing Gobuster log to: {gobuster_log}")
        gobuster_cmd = [
            "gobuster",
            "dir",
            "-u",
            target_url,
            "-w",
            chosen_wordlist,
            "-k",
            "-q",
            "-t",
            "20",
        ]
        gobuster_rc = run_command(gobuster_cmd, gobuster_log)
        print(f"[+] Gobuster completed with exit code {gobuster_rc}")
    else:
        gobuster_log = None
        print("[!] No Gobuster wordlist found; skipping directory enumeration.")

    build_summary(
        target=args.target,
        port=args.port,
        nmap_log=nmap_log,
        gobuster_log=gobuster_log,
        gobuster_rc=gobuster_rc,
        summary_path=summary_path,
    )
    print(f"[+] Summary written to: {summary_path}")

    # Treat Nmap failure as the overall failure signal.
    return 0 if nmap_rc == 0 else nmap_rc


if __name__ == "__main__":
    raise SystemExit(main())
