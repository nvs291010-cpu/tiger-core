"""Universe / galaxy core — animation engine (background) + Tk canvas painter (UI thread)."""

from __future__ import annotations

import math
import threading
import time
import tkinter as tk
from typing import Literal

import customtkinter as ctk

from audio_handler import VoiceHologramFeed

UniverseVisualState = Literal["IDLE", "PROCESSING", "LOCKED"]

OBSIDIAN = "#0A0F1D"
NEON_CYAN = "#00F0FF"
NEON_PURPLE = "#B026FF"
NEON_CRIMSON = "#FF1744"
NEON_AMBER = "#FFAB00"
CORE_WHITE = "#F8FAFF"
LOCK_RED = "#FF2D55"
LOCK_RING = "#8B0016"

_RING_SPEC = (
    (0.38, 4),
    (0.58, 5),
    (0.78, 6),
)


def jarvis_state_to_universe(state: str) -> UniverseVisualState:
    upper = (state or "IDLE").upper()
    if upper in ("LOCKED",):
        return "LOCKED"
    if upper in ("PROCESSING", "THINKING", "SPEAKING", "EXECUTING", "LISTENING"):
        return "PROCESSING"
    return "IDLE"


class UniverseAnimEngine:
    """Runs orbit math off the Tk main loop (~60 Hz)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._visual: UniverseVisualState = "IDLE"
        self._system_strained = False
        self._background_op = False
        self._bg_progress = 0.0
        self._bg_label = ""
        self._snapshot: dict = {
            "angles": [0.0, 0.0, 0.0],
            "pulse": 0.35,
            "visual": "IDLE",
            "voice_amp": 0.0,
            "wave_t": 0.0,
            "system_strained": False,
            "background_op": False,
            "bg_progress": 0.0,
            "bg_label": "",
        }
        self._thread = threading.Thread(target=self._loop, name="universe-anim", daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def set_visual_state(self, visual: UniverseVisualState) -> None:
        with self._lock:
            self._visual = visual

    def set_system_strained(self, strained: bool) -> None:
        with self._lock:
            self._system_strained = bool(strained)

    def set_background_operation(
        self, active: bool, *, progress: float = 0.0, label: str = ""
    ) -> None:
        with self._lock:
            self._background_op = bool(active)
            self._bg_progress = max(0.0, min(1.0, float(progress)))
            self._bg_label = (label or "").strip()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "angles": list(self._snapshot["angles"]),
                "pulse": float(self._snapshot["pulse"]),
                "visual": self._snapshot["visual"],
                "voice_amp": float(self._snapshot["voice_amp"]),
                "wave_t": float(self._snapshot["wave_t"]),
                "system_strained": bool(self._snapshot["system_strained"]),
                "background_op": bool(self._snapshot["background_op"]),
                "bg_progress": float(self._snapshot["bg_progress"]),
                "bg_label": str(self._snapshot["bg_label"]),
            }

    def _loop(self) -> None:
        t0 = time.perf_counter()
        while not self._stop.is_set():
            t = time.perf_counter() - t0
            with self._lock:
                visual = self._visual
                strained = self._system_strained
                bg_op = self._background_op
                bg_progress = self._bg_progress
            voice = VoiceHologramFeed.read()
            if voice < 0.02 and visual != "PROCESSING":
                VoiceHologramFeed.decay(0.88)
                voice = VoiceHologramFeed.read()

            if visual == "LOCKED":
                speeds = (0.08, 0.12, 0.16)
                pulse = 0.45 + 0.55 * math.sin(t * 3.2)
            elif bg_op or visual == "PROCESSING" or voice > 0.05:
                boost = 1.0 + (0.65 * bg_progress if bg_op else 0.0)
                speeds = (2.8 * boost, 3.6 * boost, 4.4 * boost)
                pulse = 0.55 + 0.45 * math.sin(t * (10.0 + 6.0 * bg_progress))
            else:
                speeds = (0.18, 0.26, 0.34)
                pulse = 0.25 + 0.15 * math.sin(t * 1.4)

            angles = [(t * speed) % (2 * math.pi) for speed in speeds]
            wave_t = t * (6.0 + voice * 18.0 + (8.0 if bg_op else 0.0))
            with self._lock:
                self._snapshot = {
                    "angles": angles,
                    "pulse": pulse,
                    "visual": visual,
                    "voice_amp": voice,
                    "wave_t": wave_t,
                    "system_strained": strained,
                    "background_op": bg_op,
                    "bg_progress": bg_progress,
                    "bg_label": self._bg_label,
                }
            time.sleep(1 / 60.0)


class UniverseCoreWidget(ctk.CTkFrame):
    """Centerpiece universe symbol — redraw uses precomputed snapshot only."""

    def __init__(
        self,
        master,
        *,
        size: int = 168,
        engine: UniverseAnimEngine | None = None,
        **kwargs,
    ) -> None:
        super().__init__(master, fg_color=OBSIDIAN, **kwargs)
        self._size = size
        self._own_engine = engine is None
        self._engine = engine or UniverseAnimEngine()
        self._engine.start()
        self._canvas = tk.Canvas(
            self,
            width=size,
            height=size,
            bg=OBSIDIAN,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack()
        self._tick_ms = 16
        self.after(self._tick_ms, self._tick)

    def set_jarvis_state(self, state: str) -> None:
        self._engine.set_visual_state(jarvis_state_to_universe(state))

    def set_system_strain(self, strained: bool) -> None:
        self._engine.set_system_strained(strained)

    def set_background_operation(
        self, active: bool, *, progress: float = 0.0, label: str = ""
    ) -> None:
        self._engine.set_background_operation(active, progress=progress, label=label)
        if active:
            self._engine.set_visual_state("PROCESSING")

    def _tick(self) -> None:
        if not self.winfo_exists():
            return
        snap = self._engine.snapshot()
        self._paint(snap)
        self.after(self._tick_ms, self._tick)

    def _ring_radius_at(
        self,
        angle: float,
        base_r: float,
        voice_amp: float,
        wave_t: float,
        ring_idx: int,
    ) -> float:
        harmonics = 4 + ring_idx * 2
        wave = (
            1.0
            + voice_amp * 0.42 * math.sin(angle * harmonics + wave_t)
            + voice_amp * 0.28 * math.sin(angle * (harmonics + 3) - wave_t * 1.35)
            + voice_amp * 0.15 * math.cos(angle * 2 + wave_t * 0.7)
        )
        return base_r * max(0.55, wave)

    def _paint(self, snap: dict) -> None:
        c = self._canvas
        c.delete("all")
        s = self._size
        cx = cy = s / 2.0
        visual = snap.get("visual", "IDLE")
        pulse = float(snap.get("pulse", 0.3))
        angles = snap.get("angles") or [0.0, 0.0, 0.0]
        voice_amp = float(snap.get("voice_amp", 0.0))
        wave_t = float(snap.get("wave_t", 0.0))
        strained = bool(snap.get("system_strained"))

        locked = visual == "LOCKED"
        processing = visual == "PROCESSING" or voice_amp > 0.08

        if locked:
            ring_a, ring_b, node_a, node_b = LOCK_RED, LOCK_RING, LOCK_RED, LOCK_RING
        elif strained:
            ring_a, ring_b = NEON_CRIMSON, NEON_AMBER
            node_a, node_b = NEON_CRIMSON, NEON_AMBER
        else:
            ring_a, ring_b = NEON_PURPLE, NEON_CYAN
            node_a, node_b = NEON_PURPLE, NEON_CYAN

        steps = 72
        for idx, (radius_frac, node_count) in enumerate(_RING_SPEC):
            color = ring_a if idx % 2 == 0 else ring_b
            if locked:
                color = LOCK_RED if idx == 1 else LOCK_RING
            base_r = (s / 2.0) * radius_frac * (1.0 + voice_amp * 0.12)
            points: list[float] = []
            for i in range(steps + 1):
                a = (2 * math.pi * i) / steps
                rr = self._ring_radius_at(a, base_r, voice_amp, wave_t, idx)
                points.extend([cx + rr * math.cos(a), cy + rr * math.sin(a)])
            c.create_line(*points, fill=color, width=2, smooth=True)

            base_angle = angles[idx] if idx < len(angles) else 0.0
            for n in range(node_count):
                a = base_angle + (2 * math.pi * n / node_count)
                rr = self._ring_radius_at(a, base_r, voice_amp, wave_t, idx)
                px = cx + rr * math.cos(a)
                py = cy + rr * math.sin(a)
                dot_r = 3.5 + voice_amp * 4.0 + (1.0 if processing else 0.0)
                dot_fill = node_a if (n + idx) % 2 == 0 else node_b
                if locked:
                    dot_fill = LOCK_RED
                c.create_oval(
                    px - dot_r,
                    py - dot_r,
                    px + dot_r,
                    py + dot_r,
                    fill=dot_fill,
                    outline=NEON_CYAN if not locked and not strained else NEON_AMBER,
                    width=1,
                )

        core_r = 8 + pulse * (10 if processing else 4) + voice_amp * 14
        if locked:
            core_fill = "#FF6B6B"
            halo = "#4A0000"
        elif strained:
            core_fill = NEON_AMBER
            halo = "#5C1010"
        elif processing:
            core_fill = "#D946EF"
            halo = "#4C1D95"
        else:
            core_fill = CORE_WHITE
            halo = "#1E3A5F"

        for scale in (2.2, 1.6, 1.0):
            rr = core_r * scale
            c.create_oval(
                cx - rr,
                cy - rr,
                cx + rr,
                cy + rr,
                fill=halo if scale > 1.1 else core_fill,
                outline=NEON_CYAN if not locked and not strained else NEON_CRIMSON,
                width=1,
            )

    def destroy(self) -> None:
        if self._own_engine:
            self._engine.stop()
        super().destroy()
