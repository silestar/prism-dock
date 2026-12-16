"""Windows Win32 window discovery, focus, and side-by-side docking helper.

Provides native multi-window switching ergonomics on Windows without injecting
into or altering browser processes:
- Discovers top-level Chromium windows owned by a launched session PID (or its children).
- Docks the active browser window cleanly into the right work area beside PrismDock.
- Optionally minimizes other PrismDock-managed browser windows when switching profiles.
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

SW_SHOWNORMAL = 1
SW_MINIMIZE = 6
SW_RESTORE = 9
SPI_GETWORKAREA = 0x0030
SWP_SHOWWINDOW = 0x0040
SWP_NOZORDER = 0x0004


@dataclass(frozen=True)
class WorkArea:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def to_dict(self) -> dict[str, int]:
        return {
            "left": self.left,
            "top": self.top,
            "right": self.right,
            "bottom": self.bottom,
            "width": self.width,
            "height": self.height,
        }


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class WindowManager:
    """Win32 window controller (gracefully no-ops on non-Windows platforms)."""

    def __init__(self) -> None:
        self.enabled = sys.platform == "win32"
        self._user32 = ctypes.windll.user32 if self.enabled else None

    def get_work_area(self) -> WorkArea:
        if not self.enabled or self._user32 is None:
            return WorkArea(0, 0, 1920, 1040)
        rect = _RECT()
        ok = self._user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
        if not ok:
            return WorkArea(0, 0, 1920, 1040)
        return WorkArea(rect.left, rect.top, rect.right, rect.bottom)

    def find_chrome_hwnds(self, pids: set[int]) -> list[int]:
        if not self.enabled or self._user32 is None or not pids:
            return []
        found: list[int] = []
        user32 = self._user32

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd: int, _lparam: int) -> bool:
            proc_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if proc_id.value not in pids:
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            if cls_buf.value != "Chrome_WidgetWin_1":
                return True
            title_len = user32.GetWindowTextLengthW(hwnd)
            rect = _RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if title_len > 0 or (width >= 240 and height >= 160):
                found.append(int(hwnd))
            return True

        user32.EnumWindows(callback, 0)
        return found

    def wait_for_chrome_hwnd(self, pid: int, timeout: float = 6.0) -> int | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hwnds = self.find_chrome_hwnds({pid})
            if hwnds:
                return hwnds[0]
            time.sleep(0.15)
        return None

    def focus_and_dock_right(
        self,
        pid: int,
        *,
        sidebar_width: int = 332,
        other_pids: list[int] | None = None,
        minimize_others: bool = True,
        wait_timeout: float = 0.8,
    ) -> dict[str, Any]:
        if not self.enabled or self._user32 is None:
            return {"ok": False, "reason": "non-win32"}

        user32 = self._user32
        hwnd = self.wait_for_chrome_hwnd(pid, timeout=wait_timeout)
        if not hwnd:
            return {"ok": False, "reason": "window-not-found", "pid": pid}

        if minimize_others and other_pids:
            for other_hwnd in self.find_chrome_hwnds(set(other_pids)):
                if other_hwnd != hwnd:
                    user32.ShowWindow(other_hwnd, SW_MINIMIZE)

        work = self.get_work_area()
        dock_left = work.left + max(0, sidebar_width)
        dock_width = max(640, work.width - max(0, sidebar_width))
        dock_height = max(480, work.height)

        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetWindowPos(
            hwnd,
            0,
            dock_left,
            work.top,
            dock_width,
            dock_height,
            SWP_NOZORDER | SWP_SHOWWINDOW,
        )
        user32.SetForegroundWindow(hwnd)
        return {
            "ok": True,
            "hwnd": hwnd,
            "bounds": {
                "left": dock_left,
                "top": work.top,
                "width": dock_width,
                "height": dock_height,
            },
        }

    def focus_only(self, pid: int) -> dict[str, Any]:
        if not self.enabled or self._user32 is None:
            return {"ok": False, "reason": "non-win32"}
        hwnds = self.find_chrome_hwnds({pid})
        if not hwnds:
            return {"ok": False, "reason": "window-not-found", "pid": pid}
        hwnd = hwnds[0]
        self._user32.ShowWindow(hwnd, SW_RESTORE)
        self._user32.SetForegroundWindow(hwnd)
        return {"ok": True, "hwnd": hwnd}
