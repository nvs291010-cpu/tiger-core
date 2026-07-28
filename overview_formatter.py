"""Google AI Overview–style markdown rendering for Tk / CTk text widgets."""

from __future__ import annotations

import re
from typing import Any

_DIVIDER_LINE = re.compile(r"^\s*---+\s*$")
_HEADING = re.compile(r"^(#{1,3})\s+(.+)$")
_BULLET = re.compile(r"^(\s*[-*•])\s+(.+)$")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_INLINE_CODE = re.compile(r"`([^`]+)`")


def domain_to_chip_title(domain: str) -> str:
    """Turn ``en.wikipedia.org`` into a readable chip label."""
    host = (domain or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return "Source"
    base = host.split(".")[0]
    special = {
        "wikipedia": "Wikipedia",
        "techcrunch": "TechCrunch",
        "github": "GitHub",
        "youtube": "YouTube",
        "reddit": "Reddit",
        "nytimes": "The New York Times",
        "bbc": "BBC",
        "cnn": "CNN",
    }
    if base in special:
        return special[base]
    return base.replace("-", " ").title()


def configure_overview_tags(text_widget: Any) -> None:
    """Register tag styles on a tkinter Text (or CTkTextbox inner widget)."""
    text_widget.tag_configure(
        "ov_title",
        font=("Segoe UI", 14, "bold"),
        foreground="#F8FAFC",
        spacing3=6,
    )
    text_widget.tag_configure(
        "ov_heading",
        font=("Segoe UI", 12, "bold"),
        foreground="#00F0FF",
        spacing1=10,
        spacing3=4,
    )
    text_widget.tag_configure(
        "ov_subheading",
        font=("Segoe UI", 11, "bold"),
        foreground="#7DD3FC",
        spacing1=8,
        spacing3=3,
    )
    text_widget.tag_configure(
        "ov_body",
        font=("Segoe UI", 11),
        foreground="#E2E8F0",
        spacing1=2,
        lmargin1=4,
        lmargin2=4,
    )
    text_widget.tag_configure(
        "ov_bullet",
        font=("Segoe UI", 11),
        foreground="#E2E8F0",
        lmargin1=18,
        lmargin2=28,
        spacing1=3,
    )
    text_widget.tag_configure(
        "ov_bullet_mark",
        font=("Segoe UI", 11, "bold"),
        foreground="#00F0FF",
    )
    text_widget.tag_configure(
        "ov_divider",
        font=("Consolas", 9),
        foreground="#334155",
        spacing1=8,
        spacing3=8,
    )
    text_widget.tag_configure(
        "ov_bold",
        font=("Segoe UI", 11, "bold"),
        foreground="#F1F5F9",
    )
    text_widget.tag_configure(
        "ov_code",
        font=("Consolas", 10),
        foreground="#A5F3FC",
        background="#0F172A",
    )
    text_widget.tag_configure(
        "ov_user_label",
        font=("Segoe UI", 10, "bold"),
        foreground="#94A3B8",
        spacing3=4,
    )
    text_widget.tag_configure(
        "ov_assistant_label",
        font=("Segoe UI", 10, "bold"),
        foreground="#00F0FF",
        spacing3=6,
    )
    text_widget.tag_configure(
        "exposure_alert",
        font=("Segoe UI", 11, "bold"),
        foreground="#1C1917",
        background="#FBBF24",
        spacing1=6,
        spacing3=6,
    )
    text_widget.tag_configure(
        "exposure_alert_dim",
        font=("Segoe UI", 11, "bold"),
        foreground="#FFFBEB",
        background="#B45309",
        spacing1=6,
        spacing3=6,
    )


def _insert_rich_line(text_widget: Any, line: str, base_tag: str) -> None:
    """Insert one line with inline **bold** and `code` spans."""
    pos = 0
    spans: list[tuple[int, int, str, str | None]] = []
    for match in _BOLD.finditer(line):
        spans.append((match.start(), match.end(), "bold", match.group(1)))
    for match in _INLINE_CODE.finditer(line):
        spans.append((match.start(), match.end(), "code", match.group(1)))
    spans.sort(key=lambda item: item[0])

    if not spans:
        text_widget.insert("end", line + "\n", base_tag)
        return

    cursor = 0
    for start, end, kind, inner in spans:
        if start > cursor:
            text_widget.insert("end", line[cursor:start], base_tag)
        tag = "ov_bold" if kind == "bold" else "ov_code"
        text_widget.insert("end", inner or "", tag)
        cursor = end
    if cursor < len(line):
        text_widget.insert("end", line[cursor:], base_tag)
    text_widget.insert("end", "\n", base_tag)


def render_overview_markdown(text_widget: Any, markdown: str, *, base_tag: str = "ov_body") -> None:
    """Render structured overview text into *text_widget* (append mode)."""
    for raw_line in (markdown or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            text_widget.insert("end", "\n", base_tag)
            continue
        if _DIVIDER_LINE.match(line):
            text_widget.insert("end", "─" * 42 + "\n", "ov_divider")
            continue
        head = _HEADING.match(line)
        if head:
            level = len(head.group(1))
            title = head.group(2).strip()
            tag = "ov_title" if level == 1 else "ov_heading" if level == 2 else "ov_subheading"
            text_widget.insert("end", title + "\n", tag)
            continue
        bullet = _BULLET.match(line)
        if bullet:
            text_widget.insert("end", "▸ ", "ov_bullet_mark")
            _insert_rich_line(text_widget, bullet.group(2).strip(), "ov_bullet")
            continue
        _insert_rich_line(text_widget, line, base_tag)


class OverviewStreamRenderer:
    """
    Buffers streaming tokens and applies overview styling on complete lines.

    Partial lines are held until a newline arrives so markdown markers stay intact.
    """

    def __init__(self, text_widget: Any) -> None:
        self._text = text_widget
        self._line_buffer = ""

    def reset(self) -> None:
        self._line_buffer = ""

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        self._line_buffer += chunk
        while "\n" in self._line_buffer:
            line, self._line_buffer = self._line_buffer.split("\n", 1)
            self._emit_line(line)

    def flush(self) -> None:
        if self._line_buffer:
            self._emit_line(self._line_buffer)
            self._line_buffer = ""

    def _emit_line(self, line: str) -> None:
        if line == "":
            self._text.insert("end", "\n", "ov_body")
            return
        if _DIVIDER_LINE.match(line):
            self._text.insert("end", "─" * 42 + "\n", "ov_divider")
            return
        head = _HEADING.match(line)
        if head:
            level = len(head.group(1))
            title = head.group(2).strip()
            tag = "ov_title" if level == 1 else "ov_heading" if level == 2 else "ov_subheading"
            self._text.insert("end", title + "\n", tag)
            return
        bullet = _BULLET.match(line)
        if bullet:
            self._text.insert("end", "▸ ", "ov_bullet_mark")
            _insert_rich_line(self._text, bullet.group(2).strip(), "ov_bullet")
            return
        _insert_rich_line(self._text, line, "ov_body")
