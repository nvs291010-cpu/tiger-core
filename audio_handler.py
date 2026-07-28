"""Microphone capture and Gemini audio transcription."""

from __future__ import annotations

import io
import mimetypes
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Union

import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types
from pynput import keyboard
from scipy.io import wavfile

import telemetry


DEFAULT_SAMPLE_RATE = 16_000
DEFAULT_CHANNELS = 1
DEFAULT_MAX_PTT_SECONDS = 60.0
DEFAULT_MIN_PTT_SECONDS = 0.25
SILENCE_CHUNK_SECONDS = 0.5
SILENCE_HOLD_SECONDS = 1.5
DEFAULT_SILENCE_RMS = 0.012
DEFAULT_RECORD_MAX_SECONDS = 60.0


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def voice_capture_max_seconds(fallback: float = DEFAULT_RECORD_MAX_SECONDS) -> float:
    """Upper bound for silence-terminated mic capture (see ``main.voice_capture_max_seconds``)."""
    return _env_float("JARVIS_RECORD_MAX_SECONDS", fallback)


class VoiceHologramFeed:
    """Thread-safe mic RMS feed for reactive universe canvas (0.0–1.0)."""

    _lock = threading.Lock()
    _level = 0.0

    @classmethod
    def push(cls, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        with cls._lock:
            cls._level = max(cls._level * 0.35, clamped)

    @classmethod
    def read(cls) -> float:
        with cls._lock:
            return float(cls._level)

    @classmethod
    def decay(cls, factor: float = 0.82) -> None:
        with cls._lock:
            cls._level *= factor

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._level = 0.0


def _rms_to_hologram_level(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(samples))))
    return max(0.0, min(1.0, rms * 14.0))


TRANSCRIBE_PROMPT = (
    "Transcribe the speech in this audio accurately. "
    "Return only the words the user spoke, with no labels or commentary. "
    "The user may speak any language — transcribe in that language."
)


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
    """Records audio and transcribes with Google Gemini multimodal API."""

    def __init__(
        self,
        api_key: str | None = None,
        stt_model: str = "gemini-flash-latest",
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        input_device: int | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.input_device = input_device
        self.stt_model = stt_model
        self._input_channels = self._resolve_input_channels()
        self._client = genai.Client(api_key=api_key) if api_key else genai.Client()

    def list_input_devices(self) -> None:
        print(sd.query_devices())

    def _resolve_input_channels(self) -> int:
        try:
            if self.input_device is not None:
                info = sd.query_devices(self.input_device)
            else:
                info = sd.query_devices(kind="input")
            return max(1, min(2, int(info["max_input_channels"])))
        except Exception:
            return DEFAULT_CHANNELS

    def _to_mono(self, audio: np.ndarray) -> np.ndarray:
        if audio.ndim == 1:
            return audio
        return audio.mean(axis=1)

    def _record_kwargs(self) -> dict:
        kwargs: dict = {
            "samplerate": self.sample_rate,
            "channels": self._input_channels,
            "dtype": "float32",
        }
        if self.input_device is not None:
            kwargs["device"] = self.input_device
        return kwargs

    def mic_peak(self, duration_seconds: float = 1.0) -> float:
        frames = int(duration_seconds * self.sample_rate)
        recording = sd.rec(frames, **self._record_kwargs())
        sd.wait()
        if self._input_channels > 1:
            audio = self._to_mono(recording.copy())
        else:
            audio = recording.flatten()
        return float(np.max(np.abs(audio))) if audio.size else 0.0

    def _prepare_audio(self, audio: np.ndarray) -> np.ndarray:
        if audio.size == 0:
            return audio
        peak = float(np.max(np.abs(audio)))
        if peak < 1e-6:
            return audio
        if peak < 0.08:
            audio = audio * (0.85 / peak)
        return np.clip(audio, -1.0, 1.0)

    def record_with_live_levels(
        self,
        duration_seconds: float = 5.0,
        *,
        on_level: Callable[[float], None] | None = None,
    ) -> np.ndarray:
        if duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")

        target_frames = int(duration_seconds * self.sample_rate)
        chunks: list[np.ndarray] = []
        captured = {"frames": 0}
        done = threading.Event()

        def callback(indata, frame_count, _time, status) -> None:
            if status:
                print(status, flush=True)
            chunk = indata.copy()
            chunks.append(chunk)
            captured["frames"] += int(frame_count)
            mono = self._to_mono(chunk) if chunk.ndim > 1 else chunk.flatten()
            level = _rms_to_hologram_level(mono)
            VoiceHologramFeed.push(level)
            if on_level:
                on_level(level)
            if captured["frames"] >= target_frames:
                done.set()

        print(f"\n[Listening for {duration_seconds:.1f}s — speak now]", flush=True)
        stream = sd.InputStream(callback=callback, **self._record_kwargs())
        stream.start()
        try:
            done.wait(timeout=duration_seconds + 2.0)
        finally:
            stream.stop()
            stream.close()

        if not chunks:
            return np.array([], dtype=np.float32)
        audio = np.concatenate(chunks, axis=0)
        if self._input_channels > 1:
            audio = self._to_mono(audio)
        else:
            audio = audio.flatten()
        if audio.size > target_frames:
            audio = audio[:target_frames]
        return self._prepare_audio(audio)

    def record_until_silence(
        self,
        *,
        max_seconds: float | None = None,
        min_seconds: float = 0.5,
        chunk_seconds: float = SILENCE_CHUNK_SECONDS,
        silence_hold_seconds: float = SILENCE_HOLD_SECONDS,
        silence_rms_threshold: float | None = None,
        on_level: Callable[[float], None] | None = None,
        should_abort: Callable[[], bool] | None = None,
    ) -> np.ndarray:
        """
        Capture audio in ``chunk_seconds`` blocks; stop after ``silence_hold_seconds``
        of quiet audio once the user has started speaking.
        """
        cap = max_seconds if max_seconds is not None else voice_capture_max_seconds()
        cap = max(2.0, float(cap))
        chunk_seconds = max(0.1, float(chunk_seconds))
        silence_hold_seconds = max(0.5, float(silence_hold_seconds))
        threshold = (
            float(silence_rms_threshold)
            if silence_rms_threshold is not None
            else _env_float("JARVIS_SILENCE_RMS", DEFAULT_SILENCE_RMS)
        )
        chunk_frames = max(1, int(chunk_seconds * self.sample_rate))
        silence_chunks_needed = max(1, int(round(silence_hold_seconds / chunk_seconds)))

        chunks: list[np.ndarray] = []
        heard_speech = False
        quiet_run = 0
        elapsed = 0.0

        print(
            f"\n[Listening — speak now; auto-stops after {silence_hold_seconds:.1f}s silence]",
            flush=True,
        )

        while elapsed < cap:
            if should_abort and should_abort():
                telemetry.log_activity("Mic capture aborted by user.")
                break
            recording = sd.rec(chunk_frames, **self._record_kwargs())
            sd.wait()
            elapsed += chunk_seconds

            if self._input_channels > 1:
                mono = self._to_mono(recording.copy())
            else:
                mono = recording.flatten()

            chunks.append(mono)
            rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0
            level = _rms_to_hologram_level(mono)
            VoiceHologramFeed.push(level)
            if on_level:
                on_level(level)

            if rms >= threshold:
                heard_speech = True
                quiet_run = 0
            elif heard_speech:
                quiet_run += 1
                if quiet_run >= silence_chunks_needed and elapsed >= min_seconds:
                    telemetry.log_activity(
                        f"Silence detected ({silence_hold_seconds:.1f}s) — stopping mic capture"
                    )
                    break

        if not chunks:
            return np.array([], dtype=np.float32)

        audio = np.concatenate(chunks, axis=0)
        return self._prepare_audio(audio)

    def record(self, duration_seconds: float = 5.0) -> np.ndarray:
        if duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")

        frames = int(duration_seconds * self.sample_rate)
        print(f"\n[Listening for {duration_seconds:.1f}s — speak now]", flush=True)
        recording = sd.rec(frames, **self._record_kwargs())
        sd.wait()
        audio = recording.copy()
        if self._input_channels > 1:
            audio = self._to_mono(audio)
        else:
            audio = audio.flatten()
        return self._prepare_audio(audio)

    def _float32_to_int16(self, audio: np.ndarray) -> np.ndarray:
        audio = np.clip(audio, -1.0, 1.0)
        return (audio * 32767).astype(np.int16)

    def _write_temp_wav(self, audio: np.ndarray) -> Path:
        buffer = io.BytesIO()
        int16 = self._float32_to_int16(audio)
        wavfile.write(buffer, self.sample_rate, int16)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(buffer.getvalue())
            return Path(tmp.name)

    def transcribe(self, audio: np.ndarray, language: Optional[str] = None) -> str:
        if audio.size == 0:
            return ""

        audio = self._prepare_audio(audio)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak < 1e-5:
            print(
                f"[Mic level very low (peak={peak:.5f}) — check input device / permissions]",
                flush=True,
            )
            return ""

        tmp_path = self._write_temp_wav(audio)
        try:
            prompt = TRANSCRIBE_PROMPT
            if language:
                prompt += f" Prefer locale/language hint: {language}."

            print(f"[Transcribing with Gemini {self.stt_model}… peak={peak:.2f}]", flush=True)
            wav_bytes = tmp_path.read_bytes()
            mime = mimetypes.types_map.get(".wav", "audio/wav")
            telemetry.log_activity("Initiating audio stream → Gemini STT…")

            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    response = self._client.models.generate_content(
                        model=self.stt_model,
                        contents=[
                            types.Content(
                                role="user",
                                parts=[
                                    types.Part.from_bytes(data=wav_bytes, mime_type=mime),
                                    types.Part.from_text(text=prompt),
                                ],
                            )
                        ],
                    )
                    telemetry.record_gemini_usage(
                        response, fallback_prompt_text=prompt + "[audio]"
                    )
                    telemetry.add_network_bytes(len(wav_bytes), "Gemini API")
                    return (response.text or "").strip()
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise RuntimeError(f"Gemini transcription failed: {exc}") from exc

            if last_error is not None:
                raise RuntimeError(f"Gemini transcription failed: {last_error}")
            return ""
        finally:
            tmp_path.unlink(missing_ok=True)

    def listen_and_transcribe(
        self,
        duration_seconds: float = 5.0,
        language: Optional[str] = None,
        *,
        on_level: Callable[[float], None] | None = None,
        should_abort: Callable[[], bool] | None = None,
    ) -> str:
        max_cap = max(float(duration_seconds), voice_capture_max_seconds())
        try:
            audio = self.record_until_silence(
                max_seconds=max_cap,
                on_level=on_level,
                should_abort=should_abort,
            )
        finally:
            VoiceHologramFeed.reset()
        return self.transcribe(audio, language=language)

    def record_push_to_talk(
        self,
        key_name: str = "space",
        max_seconds: float = DEFAULT_MAX_PTT_SECONDS,
        min_seconds: float = DEFAULT_MIN_PTT_SECONDS,
    ) -> np.ndarray:
        trigger = _resolve_ptt_key(key_name)
        chunks: list[np.ndarray] = []
        state = {"recording": False, "started": False}
        done = threading.Event()

        def callback(indata, _frames, _time, status) -> None:
            if status:
                print(status, flush=True)
            if state["recording"]:
                chunks.append(indata.copy())

        print(
            f"\nHold [{key_name.upper()}] to speak, release when finished.",
            flush=True,
        )

        stream = sd.InputStream(
            callback=callback,
            **self._record_kwargs(),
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

        audio = np.concatenate(chunks, axis=0)
        if audio.ndim > 1:
            audio = self._to_mono(audio)
        else:
            audio = audio.flatten()
        if audio.size < int(min_seconds * self.sample_rate):
            return np.array([], dtype=np.float32)
        return self._prepare_audio(audio)

    def listen_push_to_talk(
        self,
        key_name: str = "space",
        language: Optional[str] = None,
        max_seconds: float = DEFAULT_MAX_PTT_SECONDS,
        min_seconds: float = DEFAULT_MIN_PTT_SECONDS,
    ) -> str:
        audio = self.record_push_to_talk(
            key_name=key_name,
            max_seconds=max_seconds,
            min_seconds=min_seconds,
        )
        return self.transcribe(audio, language=language)


def _detect_language(text: str, hint: str | None = None) -> str:
    if hint:
        return hint.split("-")[0].lower()
    if len(text.strip()) < 8:
        return "en"
    try:
        from langdetect import detect

        return detect(text)
    except Exception:
        return "en"


def _play_wav_bytes(audio_bytes: bytes) -> None:
    rate, data = wavfile.read(io.BytesIO(audio_bytes))
    if data.ndim > 1:
        data = data.mean(axis=1)
    if data.dtype == np.int16:
        samples = data.astype(np.float32) / 32767.0
    else:
        samples = data.astype(np.float32)
    sd.play(samples, rate)
    sd.wait()


def _play_mp3_file(path: str) -> None:
    uri = Path(path).resolve().as_uri()
    script = f"""
Add-Type -AssemblyName presentationCore
$p = New-Object System.Windows.Media.MediaPlayer
$p.Open([uri]'{uri}')
$p.Play()
Start-Sleep -Milliseconds 300
while ($p.NaturalDuration.HasTimeSpan -and $p.Position -lt $p.NaturalDuration.TimeSpan) {{
    Start-Sleep -Milliseconds 150
}}
$p.Stop()
"""
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _play_audio_bytes(audio_bytes: bytes, *, suffix: str = ".mp3") -> None:
    if suffix.lower() == ".wav":
        _play_wav_bytes(audio_bytes)
        return

    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    try:
        tmp.write(audio_bytes)
        tmp.close()
        if suffix.lower() == ".mp3":
            _play_mp3_file(tmp.name)
        else:
            raise ValueError(f"Unsupported audio type: {suffix}")
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def _speak_pyttsx3(text: str) -> None:
    import pyttsx3

    engine = pyttsx3.init()
    engine.setProperty("rate", 175)
    engine.setProperty("volume", 1.0)
    engine.say(text)
    engine.runAndWait()


def _speak_gtts(text: str, lang: str) -> None:
    from gtts import gTTS

    buffer = io.BytesIO()
    gTTS(text=text, lang=lang).write_to_fp(buffer)
    _play_audio_bytes(buffer.getvalue(), suffix=".mp3")


def _speak_gemini(
    text: str,
    *,
    api_key: str | None,
    model: str,
    voice_name: str,
) -> None:
    client = genai.Client(api_key=api_key) if api_key else genai.Client()
    response = client.models.generate_content(
        model=model,
        contents=text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=voice_name,
                    )
                )
            ),
        ),
    )
    if not response.candidates:
        raise RuntimeError("Gemini returned no audio candidates.")

    for part in response.candidates[0].content.parts or []:
        inline = part.inline_data
        if inline and inline.data:
            mime = (inline.mime_type or "audio/wav").lower()
            ext = ".wav" if "wav" in mime else ".mp3"
            _play_audio_bytes(inline.data, suffix=ext)
            return

    raise RuntimeError("Gemini audio response contained no playable data.")


def play_audio_response(
    text_content: str,
    *,
    api_key: str | None = None,
    tts_engine: str = "auto",
    tts_lang: str | None = None,
    gemini_tts_model: str = "gemini-2.5-flash-preview-tts",
    gemini_voice: str = "Kore",
) -> None:
    """Speak Jarvis text through the system speakers."""
    text = text_content.strip()
    if not text:
        return

    engine = (tts_engine or "auto").strip().lower()
    lang = _detect_language(text, tts_lang)
    print(f"[Speaking aloud — engine={engine}, lang={lang}]", flush=True)

    if engine == "pyttsx3":
        _speak_pyttsx3(text)
        return

    if engine == "gtts":
        _speak_gtts(text, lang)
        return

    if engine == "gemini":
        _speak_gemini(
            text,
            api_key=api_key,
            model=gemini_tts_model,
            voice_name=gemini_voice,
        )
        return

    # auto: gTTS (reliable) → pyttsx3 → Gemini TTS
    try:
        _speak_gtts(text, lang)
        return
    except Exception as exc:
        print(f"[gTTS unavailable: {exc}]", flush=True)

    try:
        _speak_pyttsx3(text)
        return
    except Exception as exc:
        print(f"[pyttsx3 unavailable: {exc}]", flush=True)

    _speak_gemini(
        text,
        api_key=api_key,
        model=gemini_tts_model,
        voice_name=gemini_voice,
    )


VOICE_VERIFY_SECONDS = 2.0
_VOICE_MATCH_RMS_TOLERANCE = 0.45
_VOICE_MATCH_PITCH_TOLERANCE = 0.35
_VOICE_MATCH_DURATION_TOLERANCE = 0.25


def _load_mono_wav(path: Path) -> tuple[np.ndarray, int]:
    rate, data = wavfile.read(str(path))
    if data.ndim > 1:
        data = data.mean(axis=1)
    if data.dtype == np.int16:
        samples = data.astype(np.float32) / 32767.0
    elif data.dtype == np.int32:
        samples = data.astype(np.float32) / 2147483647.0
    else:
        samples = np.asarray(data, dtype=np.float32)
    return samples, int(rate)


def _resample_linear(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or audio.size == 0:
        return audio
    duration = audio.size / float(src_rate)
    dst_len = max(1, int(round(duration * dst_rate)))
    x_src = np.linspace(0.0, 1.0, num=audio.size, endpoint=False)
    x_dst = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    return np.interp(x_dst, x_src, audio).astype(np.float32)


def _audio_signature(audio: np.ndarray, sample_rate: int) -> dict[str, float]:
    if audio.size == 0:
        return {"rms": 0.0, "duration": 0.0, "pitch_hz": 0.0}
    rms = float(np.sqrt(np.mean(np.square(audio))))
    duration = float(audio.size) / float(sample_rate)
    pitch_hz = _estimate_pitch_hz(audio, sample_rate)
    return {"rms": rms, "duration": duration, "pitch_hz": pitch_hz}


def _estimate_pitch_hz(audio: np.ndarray, sample_rate: int) -> float:
    if audio.size < 64:
        return 0.0
    frame = audio[: min(audio.size, sample_rate)]
    frame = frame - float(np.mean(frame))
    if float(np.max(np.abs(frame))) < 1e-5:
        return 0.0
    corr = np.correlate(frame, frame, mode="full")
    corr = corr[corr.size // 2 :]
    min_lag = max(1, int(sample_rate / 400))
    max_lag = min(corr.size - 1, int(sample_rate / 70))
    if max_lag <= min_lag:
        return 0.0
    segment = corr[min_lag : max_lag + 1]
    lag = int(min_lag + int(np.argmax(segment)))
    if lag <= 0:
        return 0.0
    return float(sample_rate) / float(lag)


def _relative_delta(a: float, b: float) -> float:
    denom = max(abs(a), abs(b), 1e-6)
    return abs(a - b) / denom


def _signatures_match(
    baseline: dict[str, float],
    sample: dict[str, float],
) -> bool:
    if sample["rms"] < 1e-4:
        return False
    if _relative_delta(baseline["duration"], sample["duration"]) > _VOICE_MATCH_DURATION_TOLERANCE:
        return False
    if _relative_delta(baseline["rms"], sample["rms"]) > _VOICE_MATCH_RMS_TOLERANCE:
        return False
    if baseline["pitch_hz"] > 40 and sample["pitch_hz"] > 40:
        if _relative_delta(baseline["pitch_hz"], sample["pitch_hz"]) > _VOICE_MATCH_PITCH_TOLERANCE:
            return False
    return True


def record_voice_sample(
    duration_seconds: float = VOICE_VERIFY_SECONDS,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    input_device: int | None = None,
) -> np.ndarray:
    handler = AudioHandler(sample_rate=sample_rate, input_device=input_device)
    return handler.record(duration_seconds)


def save_voice_baseline(
    audio: np.ndarray,
    path: Path | None = None,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
) -> Path:
    target = path or (Path(__file__).resolve().parent / "user_voice_print.wav")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    int16 = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    wavfile.write(str(target), sample_rate, int16)
    return target


def ensure_voice_baseline(
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    input_device: int | None = None,
) -> Path | None:
    path = Path(__file__).resolve().parent / "user_voice_print.wav"
    if path.is_file() and path.stat().st_size > 44:
        return path
    audio = record_voice_sample(
        VOICE_VERIFY_SECONDS,
        sample_rate=sample_rate,
        input_device=input_device,
    )
    if audio.size == 0 or float(np.max(np.abs(audio))) < 1e-4:
        return None
    return save_voice_baseline(audio, path, sample_rate=sample_rate)


def verify_voice_signature(
    *,
    baseline_path: Path | str | None = None,
    duration_seconds: float = VOICE_VERIFY_SECONDS,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    input_device: int | None = None,
) -> bool:
    """
    Record a short sample and compare coarse audio traits against the saved baseline WAV.
    """
    path = Path(baseline_path) if baseline_path else (
        Path(__file__).resolve().parent / "user_voice_print.wav"
    )
    if not path.is_file():
        return False
    try:
        baseline_audio, baseline_rate = _load_mono_wav(path)
    except Exception:
        return False
    baseline_audio = _resample_linear(baseline_audio, baseline_rate, sample_rate)
    baseline_sig = _audio_signature(baseline_audio, sample_rate)

    sample = record_voice_sample(
        duration_seconds,
        sample_rate=sample_rate,
        input_device=input_device,
    )
    sample_sig = _audio_signature(sample, sample_rate)
    return _signatures_match(baseline_sig, sample_sig)
