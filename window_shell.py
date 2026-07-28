"""Standard floating CustomTkinter windows — no dock, no overrideredirect."""

from __future__ import annotations

from pathlib import Path

import customtkinter as ctk

APP_WIDTH = 1100
APP_HEIGHT = 650
OBSIDIAN = "#0A0F1D"

# Keep icon PhotoImage alive for the process lifetime (GC-safe).
_JARVIS_ICON_REFS: list[object] = []


def apply_safe_window_icon(window: ctk.CTk) -> None:
    """
    Load ``jarvis_icon.png`` when Pillow and the asset exist.

    Falls back silently; stores references on *window* and module globals.
    """
    icon_path = Path(__file__).resolve().parent / "jarvis_icon.png"
    try:
        if not icon_path.is_file():
            print(f"[DEBUG] Window icon not found ({icon_path.name}) — using title bar only")
            return
        from PIL import Image, ImageTk

        pil_img = Image.open(icon_path)
        photo = ImageTk.PhotoImage(pil_img)
        _JARVIS_ICON_REFS.extend((pil_img, photo))
        window._icon_pil = pil_img  # type: ignore[attr-defined]
        window._icon_img = photo  # type: ignore[attr-defined]
        window._jarvis_icon_refs = [pil_img, photo]  # type: ignore[attr-defined]
        window.iconphoto(True, photo)
        print("[DEBUG] Window icon applied successfully")
    except Exception as exc:
        print(f"[DEBUG] Window icon skipped ({exc}) — using standard window chrome")


def apply_window_branding_fallback_label(parent: ctk.CTkBaseClass) -> ctk.CTkLabel | None:
    """Optional HUD marker when icon loading fails (kept as instance attr on parent)."""
    try:
        label = ctk.CTkLabel(
            parent,
            text="◆ JARVIS",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#00F0FF",
        )
        parent._jarvis_brand_fallback = label  # type: ignore[attr-defined]
        return label
    except Exception as exc:
        print(f"[DEBUG] Branding fallback label skipped: {exc}")
        return None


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
    apply_safe_window_icon(window)
