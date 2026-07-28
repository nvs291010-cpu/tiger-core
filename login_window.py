"""Secure login gate — wide centered layout, native OS window."""

from __future__ import annotations

import queue
import threading

import auth_lock
import memory
import telemetry
from audio_handler import ensure_voice_baseline, verify_voice_signature
from login_security import (
    LOGIN_FAILURE_INTRUDER_SNAPSHOT,
    LOGIN_FAILURE_LOCKDOWN_THRESHOLD,
    activate_login_lockout_penalty,
    format_login_lockout_countdown,
    login_lockout_is_active,
)
from universe_core import UniverseCoreWidget
from window_shell import APP_WIDTH, configure_standard_window

LOCK_RED_BG = "#1A0505"


def run_login_gate() -> bool:
    """Block until the user unlocks Jarvis. Returns False if the window was closed."""
    import customtkinter as ctk

    result = {"ok": False}

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")

    root = ctk.CTk(fg_color=LOCK_RED_BG)
    configure_standard_window(root, title="JARVIS — Secure Access")

    ui_queue: queue.SimpleQueue[tuple[str, object]] = queue.SimpleQueue()
    lockdown_active = {"on": login_lockout_is_active()}
    fail_count = {"n": 0}
    voice_busy = {"on": False}
    intruder_snap_sent = {"done": False}
    interactive_widgets: list[ctk.CTkBaseClass] = []

    shell = ctk.CTkFrame(root, fg_color=LOCK_RED_BG, corner_radius=0)
    shell.pack(fill="both", expand=True, padx=16, pady=12)
    shell.grid_columnconfigure(0, weight=1, uniform="auth")
    shell.grid_columnconfigure(1, weight=0)
    shell.grid_columnconfigure(2, weight=1, uniform="auth")
    shell.grid_rowconfigure(2, weight=1)

    status_label = ctk.CTkLabel(
        shell,
        text="SECURE LOCK — voice, PIN, or master passphrase required",
        font=ctk.CTkFont(family="Consolas", size=14, weight="bold"),
        text_color="#FF8A80",
    )
    status_label.grid(row=0, column=0, columnspan=3, pady=(0, 8))

    universe = UniverseCoreWidget(shell, size=150)
    universe.grid(row=1, column=1, pady=(0, 12))
    universe.set_jarvis_state("LOCKED" if lockdown_active["on"] else "IDLE")

    # --- Left: 6-digit PIN ---
    pin_panel = ctk.CTkFrame(
        shell,
        fg_color="#0A1020",
        border_width=1,
        border_color="#00F0FF",
        corner_radius=8,
    )
    pin_panel.grid(row=2, column=0, sticky="nsew", padx=(0, 12), pady=8)

    ctk.CTkLabel(
        pin_panel,
        text="BACKUP PIN",
        font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
        text_color="#00F0FF",
    ).pack(pady=(14, 6))

    pin_var = ctk.StringVar()
    ctk.CTkEntry(
        pin_panel,
        placeholder_text="6-digit PIN",
        show="•",
        textvariable=pin_var,
        state="disabled",
        width=220,
        border_color="#00F0FF",
    ).pack(padx=12, pady=(0, 8))

    def append_pin(digit: str) -> None:
        if lockdown_active["on"]:
            return
        current = pin_var.get()
        if len(current) >= 6:
            return
        pin_var.set(current + digit)

    def clear_pin() -> None:
        if lockdown_active["on"]:
            return
        pin_var.set("")

    pad = ctk.CTkFrame(pin_panel, fg_color="transparent")
    pad.pack(pady=4)
    for digits in ("123", "456", "789"):
        row_frame = ctk.CTkFrame(pad, fg_color="transparent")
        row_frame.pack(pady=3)
        for d in digits:
            btn = ctk.CTkButton(
                row_frame,
                text=d,
                width=56,
                height=40,
                command=lambda digit=d: append_pin(digit),
            )
            btn.pack(side="left", padx=3)
            interactive_widgets.append(btn)
    bottom_row = ctk.CTkFrame(pad, fg_color="transparent")
    bottom_row.pack(pady=3)
    clr_btn = ctk.CTkButton(bottom_row, text="CLR", width=56, height=40, command=clear_pin)
    clr_btn.pack(side="left", padx=3)
    interactive_widgets.append(clr_btn)
    zero_btn = ctk.CTkButton(
        bottom_row, text="0", width=56, height=40, command=lambda: append_pin("0")
    )
    zero_btn.pack(side="left", padx=3)
    interactive_widgets.append(zero_btn)

    # --- Center: voice mic ---
    center_panel = ctk.CTkFrame(shell, fg_color="transparent")
    center_panel.grid(row=2, column=1, padx=8, pady=8)

    glow = ctk.CTkFrame(
        center_panel,
        fg_color="#0C1424",
        corner_radius=999,
        border_width=3,
        border_color="#00F0FF",
    )
    glow.pack()

    def set_inputs_enabled(enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for widget in interactive_widgets:
            try:
                widget.configure(state=state)
            except Exception:
                pass
        mic_btn.configure(text="Speak to Unlock" if enabled else "Locked")

    def apply_lockdown_ui() -> None:
        lockdown_active["on"] = True
        root.configure(fg_color="#4A0000")
        shell.configure(fg_color="#4A0000")
        universe.set_jarvis_state("LOCKED")
        glow.configure(fg_color="#7F0000", border_color="#FF2D55")
        status_label.configure(
            text=format_login_lockout_countdown(),
            text_color="#FFCDD2",
            wraplength=APP_WIDTH - 80,
            justify="center",
        )
        set_inputs_enabled(False)

    def refresh_lockdown_countdown() -> None:
        if not lockdown_active["on"]:
            return
        if not login_lockout_is_active():
            lockdown_active["on"] = False
            fail_count["n"] = 0
            intruder_snap_sent["done"] = False
            root.configure(fg_color=LOCK_RED_BG)
            shell.configure(fg_color=LOCK_RED_BG)
            universe.set_jarvis_state("IDLE")
            glow.configure(fg_color="#0C1424", border_color="#00F0FF")
            status_label.configure(
                text="SECURE LOCK — voice, PIN, or master passphrase required",
                text_color="#FF8A80",
            )
            set_inputs_enabled(True)
            return
        status_label.configure(text=format_login_lockout_countdown())
        root.after(1000, refresh_lockdown_countdown)

    def trigger_intruder_snapshot() -> None:
        if intruder_snap_sent["done"]:
            return
        intruder_snap_sent["done"] = True

        def worker() -> None:
            try:
                from tools import capture_intruder_snapshot

                capture_intruder_snapshot()
            except Exception as exc:
                telemetry.log_activity(f"Intruder capture thread error: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def register_login_failure() -> None:
        if lockdown_active["on"]:
            return
        fail_count["n"] += 1
        count = fail_count["n"]
        ui_queue.put(("fail_count", count))
        if count >= LOGIN_FAILURE_INTRUDER_SNAPSHOT:
            trigger_intruder_snapshot()
        if count >= LOGIN_FAILURE_LOCKDOWN_THRESHOLD:
            activate_login_lockout_penalty()
            ui_queue.put(("lockdown", None))

    def complete_unlock() -> None:
        memory.clear_login_lockout()
        fail_count["n"] = 0
        intruder_snap_sent["done"] = False
        auth_lock.unlock()
        universe.set_jarvis_state("IDLE")
        ui_queue.put(("unlock", None))

    def run_voice_verify() -> None:
        if lockdown_active["on"] or voice_busy["on"]:
            return
        voice_busy["on"] = True
        ui_queue.put(("listening", None))

        def worker() -> None:
            try:
                memory.ensure_db_ready()
                ensure_voice_baseline()
                ok = verify_voice_signature()
            except Exception as exc:
                telemetry.log_activity(f"Voice verify error: {exc}")
                ok = False
            if ok:
                telemetry.log_activity("Login: voice signature accepted.")
                complete_unlock()
            else:
                register_login_failure()
                ui_queue.put(("idle", None))
            voice_busy["on"] = False

        threading.Thread(target=worker, daemon=True).start()

    mic_btn = ctk.CTkButton(
        glow,
        text="Speak to Unlock",
        width=220,
        height=220,
        corner_radius=110,
        font=ctk.CTkFont(family="Consolas", size=18, weight="bold"),
        fg_color="#1565C0",
        hover_color="#1E88FF",
        border_width=2,
        border_color="#64B5F6",
        text_color="#E0F2FE",
        command=run_voice_verify,
    )
    mic_btn.pack(padx=20, pady=20)
    interactive_widgets.append(mic_btn)

    # --- Right: master passphrase ---
    pass_panel = ctk.CTkFrame(
        shell,
        fg_color="#0A1020",
        border_width=1,
        border_color="#00F0FF",
        corner_radius=8,
    )
    pass_panel.grid(row=2, column=2, sticky="nsew", padx=(12, 0), pady=8)

    ctk.CTkLabel(
        pass_panel,
        text="MASTER PASSPHRASE",
        font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
        text_color="#00F0FF",
    ).pack(pady=(14, 6))

    pass_var = ctk.StringVar()
    pass_entry = ctk.CTkEntry(
        pass_panel,
        placeholder_text="Type or paste passphrase",
        show="•",
        textvariable=pass_var,
        width=260,
        height=40,
        border_color="#00F0FF",
    )
    pass_entry.pack(padx=14, pady=(0, 12))
    interactive_widgets.append(pass_entry)

    def try_mfa_unlock() -> None:
        if lockdown_active["on"]:
            return
        phrase = pass_var.get().strip()
        pin = pin_var.get().strip()
        if phrase and auth_lock.verify_typed_passphrase(phrase):
            telemetry.log_activity("Login: backup passphrase accepted.")
            complete_unlock()
            return
        if len(pin) == 6 and auth_lock.verify_backup_pin(pin):
            telemetry.log_activity("Login: backup PIN accepted.")
            complete_unlock()
            return
        register_login_failure()
        status_label.configure(text="Verification failed — check PIN or passphrase.")
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONHAND)
        except Exception:
            pass

    unlock_btn = ctk.CTkButton(
        pass_panel,
        text="Verify & Unlock",
        command=try_mfa_unlock,
        fg_color="#1E293B",
        hover_color="#334155",
        border_width=1,
        border_color="#00F0FF",
        height=40,
        font=ctk.CTkFont(family="Consolas", weight="bold"),
    )
    unlock_btn.pack(padx=14, pady=(0, 16), fill="x")
    interactive_widgets.append(unlock_btn)

    ctk.CTkLabel(
        shell,
        text="Voice-first unlock · PIN and passphrase available on both flanks",
        font=ctk.CTkFont(size=10),
        text_color="#64748B",
    ).grid(row=3, column=0, columnspan=3, pady=(4, 0))

    def pump_queue() -> None:
        try:
            while True:
                kind, payload = ui_queue.get_nowait()
                if kind == "unlock":
                    result["ok"] = True
                    root.quit()
                    return
                if kind == "lockdown":
                    apply_lockdown_ui()
                    refresh_lockdown_countdown()
                elif kind == "fail_count":
                    fails = int(payload)
                    if not lockdown_active["on"]:
                        status_label.configure(
                            text=(
                                f"Voice mismatch ({fails}/{LOGIN_FAILURE_LOCKDOWN_THRESHOLD}). "
                                "Use PIN or passphrase."
                            )
                            if fails >= 1
                            else status_label.cget("text")
                        )
                elif kind == "listening":
                    if not lockdown_active["on"]:
                        universe.set_jarvis_state("PROCESSING")
                        mic_btn.configure(state="disabled", text="Listening…")
                elif kind == "idle":
                    if not lockdown_active["on"]:
                        universe.set_jarvis_state("IDLE")
                        mic_btn.configure(state="normal", text="Speak to Unlock")
        except queue.Empty:
            pass
        if root.winfo_exists():
            root.after(80, pump_queue)

    if lockdown_active["on"]:
        apply_lockdown_ui()
        refresh_lockdown_countdown()

    root.after(80, pump_queue)
    root.mainloop()
    try:
        root.destroy()
    except Exception:
        pass
    return bool(result["ok"])
