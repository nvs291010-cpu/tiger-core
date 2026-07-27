"""Voice-controlled Jarvis agent — entry point."""

from __future__ import annotations

import os
import sys
from typing import Optional

from dotenv import load_dotenv

from audio_handler import AudioHandler
from brain import Brain
from tts_handler import SpeechOutput


def load_api_key() -> str:
    load_dotenv()
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        print(
            "Error: OPENAI_API_KEY is not set.\n"
            "Create a .env file with OPENAI_API_KEY=your-key or export the variable.",
            file=sys.stderr,
        )
        sys.exit(1)
    return key


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def print_banner(input_mode: str, ptt_key: str, speak: bool) -> None:
    print("=" * 56)
    print("  JARVIS — Voice Assistant")
    if input_mode == "push_to_talk":
        print(f"  Input: hold [{ptt_key.upper()}] to talk, release to send.")
    else:
        print("  Input: press Enter, then speak for a fixed duration.")
    if speak:
        print("  Replies: streamed to terminal and spoken aloud.")
    else:
        print("  Replies: streamed to terminal only (TTS off).")
    print("  Say 'goodbye' or 'exit' to end. Ctrl+C to quit.")
    print("=" * 56)


def jarvis_reply(
    brain: Brain,
    user_text: str,
    tts: Optional[SpeechOutput],
    *,
    speak: bool,
) -> str:
    print("\nJARVIS: ", end="", flush=True)
    parts: list[str] = []
    for token in brain.think_stream(user_text):
        print(token, end="", flush=True)
        parts.append(token)
    print(flush=True)
    reply = "".join(parts).strip()
    if speak and tts and reply:
        tts.speak(reply)
    return reply


def capture_transcript(
    audio: AudioHandler,
    *,
    input_mode: str,
    record_seconds: float,
    whisper_language: Optional[str],
    ptt_key: str,
) -> str:
    if input_mode == "push_to_talk":
        return audio.listen_push_to_talk(key_name=ptt_key, language=whisper_language)
    input("\nPress Enter to speak to Jarvis...")
    return audio.listen_and_transcribe(
        duration_seconds=record_seconds,
        language=whisper_language,
    )


def main() -> None:
    api_key = load_api_key()

    input_mode = os.getenv("JARVIS_INPUT_MODE", "push_to_talk").strip().lower()
    if input_mode not in ("push_to_talk", "timed"):
        print("JARVIS_INPUT_MODE must be 'push_to_talk' or 'timed'.", file=sys.stderr)
        sys.exit(1)

    record_seconds = float(os.getenv("JARVIS_RECORD_SECONDS", "5"))
    whisper_language = os.getenv("JARVIS_WHISPER_LANGUAGE") or None
    ptt_key = os.getenv("JARVIS_PTT_KEY", "space")
    speak = env_bool("JARVIS_SPEAK", True)
    tts_voice = os.getenv("JARVIS_TTS_VOICE", "onyx")
    tts_model = os.getenv("JARVIS_TTS_MODEL", "tts-1")

    audio = AudioHandler(api_key=api_key)
    brain = Brain(api_key=api_key)
    tts = SpeechOutput(api_key=api_key, model=tts_model, voice=tts_voice) if speak else None

    print_banner(input_mode, ptt_key, speak)
    jarvis_reply(
        brain,
        "The user just started the session. Greet them briefly as Jarvis.",
        tts,
        speak=speak,
    )
    brain.reset_conversation()

    try:
        while True:
            transcript = capture_transcript(
                audio,
                input_mode=input_mode,
                record_seconds=record_seconds,
                whisper_language=whisper_language,
                ptt_key=ptt_key,
            )

            if not transcript:
                print("[No speech detected]")
                continue

            print(f"You: {transcript}")

            if brain.should_exit(transcript):
                jarvis_reply(brain, transcript, tts, speak=speak)
                print("\nSession ended.")
                break

            jarvis_reply(brain, transcript, tts, speak=speak)

    except KeyboardInterrupt:
        print("\n\nInterrupted. Goodbye.")


if __name__ == "__main__":
    main()
