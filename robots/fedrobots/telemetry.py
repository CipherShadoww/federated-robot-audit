"""Off-chain live telemetry (robot positions) for the dashboard's arena view.

Fire-and-forget through one background worker: if the backend is not running, the
simulation carries on. Positions are operational data, not audit data, so they stay off-chain.
"""
from __future__ import annotations

import queue
import threading

import requests


class Telemetry:
    def __init__(self, url: str | None, max_queue: int = 2000):
        self.url = url.rstrip("/") if url else None
        self.session = requests.Session()
        self.enabled = bool(self.url) and self._ping()
        self.q: queue.Queue = queue.Queue(maxsize=max_queue)
        if self.enabled:
            threading.Thread(target=self._worker, daemon=True).start()

    def _ping(self) -> bool:
        try:
            return self.session.get(f"{self.url}/api/health", timeout=1).ok
        except requests.RequestException:
            return False

    def _post(self, path: str, payload: dict) -> None:
        try:
            self.session.post(f"{self.url}{path}", json=payload, timeout=1)
        except requests.RequestException:
            pass

    def _worker(self) -> None:
        while True:
            path, payload = self.q.get()
            self._post(path, payload)
            self.q.task_done()

    def send(self, path: str, payload: dict) -> None:
        if not self.enabled:
            return
        try:
            self.q.put_nowait((path, payload))
        except queue.Full:
            pass  # drop telemetry rather than slow the robots

    def flush(self) -> None:
        if self.enabled:
            self.q.join()
