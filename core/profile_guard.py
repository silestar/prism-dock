"""Per-profile run guard: a profile that is running (or starting) cannot be edited or deleted.

Launch (both engines) and update / delete share one lock per profile:

- launch registers a "starting" reservation inside the lock, releases the lock, runs the
  (possibly slow) preflight + process / WebView2 start, and drops the reservation once the
  session is registered with its engine (or the launch failed);
- update / delete check "starting or running" and write inside the same lock.

So an edit either lands before the launch reads the profile, or is refused; it can never
change the configuration of a session that is already starting or running.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from contextlib import contextmanager
from typing import Callable, Iterable, Iterator

PROFILE_RUNNING_MESSAGE = "该身份正在运行（或正在启动），请先停止该身份再编辑或删除。"


class ProfileRunningError(ValueError):
    """Raised when an update / delete targets a profile that is running or starting."""

    code = "profile_running"

    def __init__(self, profile_id: str, message: str = PROFILE_RUNNING_MESSAGE) -> None:
        super().__init__(message)
        self.profile_id = profile_id


class ProfileRunGuard:
    """Per-profile lock + "starting" reservations + pluggable running probes."""

    def __init__(self, probes: Iterable[Callable[[str], bool]] = ()) -> None:
        self._meta_lock = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}
        self._starting: dict[str, int] = defaultdict(int)
        self._probes: list[Callable[[str], bool]] = list(probes)

    def add_running_probe(self, probe: Callable[[str], bool]) -> None:
        """Register another "is this profile running?" source (e.g. the embedded WebView2 host)."""
        with self._meta_lock:
            if probe not in self._probes:
                self._probes.append(probe)

    def lock_for(self, profile_id: str) -> threading.RLock:
        with self._meta_lock:
            lock = self._locks.get(profile_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[profile_id] = lock
            return lock

    def is_starting(self, profile_id: str) -> bool:
        with self._meta_lock:
            return self._starting.get(profile_id, 0) > 0

    def is_running(self, profile_id: str) -> bool:
        """True while a launch is in flight or any engine reports a live session."""
        if self.is_starting(profile_id):
            return True
        with self._meta_lock:
            probes = list(self._probes)
        for probe in probes:
            try:
                if probe(profile_id):
                    return True
            except Exception:  # noqa: BLE001 - a broken probe must not hide a running session
                continue
        return False

    @contextmanager
    def launching(self, profile_id: str) -> Iterator[None]:
        """Hold a "starting" reservation for the duration of a launch."""
        lock = self.lock_for(profile_id)
        with lock:
            with self._meta_lock:
                self._starting[profile_id] += 1
        try:
            yield
        finally:
            with lock:
                with self._meta_lock:
                    left = self._starting.get(profile_id, 0) - 1
                    if left > 0:
                        self._starting[profile_id] = left
                    else:
                        self._starting.pop(profile_id, None)

    @contextmanager
    def editing(self, profile_id: str, *, allow_running: bool = False) -> Iterator[None]:
        """Check "not running" and keep the profile lock held while the caller writes."""
        lock = self.lock_for(profile_id)
        with lock:
            if not allow_running and self.is_running(profile_id):
                raise ProfileRunningError(profile_id)
            yield
