"""Shared configuration helpers for CLI and GUI."""

from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

DEFAULT_MODEL = "gemini-flash-latest"

WARMUP_GREETING = (
    "Hello, sir. All systems are online and ready for your command."
)


def load_config() -> None:
    load_dotenv()


def load_gemini_api_key(*, required: bool = True) -> str:
    load_dotenv()
    key = os.getenv("GEMINI_API_KEY", "").strip().strip('"').strip("'")
    if not key:
        if required:
            print(
                "Error: GEMINI_API_KEY is not set.\n"
                "Get a key at https://aistudio.google.com/apikey and add it to .env",
                file=sys.stderr,
            )
            sys.exit(1)
        return ""
    return key


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def tts_settings() -> dict[str, str | None]:
    return {
        "tts_engine": os.getenv("JARVIS_TTS_ENGINE", "auto"),
        "tts_lang": os.getenv("JARVIS_TTS_LANG") or None,
        "gemini_tts_model": os.getenv(
            "GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts"
        ),
        "gemini_voice": os.getenv("GEMINI_TTS_VOICE", "Kore"),
    }


def parse_input_device(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    return int(raw.strip())


def jarvis_env_config(*, require_api_key: bool = True) -> dict:
    load_config()
    gemini_model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL)
    return {
        "api_key": load_gemini_api_key(required=require_api_key),
        "gemini_model": gemini_model,
        "stt_model": os.getenv("GEMINI_STT_MODEL", gemini_model),
        "record_seconds": float(os.getenv("JARVIS_RECORD_SECONDS", "5")),
        "speech_language": os.getenv("JARVIS_SPEECH_LANGUAGE") or None,
        "speak": env_bool("JARVIS_SPEAK", True),
        "input_device": parse_input_device(os.getenv("JARVIS_INPUT_DEVICE")),
        "warmup": env_bool("JARVIS_WARMUP", True),
        "warmup_greeting": os.getenv("JARVIS_WARMUP_GREETING") or WARMUP_GREETING,
    }
