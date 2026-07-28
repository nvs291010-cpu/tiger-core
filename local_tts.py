"""Offline text-to-speech via pyttsx3 (Windows SAPI / cross-platform)."""

from __future__ import annotations

import pyttsx3


class LocalSpeech:
    """Speaks text locally without calling the OpenAI API."""

    def __init__(self, rate: int = 175, volume: float = 1.0) -> None:
        self.engine = pyttsx3.init()
        self.engine.setProperty("rate", rate)
        self.engine.setProperty("volume", max(0.0, min(volume, 1.0)))

    def speak(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self.engine.say(text)
        self.engine.runAndWait()
