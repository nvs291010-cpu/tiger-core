"""Cyberpunk HUD widgets — core matrix, audio visualizer, media canvas."""

from __future__ import annotations

import math
import random
from typing import Any

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget

    _HAS_QT_VIDEO = True
except ImportError:
    _HAS_QT_VIDEO = False

HUD_CYAN = "#22d3ee"
HUD_GREEN = "#4ade80"
HUD_OBSIDIAN = "#05080f"


class CoreMatrixWidget(QWidget):
    """Pulsing core matrix — ripples while Jarvis is thinking."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = "IDLE"
        self._phase = 0.0
        self.setMinimumSize(160, 160)
        self.setMaximumSize(200, 200)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(36)

    def set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def _tick(self) -> None:
        if self._state == "THINKING":
            self._phase += 0.14
        elif self._state == "SPEAKING":
            self._phase += 0.09
        elif self._state == "LISTENING":
            self._phase += 0.07
        else:
            self._phase += 0.035
        self.update()

    def _accent(self) -> QColor:
        if self._state == "LOCKED":
            return QColor("#f87171")
        if self._state in ("SPEAKING", "EXECUTING"):
            return QColor(HUD_GREEN)
        if self._state == "THINKING":
            return QColor("#a78bfa")
        if self._state == "LISTENING":
            return QColor("#60a5fa")
        return QColor(HUD_CYAN)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = self.rect().center()
        base_r = min(self.width(), self.height()) // 2 - 14
        accent = self._accent()

        for ring in range(4, 0, -1):
            ripple = 0.0
            if self._state == "THINKING":
                ripple = math.sin(self._phase * 2.2 + ring) * 6
            radius = base_r * (ring / 4.0) + ripple
            glow = QColor(accent)
            glow.setAlpha(28 + ring * 12)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(center, int(radius + 8), int(radius + 8))

        painter.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(6):
            angle = self._phase + i * (math.pi / 3)
            x1 = center.x() + math.cos(angle) * (base_r * 0.35)
            y1 = center.y() + math.sin(angle) * (base_r * 0.35)
            x2 = center.x() + math.cos(angle) * (base_r * 0.95)
            y2 = center.y() + math.sin(angle) * (base_r * 0.95)
            line = QColor(accent)
            line.setAlpha(180)
            painter.setPen(QPen(line, 2))
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))

        core = QColor(HUD_OBSIDIAN)
        painter.setBrush(core)
        painter.setPen(QPen(accent, 3))
        painter.drawEllipse(center, int(base_r * 0.32), int(base_r * 0.32))

        painter.setPen(QPen(accent, 1))
        font = QFont("Consolas", 8, QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(
            self.rect(),
            Qt.AlignmentFlag.AlignCenter,
            "CORE\nMATRIX",
        )


class AudioVisualizerWidget(QWidget):
    """Live-style audio line visualizer (active while speaking/listening)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active = False
        self._bars = [0.12] * 32
        self.setMinimumHeight(42)
        self.setMaximumHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(48)

    def set_active(self, active: bool) -> None:
        self._active = active

    def _tick(self) -> None:
        if self._active:
            self._bars = [random.uniform(0.15, 1.0) for _ in range(len(self._bars))]
        else:
            self._bars = [max(0.06, b * 0.82) for b in self._bars]
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        count = len(self._bars)
        gap = 3
        bar_w = max(3, (w - gap * (count + 1)) // count)
        x = gap
        for level in self._bars:
            bar_h = int((h - 8) * level)
            y = h - 4 - bar_h
            color = QColor(HUD_GREEN if self._active else HUD_CYAN)
            color.setAlpha(220 if self._active else 120)
            painter.fillRect(x, y, bar_w, bar_h, color)
            x += bar_w + gap


class MediaGridCanvas(QFrame):
    """Responsive media grid for images, HTML, maps, and video."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mediaCanvas")
        self.setMinimumHeight(220)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        header = QLabel("◈ MEDIA GRID CANVAS")
        header.setObjectName("mediaCanvasHeader")
        outer.addWidget(header)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setObjectName("mediaScroll")
        self._host = QWidget()
        self._grid = QGridLayout(self._host)
        self._grid.setSpacing(10)
        self._scroll.setWidget(self._host)
        outer.addWidget(self._scroll, stretch=1)

        self._placeholder = QLabel("Awaiting holographic visual payload…")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setObjectName("mediaPlaceholder")
        self._grid.addWidget(self._placeholder, 0, 0)

        self._players: list[Any] = []

    def clear(self) -> None:
        for player in self._players:
            try:
                player.stop()
            except Exception:
                pass
        self._players.clear()
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def show_items(self, payloads: list[dict[str, Any]]) -> None:
        self.clear()
        if not payloads:
            self._placeholder = QLabel("Awaiting holographic visual payload…")
            self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._placeholder.setObjectName("mediaPlaceholder")
            self._grid.addWidget(self._placeholder, 0, 0)
            return

        col_count = 2 if len(payloads) > 1 else 1
        for index, payload in enumerate(payloads):
            row, col = divmod(index, col_count)
            cell = self._build_cell(payload)
            self._grid.addWidget(cell, row, col)

    def _build_cell(self, payload: dict[str, Any]) -> QFrame:
        frame = QFrame()
        frame.setObjectName("mediaCell")
        layout = QVBoxLayout(frame)
        title = QLabel(payload.get("title") or payload.get("type", "MEDIA").upper())
        title.setObjectName("mediaCellTitle")
        layout.addWidget(title)

        kind = payload.get("type", "image")
        if kind in ("image", "map") and payload.get("image_data"):
            label = QLabel()
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setObjectName("mediaImage")
            pix = QPixmap()
            pix.loadFromData(payload["image_data"])
            if not pix.isNull():
                scaled = pix.scaled(
                    360,
                    220,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                label.setPixmap(scaled)
            layout.addWidget(label)
            return frame

        if kind == "html" and payload.get("html"):
            browser = QTextBrowser()
            browser.setObjectName("mediaHtml")
            browser.setOpenExternalLinks(True)
            browser.setHtml(payload["html"][:120_000])
            browser.setMinimumHeight(180)
            layout.addWidget(browser)
            return frame

        if kind == "video" and payload.get("source"):
            source = payload["source"]
            if _HAS_QT_VIDEO:
                video = QVideoWidget()
                video.setMinimumHeight(180)
                player = QMediaPlayer()
                audio = QAudioOutput()
                player.setAudioOutput(audio)
                player.setVideoOutput(video)
                url = QUrl.fromLocalFile(source) if payload.get("local") else QUrl(source)
                player.setSource(url)
                player.play()
                self._players.append(player)
                layout.addWidget(video)
            else:
                fallback = QLabel(f"Video: {source}")
                fallback.setWordWrap(True)
                layout.addWidget(fallback)
            return frame

        fallback = QLabel("Unsupported or failed media payload.")
        layout.addWidget(fallback)
        return frame

    def apply_payload(self, _index: int, payload: dict[str, Any]) -> None:
        """Incremental update — used when the media worker streams items."""
        if self._grid.count() == 1:
            w = self._grid.itemAt(0).widget()
            if w and w.objectName() != "mediaCell":
                self.clear()
        if self._grid.count() == 0:
            pass
        existing = self._grid.count()
        row, col = divmod(existing, 2)
        self._grid.addWidget(self._build_cell(payload), row, col)
