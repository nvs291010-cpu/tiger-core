"""Text-to-speech via OpenAI and playback through sounddevice."""

from __future__ import annotations

import io
from typing import Optional

import numpy as np
import sounddevice as sd
from scipy.io import wavfile
from openai import OpenAI


class SpeechOutput:
    """Synthesizes speech with OpenAI TTS and plays it on the default output device."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "tts-1",
        voice: str = "onyx",
    ) -> None:
        self.model = model
        self.voice = voice
        self.client = OpenAI(api_key=api_key)

    def speak(self, text: str) -> None:
        text = text.strip()
        if not text:
            return

        response = self.client.audio.speech.create(
            model=self.model,
            voice=self.voice,
            input=text,
            response_format="wav",
        )

        buffer = io.BytesIO(response.content)
        sample_rate, data = wavfile.read(buffer)

        if data.ndim > 1:
            data = data.mean(axis=1)

        if data.dtype == np.int16:
            audio = data.astype(np.float32) / 32767.0
        elif data.dtype == np.int32:
            audio = data.astype(np.float32) / 2147483647.0
        else:
            audio = data.astype(np.float32)

        sd.play(audio, sample_rate)
        sd.wait()
