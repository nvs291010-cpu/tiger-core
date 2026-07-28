"""Minimal sci-fi HUD widgets (fast paint, no heavy deps)."""

from __future__ import annotations

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QWidget

STATE_COLORS = {
    "LOCKED": "#64748b",
    "IDLE": "#9ca3af",
    "LISTENING": "#3b82f6",
    "THINKING": "#a855f7",
    "SPEAKING": "#22c55e",
    "EXECUTING": "#a855f7",
}


class StatePulseDot(QWidget):
    """Minimal pulsing status indicator."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._state = "IDLE"
        self._pulse = 0.0
        self._direction = 1
        self.setFixedSize(18, 18)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(60)

    def set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def _tick(self) -> None:
        self._pulse += 0.08 * self._direction
        if self._pulse >= 1.0:
            self._pulse = 1.0
            self._direction = -1
        elif self._pulse <= 0.2:
            self._pulse = 0.2
            self._direction = 1
        self.update()

    def paintEvent(self, event) -> None:
        del event
        color = QColor(STATE_COLORS.get(self._state, "#9ca3af"))
        glow = int(120 + 100 * self._pulse)
        color.setAlpha(255)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2, self.height() / 2
        r = 6
        pen = QPen(QColor(color.red(), color.green(), color.blue(), glow))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(color)
        painter.drawEllipse(int(cx - r), int(cy - r), r * 2, r * 2)
