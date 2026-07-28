"""Background monitor: merge offline knowledge when internet returns."""

from __future__ import annotations

import threading

import telemetry
import memory
import privacy_mode
from brain import is_internet_available

SYNC_LOG_MESSAGE = (
    "[SYNC] Successfully merged offline self-learned databases with cloud matrix."
)
POLL_INTERVAL_SEC = 5.0


class OfflineSyncMonitor:
    def __init__(self, poll_interval: float = POLL_INTERVAL_SEC) -> None:
        self._poll_interval = poll_interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._was_online = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._was_online = (
            is_internet_available() and not privacy_mode.is_privacy_mode_active()
        )
        self._thread = threading.Thread(target=self._run, name="jarvis-offline-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self._poll_interval):
            if privacy_mode.is_privacy_mode_active():
                self._was_online = False
                continue

            online = is_internet_available()
            self._was_online = online

            if not online:
                continue

            pending = memory.count_unsynced_offline_knowledge()
            if pending <= 0:
                continue

            merged = memory.merge_unsynced_offline_knowledge_into_conversations()
            if merged > 0:
                telemetry.log_activity(SYNC_LOG_MESSAGE)


_monitor: OfflineSyncMonitor | None = None


def start_offline_sync_monitor() -> OfflineSyncMonitor:
    global _monitor
    if _monitor is None:
        _monitor = OfflineSyncMonitor()
    _monitor.start()
    return _monitor


def stop_offline_sync_monitor() -> None:
    global _monitor
    if _monitor is not None:
        _monitor.stop()
