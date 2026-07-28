"""Save Gemini API key to .env and verify the connection."""

from __future__ import annotations

import os
import re
import sys
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"


def update_env_key(api_key: str) -> None:
    api_key = api_key.strip()
    if not api_key:
        raise ValueError("API key cannot be empty.")

    if ENV_PATH.exists():
        text = ENV_PATH.read_text(encoding="utf-8")
    else:
        text = (ROOT / ".env.example").read_text(encoding="utf-8")

    if re.search(r"^GEMINI_API_KEY=.*$", text, flags=re.MULTILINE):
        text = re.sub(
            r"^GEMINI_API_KEY=.*$",
            f"GEMINI_API_KEY={api_key}",
            text,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        text = f"GEMINI_API_KEY={api_key}\n{text}"

    ENV_PATH.write_text(text, encoding="utf-8")


def verify_key(api_key: str) -> None:
    from google import genai

    load_dotenv(ENV_PATH)
    model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents="Reply with exactly: ok",
    )
    print(f"Gemini connected ({model}). Response: {(response.text or '').strip()}")


def main() -> None:
    print("Get a free key: https://aistudio.google.com/apikey")
    key = getpass("Paste GEMINI_API_KEY (hidden): ").strip()
    if not key:
        print("No key entered.", file=sys.stderr)
        sys.exit(1)

    update_env_key(key)
    print(f"Saved to {ENV_PATH}")
    verify_key(key)
    print("\nRun Jarvis: python main.py")


if __name__ == "__main__":
    main()
