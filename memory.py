"""Local SQLite persistence for Jarvis conversations and user profile."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DB_PATH = Path(__file__).resolve().parent / "jarvis_memory.db"
_lock = threading.Lock()

DEFAULT_MASTER_PASSPHRASE = "Jarvis, authorize access"  # legacy CLI messages only
_JARVIS_PIN_KEY = "jarvis_pin"
_PIN_PBKDF2_ITERATIONS = 120_000
_PROFILE_SECRET_KEYS = frozenset({_JARVIS_PIN_KEY})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create tables if they do not exist."""
    with _lock:
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    user_input TEXT NOT NULL,
                    jarvis_response TEXT NOT NULL,
                    language_used TEXT
                );

                CREATE TABLE IF NOT EXISTS user_profile (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS authorized_ips (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label TEXT NOT NULL,
                    ip_address TEXT,
                    mac_address TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_authorized_ips_ip
                    ON authorized_ips(ip_address)
                    WHERE ip_address IS NOT NULL AND ip_address != '';

                CREATE TABLE IF NOT EXISTS intrusion_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    source_ip TEXT NOT NULL,
                    mac_address TEXT,
                    detail TEXT
                );

                CREATE TABLE IF NOT EXISTS offline_knowledge_base (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    query TEXT NOT NULL,
                    solution TEXT NOT NULL,
                    source TEXT,
                    synced INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS target_profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_ip TEXT NOT NULL,
                    reference_identifier TEXT,
                    last_connected_timestamp TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_target_profiles_last_connected
                    ON target_profiles(last_connected_timestamp DESC);
                """
            )
            conn.commit()
            _ensure_offline_sync_column(conn)
            _ensure_target_profiles_table(conn)
            _purge_legacy_auth_profile_keys(conn)
        finally:
            conn.close()


def _purge_legacy_auth_profile_keys(conn: sqlite3.Connection) -> None:
    """Drop obsolete login credentials (voice, passphrase, security row)."""
    if _get_jarvis_pin_hash(conn) is None:
        row = conn.execute(
            "SELECT backup_pin_hash FROM user_profile WHERE key = '__jarvis_security__'"
        ).fetchone()
        if row and row[0]:
            conn.execute(
                """
                INSERT INTO user_profile (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO NOTHING
                """,
                (_JARVIS_PIN_KEY, row[0], _utc_now_iso()),
            )
    legacy_keys = (
        "master_passphrase",
        "__jarvis_security__",
        "jarvis_user_registered",
    )
    conn.executemany(
        "DELETE FROM user_profile WHERE key = ?",
        [(k,) for k in legacy_keys],
    )
    conn.commit()


def _ensure_target_profiles_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS target_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_ip TEXT NOT NULL,
            reference_identifier TEXT,
            last_connected_timestamp TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_target_profiles_last_connected
            ON target_profiles(last_connected_timestamp DESC)
        """
    )
    conn.commit()


def upsert_target_profile(
    node_ip: str,
    reference_identifier: str = "",
    *,
    auth_port: int | None = None,
) -> None:
    """Persist or refresh the most recently used remote target configuration."""
    ip = (node_ip or "").strip()
    if not ip:
        return
    ensure_db_ready()
    ref = (reference_identifier or "").strip()
    ts = _utc_now_iso()
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT id FROM target_profiles WHERE node_ip = ?",
                (ip,),
            ).fetchone()
            if row:
                conn.execute(
                    """
                    UPDATE target_profiles
                    SET reference_identifier = ?, last_connected_timestamp = ?
                    WHERE id = ?
                    """,
                    (ref, ts, row["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO target_profiles
                        (node_ip, reference_identifier, last_connected_timestamp)
                    VALUES (?, ?, ?)
                    """,
                    (ip, ref, ts),
                )
            if auth_port is not None:
                conn.execute(
                    """
                    INSERT INTO user_profile (key, value, updated_at)
                    VALUES ('target_profile_auth_port', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (str(int(auth_port)), ts),
                )
            conn.commit()
        finally:
            conn.close()


def get_latest_target_profile() -> dict[str, str] | None:
    """Return the most recently connected target profile, if any."""
    ensure_db_ready()
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                """
                SELECT node_ip, reference_identifier, last_connected_timestamp
                FROM target_profiles
                ORDER BY last_connected_timestamp DESC
                LIMIT 1
                """
            ).fetchone()
            port_row = conn.execute(
                "SELECT value FROM user_profile WHERE key = 'target_profile_auth_port'"
            ).fetchone()
        finally:
            conn.close()
    if not row:
        return None
    out = {
        "node_ip": row["node_ip"] or "",
        "reference_identifier": row["reference_identifier"] or "",
        "last_connected_timestamp": row["last_connected_timestamp"] or "",
    }
    if port_row and port_row["value"]:
        out["auth_port"] = str(port_row["value"])
    return out


def _ensure_offline_sync_column(conn: sqlite3.Connection) -> None:
    cols = {
        row[1] for row in conn.execute("PRAGMA table_info(offline_knowledge_base)")
    }
    if "synced" not in cols:
        conn.execute(
            "ALTER TABLE offline_knowledge_base ADD COLUMN synced INTEGER NOT NULL DEFAULT 0"
        )
        conn.commit()


def _hash_pin(pin: str, *, salt: bytes | None = None) -> str:
    digits = "".join(ch for ch in (pin or "") if ch.isdigit())
    if len(digits) != 6:
        raise ValueError("Password must be exactly 6 digits.")
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        digits.encode("utf-8"),
        salt,
        _PIN_PBKDF2_ITERATIONS,
    )
    return f"{salt.hex()}${digest.hex()}"


def _verify_pin_hash(pin: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    digits = "".join(ch for ch in (pin or "") if ch.isdigit())
    if len(digits) != 6:
        return False
    got = hashlib.pbkdf2_hmac(
        "sha256",
        digits.encode("utf-8"),
        salt,
        _PIN_PBKDF2_ITERATIONS,
    )
    return secrets.compare_digest(got, expected)


def _get_jarvis_pin_hash(conn: sqlite3.Connection | None = None) -> str | None:
    if conn is not None:
        row = conn.execute(
            "SELECT value FROM user_profile WHERE key = ?",
            (_JARVIS_PIN_KEY,),
        ).fetchone()
        return (row["value"] if row else None) or None
    with _lock:
        c = _connect()
        try:
            return _get_jarvis_pin_hash(c)
        finally:
            c.close()


def ensure_security_defaults() -> None:
    """Legacy hook — DB init handles auth schema cleanup."""
    init_db()


def set_jarvis_pin(pin: str) -> None:
    """Store a PBKDF2 hash of the 6-digit Jarvis password."""
    pin_hash = _hash_pin(pin)
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO user_profile (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (_JARVIS_PIN_KEY, pin_hash, _utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()


def verify_jarvis_pin(pin: str) -> bool:
    stored = _get_jarvis_pin_hash()
    return _verify_pin_hash(pin, stored)


def has_registered_user() -> bool:
    """True when ``jarvis_pin`` holds a saved 6-digit password hash."""
    ensure_db_ready()
    stored = _get_jarvis_pin_hash()
    if not stored or "$" not in stored:
        return False
    return True


def reset_user_registration(*, remove_voice_file: bool = True) -> None:
    """Clear ``jarvis_pin`` so the next launch opens setup."""
    del remove_voice_file  # voice login removed
    ensure_db_ready()
    with _lock:
        conn = _connect()
        try:
            _purge_legacy_auth_profile_keys(conn)
            conn.execute(
                "DELETE FROM user_profile WHERE key = ?",
                (_JARVIS_PIN_KEY,),
            )
            conn.commit()
        finally:
            conn.close()
    legacy_voice = _DB_PATH.parent / "user_voice_print.wav"
    try:
        legacy_voice.unlink(missing_ok=True)
    except OSError:
        pass


def get_user_display_name() -> str | None:
    """Registered name from profile facts (for greetings)."""
    facts = get_user_facts()
    for key in ("name", "user_name", "preferred_name", "full_name"):
        value = (facts.get(key) or "").strip()
        if value:
            return value
    return None


def _detect_language(text: str) -> str | None:
    try:
        from langdetect import detect

        return detect(text)
    except Exception:
        return None


_CHAT_SESSION_TURNS_KEY = "gemini_chat_session_turns"


def get_chat_session_turn_count() -> int:
    """How many turns are in the current in-app Gemini chat session (persisted)."""
    ensure_db_ready()
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT value FROM user_profile WHERE key = ?",
                (_CHAT_SESSION_TURNS_KEY,),
            ).fetchone()
        finally:
            conn.close()
    if not row or not row["value"]:
        return 0
    try:
        return max(0, int(str(row["value"]).strip()))
    except ValueError:
        return 0


def set_chat_session_turn_count(count: int) -> None:
    """Persist turn count for dashboard session continuity hints."""
    ensure_db_ready()
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO user_profile (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (_CHAT_SESSION_TURNS_KEY, str(max(0, count)), _utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()


def reset_chat_session_turn_count() -> None:
    set_chat_session_turn_count(0)


def increment_chat_session_turn_count() -> int:
    n = get_chat_session_turn_count() + 1
    set_chat_session_turn_count(n)
    return n


def load_recent_session_messages(max_turns: int = 10) -> list[dict[str, str]]:
    """Rebuild in-memory chat turns from SQLite for Gemini session continuity."""
    ensure_db_ready()
    limit = max(1, int(max_turns))
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT user_input, jarvis_response
                FROM conversations
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    rows = list(reversed(rows))
    messages: list[dict[str, str]] = []
    for row in rows:
        user = (row["user_input"] or "").strip()
        reply = (row["jarvis_response"] or "").strip()
        if user:
            messages.append({"role": "user", "content": user})
        if reply:
            messages.append({"role": "assistant", "content": reply})
    return messages


def save_interaction(
    user: str,
    response: str,
    *,
    language_used: str | None = None,
) -> None:
    """Persist one completed user/Jarvis exchange."""
    user = (user or "").strip()
    response = (response or "").strip()
    if not user and not response:
        return
    ensure_db_ready()
    lang = language_used or _detect_language(user) or "unknown"
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO conversations (timestamp, user_input, jarvis_response, language_used)
                VALUES (?, ?, ?, ?)
                """,
                (_utc_now_iso(), user, response, lang),
            )
            conn.commit()
        finally:
            conn.close()


def get_recent_context(limit: int = 5) -> str:
    """Return the last N stored exchanges as text for LLM context."""
    if limit <= 0:
        return ""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT timestamp, user_input, jarvis_response, language_used
                FROM conversations
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()

    if not rows:
        return ""

    lines: list[str] = []
    for row in reversed(rows):
        lang = row["language_used"] or "unknown"
        ts = row["timestamp"]
        lines.append(
            f"[{ts}] User ({lang}): {row['user_input']}\nJarvis: {row['jarvis_response']}"
        )
    return "\n\n".join(lines)


def update_user_fact(key: str, value: str) -> None:
    """Store or replace a user profile fact (name, preferences, etc.)."""
    key = (key or "").strip()
    value = (value or "").strip()
    if not key:
        return
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO user_profile (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, _utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()


def get_user_facts() -> dict[str, str]:
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT key, value FROM user_profile ORDER BY key"
            ).fetchall()
        finally:
            conn.close()
    return {
        row["key"]: row["value"]
        for row in rows
        if row["key"] not in _PROFILE_SECRET_KEYS
        and not str(row["key"]).startswith("__jarvis_")
    }


def format_profile_for_prompt() -> str:
    facts = get_user_facts()
    if not facts:
        return ""
    lines = [
        f"- {key}: {value}"
        for key, value in facts.items()
        if key not in _PROFILE_SECRET_KEYS
    ]
    if not lines:
        return ""
    return "Known user facts:\n" + "\n".join(lines)


def _normalize_mac(mac: str | None) -> str:
    if not mac:
        return ""
    cleaned = mac.strip().lower().replace("-", ":")
    parts = cleaned.split(":")
    if len(parts) == 6 and all(len(p) <= 2 for p in parts):
        return ":".join(p.zfill(2) for p in parts)
    return cleaned


def add_authorized_ip(
    label: str,
    *,
    ip_address: str | None = None,
    mac_address: str | None = None,
) -> None:
    """Register a trusted device by LAN IP and/or MAC address."""
    label = (label or "").strip() or "Device"
    ip = (ip_address or "").strip() or None
    mac = _normalize_mac(mac_address) or None
    if not ip and not mac:
        raise ValueError("Provide at least one of ip_address or mac_address.")
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO authorized_ips (label, ip_address, mac_address, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (label, ip, mac, _utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()


def remove_authorized_ip(*, ip_address: str | None = None, mac_address: str | None = None) -> int:
    ip = (ip_address or "").strip()
    mac = _normalize_mac(mac_address)
    if not ip and not mac:
        return 0
    with _lock:
        conn = _connect()
        try:
            if ip:
                cur = conn.execute(
                    "DELETE FROM authorized_ips WHERE ip_address = ?",
                    (ip,),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM authorized_ips WHERE mac_address = ?",
                    (mac,),
                )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


def list_authorized_ips() -> list[dict[str, Any]]:
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT id, label, ip_address, mac_address, created_at
                FROM authorized_ips
                ORDER BY id
                """
            ).fetchall()
        finally:
            conn.close()
    return [dict(row) for row in rows]


def authorized_ip_whitelist_active() -> bool:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS c FROM authorized_ips").fetchone()
        finally:
            conn.close()
    return bool(row and int(row["c"]) > 0)


def resolve_mac_for_ip(ip: str) -> str | None:
    """Best-effort MAC lookup via local ARP table (same subnet)."""
    ip = (ip or "").strip()
    if not ip:
        return None
    import platform
    import re
    import subprocess

    try:
        if platform.system() == "Windows":
            proc = subprocess.run(
                ["arp", "-a", ip],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            text = proc.stdout or ""
        else:
            proc = subprocess.run(
                ["arp", "-n", ip],
                capture_output=True,
                text=True,
                timeout=5,
            )
            text = (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return None

    match = re.search(
        r"([0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2}",
        text,
    )
    if not match:
        return None
    return _normalize_mac(match.group(0))


def is_ip_authorized(ip: str, mac_hint: str | None = None) -> bool:
    """If the whitelist has entries, only listed IPs/MACs may connect."""
    if not authorized_ip_whitelist_active():
        return True
    ip = (ip or "").strip()
    mac = _normalize_mac(mac_hint) or _normalize_mac(resolve_mac_for_ip(ip))
    with _lock:
        conn = _connect()
        try:
            if ip:
                row = conn.execute(
                    "SELECT 1 FROM authorized_ips WHERE ip_address = ? LIMIT 1",
                    (ip,),
                ).fetchone()
                if row:
                    return True
            if mac:
                row = conn.execute(
                    "SELECT 1 FROM authorized_ips WHERE mac_address = ? LIMIT 1",
                    (mac,),
                ).fetchone()
                if row:
                    return True
        finally:
            conn.close()
    return False


def log_silent_intrusion(
    source_ip: str,
    *,
    mac_address: str | None = None,
    detail: str | None = None,
) -> None:
    """Persist intrusion attempt without UI notification."""
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO intrusion_alerts (timestamp, source_ip, mac_address, detail)
                VALUES (?, ?, ?, ?)
                """,
                (
                    _utc_now_iso(),
                    (source_ip or "").strip() or "unknown",
                    _normalize_mac(mac_address) or None,
                    (detail or "").strip() or None,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_full_conversation_context(max_rows: int = 250) -> str:
    """Return stored conversation history for offline LLM context (oldest first)."""
    if max_rows <= 0:
        return ""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT timestamp, user_input, jarvis_response, language_used
                FROM conversations
                ORDER BY id ASC
                LIMIT ?
                """,
                (max_rows,),
            ).fetchall()
        finally:
            conn.close()
    if not rows:
        return ""
    lines: list[str] = []
    for row in rows:
        lang = row["language_used"] or "unknown"
        lines.append(
            f"[{row['timestamp']}] User ({lang}): {row['user_input']}\n"
            f"Jarvis: {row['jarvis_response']}"
        )
    return "\n\n".join(lines)


def cache_offline_knowledge(
    query: str,
    solution: str,
    *,
    source: str | None = None,
) -> None:
    """Persist a query/solution pair learned while offline."""
    q = (query or "").strip()
    s = (solution or "").strip()
    if not q or not s:
        return
    if len(s) > 50_000:
        s = s[:50_000] + "\n… [truncated]"
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO offline_knowledge_base (timestamp, query, solution, source)
                VALUES (?, ?, ?, ?)
                """,
                (_utc_now_iso(), q, s, (source or "").strip() or None),
            )
            conn.commit()
        finally:
            conn.close()


def count_unsynced_offline_knowledge() -> int:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM offline_knowledge_base WHERE synced = 0"
            ).fetchone()
        finally:
            conn.close()
    return int(row["c"]) if row else 0


def merge_unsynced_offline_knowledge_into_conversations() -> int:
    """Copy unsynced offline rows into conversations for Gemini context; mark synced."""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT id, query, solution, source, timestamp
                FROM offline_knowledge_base
                WHERE synced = 0
                ORDER BY id ASC
                """
            ).fetchall()
            if not rows:
                return 0
            merged = 0
            for row in rows:
                src = row["source"] or "local"
                response = (
                    f"(Offline knowledge sync — {src} @ {row['timestamp']})\n"
                    f"{row['solution']}"
                )
                conn.execute(
                    """
                    INSERT INTO conversations (timestamp, user_input, jarvis_response, language_used)
                    VALUES (?, ?, ?, ?)
                    """,
                    (_utc_now_iso(), row["query"], response, "offline-sync"),
                )
                conn.execute(
                    "UPDATE offline_knowledge_base SET synced = 1 WHERE id = ?",
                    (row["id"],),
                )
                merged += 1
            conn.commit()
            return merged
        finally:
            conn.close()


def format_offline_knowledge_for_prompt(limit: int = 30) -> str:
    if limit <= 0:
        return ""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT query, solution, source, timestamp
                FROM offline_knowledge_base
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    if not rows:
        return ""
    lines = ["Offline knowledge base (learned while disconnected):"]
    for row in reversed(rows):
        src = row["source"] or "local"
        lines.append(f"- Q ({src} @ {row['timestamp']}): {row['query']}")
        lines.append(f"  A: {row['solution'][:400]}")
    return "\n".join(lines)


def build_offline_memory_block() -> str:
    """Profile + full history + offline knowledge for Ollama prompts."""
    parts: list[str] = []
    profile = format_profile_for_prompt()
    if profile:
        parts.append(profile)
    history = get_full_conversation_context()
    if history:
        parts.append(f"Conversation history (SQLite):\n{history}")
    learned = format_offline_knowledge_for_prompt()
    if learned:
        parts.append(learned)
    return "\n\n".join(parts)


def build_memory_prompt_block(*, recent_limit: int = 5) -> str:
    """Combined profile + recent conversation block for the system prompt."""
    parts: list[str] = []
    profile = format_profile_for_prompt()
    if profile:
        parts.append(profile)
    recent = get_recent_context(recent_limit)
    if recent:
        parts.append(f"Recent conversations (last {recent_limit}):\n{recent}")
    if not parts:
        return ""
    return "\n\n".join(parts)


def ensure_db_ready() -> None:
    """Lazy DB init (GUI fast boot)."""
    init_db()
    ensure_security_defaults()
