"""Sci-Fi Multimodal Media Canvas — live camera + HUD visuals + source citations."""

from __future__ import annotations

import io
import tkinter as tk
from typing import Callable

import customtkinter as ctk

OBSIDIAN = "#0A0F1D"
NEON_CYAN = "#00F0FF"


class MultimodalMediaCanvas(ctk.CTkFrame):
    """Central HUD surface for live MJPEG/RTSP frames, citations, and static visuals."""

    def __init__(
        self,
        master,
        *,
        width: int = 320,
        height: int = 168,
        on_source_click: Callable[[str], None] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(
            master,
            fg_color="#060A14",
            border_width=1,
            border_color=NEON_CYAN,
            corner_radius=4,
            **kwargs,
        )
        self._display_w = width
        self._display_h = height
        self._photo = None
        self._feed_live = False
        self._on_source_click = on_source_click
        self._citation_keys: set[str] = set()

        self._title = ctk.CTkLabel(
            self,
            text="MULTIMODAL MEDIA CANVAS",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color=NEON_CYAN,
        )
        self._title.pack(pady=(6, 2))

        self._canvas = tk.Canvas(
            self,
            width=width,
            height=height,
            bg=OBSIDIAN,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack(padx=6, pady=(0, 4))

        self._cites_outer = ctk.CTkFrame(self, fg_color="transparent")
        self._cites_outer.pack(fill="x", padx=6, pady=(0, 2))

        ctk.CTkLabel(
            self._cites_outer,
            text="GROUNDED SOURCES",
            font=ctk.CTkFont(family="Consolas", size=8),
            text_color="#64748B",
        ).pack(anchor="w")

        self._cites_frame = ctk.CTkFrame(self._cites_outer, fg_color="#0A1020")
        self._cites_frame.pack(fill="x", pady=(2, 0))

        self._status = ctk.CTkLabel(
            self,
            text="NO SIGNAL",
            font=ctk.CTkFont(family="Consolas", size=9),
            text_color="#64748B",
        )
        self._status.pack(pady=(0, 6))

        self._draw_placeholder("AWAITING FEED")

    def _draw_placeholder(self, message: str) -> None:
        self._canvas.delete("all")
        self._canvas.create_rectangle(
            2,
            2,
            self._display_w - 2,
            self._display_h - 2,
            outline=NEON_CYAN,
            width=1,
        )
        self._canvas.create_text(
            self._display_w // 2,
            self._display_h // 2,
            text=message,
            fill="#475569",
            font=("Consolas", 10),
        )

    def set_status(self, text: str) -> None:
        self._status.configure(text=text[:80])

    def set_feed_live(self, live: bool) -> None:
        self._feed_live = bool(live)

    def is_feed_live(self) -> bool:
        return self._feed_live

    def clear_citations(self) -> None:
        for child in self._cites_frame.winfo_children():
            child.destroy()
        self._citation_keys.clear()

    def clear_idle_clutter(self) -> None:
        """Remove citation UI; keep live camera frames if streaming."""
        self.clear_citations()
        if not self._feed_live:
            self._photo = None
            self._draw_placeholder("AWAITING FEED")
            self.set_status("NO SIGNAL")

    def add_source_citation(self, domain: str, url: str) -> None:
        domain = (domain or "").strip() or "source"
        url = (url or "").strip()
        if not url:
            url = f"https://{domain.lstrip('https://').lstrip('http://')}"
        key = url
        if key in self._citation_keys:
            return
        self._citation_keys.add(key)

        def _copy() -> None:
            if self._on_source_click:
                self._on_source_click(url)

        btn = ctk.CTkButton(
            self._cites_frame,
            text=f"[View Source: {domain}]",
            anchor="w",
            height=28,
            fg_color="#0C1929",
            hover_color="#123456",
            border_width=1,
            border_color="#00F0FF",
            font=ctk.CTkFont(family="Consolas", size=10),
            command=_copy,
        )
        btn.pack(fill="x", pady=2, padx=4)

    def clear_feed(self) -> None:
        self._feed_live = False
        self._photo = None
        self._draw_placeholder("NO SIGNAL")
        self.set_status("NO SIGNAL")

    def render_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        if not jpeg_bytes:
            return
        try:
            from PIL import Image, ImageTk
        except ImportError:
            self.set_status("Install Pillow for live video")
            return

        self._feed_live = True
        img = Image.open(io.BytesIO(jpeg_bytes))
        img = img.convert("RGB")
        img.thumbnail((self._display_w, self._display_h), Image.Resampling.LANCZOS)
        self._photo = ImageTk.PhotoImage(img)
        self._canvas.delete("all")
        x = (self._display_w - self._photo.width()) // 2
        y = (self._display_h - self._photo.height()) // 2
        self._canvas.create_image(x, y, anchor="nw", image=self._photo)
        self._canvas.create_rectangle(
            1,
            1,
            self._display_w - 1,
            self._display_h - 1,
            outline=NEON_CYAN,
            width=1,
        )
