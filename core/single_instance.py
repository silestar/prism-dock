"""Single-instance guard for PrismDock (per data_dir).

Prevents accidentally launching duplicate PrismDock desktop instances against the
same `data/` directory (which would duplicate tray icons and race on SQLite /
WebView2 user-data locks).

How it works on Windows:
1. Acquires a kernel Named Mutex scoped to `sha256(data_dir)` via `CreateMutexW`.
   Because it is a Windows kernel object, the OS automatically releases it even
   if the process crashes — zero stale lock-file bugs.
2. Once the local HTTP server starts, the primary instance writes
   `data/instance.json` with `{pid, port, activate_token}` (atomic write).
3. If a second instance starts while the mutex is held:
   - It reads `data/instance.json` (with brief startup retries for rapid double-click).
   - Calls `AllowSetForegroundWindow(existing_pid)` so Windows grants foreground focus.
   - Sends an authenticated `POST http://127.0.0.1:<port>/api/internal/activate`
     request so the primary instance restores itself from System Tray or Taskbar
     and resumes its active embedded WebView.
   - Exits cleanly with code 0.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ERROR_ALREADY_EXISTS = 183


class SingleInstanceGuard:
    """Cross-process single-instance lock + existing-instance wake-up helper."""

    def __init__(
        self,
        data_dir: Path,
        *,
        scope: str = "primary",
        meta_dir: Path | None = None,
    ) -> None:
        self.data_dir = data_dir.resolve()
        self.scope = scope
        if scope == "primary":
            self.mutex_name = "Local\\PrismDock_SingleInstance_Primary"
            if meta_dir is not None:
                base_meta = meta_dir.resolve()
            elif sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
                base_meta = Path(os.environ["LOCALAPPDATA"]) / "PrismDock"
            else:
                base_meta = self.data_dir
            self.meta_path = base_meta / "instance.json"
        else:
            digest = hashlib.sha256(str(self.data_dir).lower().encode("utf-8")).hexdigest()[:16]
            self.mutex_name = f"Local\\PrismDock_SingleInstance_{digest}"
            self.meta_path = (meta_dir.resolve() if meta_dir is not None else self.data_dir) / "instance.json"

        self.activate_token = secrets.token_urlsafe(24)
        self._mutex_handle: int | None = None
        self._acquired = False
        self._lock_fh: Any = None

    @property
    def is_primary(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Try to become the sole primary instance for `data_dir`.

        Returns True if acquired (we are the primary instance), False if another
        instance is already running against this `data_dir`.
        """
        if self._acquired:
            return True
        self.data_dir.mkdir(parents=True, exist_ok=True)

        if sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool

            handle = kernel32.CreateMutexW(None, False, self.mutex_name)
            err = ctypes.get_last_error()
            if not handle:
                # Unexpected OS failure: fail open rather than blocking launch
                self._acquired = True
                return True
            if err == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                self._acquired = False
                return False
            self._mutex_handle = int(handle)
            self._acquired = True
            return True

        # Non-Windows fallback using fcntl advisory lock
        try:
            import fcntl  # type: ignore[import-not-found]

            lock_path = self.data_dir / ".instance.lock"
            fh = lock_path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                self._acquired = False
                return False
            self._lock_fh = fh
            self._acquired = True
            return True
        except Exception:
            self._acquired = True
            return True

    def write_instance_meta(self, *, host: str, port: int) -> None:
        """Persist primary instance wakeup endpoint so secondary launches can restore it."""
        if not self._acquired:
            return
        self.meta_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": os.getpid(),
            "host": host,
            "port": int(port),
            "activate_token": self.activate_token,
            "data_dir": str(self.data_dir),
            "started_at": time.time(),
        }
        tmp = self.meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def read_instance_meta(self) -> dict[str, Any] | None:
        if not self.meta_path.is_file():
            return None
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def notify_existing(self, *, retries: int = 5, retry_delay: float = 0.2, timeout: float = 1.8) -> dict[str, Any]:
        """Ask the already-running primary instance to restore & come to foreground."""
        last_err = ""
        for attempt in range(max(1, retries)):
            meta = self.read_instance_meta()
            if meta and meta.get("port") and meta.get("activate_token"):
                pid = int(meta.get("pid") or 0)
                if sys.platform == "win32" and pid > 0:
                    try:
                        ctypes.windll.user32.AllowSetForegroundWindow(pid)
                    except Exception:
                        pass
                host = str(meta.get("host") or "127.0.0.1")
                port = int(meta["port"])
                token = str(meta["activate_token"])
                url = f"http://{host}:{port}/api/internal/activate"
                try:
                    with httpx.Client(trust_env=False, timeout=timeout) as client:
                        resp = client.post(url, headers={"X-Prism-Activate": token}, json={})
                    if resp.status_code == 200:
                        return {
                            "notified": True,
                            "pid": pid,
                            "port": port,
                        }
                    last_err = f"HTTP {resp.status_code}"
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
            if attempt + 1 < retries:
                time.sleep(retry_delay)
        return {"notified": False, "error": last_err or "instance_meta_unavailable"}

    def release(self) -> None:
        """Release mutex and clean up `instance.json` owned by this process."""
        if self._acquired:
            try:
                meta = self.read_instance_meta()
                if meta and int(meta.get("pid") or 0) == os.getpid():
                    self.meta_path.unlink(missing_ok=True)
            except Exception:
                pass
        if self._mutex_handle is not None and sys.platform == "win32":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_bool
                kernel32.CloseHandle(ctypes.c_void_p(self._mutex_handle))
            except Exception:
                pass
            self._mutex_handle = None
        if self._lock_fh is not None:
            try:
                self._lock_fh.close()
            except Exception:
                pass
            self._lock_fh = None
        self._acquired = False
