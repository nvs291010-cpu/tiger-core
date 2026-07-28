"""First-time registration — wide native window."""

from __future__ import annotations

import queue
import threading
from pathlib import Path

import customtkinter as ctk
import memory
import telemetry
from audio_handler import record_voice_sample, save_voice_baseline
from ctk_chrome import neon_divider
from window_shell import APP_WIDTH, OBSIDIAN, configure_standard_window


def run_initial_setup_hud() -> bool:
    """Show registration panel until SAVE PROTOCOLS succeeds."""
    result = {"ok": False}
    voice_path: dict[str, Path | None] = {"path": None}
    voice_busy = {"on": False}

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")

    root = ctk.CTk(fg_color=OBSIDIAN)
    configure_standard_window(root, title="JARVIS — Initial Setup")

    ui_queue: queue.SimpleQueue[tuple[str, object]] = queue.SimpleQueue()

    shell = ctk.CTkFrame(root, fg_color=OBSIDIAN, corner_radius=0)
    shell.pack(fill="both", expand=True, padx=24, pady=16)
    shell.grid_columnconfigure(0, weight=1)
    shell.grid_columnconfigure(1, weight=1)
    shell.grid_columnconfigure(2, weight=1)

    ctk.CTkLabel(
        shell,
        text="INITIAL SETUP HUD",
        font=ctk.CTkFont(family="Consolas", size=18, weight="bold"),
        text_color="#00F0FF",
    ).grid(row=0, column=0, columnspan=3, pady=(0, 4))

    ctk.CTkLabel(
        shell,
        text="Register security protocols before your first secure lock.",
        font=ctk.CTkFont(family="Consolas", size=11),
        text_color="#94A3B8",
    ).grid(row=1, column=0, columnspan=3, pady=(0, 12))

    neon_divider(shell).grid(row=2, column=0, columnspan=3, sticky="ew", pady=8)

    form_left = ctk.CTkFrame(shell, fg_color="#0A1020", border_width=1, border_color="#00F0FF")
    form_left.grid(row=3, column=0, sticky="nsew", padx=(0, 8), pady=8)
    form_mid = ctk.CTkFrame(shell, fg_color="#0A1020", border_width=1, border_color="#00F0FF")
    form_mid.grid(row=3, column=1, sticky="nsew", padx=8, pady=8)
    form_right = ctk.CTkFrame(shell, fg_color="#0A1020", border_width=1, border_color="#00F0FF")
    form_right.grid(row=3, column=2, sticky="nsew", padx=(8, 0), pady=8)

    ctk.CTkLabel(
        form_left,
        text="Master passphrase",
        font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
        text_color="#CBD5E1",
    ).pack(anchor="w", padx=12, pady=(12, 4))
    pass_entry = ctk.CTkEntry(
        form_left,
        show="•",
        placeholder_text="Spoken unlock phrase",
        width=280,
        height=36,
        border_color="#00F0FF",
    )
    pass_entry.pack(padx=12, pady=(0, 12))

    ctk.CTkLabel(
        form_mid,
        text="6-digit backup PIN",
        font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
        text_color="#CBD5E1",
    ).pack(anchor="w", padx=12, pady=(12, 4))
    pin_entry = ctk.CTkEntry(
        form_mid,
        show="•",
        placeholder_text="123456",
        width=280,
        height=36,
        border_color="#00F0FF",
    )
    pin_entry.pack(padx=12, pady=(0, 12))

    ctk.CTkLabel(
        form_right,
        text="Voice baseline (2 seconds)",
        font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
        text_color="#CBD5E1",
    ).pack(anchor="w", padx=12, pady=(12, 4))
    voice_status = ctk.CTkLabel(
        form_right,
        text="Not recorded",
        font=ctk.CTkFont(family="Consolas", size=10),
        text_color="#64748B",
    )
    voice_status.pack(anchor="w", padx=12, pady=(0, 8))

    def record_voice() -> None:
        if voice_busy["on"]:
            return
        voice_busy["on"] = True
        record_btn.configure(state="disabled", text="Recording…")

        def worker() -> None:
            try:
                audio = record_voice_sample(2.0)
                target = memory.get_voice_print_path()
                saved = save_voice_baseline(audio, target)
                voice_path["path"] = saved
                ui_queue.put(("voice_ok", str(saved.name)))
            except Exception as exc:
                ui_queue.put(("voice_err", str(exc)))
            finally:
                voice_busy["on"] = False
                ui_queue.put(("voice_idle", None))

        threading.Thread(target=worker, daemon=True).start()

    record_btn = ctk.CTkButton(
        form_right,
        text="Record user_voice_print.wav",
        command=record_voice,
        fg_color="#0C4A6E",
        border_width=1,
        border_color="#00F0FF",
        height=36,
    )
    record_btn.pack(padx=12, pady=(0, 12))

    status_label = ctk.CTkLabel(
        shell,
        text="",
        font=ctk.CTkFont(family="Consolas", size=11),
        text_color="#F87171",
        wraplength=APP_WIDTH - 80,
    )
    status_label.grid(row=4, column=0, columnspan=3, pady=8)

    def save_protocols() -> None:
        phrase = pass_entry.get().strip()
        pin = "".join(ch for ch in pin_entry.get() if ch.isdigit())
        if len(phrase) < 4:
            status_label.configure(text="Enter a master passphrase (min 4 characters).")
            return
        if len(pin) != 6:
            status_label.configure(text="Backup PIN must be exactly 6 digits.")
            return
        if voice_path["path"] is None and not memory.get_voice_print_path().is_file():
            status_label.configure(text="Record the 2-second voice baseline first.")
            return
        try:
            vpath = voice_path["path"] or memory.get_voice_print_path()
            memory.save_user_registration_protocols(
                master_passphrase=phrase,
                backup_pin=pin,
                voice_print_path=vpath,
            )
            telemetry.log_activity("Registration protocols saved — entering secure lock.")
            result["ok"] = True
            root.quit()
        except ValueError as exc:
            status_label.configure(text=str(exc))
        except Exception as exc:
            status_label.configure(text=f"Save failed: {exc}")

    ctk.CTkButton(
        shell,
        text="SAVE PROTOCOLS",
        command=save_protocols,
        fg_color="#065F46",
        hover_color="#047857",
        border_width=1,
        border_color="#00F0FF",
        font=ctk.CTkFont(family="Consolas", size=14, weight="bold"),
        height=44,
    ).grid(row=5, column=0, columnspan=3, sticky="ew", pady=(8, 0))

    def pump() -> None:
        try:
            while True:
                kind, payload = ui_queue.get_nowait()
                if kind == "voice_ok":
                    voice_status.configure(text=str(payload), text_color="#34D399")
                elif kind == "voice_err":
                    status_label.configure(text=f"Voice capture failed: {payload}")
                elif kind == "voice_idle":
                    record_btn.configure(state="normal", text="Record user_voice_print.wav")
        except queue.Empty:
            pass
        if root.winfo_exists():
            root.after(80, pump)

    root.after(80, pump)
    root.mainloop()
    try:
        root.destroy()
    except Exception:
        pass
    return bool(result["ok"])
