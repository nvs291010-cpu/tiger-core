"""Headless voice loop — kept out of main.py for faster GUI startup."""

from __future__ import annotations

import os
import sys

from audio_handler import AudioHandler, play_audio_response
from auth_lock import lock as lock_system
from brain import Brain, BrainError
from config import jarvis_env_config, tts_settings
from security_voice import intercept_locked_transcript
from tools import set_tool_callbacks

import memory


def process_jarvis_reply(reply: str) -> tuple[str, list[dict]]:
    from media_parser import parse_jarvis_visuals

    return parse_jarvis_visuals(reply)


def persist_voice_interaction(
    user_text: str,
    reply: str,
    *,
    language_used: str | None = None,
) -> None:
    memory.save_interaction(user_text, reply, language_used=language_used)


def _cli_reply_streaming(
    brain: Brain,
    user_text: str,
    api_key: str,
    speak: bool,
    *,
    language_used: str | None = None,
) -> None:
    print("\nJARVIS: ", end="", flush=True)
    parts: list[str] = []
    try:
        for chunk in brain.think_with_tools_stream(user_text):
            parts.append(chunk)
            print(chunk, end="", flush=True)
    except BrainError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return
    print("\n", flush=True)
    reply = "".join(parts)
    display_text, visual_items = process_jarvis_reply(reply)
    persist_voice_interaction(user_text, reply, language_used=language_used)
    if visual_items:
        print(f"[HUD] {len(visual_items)} visual payload(s) for canvas.", flush=True)
    if speak and (display_text or reply):
        tts = tts_settings()
        play_audio_response(
            display_text or reply,
            api_key=api_key,
            tts_engine=str(tts["tts_engine"]),
            tts_lang=tts["tts_lang"],
            gemini_tts_model=str(tts["gemini_tts_model"]),
            gemini_voice=str(tts["gemini_voice"]),
        )


def run_cli() -> None:
    cfg = jarvis_env_config()
    api_key = cfg["api_key"]

    set_tool_callbacks(
        on_log=lambda msg: print(msg, flush=True),
        on_execute_start=lambda action: print(f"[EXECUTING] {action}", flush=True),
        on_tool_call=lambda name, args: print(f"[TOOL] {name}", flush=True),
    )

    if cfg["warmup"]:
        greeting = cfg["warmup_greeting"]
        print(f"JARVIS: {greeting}\n")
        if cfg["speak"]:
            tts = tts_settings()
            play_audio_response(
                greeting,
                api_key=api_key,
                tts_engine=str(tts["tts_engine"]),
                tts_lang=tts["tts_lang"],
                gemini_tts_model=str(tts["gemini_tts_model"]),
                gemini_voice=str(tts["gemini_voice"]),
            )

    audio = AudioHandler(
        api_key=api_key,
        stt_model=cfg["stt_model"],
        input_device=cfg["input_device"],
    )
    brain = Brain(api_key=api_key, model=cfg["gemini_model"])

    input_mode = os.getenv("JARVIS_INPUT_MODE", "timed").strip().lower()
    record_seconds = cfg["record_seconds"]
    speech_language = cfg["speech_language"]
    ptt_key = os.getenv("JARVIS_PTT_KEY", "space")
    speak = cfg["speak"]

    lock_system()
    print("JARVIS CLI — SYSTEM LOCKED. Say your 6-digit password to unlock.")
    print("JARVIS CLI — add --cli to skip GUI; Ctrl+C to quit")

    try:
        while True:
            if input_mode == "push_to_talk":
                transcript = audio.listen_push_to_talk(
                    key_name=ptt_key,
                    language=speech_language,
                )
            else:
                if sys.stdin.isatty():
                    try:
                        input("\nPress Enter to speak to Jarvis...")
                    except EOFError:
                        print("\n[Recording — speak now]", flush=True)
                transcript = audio.listen_and_transcribe(
                    duration_seconds=record_seconds,
                    language=speech_language,
                )

            if not transcript:
                print("[No speech detected]")
                continue

            print(f"You: {transcript}")

            if not intercept_locked_transcript(
                transcript,
                api_key=api_key,
                speak=speak,
                on_denied=lambda t: print("[Access Denied]", flush=True),
            ):
                continue

            if brain.should_exit(transcript):
                _cli_reply_streaming(
                    brain,
                    transcript,
                    api_key,
                    speak,
                    language_used=speech_language,
                )
                break
            _cli_reply_streaming(
                brain,
                transcript,
                api_key,
                speak,
                language_used=speech_language,
            )
    except KeyboardInterrupt:
        print("\nInterrupted.")
