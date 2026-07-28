"""Standard floating CustomTkinter windows — no dock, no overrideredirect."""

from __future__ import annotations

import customtkinter as ctk

APP_WIDTH = 1000
APP_HEIGHT = 650
OBSIDIAN = "#0A0F1D"


def configure_standard_window(window: ctk.CTk, *, title: str) -> None:
    """Native decorations only: fixed size, centered via Tk placeWindow."""
    window.title(title)
    window.geometry(f"{APP_WIDTH}x{APP_HEIGHT}")
    window.resizable(True, True)
    window.minsize(820, 560)
    try:
        window.maxsize(0, 0)  # Tk: clear any prior max-size cap (e.g. old 350px dock)
    except Exception:
        pass
    window.update_idletasks()
    try:
        window.tk.call("tk", "placeWindow", window._w, "center")
    except Exception:
        pass
