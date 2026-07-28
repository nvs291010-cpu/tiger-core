"""Voice passphrase intercept helpers for CLI and GUI."""

from __future__ import annotations

from typing import Callable

import auth_lock
import telemetry
from audio_handler import play_audio_response
from config import tts_settings


def play_unlock_confirmation(*, api_key: str, speak: bool) -> None:
    if speak:
        tts = tts_settings()
        play_audio_response(
            "Authorization confirmed. All systems online.",
            api_key=api_key,
            tts_engine=str(tts["tts_engine"]),
            tts_lang=tts["tts_lang"],
            gemini_tts_model=str(tts["gemini_tts_model"]),
            gemini_voice=str(tts["gemini_voice"]),
        )
    else:
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_OK)
        except Exception:
            pass


def play_access_denied(*, api_key: str, speak: bool) -> None:
    if speak:
        tts = tts_settings()
        play_audio_response(
            "Access Denied.",
            api_key=api_key,
            tts_engine=str(tts["tts_engine"]),
            tts_lang=tts["tts_lang"],
            gemini_tts_model=str(tts["gemini_tts_model"]),
            gemini_voice=str(tts["gemini_voice"]),
        )
    else:
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONHAND)
        except Exception:
            pass


def intercept_locked_transcript(
    transcript: str,
    *,
    api_key: str,
    speak: bool,
    on_unlock: Callable[[], None] | None = None,
    on_denied: Callable[[str], None] | None = None,
) -> bool:
    """
    If the system is locked, validate the spoken passphrase.

    Returns True when normal Jarvis processing should continue.
    Returns False when locked (denied or just unlocked — do not run brain on passphrase).
    """
    if not auth_lock.is_locked():
        return True

    text = (transcript or "").strip()
    if auth_lock.verify_spoken_passphrase(text):
        auth_lock.unlock()
        telemetry.log_activity("6-digit password accepted — system unlocked.")
        play_unlock_confirmation(api_key=api_key, speak=speak)
        if on_unlock:
            on_unlock()
        return False

    telemetry.log_activity(f"Failed unlock attempt: {text[:80]!r}")
    if on_denied:
        on_denied(text)
    play_access_denied(api_key=api_key, speak=speak)
    return False
