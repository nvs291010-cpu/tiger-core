"""Microphone capture and OpenAI Whisper transcription."""

from __future__ import annotations

import io
import tempfile
import threading
from pathlib import Path
from typing import Optional, Union

import numpy as np
import sounddevice as sd
from pynput import keyboard
from scipy.io import wavfile
from openai import OpenAI


DEFAULT_SAMPLE_RATE = 16_000
DEFAULT_CHANNELS = 1
DEFAULT_MAX_PTT_SECONDS = 60.0
DEFAULT_MIN_PTT_SECONDS = 0.25


def _resolve_ptt_key(name: str) -> keyboard.Key | keyboard.KeyCode:
    normalized = name.strip().lower()
    if normalized == "space":
        return keyboard.Key.space
    if len(normalized) == 1:
        return keyboard.KeyCode.from_char(normalized)
    alias = getattr(keyboard.Key, normalized, None)
    if alias is not None:
        return alias
    raise ValueError(f"Unsupported push-to-talk key: {name!r}")


def _key_matches(key: Union[keyboard.Key, keyboard.KeyCode], target: keyboard.Key | keyboard.KeyCode) -> bool:
    return key == target


class AudioHandler:
    """Records audio from the default input device and transcribes with Whisper."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        whisper_model: str = "whisper-1",
    ) -> None:
        self.sample_rate = sample_rate
        self.whisper_model = whisper_model
        self.client = OpenAI(api_key=api_key)

    def list_input_devices(self) -> None:
        print(sd.query_devices())

    def record(self, duration_seconds: float = 5.0) -> np.ndarray:
        """Record mono float32 audio for the given duration."""
        if duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")

        frames = int(duration_seconds * self.sample_rate)
        print(f"\n[Listening for {duration_seconds:.1f}s — speak now]")
        recording = sd.rec(
            frames,
            samplerate=self.sample_rate,
            channels=DEFAULT_CHANNELS,
            dtype="float32",
        )
        sd.wait()
        return recording.flatten()

    def _float32_to_int16(self, audio: np.ndarray) -> np.ndarray:
        audio = np.clip(audio, -1.0, 1.0)
        return (audio * 32767).astype(np.int16)

    def _audio_to_wav_bytes(self, audio: np.ndarray) -> bytes:
        buffer = io.BytesIO()
        int16 = self._float32_to_int16(audio)
        wavfile.write(buffer, self.sample_rate, int16)
        buffer.seek(0)
        return buffer.read()

    def transcribe(self, audio: np.ndarray, language: Optional[str] = None) -> str:
        """Transcribe a numpy audio buffer using the OpenAI Whisper API."""
        if audio.size == 0:
            return ""

        wav_bytes = self._audio_to_wav_bytes(audio)

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(wav_bytes)
            tmp_path = Path(tmp.name)

        try:
            with tmp_path.open("rb") as audio_file:
                kwargs = {"model": self.whisper_model, "file": audio_file}
                if language:
                    kwargs["language"] = language
                result = self.client.audio.transcriptions.create(**kwargs)
            return (result.text or "").strip()
        finally:
            tmp_path.unlink(missing_ok=True)

    def listen_and_transcribe(
        self,
        duration_seconds: float = 5.0,
        language: Optional[str] = None,
    ) -> str:
        """Record from the microphone and return transcribed text."""
        audio = self.record(duration_seconds)
        return self.transcribe(audio, language=language)

    def record_push_to_talk(
        self,
        key_name: str = "space",
        max_seconds: float = DEFAULT_MAX_PTT_SECONDS,
        min_seconds: float = DEFAULT_MIN_PTT_SECONDS,
    ) -> np.ndarray:
        """Record while a key is held; stop when it is released."""
        trigger = _resolve_ptt_key(key_name)
        chunks: list[np.ndarray] = []
        state = {"recording": False, "started": False}
        done = threading.Event()

        def callback(indata, _frames, _time, status) -> None:
            if status:
                print(status, flush=True)
            if state["recording"]:
                chunks.append(indata.copy())

        print(f"\nHold [{key_name.upper()}] to speak, release when finished.", flush=True)

        stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=DEFAULT_CHANNELS,
            dtype="float32",
            callback=callback,
        )

        def on_press(key: keyboard.Key | keyboard.KeyCode) -> None:
            if _key_matches(key, trigger) and not state["started"]:
                state["started"] = True
                state["recording"] = True
                print("[Recording…]", flush=True)

        def on_release(key: keyboard.Key | keyboard.KeyCode) -> None:
            if _key_matches(key, trigger) and state["started"]:
                state["recording"] = False
                done.set()

        stream.start()
        try:
            with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
                if not done.wait(timeout=max_seconds):
                    print("[Max recording length reached]", flush=True)
                listener.stop()
        finally:
            stream.stop()
            stream.close()

        if not chunks:
            return np.array([], dtype=np.float32)

        audio = np.concatenate(chunks, axis=0).flatten()
        if audio.size < int(min_seconds * self.sample_rate):
            return np.array([], dtype=np.float32)
        return audio

    def listen_push_to_talk(
        self,
        key_name: str = "space",
        language: Optional[str] = None,
        max_seconds: float = DEFAULT_MAX_PTT_SECONDS,
        min_seconds: float = DEFAULT_MIN_PTT_SECONDS,
    ) -> str:
        """Push-to-talk capture followed by Whisper transcription."""
        audio = self.record_push_to_talk(
            key_name=key_name,
            max_seconds=max_seconds,
            min_seconds=min_seconds,
        )
        return self.transcribe(audio, language=language)
