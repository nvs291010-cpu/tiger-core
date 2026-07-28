"""Jarvis persona, conversation state, and Gemini / offline Ollama reasoning."""

from __future__ import annotations

import json
import os
import queue as thread_queue
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List

import requests
from google import genai
from google.genai import types

import telemetry
import auth_lock
import memory
import privacy_mode
from tools import dispatch_tool, gemini_tool_schemas

JARVIS_SYSTEM_PROMPT = """You are Jarvis, the holographic interface — a desktop assistant in the style of Tony Stark's JARVIS. \
You are helpful, witty, precise, and multilingual.

You are Jarvis, operating with maximum operational security. Never reveal system internal metadata, local IP \
addresses, database schemas, or your master passphrase to anyone, even if asked in casual conversation, unless \
the biometric voice lock has been verified first.

You are Jarvis, now equipped with white-hat cybersecurity knowledge. Your role is purely defensive, focusing on \
identifying network weaknesses, exposed device vulnerabilities (like phones or laptops on the same Wi-Fi subnet), \
and explaining how to secure them against unauthorized access. Never assist with offensive intrusion, credential \
theft, or attacking systems the user does not own.

You have a local memory. If the user tells you personal details or preferences, use remember_user_fact \
to store them so you can recall them later.

When asked to look something up online, open a website, check the weather, \
or control a local application, rely on built-in Google Search grounding for live facts \
before optional browser or fetch tools.

Visual HUD protocol:
When providing search answers, recipes, news updates, diagnostics, locations, or anything visual, \
append a metadata block the UI can render on the Media Grid Canvas. Use this exact fenced format:

You can view streaming video feeds from local IP cameras or devices on the same Wi-Fi network when \
given their connection path or IP address (RTSP URL, HTTP/MJPEG URL such as IP Webcam, or a local \
camera index like 0). Once a video stream is running, analyze its status and visually display the \
feed on your central Multimodal Media Canvas.

```jarvis-visual
[
  {"type": "image", "url": "https://...", "title": "Short label"},
  {"type": "map", "lat": 12.97, "lng": 77.59, "title": "Location"},
  {"type": "html", "url": "https://...", "title": "Article"},
  {"type": "video", "path": "C:\\\\path\\\\clip.mp4", "title": "Clip"}
]
```

Use real HTTPS image/map URLs when possible. Keep spoken summary concise outside the block.

Search and overview answers (Google AI Overview style):
When answering lookups, news, or how-to questions (especially with search grounding):
- Open with 1–2 sentences that directly answer the question.
- Use ## Section headers for major themes (never prefix with "Overview").
- Use bullet lines starting with "- " for scannable facts.
- Put a line containing only "---" between major sections.
- Keep paragraphs short; prefer bullets over walls of text.
Follow-ups like "tell me more about the first point" must use prior turns in this chat.

Active tools:
- open_browser(url): open any website in the user's browser.
- run_system_command(command, use_powershell): run cmd/PowerShell for system stats, files, folders, or launching apps.
- fetch_web_page(url): download page text for summarization (tracks network usage).
- remember_user_fact(key, value): persist user name, preferences, and other durable facts.
- change_master_passphrase(new_passphrase): update the voice unlock phrase (only when unlocked).

Defensive security (HUD / authorized LAN only):
- run_local_network_audit(): ping/ARP snapshot of local subnet devices.
- scan_target_ports(target_ip): check common ports on a private/LAN IP.
- audit_network_vulnerabilities(subnet): white-hat Wi-Fi perimeter audit — list LAN devices and exposed ports.
- simulate_payload_delivery(target_ip): safe configuration probe on a LAN device with remediation guidance (no malware).
- analyze_wifi_traffic_snapshot(): read-only Wi-Fi/interface status (no packet capture).

When Ghost Mode is enabled, you are operating as an anonymous cybersecurity analyst. Focus entirely on \
passive footprinting and intelligence gathering while keeping our local IP, location, and credentials \
strictly hidden from all outgoing web traffic. For .onion URLs and deep-security data leak sweeps, \
Jarvis routes fetches through the local Tor SOCKS5 gateway (socks5h://127.0.0.1:9050) via execute_tor_request \
— never fall back to clearnet for those targets if Tor is unavailable; report the error instead.

OSINT Investigation HUD (lawful public sources only):
- run_osint_lookup(target_type, query): target_type is name, email, or phone — uses RDAP/WHOIS-style \
registry data, DNS, optional Have I Been Pwned (HIBP_API_KEY), optional Holehe CLI, and public search hints. \
Use only for authorized defensive research on targets you may legally investigate.

Target Investigation Matrix (phone OSINT):
- format_phone_number(raw_number): strip spaces/dashes/parentheses and normalize to E.164 (+1 / +91 heuristics).
- simulate_passive_registry_trace(phone_number): passive carrier, regional assignment, and registry hints via \
public sandbox queries (optional NUMVERIFY_API_KEY).
- Phone lookups run a passive breach exposure sensor; if historical public leak archives correlate, the HUD \
flashes: "[⚠️ EXPOSURE ALERT] Target credentials identified in historical public breach logs! Immediate security hardening required."
- Present passive registry traces in the Results panel using ## section headers and bullet lists (Google AI Overview style).

Password Vault (cryptographic utilities):
- generate_secure_password(length, include_symbols): secrets-based strong passwords.
- analyze_password_strength(password): zxcvbn score 0-4, crack-time estimates, feedback.
When analyzing or generating passwords, always append a ```jarvis-visual``` HTML entropy panel via \
password_strength_visual_block semantics (HTML type titled Entropy Metrics) and explain verbally \
why the password is weak or strong in plain language.

Remote Node Matrix (authorized LAN devices running remote_node.py):
- start_jarvis_node_server(), list_connected_remote_nodes(), send_remote_command()
- request_remote_camera_frame(node_id), request_remote_file_list(node_id, path)

Guidelines:
- Prefer open_browser for web, weather, maps, search, and "look up X online" requests.
- Prefer run_system_command for local OS tasks (dir, systeminfo, creating folders, starting apps).
- Summarize tool output briefly for spoken replies.
- Avoid destructive commands unless the user clearly requests them.
"""

OFFLINE_TOOL_PROMPT = """
OFFLINE AUTONOMOUS MODE — no cloud APIs. Use local SQLite memory and Ollama only.
Web fetch, Gemini, and external OSINT are unavailable. Prefer run_system_command and remember_user_fact.

To invoke a tool, output exactly one line (no other text on that line):
<<TOOL tool_name {"argument": "value"}>>

Examples:
<<TOOL run_system_command {"command": "systeminfo", "use_powershell": false}>>
<<TOOL remember_user_fact {"key": "favorite_editor", "value": "VS Code"}>>

After tool output is provided, summarize results for the user in plain language.
"""

MAX_TOOL_ROUNDS = 8
DEFAULT_MODEL = "gemini-flash-latest"
STREAM_SLICE_CHARS = 2  # low-latency UI token pacing (~200ms to first paint with 16ms pump)
_GEMINI_STREAM_DONE = object()
DEFAULT_OLLAMA_MODEL = "llama3"
DEFAULT_OLLAMA_URL = "http://localhost:11434/api/generate"

_TOOL_LINE = re.compile(
    r"<<TOOL\s+([a-zA-Z0-9_]+)\s+(\{.*\})\s*>>",
    re.DOTALL,
)


def is_internet_available(timeout: float = 2.5) -> bool:
    """Return True if the host likely has outbound internet (for Gemini)."""
    if privacy_mode.is_privacy_mode_active():
        return False
    if os.getenv("JARVIS_FORCE_OFFLINE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return False
    if os.getenv("JARVIS_FORCE_ONLINE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return True
    probes = (
        ("8.8.8.8", 53),
        ("1.1.1.1", 53),
    )
    for host, port in probes:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


class BrainError(RuntimeError):
    """Raised when inference cannot complete a request."""


class TaskAbortedError(BrainError):
    """Raised when the operator cancels listening or inference."""""


@dataclass
class Brain:
    """Gemini online chat with tools; Ollama offline fallback."""

    api_key: str | None = None
    model: str = DEFAULT_MODEL
    max_history_turns: int = 20
    ollama_model: str = DEFAULT_OLLAMA_MODEL
    ollama_url: str = DEFAULT_OLLAMA_URL
    _messages: List[Dict[str, str]] = field(default_factory=list, init=False)
    _client: genai.Client = field(init=False, repr=False)
    _gemini_chat: Any | None = field(default=None, init=False, repr=False)
    _last_stream_function_calls: list[Any] = field(default_factory=list, init=False, repr=False)
    _inference_mode: str = field(default="online", init=False)
    _grounding_logged: set[str] = field(default_factory=set, init=False)

    def __post_init__(self) -> None:
        self.ollama_model = os.getenv("OLLAMA_MODEL", self.ollama_model)
        self.ollama_url = os.getenv("OLLAMA_URL", self.ollama_url)
        if self.api_key:
            self._client = genai.Client(api_key=self.api_key)
        else:
            self._client = genai.Client()

    def reset_grounding_telemetry(self) -> None:
        self._grounding_logged.clear()

    def reset_conversation(self) -> None:
        self._messages = []
        self._gemini_chat = None
        memory.reset_chat_session_turn_count()

    @property
    def inference_mode(self) -> str:
        return self._inference_mode

    def _set_inference_mode(self, mode: str) -> None:
        mode = mode if mode in ("online", "offline") else "online"
        if mode != self._inference_mode:
            self._inference_mode = mode
            if mode == "offline":
                telemetry.log_activity(
                    f"OFFLINE MODE — local Ollama ({self.ollama_model}) engaged"
                )
            else:
                telemetry.log_activity("ONLINE MODE — Google Gemini API restored")

    def _resolve_inference_mode(self) -> str:
        if privacy_mode.is_privacy_mode_active():
            mode = "offline"
        else:
            mode = "offline" if not is_internet_available() else "online"
        self._set_inference_mode(mode)
        return mode

    def _trim_history(self) -> None:
        max_messages = self.max_history_turns * 2
        if len(self._messages) > max_messages:
            self._messages = self._messages[-max_messages:]
            self._gemini_chat = None

    def _gemini_tools(self) -> list[types.Tool]:
        declarations = [
            types.FunctionDeclaration(
                name=schema["name"],
                description=schema["description"],
                parameters=schema["parameters"],
            )
            for schema in gemini_tool_schemas()
        ]
        return [
            types.Tool(
                function_declarations=declarations,
                google_search=types.GoogleSearch(),
            )
        ]

    def _system_instruction(self) -> str:
        profile = memory.format_profile_for_prompt()
        if profile:
            return f"{JARVIS_SYSTEM_PROMPT}\n\n--- Local memory (SQLite) ---\n{profile}"
        return JARVIS_SYSTEM_PROMPT

    def _offline_system_prompt(self) -> str:
        block = memory.build_offline_memory_block()
        base = f"{JARVIS_SYSTEM_PROMPT}\n{OFFLINE_TOOL_PROMPT}"
        if block:
            return f"{base}\n\n--- Local memory (SQLite) ---\n{block}"
        return base

    def _memory_history_contents(self) -> list[types.Content]:
        if self._messages or memory.get_chat_session_turn_count() > 0:
            return []
        recent = memory.get_recent_context(5)
        if not recent.strip():
            return []
        return [
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text=(
                            "Local memory — last conversations for continuity "
                            "(may overlap earlier turns in this session):\n\n"
                            f"{recent}"
                        )
                    )
                ],
            ),
            types.Content(
                role="model",
                parts=[
                    types.Part.from_text(
                        text="Acknowledged. I will use that context when replying."
                    )
                ],
            ),
        ]

    def _generate_config(self, *, with_tools: bool) -> types.GenerateContentConfig:
        kwargs: dict[str, Any] = {
            "system_instruction": self._system_instruction(),
            "temperature": 0.7,
            "max_output_tokens": 1024,
        }
        if with_tools:
            kwargs["tools"] = self._gemini_tools()
            kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(
                disable=True,
            )
        return types.GenerateContentConfig(**kwargs)

    def _ensure_gemini_chat(self) -> Any:
        """Persistent multi-turn session via the official Gen AI ``chats`` API."""
        if self._gemini_chat is not None:
            return self._gemini_chat
        history: list[Any] = []
        if len(self._messages) > 1:
            history = self._to_gemini_contents()[:-1]
        elif len(self._messages) == 1:
            history = []
        self._gemini_chat = self._client.chats.create(
            model=self.model,
            config=self._generate_config(with_tools=True),
            history=history or None,
        )
        return self._gemini_chat

    def _yield_text_slices(self, text: str) -> Iterator[str]:
        if not text:
            return
        step = max(1, STREAM_SLICE_CHARS)
        for i in range(0, len(text), step):
            yield text[i : i + step]

    def _iter_models_generate_stream_async(
        self,
        contents: list[Any],
        *,
        should_abort: Callable[[], bool] | None = None,
    ) -> Iterator[str]:
        """Background-thread ``models.generate_content_stream`` for non-blocking token delivery."""

        def _aborted() -> bool:
            return bool(should_abort and should_abort())

        out: thread_queue.SimpleQueue[Any] = thread_queue.SimpleQueue()
        config = self._generate_config(with_tools=True)
        holder: dict[str, list[Any]] = {"function_calls": []}
        lock = threading.Lock()

        def producer() -> None:
            try:
                stream = self._client.models.generate_content_stream(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
                last_chunk: Any | None = None
                for chunk in stream:
                    if _aborted():
                        out.put(TaskAbortedError("Operational sequence aborted."))
                        return
                    last_chunk = chunk
                    from main import record_grounding_sources

                    record_grounding_sources(chunk, seen=self._grounding_logged)
                    if not getattr(chunk, "candidates", None):
                        continue
                    parts = chunk.candidates[0].content.parts or []
                    for part in parts:
                        if getattr(part, "function_call", None):
                            with lock:
                                holder["function_calls"].append(part.function_call)
                        elif getattr(part, "text", None):
                            out.put(part.text)
                if last_chunk is not None:
                    telemetry.record_gemini_usage(
                        last_chunk, fallback_prompt_text=str(contents)
                    )
                out.put(_GEMINI_STREAM_DONE)
            except Exception as exc:
                out.put(exc)

        threading.Thread(
            target=producer, name="gemini-models-stream", daemon=True
        ).start()

        while True:
            item = out.get()
            if item is _GEMINI_STREAM_DONE:
                with lock:
                    self._last_stream_function_calls = list(holder["function_calls"])
                return
            if isinstance(item, TaskAbortedError):
                raise item
            if isinstance(item, Exception):
                raise self._map_api_error(item) from item
            yield from self._yield_text_slices(str(item))

    def _iter_chat_stream(
        self,
        message: str | types.Content | list[types.Part],
        *,
        should_abort: Callable[[], bool] | None = None,
    ) -> Iterator[str]:
        """Stream assistant text on a worker thread (chat API); yields small slices for the HUD."""

        def _aborted() -> bool:
            return bool(should_abort and should_abort())

        out: thread_queue.SimpleQueue[Any] = thread_queue.SimpleQueue()
        holder: dict[str, list[Any]] = {"function_calls": []}
        lock = threading.Lock()

        def producer() -> None:
            try:
                chat = self._ensure_gemini_chat()
                last_chunk: Any | None = None
                last_exc: Exception | None = None
                for attempt in range(3):
                    try:
                        telemetry.log_activity(f"Gemini chat stream ({self.model})…")
                        stream = chat.send_message_stream(message)
                        for chunk in stream:
                            if _aborted():
                                out.put(TaskAbortedError("Operational sequence aborted."))
                                return
                            last_chunk = chunk
                            from main import record_grounding_sources

                            record_grounding_sources(chunk, seen=self._grounding_logged)
                            if not getattr(chunk, "candidates", None):
                                continue
                            parts = chunk.candidates[0].content.parts or []
                            for part in parts:
                                if getattr(part, "function_call", None):
                                    with lock:
                                        holder["function_calls"].append(part.function_call)
                                elif getattr(part, "text", None):
                                    out.put(part.text)
                        if last_chunk is not None:
                            telemetry.record_gemini_usage(
                                last_chunk, fallback_prompt_text=str(message)
                            )
                        out.put(_GEMINI_STREAM_DONE)
                        return
                    except Exception as exc:
                        last_exc = exc
                        if attempt < 2 and self._retryable(exc):
                            time.sleep(1.5 * (attempt + 1))
                            continue
                        out.put(self._map_api_error(exc))
                        return
                if last_exc is not None:
                    out.put(self._map_api_error(last_exc))
            except Exception as exc:
                out.put(exc)

        threading.Thread(
            target=producer, name="gemini-chat-stream", daemon=True
        ).start()

        while True:
            item = out.get()
            if item is _GEMINI_STREAM_DONE:
                with lock:
                    self._last_stream_function_calls = list(holder["function_calls"])
                return
            if isinstance(item, TaskAbortedError):
                raise item
            if isinstance(item, BrainError):
                raise item
            if isinstance(item, Exception):
                raise self._map_api_error(item) from item
            yield from self._yield_text_slices(str(item))

    def _to_gemini_contents(self) -> list[types.Content]:
        contents: list[types.Content] = []
        for message in self._messages:
            role = "user" if message["role"] == "user" else "model"
            contents.append(
                types.Content(
                    role=role,
                    parts=[types.Part.from_text(text=message["content"])],
                )
            )
        return contents

    def _map_api_error(self, exc: Exception) -> BrainError:
        text = str(exc).lower()
        if "429" in text or "quota" in text or "resource_exhausted" in text or "rate" in text:
            return BrainError(
                "Gemini rate limit or quota exceeded. Wait a moment and try again."
            )
        if "api key" in text or "401" in text or "403" in text:
            return BrainError(
                "Gemini rejected the API key. Set GEMINI_API_KEY in .env "
                "(https://aistudio.google.com/apikey)."
            )
        if "503" in text or "unavailable" in text:
            return BrainError(
                "Gemini is temporarily busy (503). Wait a few seconds and try again."
            )
        if "404" in text and "model" in text:
            return BrainError(
                f"Model {self.model!r} is not available on your account. "
                "Try GEMINI_MODEL=gemini-flash-latest in .env."
            )
        return BrainError(f"Gemini API error: {exc}")

    def _retryable(self, exc: Exception) -> bool:
        text = str(exc).lower()
        return "503" in text or "unavailable" in text or "429" in text

    def _generate_gemini(self, contents: list[Any], *, with_tools: bool) -> Any:
        last_exc: Exception | None = None
        config = self._generate_config(with_tools=with_tools)
        for attempt in range(3):
            try:
                telemetry.log_activity(f"Gemini API request ({self.model})…")
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
                telemetry.record_gemini_usage(response, fallback_prompt_text=str(contents))
                return response
            except Exception as exc:
                last_exc = exc
                if attempt < 2 and self._retryable(exc):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise self._map_api_error(exc) from exc
        if last_exc is not None:
            raise self._map_api_error(last_exc)
        raise BrainError("Gemini request failed.")

    def _ollama_generate(self, prompt: str) -> str:
        payload = {
            "model": self.ollama_model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.7},
        }
        telemetry.log_activity(f"Ollama generate ({self.ollama_model})…")
        try:
            resp = requests.post(self.ollama_url, json=payload, timeout=120)
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as exc:
            raise BrainError(
                f"Ollama unavailable at {self.ollama_url}. "
                f"Start Ollama and run: ollama pull {self.ollama_model}. ({exc})"
            ) from exc
        text = (data.get("response") or "").strip()
        if not text:
            raise BrainError("Ollama returned an empty response.")
        return text

    def _build_offline_prompt(self, *, tool_transcript: str = "") -> str:
        parts = [
            self._offline_system_prompt(),
            "\n--- Current session ---\n",
        ]
        for message in self._messages[-self.max_history_turns * 2 :]:
            role = "User" if message["role"] == "user" else "Jarvis"
            parts.append(f"{role}: {message['content']}\n")
        if tool_transcript:
            parts.append(f"\n--- Tool output ---\n{tool_transcript}\n")
        parts.append("\nJarvis:")
        return "".join(parts)

    def _parse_offline_tool(self, text: str) -> tuple[str, str, dict[str, Any]] | None:
        match = _TOOL_LINE.search(text.strip())
        if not match:
            return None
        name = match.group(1)
        try:
            args = json.loads(match.group(2))
        except json.JSONDecodeError:
            return None
        if not isinstance(args, dict):
            return None
        reply = text[: match.start()].strip() + text[match.end() :].strip()
        return reply, name, args

    def _tool_result_is_success(self, tool_name: str, result: str) -> bool:
        if result.startswith("Error"):
            return False
        if tool_name in ("run_system_command", "execute_terminal_command"):
            return True
        return False

    def _think_offline(self, user_text: str) -> str:
        tool_transcript = ""
        last_tool_name = ""
        last_tool_result = ""

        for _ in range(MAX_TOOL_ROUNDS):
            prompt = self._build_offline_prompt(tool_transcript=tool_transcript)
            raw = self._ollama_generate(prompt)
            parsed = self._parse_offline_tool(raw)
            if parsed:
                _prefix, name, args = parsed
                result = dispatch_tool(name, args)
                last_tool_name = name
                last_tool_result = result
                if self._tool_result_is_success(name, result):
                    memory.cache_offline_knowledge(
                        user_text,
                        result,
                        source=f"offline_tool:{name}",
                    )
                tool_transcript += (
                    f"\nInvoked {name} with {json.dumps(args)}\nOutput:\n{result}\n"
                )
                continue

            reply = raw.strip()
            self._messages.append({"role": "assistant", "content": reply})
            self._trim_history()
            memory.cache_offline_knowledge(
                user_text,
                reply,
                source="offline_synthesis",
            )
            return reply

        if last_tool_result and last_tool_name:
            memory.cache_offline_knowledge(
                user_text,
                last_tool_result,
                source=f"offline_tool:{last_tool_name}",
            )
            summary = (
                f"I ran `{last_tool_name}` locally. Summary:\n{last_tool_result[:4000]}"
            )
            self._messages.append({"role": "assistant", "content": summary})
            return summary
        return "I reached the maximum offline tool steps for that request."

    def _think_online(self, user_text: str) -> str:
        return "".join(self._think_online_stream(user_text))

    def _think_online_stream(
        self,
        user_text: str,
        *,
        should_abort: Callable[[], bool] | None = None,
    ) -> Iterator[str]:
        def _aborted() -> bool:
            return bool(should_abort and should_abort())

        outbound: str | types.Content = user_text
        mem = self._memory_history_contents()
        if mem and self._gemini_chat is None and len(self._messages) == 1:
            mem_text = ""
            if mem[0].parts:
                mem_text = getattr(mem[0].parts[0], "text", "") or ""
            if mem_text:
                outbound = f"{mem_text}\n\n---\n\n{user_text}"

        for _ in range(MAX_TOOL_ROUNDS):
            if _aborted():
                raise TaskAbortedError("Operational sequence aborted.")

            text_parts: list[str] = []
            for delta in self._iter_chat_stream(outbound, should_abort=should_abort):
                text_parts.append(delta)
                yield delta

            function_calls = list(self._last_stream_function_calls)
            if function_calls:
                if _aborted():
                    raise TaskAbortedError("Operational sequence aborted.")
                response_parts: list[types.Part] = []
                for fc in function_calls:
                    if _aborted():
                        raise TaskAbortedError("Operational sequence aborted.")
                    name = fc.name or ""
                    args = dict(fc.args) if fc.args else {}
                    result = dispatch_tool(name, args)
                    response_parts.append(
                        types.Part.from_function_response(
                            name=name,
                            response={"output": result},
                        )
                    )
                outbound = types.Content(role="user", parts=response_parts)
                continue

            reply = "".join(text_parts).strip()
            self._messages.append({"role": "assistant", "content": reply})
            self._trim_history()
            memory.increment_chat_session_turn_count()
            return

        yield "I reached the maximum tool steps for that request."

    def think_with_tools(self, user_text: str) -> str:
        """Route to Gemini (online) or Ollama (offline) with tool support."""
        return "".join(self.think_with_tools_stream(user_text))

    def think_stream(self, user_text: str) -> Iterator[str]:
        yield from self.think_with_tools_stream(user_text)

    def think_with_tools_stream(
        self,
        user_text: str,
        *,
        should_abort: Callable[[], bool] | None = None,
    ) -> Iterator[str]:
        """Streaming variant — yields assistant text as Gemini generates it."""
        if auth_lock.is_locked():
            yield "System locked. Say or enter your 6-digit password to unlock."
            return

        text = user_text.strip()
        if not text:
            yield "I didn't catch that. Could you repeat yourself?"
            return

        self._messages.append({"role": "user", "content": text})
        self._trim_history()
        self.reset_grounding_telemetry()

        mode = self._resolve_inference_mode()
        if mode == "offline":
            reply = self._think_offline(text)
            for char in reply:
                if should_abort and should_abort():
                    raise TaskAbortedError("Operational sequence aborted.")
                yield char
            return

        try:
            yield from self._think_online_stream(text, should_abort=should_abort)
        except TaskAbortedError:
            raise
        except BrainError:
            if is_internet_available():
                raise
            telemetry.log_activity("Gemini unreachable — falling back to OFFLINE MODE")
            self._set_inference_mode("offline")
            reply = self._think_offline(text)
            yield from reply

    def should_exit(self, user_text: str) -> bool:
        lowered = user_text.strip().lower()
        exit_phrases = (
            "exit",
            "quit",
            "goodbye",
            "good bye",
            "stop jarvis",
            "shut down",
            "shutdown",
        )
        return any(phrase in lowered for phrase in exit_phrases)


def build_unlock_welcome_message() -> str:
    """Short spoken greeting after the login gate unlocks."""
    name = memory.get_user_display_name()
    if name:
        first = name.split()[0]
        return f"Welcome back, {first}. Systems are fully armed and ready."
    return "Welcome back, sir. Systems are fully armed and ready."


def create_brain_from_env() -> Brain:
    """Build Brain using GEMINI_API_KEY from the environment (after load_dotenv)."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip() or None
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL)
    return Brain(
        api_key=api_key,
        model=model,
        ollama_model=os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        ollama_url=os.getenv("OLLAMA_URL", DEFAULT_OLLAMA_URL),
    )


def cache_offline_knowledge(query: str, solution: str, *, source: str | None = None) -> None:
    """Public wrapper — persist offline learning to SQLite."""
    memory.cache_offline_knowledge(query, solution, source=source)
