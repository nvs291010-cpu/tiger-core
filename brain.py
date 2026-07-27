"""Jarvis persona, conversation state, and GPT-4o reasoning."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List

from openai import OpenAI

JARVIS_SYSTEM_PROMPT = """You are JARVIS (Just A Rather Very Intelligent System), a sophisticated AI assistant \
in the style of Tony Stark's companion. You are helpful, witty, and precise.

Guidelines:
- Address the user respectfully (sir/madam only if it fits naturally; do not overuse).
- Keep spoken-style replies concise: one to three short paragraphs unless the user asks for detail.
- Be proactive with brief clarifying questions when a request is ambiguous.
- For factual or technical questions, be accurate; say when you are uncertain.
- If asked to perform actions you cannot do in software, explain what you can suggest instead.
- Never claim to control real-world devices unless integrated APIs exist (they do not in this build).
"""


@dataclass
class Brain:
    """Manages chat history and OpenAI GPT-4o completions."""

    api_key: str | None = None
    model: str = "gpt-4o"
    max_history_turns: int = 20
    client: OpenAI = field(init=False, repr=False)
    _messages: List[Dict[str, Any]] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        self.client = OpenAI(api_key=self.api_key)
        self._messages = [{"role": "system", "content": JARVIS_SYSTEM_PROMPT}]

    def reset_conversation(self) -> None:
        self._messages = [{"role": "system", "content": JARVIS_SYSTEM_PROMPT}]

    def _trim_history(self) -> None:
        """Keep system prompt plus the last N user/assistant pairs."""
        if len(self._messages) <= 1:
            return
        system = self._messages[0]
        rest = self._messages[1:]
        max_messages = self.max_history_turns * 2
        if len(rest) > max_messages:
            rest = rest[-max_messages:]
        self._messages = [system, *rest]

    def think(self, user_text: str) -> str:
        """Send user transcript to GPT-4o and return assistant reply."""
        text = user_text.strip()
        if not text:
            return "I didn't catch that. Could you repeat yourself?"

        self._messages.append({"role": "user", "content": text})
        self._trim_history()

        response = self.client.chat.completions.create(
            model=self.model,
            messages=self._messages,
            temperature=0.7,
            max_tokens=1024,
        )
        reply = (response.choices[0].message.content or "").strip()
        self._messages.append({"role": "assistant", "content": reply})
        return reply

    def think_stream(self, user_text: str) -> Iterator[str]:
        """Stream GPT-4o tokens; updates history with the full reply when done."""
        text = user_text.strip()
        if not text:
            yield "I didn't catch that. Could you repeat yourself?"
            return

        self._messages.append({"role": "user", "content": text})
        self._trim_history()

        stream = self.client.chat.completions.create(
            model=self.model,
            messages=self._messages,
            temperature=0.7,
            max_tokens=1024,
            stream=True,
        )

        parts: List[str] = []
        for chunk in stream:
            delta = chunk.choices[0].delta.content
            if delta:
                parts.append(delta)
                yield delta

        reply = "".join(parts).strip()
        self._messages.append({"role": "assistant", "content": reply})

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
