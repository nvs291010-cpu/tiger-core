"""Borderless obsidian glass shell with custom window controls."""

from __future__ import annotations

import sys
import tkinter as tk

import customtkinter as ctk

OBSIDIAN = "#0A0F1D"
NEON_CYAN = "#00F0FF"
CHROME_H = 36


def _minimize_window(window: tk.Misc) -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
            if hwnd == 0:
                hwnd = window.winfo_id()
            # SW_MINIMIZE
            if ctypes.windll.user32.ShowWindow(hwnd, 6):
                return
        except Exception:
            pass
    try:
        if isinstance(window, ObsidianGlassWindow):
            window._restore_border_on_map = True
            window.overrideredirect(False)
        window.iconify()
    except Exception:
        pass


class ObsidianGlassWindow(ctk.CTk):
    """Borderless root with draggable title chrome and custom window controls."""

    def __init__(self, *, title: str = "JARVIS", docked_hud: bool = False, **kwargs) -> None:
        kwargs.setdefault("fg_color", OBSIDIAN)
        super().__init__(**kwargs)
        self.title(title)
        self.overrideredirect(True)
        self._docked_hud = docked_hud
        self._drag: tuple[int, int] | None = None
        self._restore_border_on_map = False

        self._chrome = ctk.CTkFrame(
            self,
            height=CHROME_H,
            fg_color=OBSIDIAN,
            corner_radius=0,
            border_width=1,
            border_color=NEON_CYAN,
        )
        self._chrome.pack(fill="x", side="top")
        self._chrome.pack_propagate(False)

        self._title_label = ctk.CTkLabel(
            self._chrome,
            text=title,
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=NEON_CYAN,
        )
        self._title_label.pack(side="left", padx=(12, 0), pady=6)

        controls = ctk.CTkFrame(self._chrome, fg_color="transparent")
        controls.pack(side="right", padx=6, pady=4)

        min_btn = ctk.CTkButton(
            controls,
            text="−",
            width=28,
            height=24,
            corner_radius=4,
            fg_color="#111827",
            hover_color="#1F2937",
            border_width=1,
            border_color=NEON_CYAN,
            text_color=NEON_CYAN,
            font=ctk.CTkFont(size=16),
            command=lambda: _minimize_window(self),
        )
        min_btn.pack(side="left", padx=2)

        close_btn = ctk.CTkButton(
            controls,
            text="×",
            width=28,
            height=24,
            corner_radius=4,
            fg_color="#111827",
            hover_color="#7F1D1D",
            border_width=1,
            border_color=NEON_CYAN,
            text_color=NEON_CYAN,
            font=ctk.CTkFont(size=16),
            command=self._on_close,
        )
        close_btn.pack(side="left", padx=2)

        self.body = ctk.CTkFrame(self, fg_color=OBSIDIAN, corner_radius=0)
        self.body.pack(fill="both", expand=True)

        if not self._docked_hud:
            self._bind_window_drag(self._chrome)
            self._bind_window_drag(self._title_label)

        self.bind("<Map>", self._on_window_map)
        self._close_handler = self.destroy

    def _bind_window_drag(self, widget: tk.Misc) -> None:
        widget.bind("<ButtonPress-1>", self._start_drag, add="+")
        widget.bind("<B1-Motion>", self._on_drag, add="+")

    def _on_window_map(self, _event=None) -> None:
        if self._restore_border_on_map and str(self.state()) != "iconic":
            self.overrideredirect(True)
            self._restore_border_on_map = False

    def set_close_handler(self, handler) -> None:
        self._close_handler = handler

    def _on_close(self) -> None:
        if self._close_handler:
            self._close_handler()

    def _start_drag(self, event) -> None:
        self._drag = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _on_drag(self, event) -> None:
        if self._drag is None:
            return
        x = event.x_root - self._drag[0]
        y = event.y_root - self._drag[1]
        self.geometry(f"+{x}+{y}")


def neon_divider(parent, **kwargs) -> ctk.CTkFrame:
    return ctk.CTkFrame(
        parent,
        height=1,
        fg_color=NEON_CYAN,
        corner_radius=0,
        **kwargs,
    )


def desktop_work_area() -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) usable desktop rect."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
                return rect.left, rect.top, rect.right, rect.bottom
        except Exception:
            pass
    return 0, 0, 1920, 1080


def center_window(window: tk.Misc, *, width: int = 900, height: int = 600) -> None:
    """Place a movable window centered on the primary screen."""
    window.update_idletasks()
    left, top, right, bottom = desktop_work_area()
    area_w = max(width, right - left)
    area_h = max(height, bottom - top)
    x = left + max(0, (area_w - width) // 2)
    y = top + max(0, (area_h - height) // 2)
    window.geometry(f"{width}x{height}+{x}+{y}")
    try:
        window.minsize(720, 480)
    except Exception:
        pass


def apply_hud_right_dock(window: tk.Misc, *, width: int = 350) -> None:
    """Pin borderless HUD to the right edge as a full-height column."""
    window.update_idletasks()
    left, top, right, bottom = desktop_work_area()
    height = max(400, bottom - top)
    x = right - width
    window.geometry(f"{width}x{height}+{x}+{top}")
    try:
        window.minsize(width, 400)
        window.maxsize(width, height)
    except Exception:
        pass
