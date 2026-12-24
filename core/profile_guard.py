"""Per-profile run guard: a profile that is running (or starting) cannot be edited or deleted.

Launch (both engines) and update / delete share one lock per profile:

- launch registers a "starting" reservation inside the lock, releases the lock, runs the
  (possibly slow) preflight + process / WebView2 start, and drops the reservation once the
  session is registered with its engine (or the launch failed);
- update / delete check "starting or running" and write inside the same lock.

So an edit either lands before the launch reads the profile, or is refused; it can never
change the configuration of a session that is already starting or running.

Locks are reference counted: an entry exists only while somebody holds or waits for it, so
the table does not grow with every profile id ever touched. A backup restore can block new
launches for its whole duration (`blocking_launches`).
"""

from __future__ import annotations

import logging
import threading
from contextlib import ExitStack, contextmanager
from typing import Callable, Iterable, Iterator

log = logging.getLogger(__name__)

PROFILE_RUNNING_MESSAGE = "该身份正在运行（或正在启动），请先停止该身份再编辑或删除。"
RESTORE_RUNNING_MESSAGE = "请先停止所有身份再恢复"
LAUNCH_BLOCKED_MESSAGE = "正在恢复备份，暂时不能启动身份，请稍后再试。"


class ProfileRunningError(ValueError):
    """Raised when an update / delete targets a profile that is running or starting."""

    code = "profile_running"

    def __init__(self, profile_id: str, message: str = PROFILE_RUNNING_MESSAGE) -> None:
        super().__init__(message)
        self.profile_id = profile_id


class RestoreBlockedError(ProfileRunningError):
    """A replace restore was asked for while at least one profile runs or starts."""

    code = "restore_profiles_running"

    def __init__(self, running_ids: list[str], message: str = RESTORE_RUNNING_MESSAGE) -> None:
        super().__init__(running_ids[0] if running_ids else "", message)
        self.running_ids = list(running_ids)


class LaunchBlockedError(ValueError):
    """A launch was asked for while a backup restore blocks new launches."""

    code = "launch_blocked_restore"

    def __init__(self, profile_id: str, message: str = LAUNCH_BLOCKED_MESSAGE) -> None:
        super().__init__(message)
        self.profile_id = profile_id


class _LockEntry:
    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.refs = 0


class _ProfileLock:
    """Context manager over one profile's re-entrant lock (reference counted in the guard)."""

    def __init__(self, guard: "ProfileRunGuard", profile_id: str) -> None:
        self._guard = guard
        self._pid = profile_id
        self._held: list[_LockEntry] = []

    def __enter__(self) -> "_ProfileLock":
        entry = self._guard._acquire_entry(self._pid)
        try:
            entry.lock.acquire()
        except BaseException:
            self._guard._release_entry(self._pid, entry)
            raise
        self._held.append(entry)
        return self

    def __exit__(self, *_exc: object) -> None:
        entry = self._held.pop()
        entry.lock.release()
        self._guard._release_entry(self._pid, entry)


class ProfileRunGuard:
    """Per-profile lock + "starting" reservations + pluggable running probes."""

    def __init__(self, probes: Iterable[Callable[[str], bool]] = ()) -> None:
        self._meta_lock = threading.Lock()
        self._entries: dict[str, _LockEntry] = {}
        self._starting: dict[str, int] = {}
        self._probes: list[Callable[[str], bool]] = list(probes)
        self._launch_block = 0

    # ---------------- probes ----------------

    def add_running_probe(self, probe: Callable[[str], bool]) -> None:
        """Register another "is this profile running?" source (e.g. the embedded WebView2 host)."""
        with self._meta_lock:
            if probe not in self._probes:
                self._probes.append(probe)

    def remove_running_probe(self, probe: Callable[[str], bool]) -> None:
        with self._meta_lock:
            self._probes = [p for p in self._probes if p != probe]

    def probe_count(self) -> int:
        with self._meta_lock:
            return len(self._probes)

    # ---------------- locks ----------------

    def _acquire_entry(self, profile_id: str) -> _LockEntry:
        with self._meta_lock:
            entry = self._entries.get(profile_id)
            if entry is None:
                entry = _LockEntry()
                self._entries[profile_id] = entry
            entry.refs += 1
            return entry

    def _release_entry(self, profile_id: str, entry: _LockEntry) -> None:
        with self._meta_lock:
            entry.refs -= 1
            if entry.refs <= 0 and self._entries.get(profile_id) is entry:
                del self._entries[profile_id]

    def lock_for(self, profile_id: str) -> _ProfileLock:
        """`with guard.lock_for(pid):` holds that profile's lock (re-entrant)."""
        return _ProfileLock(self, profile_id)

    @contextmanager
    def holding(self, profile_ids: Iterable[str]) -> Iterator[None]:
        """Hold several profile locks at once, always taken in sorted order (no lock-order deadlock)."""
        with ExitStack() as stack:
            for pid in sorted({str(p) for p in profile_ids if str(p)}):
                stack.enter_context(self.lock_for(pid))
            yield

    def lock_count(self) -> int:
        with self._meta_lock:
            return len(self._entries)

    # ---------------- running state ----------------

    def is_starting(self, profile_id: str) -> bool:
        with self._meta_lock:
            return self._starting.get(profile_id, 0) > 0

    def starting_ids(self) -> list[str]:
        with self._meta_lock:
            return [pid for pid, n in self._starting.items() if n > 0]

    def is_running(self, profile_id: str) -> bool:
        """True while a launch is in flight or any engine reports a live session.

        A probe that raises counts as "running" (fail closed): a broken probe must never let a
        running session be edited or deleted.
        """
        if self.is_starting(profile_id):
            return True
        with self._meta_lock:
            probes = list(self._probes)
        for probe in probes:
            try:
                if probe(profile_id):
                    return True
            except Exception:  # noqa: BLE001
                log.warning("running probe %r failed for %s; treating the profile as running", probe, profile_id, exc_info=True)
                return True
        return False

    def running_among(self, profile_ids: Iterable[str]) -> list[str]:
        """Ids (from `profile_ids` plus every in-flight launch) that are running or starting."""
        ids = list(dict.fromkeys([*(str(p) for p in profile_ids if str(p)), *self.starting_ids()]))
        return [pid for pid in ids if self.is_running(pid)]

    # ---------------- launch / edit ----------------

    def launches_blocked(self) -> bool:
        with self._meta_lock:
            return self._launch_block > 0

    @contextmanager
    def blocking_launches(self) -> Iterator[None]:
        """Refuse new launches (LaunchBlockedError) while the block is held, e.g. during a restore."""
        with self._meta_lock:
            self._launch_block += 1
        try:
            yield
        finally:
            with self._meta_lock:
                self._launch_block -= 1

    @contextmanager
    def launching(self, profile_id: str) -> Iterator[None]:
        """Hold a "starting" reservation for the duration of a launch."""
        if self.launches_blocked():
            # Fail fast: a restore may hold this profile's lock for its whole duration
            raise LaunchBlockedError(profile_id)
        with self.lock_for(profile_id):
            with self._meta_lock:
                if self._launch_block > 0:
                    raise LaunchBlockedError(profile_id)
                self._starting[profile_id] = self._starting.get(profile_id, 0) + 1
        try:
            yield
        finally:
            with self.lock_for(profile_id):
                with self._meta_lock:
                    left = self._starting.get(profile_id, 0) - 1
                    if left > 0:
                        self._starting[profile_id] = left
                    else:
                        self._starting.pop(profile_id, None)

    @contextmanager
    def editing(self, profile_id: str, *, allow_running: bool = False) -> Iterator[None]:
        """Check "not running" and keep the profile lock held while the caller writes."""
        with self.lock_for(profile_id):
            if not allow_running and self.is_running(profile_id):
                raise ProfileRunningError(profile_id)
            yield
