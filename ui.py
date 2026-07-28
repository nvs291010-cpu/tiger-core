"""CustomTkinter HUD — standard floating 1000×650 window + universe core."""

from __future__ import annotations

print("[DEBUG] ui.py loading")

import queue
import threading
import time
from tkinter import simpledialog
from typing import Any, Callable

import customtkinter as ctk

import auth_lock
import ghost_mode
import memory
import privacy_mode
import telemetry
from boot_worker import start_boot_async
from ctk_chrome import neon_divider
from media_canvas import MultimodalMediaCanvas
from universe_core import UniverseCoreWidget
from overview_formatter import (
    OverviewStreamRenderer,
    configure_overview_tags,
    render_overview_markdown,
)
from window_shell import (
    APP_WIDTH,
    OBSIDIAN,
    apply_window_branding_fallback_label,
    configure_standard_window,
)

LEFT_HUD_WIDTH = 400
REMOTE_TARGET_SIDEBAR_WIDTH = 252
IDLE_CLEANUP_SECONDS = 5 * 60


def _configure_floating_main_window(window: ctk.CTk) -> None:
    configure_standard_window(window, title="JARVIS")

STATUS_LABELS = {
    "LOCKED": "SYSTEM LOCKED — 6-digit password required",
    "IDLE": "Idle — ready",
    "LISTENING": "Listening…",
    "THINKING": "Thinking…",
    "SPEAKING": "Speaking…",
    "EXECUTING": "Executing…",
}

GUIDANCE_BY_STATE: dict[str, tuple[str, str]] = {
    "LISTENING": (
        "🎙️ JARVIS IS LISTENING... Speak your command clearly.",
        "#00F0FF",
    ),
    "THINKING": (
        "🧠 JARVIS IS THINKING... Please wait, analyzing data streams.",
        "#B026FF",
    ),
    "EXECUTING": (
        "🧠 JARVIS IS THINKING... Please wait, analyzing data streams.",
        "#B026FF",
    ),
    "SPEAKING": (
        "🔊 JARVIS IS SPEAKING... Listen to the readout report.",
        "#34D399",
    ),
    "IDLE": (
        "📡 SYSTEM IDLE... Type a command or press the Talk button. "
        "Double-click [X] to close application safely.",
        "#94A3B8",
    ),
    "LOCKED": (
        "📡 SYSTEM IDLE... Type a command or press the Talk button. "
        "Double-click [X] to close application safely.",
        "#94A3B8",
    ),
}

THINKING_ANIM_FRAMES = (
    "🧠 JARVIS IS THINKING.",
    "🧠 JARVIS IS THINKING..",
    "🧠 JARVIS IS THINKING...",
    "🧠 JARVIS IS THINKING....",
)
THINKING_ANIM_MS = 400


class AgentWorker:
    """Voice agent loop — all UI updates go through ``ui_queue``."""

    def __init__(self, cfg: dict, ui_queue: queue.SimpleQueue) -> None:
        self.cfg = cfg
        self.ui_queue = ui_queue
        self._stop = threading.Event()
        self._listen_once = threading.Event()
        self._permission_event = threading.Event()
        self._permission_granted = False
        self._running = True
        self._last_status = "LOCKED"
        self._thread: threading.Thread | None = None
        self._brain: Any | None = None
        self._api_key: str | None = None
        self._cfg_tts: dict | None = None
        self._should_abort: Callable[[], bool] | None = None

    def set_should_abort(self, checker: Callable[[], bool] | None) -> None:
        self._should_abort = checker

    def _abort_requested(self) -> bool:
        return bool(self._should_abort and self._should_abort())

    def submit_text_command(self, text: str) -> None:
        """Run a typed command through Gemini streaming (no microphone)."""
        from main import TorRoutingUiAdapter, schedule_async_agent_command

        command = (text or "").strip()
        if not command or self._brain is None or self._api_key is None or self._cfg_tts is None:
            return
        if auth_lock.is_locked():
            self._log("**Access Denied** — system is locked.")
            return
        schedule_async_agent_command(
            self.ui_queue,
            TorRoutingUiAdapter(self.ui_queue),
            command,
            final=False,
        )

    def submit_prepared_command(self, text: str, *, final: bool = False) -> None:
        """Invoke Gemini after async Tor/Ghost prep (no duplicate routing)."""
        command = (text or "").strip()
        if not command or self._brain is None or self._api_key is None or self._cfg_tts is None:
            return
        if auth_lock.is_locked():
            self._log("**Access Denied** — system is locked.")
            return
        self._enqueue_reply(
            self._brain,
            command,
            self._api_key,
            self._cfg_tts,
            final=final,
        )

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name="jarvis-agent", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._stop.set()
        self._listen_once.set()
        self._permission_event.set()

    def request_listen(self) -> None:
        self._listen_once.set()

    def deliver_permission(self, granted: bool) -> None:
        self._permission_granted = granted
        self._permission_event.set()

    def _put(self, kind: str, payload: Any = None) -> None:
        self.ui_queue.put((kind, payload))

    def _on_unlock(self) -> None:
        self._put("lock", False)
        self._log("*Voice authorization confirmed. Systems unlocked.*")
        self._set_status("IDLE")

    def _on_denied(self, transcript: str) -> None:
        self._log(f"**Access Denied** — failed passphrase attempt.\n`{transcript}`")

    def _request_permission(self, command: str) -> bool:
        self._permission_event.clear()
        self._permission_granted = False
        self._put("permission", command)
        self._permission_event.wait()
        return self._permission_granted

    def _log(self, text: str) -> None:
        self._put("log", text)

    def _set_status(self, state: str) -> None:
        if state != self._last_status:
            self._last_status = state
            telemetry.log_activity(f"State → {STATUS_LABELS.get(state, state)}")
        self._put("status", state)

    def _on_execute_start(self, action: str) -> None:
        self._set_status("EXECUTING")
        if action.startswith("browser:"):
            self._log(f"**Browser action started** — `{action.split(':', 1)[-1]}`")
        else:
            self._log(f"**System action started** — `{action}`")

    def _on_tool_call(self, name: str, arguments: dict) -> None:
        self._set_status("THINKING")
        self._log(f"**Gemini requested:** `{name}`")

    def run(self) -> None:
        from audio_handler import AudioHandler, play_audio_response
        from brain import Brain, BrainError
        from config import tts_settings
        from media_parser import parse_jarvis_visuals
        from security_voice import intercept_locked_transcript
        from tools import set_tool_callbacks

        api_key = self.cfg["api_key"]
        cfg_tts = tts_settings()

        telemetry.set_activity_callback(lambda line: self._put("activity", line))
        telemetry.set_telemetry_callback(lambda: self._put("telemetry", None))

        set_tool_callbacks(
            permission=self._request_permission,
            on_execute_start=self._on_execute_start,
            on_log=lambda msg: self._log(msg),
            on_tool_call=self._on_tool_call,
            on_security_progress=lambda progress, label: self._put(
                "universe_op",
                {"active": progress < 1.0, "progress": progress, "label": label},
            ),
        )

        audio = AudioHandler(
            api_key=api_key,
            stt_model=self.cfg["stt_model"],
            input_device=self.cfg["input_device"],
        )
        brain = Brain(api_key=api_key, model=self.cfg["gemini_model"])
        if memory.get_chat_session_turn_count() > 0:
            for turn in memory.load_recent_session_messages(brain.max_history_turns):
                brain._messages.append(turn)
        self._brain = brain
        self._api_key = api_key
        self._cfg_tts = cfg_tts

        if auth_lock.is_locked():
            self._set_status("LOCKED")
            self._put("lock", True)
            telemetry.log_activity("SYSTEM LOCKED — awaiting 6-digit password")
            self._log(
                "**SYSTEM LOCKED:** Awaiting password verification…\n\n"
                "Click **Talk** and say your 6-digit password to unlock."
            )
        else:
            self._set_status("IDLE")
            self._put("lock", False)
            self._log("*Systems online. Click **Talk** or press the talk shortcut.*")
            telemetry.log_activity("Systems online — awaiting Talk")

        if self.cfg["warmup"] and not auth_lock.is_locked():
            greeting = self.cfg["warmup_greeting"]
            self._log(f"### JARVIS\n{greeting}")
            self._set_status("SPEAKING")
            if self.cfg["speak"]:
                play_audio_response(
                    greeting,
                    api_key=api_key,
                    tts_engine=str(cfg_tts["tts_engine"]),
                    tts_lang=cfg_tts["tts_lang"],
                    gemini_tts_model=str(cfg_tts["gemini_tts_model"]),
                    gemini_voice=str(cfg_tts["gemini_voice"]),
                )
            self._set_status("IDLE")

        while self._running:
            if auth_lock.is_locked():
                self._set_status("LOCKED")
            else:
                self._set_status("IDLE")
            if not self._listen_once.wait(timeout=0.25):
                continue
            self._listen_once.clear()
            if not self._running:
                break

            from main import clear_operational_abort

            self._put("clear_abort", None)

            self._set_status("LISTENING")
            self._log("---\n**Listening** — speak now…")
            telemetry.log_activity("Initiating audio stream…")

            def _on_mic_level(lvl: float) -> None:
                VoiceHologramFeed.push(lvl)
                self._put("voice_level", lvl)

            try:
                from audio_handler import VoiceHologramFeed

                transcript = audio.listen_and_transcribe(
                    duration_seconds=self.cfg["record_seconds"],
                    language=self.cfg["speech_language"],
                    on_level=_on_mic_level,
                    should_abort=self._abort_requested,
                )
            except RuntimeError as exc:
                self._log(f"**Error:** {exc}")
                continue
            finally:
                self._put("listen_done", None)

            if self._abort_requested():
                self._put("task_aborted", None)
                continue

            if not transcript:
                self._log("*No speech detected.*")
                continue

            if not intercept_locked_transcript(
                transcript,
                api_key=api_key,
                speak=self.cfg["speak"],
                on_unlock=self._on_unlock,
                on_denied=self._on_denied,
            ):
                continue

            self._log(f"### You\n{transcript}")

            from main import TorRoutingUiAdapter, prepare_command_off_main_thread

            adapter = TorRoutingUiAdapter(self.ui_queue)
            transcript = prepare_command_off_main_thread(
                self.ui_queue, adapter, transcript
            )

            if brain.should_exit(transcript):
                self._enqueue_reply(brain, transcript, api_key, cfg_tts, final=True)
                break

            self._enqueue_reply(brain, transcript, api_key, cfg_tts, final=False)

        self._set_status("IDLE")
        self._log("*Session ended.*")

    def _enqueue_reply(
        self,
        brain: Any,
        user_text: str,
        api_key: str,
        cfg_tts: dict,
        *,
        final: bool,
    ) -> None:
        """Run Gemini streaming + TTS off the mic listen loop thread."""
        threading.Thread(
            target=self._process_reply,
            args=(brain, user_text, api_key, cfg_tts),
            kwargs={"final": final},
            name="jarvis-inference",
            daemon=True,
        ).start()

    def _process_reply(
        self,
        brain: Any,
        user_text: str,
        api_key: str,
        cfg_tts: dict,
        *,
        final: bool,
    ) -> None:
        from audio_handler import play_audio_response
        from brain import BrainError, TaskAbortedError
        from media_parser import parse_jarvis_visuals

        if auth_lock.is_locked():
            self._log("**Access Denied** — system is locked.")
            return

        self._set_status("THINKING")
        telemetry.log_activity("Streaming Gemini response…")
        reply_parts: list[str] = []
        self._put("stream_start", None)
        try:
            for chunk in brain.think_with_tools_stream(
                user_text,
                should_abort=self._abort_requested,
            ):
                if self._abort_requested():
                    raise TaskAbortedError("Operational sequence aborted.")
                reply_parts.append(chunk)
                self._put("stream_chunk", chunk)
        except TaskAbortedError:
            self._put("stream_end", "")
            self._put("task_aborted", None)
            from tools import clear_tor_intel_routing

            clear_tor_intel_routing()
            return
        except BrainError as exc:
            self._put("stream_end", "")
            from tools import clear_tor_intel_routing

            clear_tor_intel_routing()
            self._log(f"**Brain error:** {exc}")
            self._set_status("IDLE")
            return

        reply = "".join(reply_parts)
        self._put("stream_end", reply)

        from tools import clear_tor_intel_routing

        clear_tor_intel_routing()

        memory.save_interaction(
            user_text,
            reply,
            language_used=self.cfg.get("speech_language"),
        )
        display_text, visual_items = parse_jarvis_visuals(reply)
        if visual_items:
            self._put("media", visual_items)
            telemetry.log_activity(f"HUD canvas: {len(visual_items)} visual payload(s)")

        if self.cfg["speak"] and (display_text or reply) and not self._abort_requested():
            spoken = display_text or reply

            def _tts_worker() -> None:
                self._set_status("SPEAKING")
                telemetry.log_activity("Synthesizing speech output…")
                play_audio_response(
                    spoken,
                    api_key=api_key,
                    tts_engine=str(cfg_tts["tts_engine"]),
                    tts_lang=cfg_tts["tts_lang"],
                    gemini_tts_model=str(cfg_tts["gemini_tts_model"]),
                    gemini_voice=str(cfg_tts["gemini_voice"]),
                )
                self._set_status("IDLE")

            threading.Thread(target=_tts_worker, name="jarvis-tts", daemon=True).start()
        else:
            self._set_status("IDLE")

        if final:
            self._running = False


def _run_in_thread(target: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


class JarvisWindow(ctk.CTk):
    """Main dashboard — standard floating desktop window."""

    def __init__(self) -> None:
        print("[DEBUG] JarvisWindow.__init__ start")
        super().__init__(fg_color=OBSIDIAN)
        _configure_floating_main_window(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Double-Button-1>", self._on_titlebar_double_click, add="+")
        self._deferred_startup_done = False

        self.cfg: dict | None = None
        self.worker: AgentWorker | None = None
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._advanced_built = False
        self._osint_busy = False
        self._security_busy = False
        self._stream_mark: str | None = None
        self._telemetry_stop: threading.Event | None = None
        self._cpu_strain = False
        self._camera_handle = None
        self._camera_connect_active = False
        self._console_busy = False
        self._last_user_activity = time.monotonic()
        self._idle_cleanup_armed = True
        self._abort_lock = threading.Lock()
        self._abort_current_task = False
        self._guidance_state = "IDLE"
        self._thinking_anim_index = 0
        self._thinking_anim_job: str | None = None
        self._overview_renderer: OverviewStreamRenderer | None = None
        self._source_chip_keys: set[str] = set()
        self._exposure_flash_job: str | None = None
        self._exposure_flash_on = False
        self._exposure_flash_mark: str | None = None

        from main import register_grounding_citation_sink

        register_grounding_citation_sink(
            lambda cites: self._ui_queue.put(("grounding_cites", cites))
        )

        shell = ctk.CTkFrame(self, fg_color=OBSIDIAN, corner_radius=0)
        shell.pack(fill="both", expand=True, padx=0, pady=0)
        shell.grid_columnconfigure(0, weight=0, minsize=LEFT_HUD_WIDTH)
        shell.grid_columnconfigure(1, weight=1)
        shell.grid_rowconfigure(0, weight=1)

        left_hud = ctk.CTkFrame(shell, fg_color=OBSIDIAN, width=LEFT_HUD_WIDTH)
        left_hud.grid(row=0, column=0, sticky="nsew", padx=(12, 8), pady=10)
        left_hud.grid_propagate(True)

        if not getattr(self, "_icon_img", None):
            fallback = apply_window_branding_fallback_label(left_hud)
            if fallback is not None:
                fallback.pack(anchor="w", pady=(0, 4))

        right_panel = ctk.CTkFrame(shell, fg_color=OBSIDIAN)
        right_panel.grid(row=0, column=1, sticky="nsew", padx=(8, 12), pady=10)
        right_panel.grid_rowconfigure(1, weight=1)
        right_panel.grid_columnconfigure(0, weight=1)
        right_panel.grid_columnconfigure(1, weight=0, minsize=REMOTE_TARGET_SIDEBAR_WIDTH)

        self._remote_target_node_id: str | None = None
        self._remote_stream_active = False
        self._audio_bridge_on = False

        self.universe_core = UniverseCoreWidget(left_hud, size=190)
        self.universe_core.pack(pady=(4, 10))

        self.status_label = ctk.CTkLabel(
            left_hud,
            text=STATUS_LABELS["IDLE"],
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color="#CBD5E1",
            anchor="center",
            wraplength=LEFT_HUD_WIDTH - 20,
        )
        self.status_label.pack(fill="x", pady=(0, 4))

        self.subtitle = ctk.CTkLabel(
            left_hud,
            text="Booting…",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#64748B",
            anchor="center",
            wraplength=LEFT_HUD_WIDTH - 20,
        )
        self.subtitle.pack(fill="x", pady=(0, 8))

        neon_divider(left_hud).pack(fill="x", pady=4)

        self.media_canvas = MultimodalMediaCanvas(
            left_hud,
            width=LEFT_HUD_WIDTH - 28,
            height=240,
            on_source_click=self._copy_grounding_source,
        )
        self.media_canvas.pack(fill="x", padx=4, pady=(4, 10))

        camera_bar = ctk.CTkFrame(
            left_hud,
            fg_color="#0A1020",
            border_width=1,
            border_color="#00F0FF",
        )
        camera_bar.pack(fill="x", padx=4, pady=(0, 8))
        ctk.CTkLabel(
            camera_bar,
            text="Target Camera Stream ID / IP Address",
            font=ctk.CTkFont(family="Consolas", size=9),
            text_color="#94A3B8",
        ).pack(anchor="w", padx=8, pady=(6, 2))
        cam_row = ctk.CTkFrame(camera_bar, fg_color="transparent")
        cam_row.pack(fill="x", padx=6, pady=(0, 8))
        self.camera_source_entry = ctk.CTkEntry(
            cam_row,
            placeholder_text="rtsp://…  http://IP:8080/video  or 0",
            font=ctk.CTkFont(family="Consolas", size=10),
            border_color="#00F0FF",
        )
        self.camera_source_entry.pack(fill="x", padx=2, pady=(0, 6))
        self.camera_connect_btn = ctk.CTkButton(
            cam_row,
            text="CONNECT CAMERA",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            fg_color="#0C4A6E",
            hover_color="#0369A1",
            border_width=1,
            border_color="#00F0FF",
            command=self._toggle_camera_connect,
        )
        self.camera_connect_btn.pack(fill="x", padx=2)

        ctk.CTkLabel(
            right_panel,
            text="RESULTS PANEL",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#00F0FF",
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        log_wrap = ctk.CTkFrame(
            right_panel,
            fg_color="#060A14",
            border_width=1,
            border_color="#00F0FF",
            corner_radius=4,
        )
        log_wrap.grid(row=1, column=0, sticky="nsew")
        log_wrap.grid_rowconfigure(2, weight=1)
        log_wrap.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            log_wrap,
            text="SOURCES",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color="#64748B",
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(8, 0))

        self.sources_carousel = ctk.CTkScrollableFrame(
            log_wrap,
            fg_color="#0A1020",
            height=56,
            orientation="horizontal",
            border_width=1,
            border_color="#1E293B",
            corner_radius=6,
        )
        self.sources_carousel.grid(row=1, column=0, sticky="ew", padx=8, pady=(2, 4))
        self._sources_placeholder = ctk.CTkLabel(
            self.sources_carousel,
            text="Grounded sources will appear here",
            font=ctk.CTkFont(family="Consolas", size=9),
            text_color="#475569",
        )
        self._sources_placeholder.pack(side="left", padx=8, pady=8)

        self.log_view = ctk.CTkTextbox(
            log_wrap,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            fg_color="#060A14",
            text_color="#E2E8F0",
            wrap="word",
        )
        self.log_view.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 8))
        configure_overview_tags(self.log_view._textbox)
        self._overview_renderer = OverviewStreamRenderer(self.log_view._textbox)

        self.lock_overlay = ctk.CTkLabel(
            log_wrap,
            text="LOCKED — say or enter 6-digit password via Talk",
            font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
            text_color="#F87171",
            fg_color="#0A0F1D",
        )

        remote_sidebar = ctk.CTkFrame(
            right_panel,
            fg_color="#060A14",
            border_width=1,
            border_color="#22C55E",
            corner_radius=6,
            width=REMOTE_TARGET_SIDEBAR_WIDTH,
        )
        remote_sidebar.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=0)
        remote_sidebar.grid_propagate(False)

        ctk.CTkLabel(
            remote_sidebar,
            text="🎯 REMOTE TARGET CONFIGURATION",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color="#4ADE80",
            wraplength=REMOTE_TARGET_SIDEBAR_WIDTH - 16,
            justify="left",
        ).pack(anchor="w", padx=10, pady=(10, 8))

        neon_divider(remote_sidebar).pack(fill="x", padx=8, pady=(0, 8))

        self.remote_target_ip_var = ctk.StringVar()
        self.remote_device_ref_var = ctk.StringVar()
        self.remote_auth_port_var = ctk.StringVar(value="8765")

        def _remote_field(label: str, var: ctk.StringVar, placeholder: str) -> None:
            ctk.CTkLabel(
                remote_sidebar,
                text=label,
                font=ctk.CTkFont(family="Consolas", size=8),
                text_color="#94A3B8",
            ).pack(anchor="w", padx=10, pady=(4, 2))
            ctk.CTkEntry(
                remote_sidebar,
                textvariable=var,
                placeholder_text=placeholder,
                font=ctk.CTkFont(family="Consolas", size=10),
                border_color="#22C55E",
                fg_color="#0A1020",
            ).pack(fill="x", padx=10, pady=(0, 6))

        _remote_field(
            "Target IP / Network Node",
            self.remote_target_ip_var,
            "192.168.1.42",
        )
        _remote_field(
            "Associated Device Identifier (Email/Phone Reference)",
            self.remote_device_ref_var,
            "owner@phone.ref",
        )
        _remote_field(
            "Access Authentication Port",
            self.remote_auth_port_var,
            "8765",
        )

        self.remote_handshake_btn = ctk.CTkButton(
            remote_sidebar,
            text="INITIALIZE REMOTE HANDSHAKE",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            fg_color="#14532D",
            hover_color="#166534",
            border_width=1,
            border_color="#4ADE80",
            text_color="#ECFDF5",
            command=self._on_remote_handshake,
        )
        self.remote_handshake_btn.pack(fill="x", padx=10, pady=(8, 10))

        self.remote_cam_btn = ctk.CTkButton(
            remote_sidebar,
            text="STREAM REMOTE CAMERA",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            fg_color="#0C4A6E",
            hover_color="#0369A1",
            border_width=1,
            border_color="#00F0FF",
            command=self._on_remote_camera_stream,
        )
        self.remote_cam_btn.pack(fill="x", padx=10, pady=4)

        self.remote_dirs_btn = ctk.CTkButton(
            remote_sidebar,
            text="EXPLORE REMOTE DIRECTORIES",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            fg_color="#312E81",
            hover_color="#4338CA",
            border_width=1,
            border_color="#818CF8",
            command=self._on_remote_explore_directories,
        )
        self.remote_dirs_btn.pack(fill="x", padx=10, pady=(4, 6))

        self.remote_snapshot_btn = ctk.CTkButton(
            remote_sidebar,
            text="CAPTURE TELEMETRY SNAPSHOT",
            font=ctk.CTkFont(family="Consolas", size=8, weight="bold"),
            fg_color="#374151",
            hover_color="#4B5563",
            border_width=1,
            border_color="#9CA3AF",
            command=self._on_remote_telemetry_snapshot,
        )
        self.remote_snapshot_btn.pack(fill="x", padx=10, pady=4)

        self.remote_audio_bridge_btn = ctk.CTkButton(
            remote_sidebar,
            text="TOGGLE AUDIO BRIDGE",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            fg_color="#134E4A",
            hover_color="#0F766E",
            border_width=1,
            border_color="#2DD4BF",
            command=self._on_toggle_audio_bridge,
        )
        self.remote_audio_bridge_btn.pack(fill="x", padx=10, pady=(4, 12))

        self._apply_latest_target_profile()

        guidance_row = ctk.CTkFrame(right_panel, fg_color="transparent")
        guidance_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        guidance_row.grid_columnconfigure(0, weight=1)

        self.guidance_label = ctk.CTkLabel(
            guidance_row,
            text=GUIDANCE_BY_STATE["IDLE"][0],
            font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
            text_color=GUIDANCE_BY_STATE["IDLE"][1],
            fg_color="#0A1020",
            corner_radius=4,
            wraplength=APP_WIDTH - LEFT_HUD_WIDTH - REMOTE_TARGET_SIDEBAR_WIDTH - 160,
            justify="center",
            anchor="center",
        )
        self.guidance_label.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.cancel_task_btn = ctk.CTkButton(
            guidance_row,
            text="✖ ABORT",
            width=96,
            height=32,
            command=self._on_cancel_task,
            fg_color="#7F1D1D",
            hover_color="#B91C1C",
            border_width=1,
            border_color="#FF1744",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            state="disabled",
        )
        self.cancel_task_btn.grid(row=0, column=1, sticky="e")
        self.cancel_task_btn.grid_remove()

        console_wrap = ctk.CTkFrame(
            right_panel,
            fg_color="#0A1020",
            border_width=1,
            border_color="#00F0FF",
            corner_radius=4,
        )
        console_wrap.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        console_wrap.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            console_wrap,
            text="TEXT COMMAND CONSOLE",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color="#00F0FF",
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(6, 2))

        console_row = ctk.CTkFrame(console_wrap, fg_color="transparent")
        console_row.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 8))
        console_row.grid_columnconfigure(0, weight=1)

        self.console_var = ctk.StringVar()
        self.console_entry = ctk.CTkEntry(
            console_row,
            textvariable=self.console_var,
            placeholder_text="📟 Enter manual command protocols or paste scripts here...",
            font=ctk.CTkFont(family="Consolas", size=11),
            height=36,
            border_color="#00F0FF",
            fg_color="#060A14",
        )
        self.console_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.console_entry.bind("<Return>", lambda _event: self._on_console_execute())

        self.console_execute_btn = ctk.CTkButton(
            console_row,
            text="EXECUTE",
            width=108,
            height=36,
            command=self._on_console_execute,
            fg_color="#1565C0",
            hover_color="#1E88FF",
            border_width=1,
            border_color="#00F0FF",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            state="disabled",
        )
        self.console_execute_btn.grid(row=0, column=1)

        right_panel.grid_rowconfigure(1, weight=1)
        right_panel.grid_rowconfigure(2, weight=0)
        right_panel.grid_rowconfigure(3, weight=0)

        self.console_entry.configure(state="disabled")

        cyber_wrap = ctk.CTkFrame(shell, fg_color=OBSIDIAN)
        cyber_wrap.grid(row=1, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 8))
        cyber_wrap.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            cyber_wrap,
            text="CYBERSECURITY HUD CONTROLS",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#00F0FF",
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        neon_divider(cyber_wrap).grid(row=1, column=0, sticky="ew", pady=(0, 8))

        shortcuts = ctk.CTkFrame(cyber_wrap, fg_color=OBSIDIAN)
        shortcuts.grid(row=2, column=0, sticky="ew")
        for col in range(6):
            shortcuts.grid_columnconfigure(col, weight=1)

        self.talk_btn = ctk.CTkButton(
            shortcuts,
            text="Talk",
            command=self._on_talk,
            fg_color="#0C1929",
            hover_color="#123456",
            border_width=1,
            border_color="#00F0FF",
            font=ctk.CTkFont(family="Consolas", weight="bold"),
            state="disabled",
        )
        self.talk_btn.grid(row=0, column=0, padx=3, pady=3, sticky="ew")

        self.privacy_btn = ctk.CTkButton(
            shortcuts,
            text="Force Offline",
            command=self._toggle_privacy,
            fg_color="#0A1020",
            border_width=1,
            border_color="#818CF8",
            font=ctk.CTkFont(family="Consolas", size=10),
        )
        self.privacy_btn.grid(row=0, column=1, padx=3, pady=3, sticky="ew")

        self.ghost_btn = ctk.CTkButton(
            shortcuts,
            text="Ghost Mode",
            command=self._toggle_ghost,
            fg_color="#0A1020",
            border_width=1,
            border_color="#818CF8",
            font=ctk.CTkFont(family="Consolas", size=10),
        )
        self.ghost_btn.grid(row=0, column=2, padx=3, pady=3, sticky="ew")

        self.btn_audit_network = ctk.CTkButton(
            shortcuts,
            text="Network Audit",
            command=lambda: self._run_security_macro("network"),
            fg_color="#0A1020",
            border_width=1,
            border_color="#818CF8",
            font=ctk.CTkFont(family="Consolas", size=10),
        )
        self.btn_audit_network.grid(row=0, column=3, padx=3, pady=3, sticky="ew")

        self.btn_more = ctk.CTkButton(
            shortcuts,
            text="More Tools",
            command=self._toggle_advanced_hud,
            fg_color="#0A1020",
            border_width=1,
            border_color="#818CF8",
            font=ctk.CTkFont(family="Consolas", size=10),
        )
        self.btn_more.grid(row=0, column=4, padx=3, pady=3, sticky="ew")

        self.clear_btn = ctk.CTkButton(
            shortcuts,
            text="Clear Log",
            command=self._clear_logs,
            fg_color="#0A1020",
            border_width=1,
            border_color="#818CF8",
            font=ctk.CTkFont(family="Consolas", size=10),
        )
        self.clear_btn.grid(row=0, column=5, padx=3, pady=3, sticky="ew")

        self.quit_btn = ctk.CTkButton(
            shortcuts,
            text="Quit",
            command=self._on_close,
            fg_color="#1F2937",
            hover_color="#7F1D1D",
            border_width=1,
            border_color="#00F0FF",
            font=ctk.CTkFont(family="Consolas", size=10),
        )
        self.quit_btn.grid(row=1, column=0, columnspan=6, padx=3, pady=6, sticky="ew")

        self._advanced_host = ctk.CTkFrame(cyber_wrap, fg_color=OBSIDIAN)
        self._advanced_host.grid(row=3, column=0, sticky="ew", pady=(8, 0))

        self.permission_frame = ctk.CTkFrame(
            shell,
            fg_color="#111827",
            border_width=1,
            border_color="#A855F7",
        )
        self.permission_label = ctk.CTkLabel(
            self.permission_frame,
            text="",
            font=ctk.CTkFont(family="Consolas", size=11),
            wraplength=APP_WIDTH - 80,
            justify="left",
        )
        self.permission_label.pack(padx=12, pady=8, anchor="w")
        perm_row = ctk.CTkFrame(self.permission_frame, fg_color="transparent")
        perm_row.pack(padx=12, pady=(0, 10))
        self.approve_btn = ctk.CTkButton(
            perm_row, text="Approve", width=100, command=lambda: self._finish_permission(True)
        )
        self.approve_btn.pack(side="left", padx=4)
        self.deny_btn = ctk.CTkButton(
            perm_row, text="Deny", width=100, command=lambda: self._finish_permission(False)
        )
        self.deny_btn.pack(side="left", padx=4)

        self._privacy_on = False
        self._ghost_on = False
        self._apply_lock_ui(auth_lock.is_locked())
        self._on_status("LOCKED" if auth_lock.is_locked() else "IDLE")
        self.after(16, self._pump_ui_queue)
        self.after(500, self._start_idle_watchdog)
        self._bind_idle_activity_listeners()
        self.bind("<Map>", self._on_window_mapped, add="+")
        self.after(350, self._run_deferred_startup_once)
        print("[DEBUG] JarvisWindow layout complete — awaiting visibility for background services")

    def _on_window_mapped(self, _event: object = None) -> None:
        self._run_deferred_startup_once()

    def _run_deferred_startup_once(self) -> None:
        """Start SQLite boot worker, telemetry, and mic agent only after the HUD is on screen."""
        if self._deferred_startup_done or not self.winfo_exists():
            return
        try:
            self.update_idletasks()
        except Exception:
            pass
        self._deferred_startup_done = True
        print("[DEBUG] Main window visible — starting isolated background services")
        from main import register_remote_target_hooks

        register_remote_target_hooks(self)
        try:
            from tools import ensure_jarvis_node_listener

            port_raw = (
                self.remote_auth_port_var.get().strip()
                if hasattr(self, "remote_auth_port_var")
                else "8765"
            )
            port = int(port_raw) if port_raw.isdigit() else 8765
            ensure_jarvis_node_listener(port)
        except Exception as exc:
            self._append_activity(f"[REMOTE] Listener deferred: {exc}")
        self._start_background_boot()
        self._start_hud_telemetry()

    def _on_titlebar_double_click(self, event) -> None:
        """Fast exit when double-clicking near the top window chrome."""
        if event.y_root - self.winfo_rooty() < 48:
            self._on_close()

    def _should_abort_task(self) -> bool:
        with self._abort_lock:
            return self._abort_current_task

    @property
    def abort_current_task(self) -> bool:
        with self._abort_lock:
            return self._abort_current_task

    @abort_current_task.setter
    def abort_current_task(self, value: bool) -> None:
        with self._abort_lock:
            self._abort_current_task = bool(value)

    def _on_cancel_task(self) -> None:
        from main import request_operational_abort

        self.abort_current_task = True
        request_operational_abort(self)
        self._touch_idle_clock()

    def _handle_task_abort(self) -> None:
        from main import clear_operational_abort

        self._stop_thinking_animation()
        self._put_stream_end_if_needed()
        self._console_busy = False
        self._refresh_console_controls()
        clear_operational_abort(self)
        self._on_status("IDLE")

    def _put_stream_end_if_needed(self) -> None:
        if self._stream_mark is not None:
            self.log_view.insert("end", "\n\n")
            self.log_view.see("end")
            self._stream_mark = None

    def _set_guidance(self, state: str) -> None:
        self._guidance_state = state
        if state in ("THINKING", "EXECUTING"):
            self._start_thinking_animation()
        else:
            self._stop_thinking_animation()
            text, color = GUIDANCE_BY_STATE.get(state, GUIDANCE_BY_STATE["IDLE"])
            self.guidance_label.configure(text=text, text_color=color)
        self._refresh_cancel_button()

    def _start_thinking_animation(self) -> None:
        self._stop_thinking_animation()
        self._thinking_anim_index = 0
        self._tick_thinking_animation()

    def _tick_thinking_animation(self) -> None:
        if self._guidance_state not in ("THINKING", "EXECUTING"):
            return
        frame = THINKING_ANIM_FRAMES[self._thinking_anim_index % len(THINKING_ANIM_FRAMES)]
        self._thinking_anim_index += 1
        self.guidance_label.configure(text=frame, text_color="#B026FF")
        self._thinking_anim_job = self.after(THINKING_ANIM_MS, self._tick_thinking_animation)

    def _stop_thinking_animation(self) -> None:
        if self._thinking_anim_job is not None:
            try:
                self.after_cancel(self._thinking_anim_job)
            except Exception:
                pass
            self._thinking_anim_job = None

    def _refresh_cancel_button(self) -> None:
        show = self._guidance_state in ("LISTENING", "THINKING")
        if show:
            self.cancel_task_btn.grid()
            self.cancel_task_btn.configure(state="normal")
        else:
            self.cancel_task_btn.configure(state="disabled")
            self.cancel_task_btn.grid_remove()

    def _start_hud_telemetry(self) -> None:
        from tools import start_hud_telemetry_monitor

        def on_sample(payload: dict) -> None:
            self._ui_queue.put(("telemetry_hud", payload))

        self._telemetry_stop = start_hud_telemetry_monitor(on_sample, interval_seconds=2.0)

    def _on_telemetry_hud(self, payload: dict) -> None:
        strained = bool(payload.get("strained"))
        if strained != self._cpu_strain:
            self._cpu_strain = strained
            self.universe_core.set_system_strain(strained)
        cpu = float(payload.get("cpu_percent", 0.0))
        if strained:
            self.subtitle.configure(
                text=f"SYSTEM STRAIN · CPU {cpu:.0f}% · nodes crimson"
            )
        elif self.cfg:
            self.subtitle.configure(text=f"NEURAL LINK · {self.cfg.get('gemini_model', '—')}")

    def _toggle_camera_connect(self) -> None:
        if self._camera_connect_active:
            self._stop_camera_feed()
            return
        source = self.camera_source_entry.get().strip()
        if not source:
            self._append_log("**Camera:** enter an IP, RTSP/MJPEG URL, or device index.")
            self.media_canvas.set_status("MISSING SOURCE")
            return
        self._start_camera_feed(source)

    def _start_camera_feed(self, source: str) -> None:
        from main import spawn_wifi_camera_pipeline

        self._stop_camera_feed()
        self.media_canvas.set_status("CONNECTING…")
        self.camera_connect_btn.configure(state="disabled")
        self._touch_idle_clock()

        def on_started(handle) -> None:
            self._ui_queue.put(("camera_started", handle))

        def on_frame(jpeg_bytes: bytes) -> None:
            self._ui_queue.put(("camera_frame", jpeg_bytes))

        def on_error(msg: str) -> None:
            self._ui_queue.put(("camera_error", msg))

        spawn_wifi_camera_pipeline(
            source=source,
            on_started=on_started,
            on_frame=on_frame,
            on_error=on_error,
        )

    def _stop_camera_feed(self) -> None:
        self._camera_connect_active = False
        if self._camera_handle is not None:
            try:
                self._camera_handle.stop()
            except Exception:
                pass
            self._camera_handle = None
        self.media_canvas.clear_feed()
        self.media_canvas.set_feed_live(False)
        self.camera_connect_btn.configure(text="CONNECT CAMERA", fg_color="#0C4A6E")
        self.camera_connect_btn.configure(state="normal")

    def _on_camera_started(self, handle) -> None:
        self._camera_handle = handle
        self._camera_connect_active = True
        self.media_canvas.set_feed_live(True)
        self.camera_connect_btn.configure(
            text="DISCONNECT",
            fg_color="#7F1D1D",
            state="normal",
        )
        self.media_canvas.set_status(f"LIVE · {handle.opened_source}")
        self._append_log(f"**Camera:** stream active → `{handle.opened_source}`")

    def _on_camera_error(self, message: str) -> None:
        self._append_log(f"**Camera:** {message}")
        self.media_canvas.set_status("SIGNAL LOST")
        self._stop_camera_feed()

    def _on_camera_frame(self, jpeg_bytes: bytes) -> None:
        if self._remote_stream_active:
            self.media_canvas.set_feed_live(True)
            self.media_canvas.set_status("REMOTE LIVE")
        self.media_canvas.render_jpeg_frame(jpeg_bytes)

    def _apply_latest_target_profile(self) -> None:
        import memory

        try:
            memory.ensure_db_ready()
            profile = memory.get_latest_target_profile()
        except Exception as exc:
            print(f"[DEBUG] target profile load skipped: {exc}")
            return
        if not profile:
            return
        if profile.get("node_ip"):
            self.remote_target_ip_var.set(profile["node_ip"])
        if profile.get("reference_identifier"):
            self.remote_device_ref_var.set(profile["reference_identifier"])
        if profile.get("auth_port"):
            self.remote_auth_port_var.set(profile["auth_port"])
        self.after(0, lambda: self._append_activity("[TARGET] Loaded latest device profile from SQLite."))

    def _on_remote_telemetry_snapshot(self) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock to capture telemetry snapshots.")
            return

        def work() -> None:
            from tools import request_telemetry_snapshot

            try:
                prefix = "node_snapshot" if self._remote_stream_active else "camera_snapshot"
                result = request_telemetry_snapshot(prefix=prefix)
                self._ui_queue.put(("activity", result))
            except Exception as exc:
                self._ui_queue.put(("activity", f"[TELEMETRY] Snapshot failed: {exc}"))

        _run_in_thread(work)

    def _on_toggle_audio_bridge(self) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock to use the audio bridge.")
            return
        ip, ref, _port = self._remote_target_fields()

        def work() -> None:
            from tools import (
                TARGET_NODE_OFFLINE_MSG,
                is_audio_bridge_active,
                resolve_remote_node_id,
                toggle_audio_bridge,
            )

            try:
                node_id = self._remote_target_node_id or resolve_remote_node_id(ip, ref)
                if not node_id:
                    self._ui_queue.put(("activity", TARGET_NODE_OFFLINE_MSG))
                    return
                msg = toggle_audio_bridge(node_id)
                active = is_audio_bridge_active()
                self._ui_queue.put(
                    ("audio_bridge_state", {"active": active, "message": msg})
                )
            except Exception as exc:
                self._ui_queue.put(("activity", f"[AUDIO] Bridge error: {exc}"))

        _run_in_thread(work)

    def _remote_target_fields(self) -> tuple[str, str, int]:
        ip = self.remote_target_ip_var.get().strip()
        ref = self.remote_device_ref_var.get().strip()
        port_raw = self.remote_auth_port_var.get().strip()
        try:
            port = int(port_raw) if port_raw else 8765
        except ValueError:
            port = 8765
        return ip, ref, port

    def _on_remote_handshake(self) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock to initialize remote handshake.")
            return
        ip, ref, port = self._remote_target_fields()
        self._touch_idle_clock()
        self.universe_core.set_background_operation(True, progress=0.2, label="Remote handshake")

        def work() -> None:
            from tools import initialize_remote_handshake, resolve_remote_node_id

            try:
                msg = initialize_remote_handshake(ip, ref, port)
                node_id = resolve_remote_node_id(ip, ref)
                self._ui_queue.put(("remote_handshake_done", {"message": msg, "node_id": node_id}))
            except Exception as exc:
                from tools import TARGET_NODE_OFFLINE_MSG

                self._ui_queue.put(
                    (
                        "remote_handshake_done",
                        {"message": f"{TARGET_NODE_OFFLINE_MSG}\n{exc}", "node_id": None},
                    )
                )

        _run_in_thread(work)

    def _on_remote_camera_stream(self) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock to stream remote camera.")
            return
        ip, ref, _port = self._remote_target_fields()

        def work() -> None:
            from tools import (
                TARGET_NODE_OFFLINE_MSG,
                resolve_remote_node_id,
                start_remote_camera_stream,
            )

            try:
                node_id = self._remote_target_node_id or resolve_remote_node_id(ip, ref)
                if not node_id:
                    self._ui_queue.put(("activity", TARGET_NODE_OFFLINE_MSG))
                    self._ui_queue.put(("remote_target_offline", TARGET_NODE_OFFLINE_MSG))
                    return
                self._ui_queue.put(
                    ("remote_stream_started", {"node_id": node_id, "ip": ip})
                )
                result = start_remote_camera_stream(node_id)
                if result.startswith("Error") or TARGET_NODE_OFFLINE_MSG in result:
                    self._ui_queue.put(("activity", result))
            except Exception:
                self._ui_queue.put(("remote_target_offline", TARGET_NODE_OFFLINE_MSG))

        self.universe_core.set_background_operation(True, progress=0.35, label="Remote camera")
        _run_in_thread(work)

    def _on_remote_explore_directories(self) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock to browse remote directories.")
            return
        ip, ref, _port = self._remote_target_fields()

        def work() -> None:
            from tools import (
                TARGET_NODE_OFFLINE_MSG,
                explore_remote_directories,
                resolve_remote_node_id,
            )

            try:
                node_id = self._remote_target_node_id or resolve_remote_node_id(ip, ref)
                if not node_id:
                    self._ui_queue.put(("activity", TARGET_NODE_OFFLINE_MSG))
                    return
                body = explore_remote_directories(node_id, ".")
                self._ui_queue.put(
                    ("log", f"### Remote directories ({ip})\n{body}")
                )
            except Exception as exc:
                self._ui_queue.put(
                    ("log", f"### Remote directories\n{TARGET_NODE_OFFLINE_MSG}\n{exc}")
                )
            finally:
                self._ui_queue.put(("universe_op", {"active": False, "progress": 1.0}))

        self.universe_core.set_background_operation(True, progress=0.25, label="Remote FS")
        _run_in_thread(work)

    def _on_remote_target_offline(self, message: str) -> None:
        from tools import TARGET_NODE_OFFLINE_MSG, stop_remote_camera_stream

        stop_remote_camera_stream()
        self._remote_stream_active = False
        self._remote_target_node_id = None
        self.media_canvas.set_feed_live(False)
        self.media_canvas.set_status("SIGNAL LOST")
        self.universe_core.set_background_operation(False, progress=0.0)
        line = message.strip() or TARGET_NODE_OFFLINE_MSG
        self._append_activity(line)

    def _start_background_boot(self) -> None:
        self._append_log("*Opening interface — loading services in background…*")

        def on_log(line: str) -> None:
            self._ui_queue.put(("activity", line))

        def on_ready(cfg: dict) -> None:
            self._ui_queue.put(("boot_ready", cfg))

        def on_failed(msg: str) -> None:
            self._ui_queue.put(("boot_failed", msg))

        start_boot_async(on_ready=on_ready, on_failed=on_failed, on_log=on_log)

    def _pump_ui_queue(self) -> None:
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "log":
                    self._append_log(str(payload))
                elif kind == "activity":
                    line = str(payload)
                    if "[⚠️ EXPOSURE ALERT]" in line:
                        self._flash_exposure_alert_banner(line)
                    else:
                        self._append_activity(line)
                elif kind == "exposure_alert":
                    self._flash_exposure_alert_banner(str(payload))
                elif kind == "status":
                    self._on_status(str(payload))
                    self._touch_idle_clock()
                elif kind == "lock":
                    self._on_lock_state(bool(payload))
                elif kind == "media":
                    self._start_media_render(payload)
                elif kind == "permission":
                    self._on_permission(str(payload))
                elif kind == "boot_ready":
                    self._on_boot_ready(payload)
                elif kind == "boot_failed":
                    self._on_boot_failed(str(payload))
                elif kind == "osint_done":
                    self._osint_busy = False
                    if hasattr(self, "btn_osint_execute"):
                        self.btn_osint_execute.configure(
                            state="normal" if not auth_lock.is_locked() else "disabled"
                        )
                elif kind == "security_done":
                    self._security_busy = False
                    self._set_shortcuts_enabled(not auth_lock.is_locked())
                    self.universe_core.set_background_operation(False, progress=1.0)
                elif kind == "agent_prepared":
                    payload = payload if isinstance(payload, dict) else {}
                    prepared = str(payload.get("text", ""))
                    is_final = bool(payload.get("final", False))
                    if self.worker is not None and prepared:
                        self.worker.submit_prepared_command(prepared, final=is_final)
                elif kind == "universe_op":
                    data = payload if isinstance(payload, dict) else {}
                    self.universe_core.set_background_operation(
                        bool(data.get("active", False)),
                        progress=float(data.get("progress", 0.0)),
                        label=str(data.get("label", "")),
                    )
                elif kind == "holographic_diagnostic":
                    if payload:
                        self._append_log(str(payload))
                elif kind == "listen_done":
                    pass
                elif kind == "telemetry_hud":
                    self._on_telemetry_hud(payload if isinstance(payload, dict) else {})
                elif kind == "grounding_cites":
                    if isinstance(payload, list):
                        for cite in payload:
                            if isinstance(cite, dict):
                                self._add_source_chip(
                                    str(cite.get("title") or cite.get("domain", "Source")),
                                    str(cite.get("url", "")),
                                )
                                self.media_canvas.add_source_citation(
                                    str(cite.get("domain", "source")),
                                    str(cite.get("url", "")),
                                )
                    self._touch_idle_clock()
                elif kind == "stream_start":
                    self._clear_sources_carousel()
                    if self._overview_renderer is not None:
                        self._overview_renderer.reset()
                    self._stream_mark = self.log_view.index("end-1c")
                    self._text_insert("\n", "ov_body")
                    self._text_insert("AI OVERVIEW\n", "ov_assistant_label")
                    self._text_insert("─" * 42 + "\n", "ov_divider")
                    self.log_view.see("end")
                    self._touch_idle_clock()
                elif kind == "stream_chunk":
                    if self._overview_renderer is not None:
                        self._overview_renderer.feed(str(payload))
                    else:
                        self.log_view.insert("end", str(payload))
                    self.log_view.see("end")
                elif kind == "stream_end":
                    if self._overview_renderer is not None:
                        self._overview_renderer.flush()
                    self._text_insert("\n" + "─" * 42 + "\n\n", "ov_divider")
                    self.log_view.see("end")
                    self._stream_mark = None
                    self._console_busy = False
                    self._refresh_console_controls()
                elif kind == "voice_level":
                    pass
                elif kind == "camera_frame":
                    self._on_camera_frame(payload if isinstance(payload, (bytes, bytearray)) else b"")
                elif kind == "camera_error":
                    self._on_camera_error(str(payload))
                elif kind == "remote_target_offline":
                    self._on_remote_target_offline(str(payload or ""))
                elif kind == "remote_handshake_done":
                    data = payload if isinstance(payload, dict) else {}
                    msg = str(data.get("message", ""))
                    node_id = data.get("node_id")
                    if node_id:
                        self._remote_target_node_id = str(node_id)
                    try:
                        import memory

                        ip, ref, port = self._remote_target_fields()
                        memory.upsert_target_profile(ip, ref, auth_port=port)
                    except Exception:
                        pass
                    self._append_log(f"### Remote handshake\n{msg}")
                    self._append_activity(msg.split("\n")[0][:160])
                    self.universe_core.set_background_operation(False, progress=1.0)
                elif kind == "audio_bridge_state":
                    data = payload if isinstance(payload, dict) else {}
                    active = bool(data.get("active"))
                    msg = str(data.get("message", ""))
                    self._audio_bridge_on = active
                    if hasattr(self, "remote_audio_bridge_btn"):
                        label = (
                            "DISABLE AUDIO BRIDGE"
                            if active
                            else "TOGGLE AUDIO BRIDGE"
                        )
                        self.remote_audio_bridge_btn.configure(
                            text=label,
                            fg_color="#1a4d2e" if active else "#2a2a2a",
                        )
                    if msg:
                        self._append_activity(msg[:200])
                elif kind == "remote_stream_started":
                    data = payload if isinstance(payload, dict) else {}
                    self._remote_stream_active = True
                    if data.get("node_id"):
                        self._remote_target_node_id = str(data["node_id"])
                    ip = str(data.get("ip", "remote"))
                    self.media_canvas.set_feed_live(True)
                    self.media_canvas.set_status(f"REMOTE · {ip}")
                    self._append_log(f"**Remote camera:** streaming from `{ip}`")
                elif kind == "camera_started":
                    self._on_camera_started(payload)
                elif kind == "task_aborted":
                    self._handle_task_abort()
                elif kind == "clear_abort":
                    from main import clear_operational_abort

                    clear_operational_abort(self)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(16, self._pump_ui_queue)

    def _on_boot_ready(self, cfg: dict) -> None:
        self.cfg = cfg
        self.subtitle.configure(text=f"NEURAL LINK · {cfg.get('gemini_model', '—')}")
        self.worker = AgentWorker(cfg, self._ui_queue)
        self.worker.set_should_abort(self._should_abort_task)
        self.worker.start()
        self.talk_btn.configure(state="normal")
        self._set_shortcuts_enabled(not auth_lock.is_locked())
        self._refresh_console_controls()
        telemetry.log_activity("Background boot complete — voice agent online")
        self._append_log("*Core services loaded. Click **Talk** to begin.*")

    def _on_boot_failed(self, message: str) -> None:
        self.subtitle.configure(text="BOOT PARTIAL")
        self._append_log(f"**Boot:** {message}")

    def _toggle_advanced_hud(self) -> None:
        if not self._advanced_built:
            self._build_advanced_hud()
            self._advanced_built = True
            self.btn_more.configure(text="Hide Tools")
        else:
            for child in self._advanced_host.winfo_children():
                child.destroy()
            self._advanced_built = False
            self.btn_more.configure(text="More Tools")

    def _build_advanced_hud(self) -> None:
        frame = ctk.CTkFrame(
            self._advanced_host,
            fg_color="#0A1020",
            border_width=1,
            border_color="#00F0FF",
        )
        frame.pack(fill="x", pady=6)
        ctk.CTkLabel(
            frame,
            text="TARGET INVESTIGATION MATRIX",
            font=ctk.CTkFont(family="Consolas", size=9, weight="bold"),
            text_color="#F59E0B",
        ).pack(anchor="w", padx=8, pady=(8, 4))
        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=8)
        self.osint_type = ctk.CTkComboBox(row, values=["Name", "Email", "Phone Number"], width=120)
        self.osint_type.pack(side="left", padx=4)
        self.osint_query = ctk.CTkEntry(row, placeholder_text="OSINT query…")
        self.osint_query.pack(side="left", fill="x", expand=True, padx=4)
        self.btn_osint_execute = ctk.CTkButton(row, text="OSINT", width=72, command=self._run_osint_query)
        self.btn_osint_execute.pack(side="left", padx=4)
        self.osint_ghost_status = ctk.CTkLabel(
            frame,
            text="",
            font=ctk.CTkFont(size=10),
            text_color="#E879F9",
        )
        self.osint_ghost_status.pack(anchor="w", padx=10, pady=(0, 8))
        self._refresh_ghost_button()

    def _set_shortcuts_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in (
            self.privacy_btn,
            self.ghost_btn,
            self.btn_audit_network,
            self.btn_more,
        ):
            btn.configure(state=state)
        if not enabled:
            if privacy_mode.is_privacy_mode_active():
                privacy_mode.set_privacy_mode(False)
                self._refresh_privacy_button()
            if ghost_mode.is_ghost_mode_active():
                ghost_mode.set_ghost_mode(False)
                self._refresh_ghost_button()

    def _refresh_privacy_button(self) -> None:
        active = privacy_mode.is_privacy_mode_active()
        self._privacy_on = active
        self.privacy_btn.configure(
            text="Force Offline ✓" if active else "Force Offline",
            border_color="#F59E0B" if active else "#818CF8",
        )

    def _refresh_ghost_button(self) -> None:
        active = ghost_mode.is_ghost_mode_active()
        self._ghost_on = active
        self.ghost_btn.configure(
            text="Ghost Mode ✓" if active else "Ghost Mode",
            border_color="#C026D3" if active else "#818CF8",
        )
        if hasattr(self, "osint_ghost_status"):
            self.osint_ghost_status.configure(
                text=(
                    "ANONYMOUS PASSTHROUGH ROUTING OPERATIONAL - IDENTITY SHIELDED"
                    if active
                    else ""
                )
            )

    def _toggle_ghost(self) -> None:
        if auth_lock.is_locked():
            self._refresh_ghost_button()
            return
        ghost_mode.set_ghost_mode(not ghost_mode.is_ghost_mode_active())
        self._refresh_ghost_button()
        if ghost_mode.is_ghost_mode_active():
            self._append_activity(
                "[GHOST MODE] Active — .onion and leak OSINT requests route via Tor SOCKS5."
            )
        else:
            self._append_activity("[GHOST MODE] Disabled — standard egress restored.")

    def _toggle_privacy(self) -> None:
        if auth_lock.is_locked():
            self._refresh_privacy_button()
            return
        privacy_mode.set_privacy_mode(not privacy_mode.is_privacy_mode_active())
        self._refresh_privacy_button()
        if privacy_mode.is_privacy_mode_active():
            self._append_log("**Privacy Mode:** Cloud inference disabled. Using local Ollama only.")
        else:
            self._append_log("**Privacy Mode:** OFF — Gemini available when online.")

    def _start_media_render(self, items: list) -> None:
        if not items:
            return
        from media_renderer import load_media_batch_async

        telemetry.log_activity("Media renderer thread started")

        def on_item(_index: int, payload: dict) -> None:
            title = payload.get("title") or "Visual"
            self._ui_queue.put(("log", f"**Canvas:** {title} ready"))

        load_media_batch_async(
            items,
            on_item=on_item,
            on_error=lambda msg: telemetry.log_activity(msg),
        )

    def _run_osint_query(self) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock Jarvis to run OSINT queries.")
            return
        if not self._advanced_built:
            self._build_advanced_hud()
            self._advanced_built = True
        query = self.osint_query.get().strip()
        if not query or self._osint_busy:
            return
        type_label = self.osint_type.get().lower()
        if "email" in type_label:
            target_type = "email"
        elif "phone" in type_label:
            target_type = "phone"
        else:
            target_type = "name"
        self._osint_busy = True
        self.btn_osint_execute.configure(state="disabled")
        self._on_status("EXECUTING")

        def work() -> None:
            from tools import (
                PHONE_EXPOSURE_ALERT_MSG,
                format_phone_number,
                osint_report_to_visuals,
                run_osint_lookup,
                run_target_investigation_matrix_phone,
            )

            if target_type == "phone":
                formatted = format_phone_number(query) or query
                self._ui_queue.put(
                    ("activity", f"[MATRIX] Passive registry trace → {formatted}")
                )
                matrix = run_target_investigation_matrix_phone(formatted)
                overview = (matrix.get("overview_markdown") or "").strip()
                report = matrix.get("osint_report") or ""
                if ghost_mode.is_ghost_mode_active():
                    report = (
                        "ANONYMOUS PASSTHROUGH ROUTING OPERATIONAL - IDENTITY SHIELDED\n"
                        "(Passive footprinting only — local IP not sent to remote registries.)\n\n"
                        + report
                    )
                if matrix.get("breach", {}).get("exposed"):
                    self._ui_queue.put(("exposure_alert", PHONE_EXPOSURE_ALERT_MSG))
                if overview:
                    self._ui_queue.put(("log", overview))
            else:
                report = run_osint_lookup(target_type, query)

            visuals = osint_report_to_visuals(
                report,
                target_type=target_type,
                query=query if target_type != "phone" else (format_phone_number(query) or query),
            )
            self._ui_queue.put(("media", visuals))
            self._ui_queue.put(("log", f"### OSINT Investigation\n```\n{report}\n```"))
            self._ui_queue.put(("status", "LOCKED" if auth_lock.is_locked() else "IDLE"))
            self._ui_queue.put(("osint_done", None))

        _run_in_thread(work)

    def _run_security_macro(self, action: str) -> None:
        if auth_lock.is_locked():
            self._append_log("**Access Denied** — unlock Jarvis to run security audits.")
            return
        target_ip = ""
        if action == "ports":
            from tools import _local_ipv4

            text = simpledialog.askstring(
                "Port scan",
                "Target IP:",
                initialvalue=_local_ipv4() or "192.168.1.1",
                parent=self,
            )
            if not text or not text.strip():
                return
            target_ip = text.strip()
        if self._security_busy:
            return
        self._security_busy = True
        self._set_shortcuts_enabled(False)
        self._on_status("EXECUTING")

        def work() -> None:
            from tools import (
                analyze_wifi_traffic_snapshot,
                audit_network_vulnerabilities,
                simulate_payload_delivery,
            )

            try:
                if action == "network":
                    title, body = (
                        "LAN Vulnerability Audit",
                        audit_network_vulnerabilities(""),
                    )
                elif action == "ports":
                    title, body = (
                        "Defensive Target Probe",
                        simulate_payload_delivery(target_ip),
                    )
                elif action == "wifi":
                    title, body = "Wifi Traffic Analyzer", analyze_wifi_traffic_snapshot()
                else:
                    title, body = "Security Audit", "Unknown security macro."
            except Exception as exc:
                from tools import format_network_diagnostic

                title, body = "Security Audit", format_network_diagnostic(
                    f"Security macro ({action})", exc
                )
            self._ui_queue.put(("log", f"### {title}\n{body}"))
            self._ui_queue.put(("status", "LOCKED" if auth_lock.is_locked() else "IDLE"))
            self._ui_queue.put(("security_done", None))

        _run_in_thread(work)

    def _apply_lock_ui(self, locked: bool) -> None:
        if locked:
            self.lock_overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        else:
            self.lock_overlay.place_forget()

    def _on_lock_state(self, locked: bool) -> None:
        self._apply_lock_ui(locked)
        self._set_shortcuts_enabled(not locked)
        self._on_status("LOCKED" if locked else "IDLE")
        self._refresh_console_controls()

    def _text_insert(self, text: str, tag: str | None = None) -> None:
        widget = self.log_view._textbox
        if tag:
            widget.insert("end", text, tag)
        else:
            widget.insert("end", text)

    def _clear_sources_carousel(self) -> None:
        self._source_chip_keys.clear()
        for child in self.sources_carousel.winfo_children():
            child.destroy()
        self._sources_placeholder = ctk.CTkLabel(
            self.sources_carousel,
            text="Grounded sources will appear here",
            font=ctk.CTkFont(family="Consolas", size=9),
            text_color="#475569",
        )
        self._sources_placeholder.pack(side="left", padx=8, pady=8)

    def _open_source_url(self, url: str) -> None:
        link = (url or "").strip()
        if not link:
            return
        try:
            from tools import open_browser

            open_browser(link)
            telemetry.log_activity(f"[SOURCE] Opened in browser: {link}")
        except Exception as exc:
            self._append_activity(f"[SOURCE] Could not open link: {exc}")
        self._touch_idle_clock()

    def _add_source_chip(self, title: str, url: str) -> None:
        link = (url or "").strip()
        if not link:
            return
        key = link.lower()
        if key in self._source_chip_keys:
            return
        self._source_chip_keys.add(key)
        if getattr(self, "_sources_placeholder", None) is not None:
            try:
                self._sources_placeholder.destroy()
            except Exception:
                pass
            self._sources_placeholder = None
        label = (title or "Source").strip()[:48]
        chip = ctk.CTkButton(
            self.sources_carousel,
            text=label,
            width=min(max(len(label) * 9, 72), 180),
            height=32,
            fg_color="#0F172A",
            hover_color="#1E3A5F",
            border_width=1,
            border_color="#00F0FF",
            text_color="#E2E8F0",
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            corner_radius=16,
            command=lambda u=link: self._open_source_url(u),
        )
        chip.pack(side="left", padx=4, pady=6)

    def _append_activity(self, line: str) -> None:
        self.log_view.insert("end", line + "\n")
        self.log_view.see("end")

    def _flash_exposure_alert_banner(self, message: str) -> None:
        from tools import PHONE_EXPOSURE_ALERT_MSG

        text = (message or PHONE_EXPOSURE_ALERT_MSG).strip()
        widget = self.log_view._textbox
        if self._exposure_flash_job is not None:
            try:
                self.after_cancel(self._exposure_flash_job)
            except Exception:
                pass
            self._exposure_flash_job = None
        widget.insert("end", text + "\n", "exposure_alert")
        self._exposure_flash_mark = widget.index("end-2l linestart")
        self._exposure_flash_on = True
        self.log_view.see("end")

        def _tick() -> None:
            if not self.winfo_exists() or self._exposure_flash_mark is None:
                return
            end = widget.index(f"{self._exposure_flash_mark} lineend")
            widget.tag_remove("exposure_alert", self._exposure_flash_mark, end)
            widget.tag_remove("exposure_alert_dim", self._exposure_flash_mark, end)
            tag = "exposure_alert_dim" if self._exposure_flash_on else "exposure_alert"
            widget.tag_add(tag, self._exposure_flash_mark, end)
            self._exposure_flash_on = not self._exposure_flash_on
            self._exposure_flash_job = self.after(480, _tick)

        self._exposure_flash_job = self.after(480, _tick)
        self.after(12000, self._stop_exposure_alert_flash)

    def _stop_exposure_alert_flash(self) -> None:
        if self._exposure_flash_job is not None:
            try:
                self.after_cancel(self._exposure_flash_job)
            except Exception:
                pass
            self._exposure_flash_job = None
        widget = self.log_view._textbox
        if self._exposure_flash_mark is not None:
            end = widget.index(f"{self._exposure_flash_mark} lineend")
            widget.tag_remove("exposure_alert_dim", self._exposure_flash_mark, end)
            widget.tag_add("exposure_alert", self._exposure_flash_mark, end)
        self._exposure_flash_mark = None

    def _clear_logs(self) -> None:
        self.log_view.delete("1.0", "end")

    def _append_log(self, markdown: str) -> None:
        text = (markdown or "").strip()
        if text.startswith("### You"):
            body = text.replace("### You", "", 1).strip()
            self._text_insert("\n", "ov_body")
            self._text_insert("You\n", "ov_user_label")
            render_overview_markdown(self.log_view._textbox, body)
            self._text_insert("\n", "ov_body")
        elif text.startswith("### JARVIS"):
            body = text.replace("### JARVIS", "", 1).strip()
            self._text_insert("\n", "ov_body")
            self._text_insert("JARVIS\n", "ov_assistant_label")
            render_overview_markdown(self.log_view._textbox, body)
            self._text_insert("\n", "ov_body")
        else:
            render_overview_markdown(self.log_view._textbox, text)
            self._text_insert("\n", "ov_body")
        self.log_view.see("end")

    def _touch_idle_clock(self) -> None:
        self._last_user_activity = time.monotonic()

    def _bind_idle_activity_listeners(self) -> None:
        self.bind_all("<KeyPress>", self._on_global_user_activity, add="+")
        self.bind_all("<Button-1>", self._on_global_user_activity, add="+")

    def _on_global_user_activity(self, _event=None) -> None:
        self._touch_idle_clock()

    def _start_idle_watchdog(self) -> None:
        self._idle_watchdog_tick()

    def _idle_watchdog_tick(self) -> None:
        if not self.winfo_exists():
            return
        if (
            self._idle_cleanup_armed
            and time.monotonic() - self._last_user_activity >= IDLE_CLEANUP_SECONDS
        ):
            self._perform_idle_cleanup()
            self._touch_idle_clock()
        self.after(1000, self._idle_watchdog_tick)

    def _perform_idle_cleanup(self) -> None:
        self.media_canvas.clear_idle_clutter()
        self._clear_sources_carousel()
        self.console_var.set("")
        self._append_activity("[IDLE] Cleared canvas citations and console after 5 min idle.")

    def _copy_grounding_source(self, url: str) -> None:
        link = (url or "").strip()
        if not link:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(link)
            self.update_idletasks()
        except Exception:
            pass
        self._append_activity("[CLIPBOARD] Copied source link to clipboard.")
        self._touch_idle_clock()

    def _on_status(self, state: str) -> None:
        self.universe_core.set_jarvis_state(state)
        self.status_label.configure(text=STATUS_LABELS.get(state, state))
        self._set_guidance(state)
        busy = state in ("LISTENING", "THINKING", "SPEAKING", "EXECUTING")
        if self.worker:
            if busy or auth_lock.is_locked():
                self.talk_btn.configure(state="disabled")
            else:
                self.talk_btn.configure(state="normal")
        self.talk_btn.configure(text="Talk (Unlock)" if state == "LOCKED" else "Talk")
        self._refresh_console_controls()

    def _refresh_console_controls(self) -> None:
        booted = self.worker is not None and self.cfg is not None
        busy = self._console_busy or (
            self.worker is not None
            and self.worker._last_status
            in ("LISTENING", "THINKING", "SPEAKING", "EXECUTING")
        )
        enabled = booted and not auth_lock.is_locked() and not busy
        state = "normal" if enabled else "disabled"
        self.console_entry.configure(state=state)
        self.console_execute_btn.configure(state=state)

    def _on_console_execute(self) -> None:
        from main import orchestrate_dashboard_text_command

        text = self.console_var.get()
        if not text.strip():
            return
        self.console_var.set("")
        self._touch_idle_clock()
        orchestrate_dashboard_text_command(self, text)

    def _on_talk(self) -> None:
        from main import clear_operational_abort

        self._touch_idle_clock()
        clear_operational_abort(self)
        if self.worker:
            self.worker.request_listen()

    def _on_permission(self, command: str) -> None:
        self._on_status("THINKING")
        self.permission_label.configure(text=f"Permission required:\n`{command}`")
        self.permission_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 10))

    def _finish_permission(self, granted: bool) -> None:
        self.permission_frame.grid_forget()
        if self.worker:
            self.worker.deliver_permission(granted)

    def _on_close(self) -> None:
        from main import register_grounding_citation_sink
        from sync_monitor import stop_offline_sync_monitor
        from tools import stop_audio_bridge, stop_remote_camera_stream

        stop_remote_camera_stream()
        stop_audio_bridge()
        register_grounding_citation_sink(None)

        if self._telemetry_stop is not None:
            self._telemetry_stop.set()
        self._stop_camera_feed()
        stop_offline_sync_monitor()
        if self.worker:
            self.worker.stop()
        self.destroy()


def play_initialization_success_greeting() -> None:
    from audio_handler import play_audio_response
    from config import load_gemini_api_key, tts_settings

    try:
        api_key = load_gemini_api_key(required=False)
    except Exception:
        api_key = None
    tts = tts_settings()
    play_audio_response(
        "Initialization successful, sir. Systems armed and locked.",
        api_key=api_key,
        tts_engine=str(tts["tts_engine"]),
        tts_lang=tts["tts_lang"],
        gemini_tts_model=str(tts["gemini_tts_model"]),
        gemini_voice=str(tts["gemini_voice"]),
    )


def play_post_login_welcome() -> None:
    from audio_handler import play_audio_response
    from brain import build_unlock_welcome_message
    from config import load_gemini_api_key, tts_settings

    try:
        api_key = load_gemini_api_key(required=False)
    except Exception:
        api_key = None
    tts = tts_settings()
    message = build_unlock_welcome_message()
    play_audio_response(
        message,
        api_key=api_key,
        tts_engine=str(tts["tts_engine"]),
        tts_lang=tts["tts_lang"],
        gemini_tts_model=str(tts["gemini_tts_model"]),
        gemini_voice=str(tts["gemini_voice"]),
    )


def _run_jarvis_auth_shell() -> bool:
    """
    Single 1000×650 auth window: registration → unlock layer → dashboard.
    """
    print("[DEBUG] _run_jarvis_auth_shell() start")
    import customtkinter as ctk

    from window_shell import APP_WIDTH, OBSIDIAN, configure_standard_window

    result = {"ok": False}
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")

    root = ctk.CTk(fg_color=OBSIDIAN)
    configure_standard_window(root, title="JARVIS — Secure Access")

    shell = ctk.CTkFrame(root, fg_color=OBSIDIAN, corner_radius=0)
    shell.pack(fill="both", expand=True)
    body = ctk.CTkFrame(shell, fg_color=OBSIDIAN)
    body.pack(expand=True)

    pin_var = ctk.StringVar()
    status = ctk.CTkLabel(
        body,
        text="",
        font=ctk.CTkFont(family="Consolas", size=11),
        text_color="#F87171",
        wraplength=APP_WIDTH - 120,
        justify="center",
    )
    heading = ctk.CTkLabel(
        body,
        font=ctk.CTkFont(family="Consolas", size=16, weight="bold"),
        text_color="#00F0FF",
        wraplength=APP_WIDTH - 120,
        justify="center",
    )
    entry = ctk.CTkEntry(
        body,
        placeholder_text="••••••",
        show="•",
        textvariable=pin_var,
        width=280,
        height=42,
        font=ctk.CTkFont(family="Consolas", size=18),
        border_color="#00F0FF",
        justify="center",
    )
    action_btn = ctk.CTkButton(
        body,
        width=200,
        height=40,
        font=ctk.CTkFont(family="Consolas", weight="bold"),
        fg_color="#1565C0",
        hover_color="#1E88FF",
        border_width=1,
        border_color="#00F0FF",
    )

    mode = {"setup": not memory.has_registered_user()}

    def digits_only(raw: str) -> str:
        return "".join(ch for ch in raw if ch.isdigit())[:6]

    def on_pin_change(*_args: object) -> None:
        cleaned = digits_only(pin_var.get())
        if cleaned != pin_var.get():
            pin_var.set(cleaned)

    pin_var.trace_add("write", on_pin_change)

    def layout(mode_setup: bool) -> None:
        for child in body.winfo_children():
            child.pack_forget()
        heading.configure(
            text=(
                "Initialize Jarvis: Set 6-Digit Password"
                if mode_setup
                else "Enter 6-Digit Password to Unlock"
            )
        )
        heading.pack(pady=(48, 20))
        entry.pack(pady=8)
        status.pack(pady=(8, 4))
        action_btn.configure(text="SAVE" if mode_setup else "UNLOCK")
        action_btn.pack(pady=16)
        pin_var.set("")
        status.configure(text="")
        entry.focus_set()

    def submit() -> None:
        pin = digits_only(pin_var.get())
        if len(pin) != 6:
            status.configure(text="Password must be exactly 6 digits.")
            return
        if mode["setup"]:
            try:
                memory.set_jarvis_pin(pin)
            except ValueError as exc:
                status.configure(text=str(exc))
                return
            auth_lock.lock()
            mode["setup"] = False
            layout(mode_setup=False)
            status.configure(
                text="Password saved. Confirm to unlock.",
                text_color="#94A3B8",
            )
            return
        if memory.verify_jarvis_pin(pin):
            auth_lock.unlock()
            result["ok"] = True
            root.quit()
        else:
            status.configure(text="Incorrect password.", text_color="#F87171")
            try:
                import winsound

                winsound.MessageBeep(winsound.MB_ICONHAND)
            except Exception:
                pass

    action_btn.configure(command=submit)
    entry.bind("<Return>", lambda _event: submit())

    layout(mode_setup=mode["setup"])
    print("[DEBUG] Auth shell entering mainloop (primary thread)")
    root.mainloop()
    print("[DEBUG] Auth shell mainloop exited")
    try:
        root.destroy()
    except Exception:
        pass
    return bool(result["ok"])


def run_gui() -> None:
    import threading

    print("[DEBUG] run_gui() entered")
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("run_gui() must run on the primary thread.")

    import customtkinter as ctk

    print("[DEBUG] Ensuring SQLite ready for auth gate (main thread)")
    try:
        memory.ensure_db_ready()
    except Exception as exc:
        print(f"[DEBUG] SQLite init failed: {exc}")
        raise

    auth_lock.lock()

    if not _run_jarvis_auth_shell():
        print("[DEBUG] Auth cancelled or failed — exiting run_gui")
        return

    print("[DEBUG] Auth OK — building main dashboard")
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")
    app = JarvisWindow()
    print("[DEBUG] Main window instantiated successfully")
    app.update_idletasks()
    app.deiconify()
    app.lift()
    app.focus_force()

    def _welcome_worker() -> None:
        try:
            play_post_login_welcome()
        except Exception as exc:
            print(f"[DEBUG] Welcome TTS worker error: {exc}")

    threading.Thread(target=_welcome_worker, name="jarvis-welcome-tts", daemon=True).start()
    print("[DEBUG] Entering mainloop on primary thread")
    app.mainloop()
    print("[DEBUG] Main dashboard mainloop exited")
