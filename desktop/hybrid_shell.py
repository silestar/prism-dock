"""PrismDock Native Windows Hybrid Single-Window Shell (Edge WebView2 Multi-Container).

Provides a native Windows single-window dual-engine workspace using Microsoft's
official WebView2 WinForms SDK (bundled with pywebview) with ZERO Electron bloat:
- Left pane: PrismDock UI (316px sidebar in embedded split mode; expands to 100%
  width for Workbench management, Fingerprint-Chromium profiles, modals, and PIN lock).
- Right top strip: 42px modern HTML/CSS topbar (`ui/topbar.html`) sharing the
  main UI CoreWebView2Environment + native Win11 rounded floating quota popover
  (`ui/popover.html`, shown via SWP_NOACTIVATE so it never steals chat focus).
- Right stage: Isolated per-profile CoreWebView2Environment containers, each with:
  * Independent UserDataFolder (`data/profiles/<id>/webview2_data`)
  * Independent Clash or custom proxy (`--proxy-server=...`)
  * Per-network / same-exit-IP concurrency guard + global cap
  * Native background idle suspend (`CoreWebView2.TrySuspendAsync` / `Resume`)
  * WebRTC leak guard (`--force-webrtc-ip-handling-policy=disable_non_proxied_udp`)
  * Bounded 32 MB disk cache (`--disk-cache-size=33554432`)
  * CDP timezone & locale alignment (`Emulation.setTimezoneOverride` / `setLocaleOverride`)
  * Native `CoreWebView2.CookieManager` domain-filtered Cookie injection
  * Native `CoreWebView2.WebResourceResponseReceived` passive quota capture
  * Native Windows System Tray (`NotifyIcon`) with minimize-to-tray on close
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SIDEBAR_SPLIT_WIDTH = 316
DRAWER_SPLIT_WIDTH = 340
TOPBAR_HEIGHT = 42

SKIP_STATIC_EXTENSIONS: tuple[str, ...] = (
    ".js", ".mjs", ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".map", ".mp4", ".webm",
    ".mp3", ".wav", ".pdf", ".wasm",
)

SKIP_CONTENT_TYPE_PREFIXES: tuple[str, ...] = (
    "image/",
    "font/",
    "audio/",
    "video/",
    "text/css",
    "application/javascript",
    "text/javascript",
    "application/octet-stream",
)

# Allowed native text-editing context menu items inside PrismDock's own UI inputs/selections.
# Browser-only items (back/forward/reload/print/save/inspect/viewSource/webCapture) are stripped
# so PrismDock's own UI feels like a native Windows desktop application, while user AI site
# containers remain 100% untouched standard browsers.
APP_UI_ALLOWED_CTX_ITEMS: frozenset[str] = frozenset(
    {
        "undo",
        "redo",
        "cut",
        "copy",
        "paste",
        "pasteandmatchstyle",
        "delete",
        "selectall",
    }
)

THEME_BG = {
    "dark": (12, 14, 19),
    "light": (242, 244, 248),
}

THEME_POPOVER_BG = {
    "dark": (21, 25, 34),
    "light": (255, 255, 255),
}

# Win32 constants for non-activating floating popover + Win11 rounded shadow
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
HWND_TOP = 0
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


def _enable_high_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _apply_win11_rounded_corners(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        pref = ctypes.c_int(DWMWCP_ROUND)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )
    except Exception:
        pass


def _show_window_no_activate(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        ctypes.windll.user32.SetWindowPos(
            ctypes.c_void_p(hwnd),
            ctypes.c_void_p(HWND_TOP),
            int(x),
            int(y),
            int(w),
            int(h),
            SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER,
        )
    except Exception:
        pass


def _is_static_asset_url(url: str) -> bool:
    base = url.split("?", 1)[0].split("#", 1)[0].lower()
    return base.endswith(SKIP_STATIC_EXTENSIONS)


def _load_clr_webview2() -> dict[str, Any]:
    """Load WinForms + Microsoft.Web.WebView2 assemblies from pywebview's bundled lib."""
    import webview  # type: ignore[import-not-found]
    import clr  # type: ignore[import-not-found]

    lib_dir = Path(webview.__file__).resolve().parent / "lib"
    if not lib_dir.exists() and getattr(sys, "_MEIPASS", None):
        meipass_lib = Path(sys._MEIPASS) / "webview" / "lib"
        if meipass_lib.exists():
            lib_dir = meipass_lib
    arch_dir = "win-x64" if sys.maxsize > 2**32 else "win-x86"
    native_dir = lib_dir / "runtimes" / arch_dir / "native"
    if native_dir.exists():
        os.environ["PATH"] = f"{native_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(native_dir))

    if str(lib_dir) not in sys.path:
        sys.path.append(str(lib_dir))

    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
    clr.AddReference(str(lib_dir / "Microsoft.Web.WebView2.Core.dll"))
    clr.AddReference(str(lib_dir / "Microsoft.Web.WebView2.WinForms.dll"))

    from System import Action, DateTimeOffset  # type: ignore[import-not-found]
    from System.Drawing import (  # type: ignore[import-not-found]
        Bitmap,
        Color,
        Graphics,
        Icon,
        Point,
        PointF,
        Rectangle,
        Size,
        SolidBrush,
    )
    from System.Drawing.Drawing2D import (  # type: ignore[import-not-found]
        LinearGradientBrush,
        SmoothingMode,
    )
    from System.IO import StreamReader  # type: ignore[import-not-found]
    from System.Text import Encoding  # type: ignore[import-not-found]
    from System.Threading import ApartmentState, Thread as NetThread, ThreadStart  # type: ignore[import-not-found]
    from System.Windows.Forms import (  # type: ignore[import-not-found]
        Application,
        ContextMenuStrip,
        Cursor,
        DockStyle,
        Form,
        FormBorderStyle,
        FormStartPosition,
        FormWindowState,
        MouseButtons,
        NotifyIcon,
        Panel,
        Screen,
        Timer as WinTimer,
        ToolStripMenuItem,
        ToolStripSeparator,
        ToolTipIcon,
    )
    from Microsoft.Web.WebView2.Core import (  # type: ignore[import-not-found]
        CoreWebView2Environment,
        CoreWebView2EnvironmentOptions,
    )
    from Microsoft.Web.WebView2.WinForms import WebView2  # type: ignore[import-not-found]

    return {
        "Action": Action,
        "DateTimeOffset": DateTimeOffset,
        "Bitmap": Bitmap,
        "Color": Color,
        "Graphics": Graphics,
        "Icon": Icon,
        "Point": Point,
        "PointF": PointF,
        "Rectangle": Rectangle,
        "Size": Size,
        "SolidBrush": SolidBrush,
        "LinearGradientBrush": LinearGradientBrush,
        "SmoothingMode": SmoothingMode,
        "StreamReader": StreamReader,
        "Encoding": Encoding,
        "ApartmentState": ApartmentState,
        "NetThread": NetThread,
        "ThreadStart": ThreadStart,
        "Application": Application,
        "ContextMenuStrip": ContextMenuStrip,
        "Cursor": Cursor,
        "DockStyle": DockStyle,
        "Form": Form,
        "FormBorderStyle": FormBorderStyle,
        "FormStartPosition": FormStartPosition,
        "FormWindowState": FormWindowState,
        "MouseButtons": MouseButtons,
        "NotifyIcon": NotifyIcon,
        "Panel": Panel,
        "Screen": Screen,
        "WinTimer": WinTimer,
        "ToolStripMenuItem": ToolStripMenuItem,
        "ToolStripSeparator": ToolStripSeparator,
        "ToolTipIcon": ToolTipIcon,
        "CoreWebView2Environment": CoreWebView2Environment,
        "CoreWebView2EnvironmentOptions": CoreWebView2EnvironmentOptions,
        "WebView2": WebView2,
    }


class HybridDesktopShell:
    """Single-window WinForms + multi-CoreWebView2Environment host controller."""

    def __init__(
        self,
        *,
        ui_storage_dir: Path,
        initial_theme: str = "dark",
        bg_suspend_enabled: bool = True,
        minimize_to_tray: bool = True,
        close_action: str | None = None,
        pin_enabled: bool = False,
        tray_tip_shown: bool = False,
        on_tray_tip_shown: Callable[[], None] | None = None,
        embedded_sidebar_open: bool = True,
        embedded_drawer_pinned: bool = False,
    ) -> None:
        self.ui_storage_dir = ui_storage_dir
        self.ui_storage_dir.mkdir(parents=True, exist_ok=True)
        self._theme = "light" if initial_theme == "light" else "dark"
        self._bg_suspend_enabled = bool(bg_suspend_enabled)
        norm_close = str(close_action or "").strip().lower()
        if norm_close in ("tray", "taskbar", "exit"):
            self._close_action = norm_close
        else:
            self._close_action = "tray" if bool(minimize_to_tray) else "exit"
        self._minimize_to_tray = self._close_action == "tray"
        self._pin_enabled = bool(pin_enabled)
        self._was_minimized = False
        self._lock_callback: Callable[[], Any] | None = None

        self._net: dict[str, Any] = {}
        self._form: Any = None
        self._ui_panel: Any = None
        self._ui_wv: Any = None
        self._right_panel: Any = None
        self._nav_bar: Any = None
        self._topbar_wv: Any = None
        self._stage_panel: Any = None
        self._drawer_panel: Any = None
        self._drawer_wv: Any = None
        self._popover_form: Any = None
        self._popover_wv: Any = None
        self._popover_visible = False
        self._tray_menu_form: Any = None
        self._tray_menu_wv: Any = None
        self._tray_icon: Any = None
        self._tray_lock_item: Any = None
        self._app_icon: Any = None
        self._tray_tip_shown = bool(tray_tip_shown)
        self._on_tray_tip_shown = on_tray_tip_shown
        self._sidebar_open = bool(embedded_sidebar_open)
        self._drawer_pinned = bool(embedded_drawer_pinned)
        self._drawer_open = bool(embedded_drawer_pinned)
        self._force_exit = False
        self._active_timers: list[Any] = []

        self._lock = threading.RLock()
        self._embedded_controls: dict[str, dict[str, Any]] = {}
        self._active_profile_id: str | None = None
        self._embedded_visible = False
        self._ui_url: str = ""
        self._ready_event = threading.Event()
        self._closed = False

    def set_lock_callback(self, callback: Callable[[], Any] | None) -> None:
        self._lock_callback = callback

    # ---------------- Thread-safe UI Thread Marshaling ----------------

    def _run_on_ui(self, fn: Any, timeout: float = 10.0) -> Any:
        if self._closed or self._form is None or self._form.IsDisposed:
            return None
        if not self._form.InvokeRequired:
            return fn()
        done = threading.Event()
        box: dict[str, Any] = {"result": None, "error": None}

        def wrapper() -> None:
            try:
                box["result"] = fn()
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()

        self._form.BeginInvoke(self._net["Action"](wrapper))
        if not done.wait(timeout=timeout):
            raise TimeoutError("UI thread dispatch timed out")
        if box["error"] is not None:
            raise box["error"]
        return box["result"]

    def _post_to_ui(self, fn: Any) -> None:
        """Fire-and-forget marshal to the WinForms STA thread (non-blocking)."""
        if self._closed or self._form is None or self._form.IsDisposed:
            return
        try:
            self._form.BeginInvoke(self._net["Action"](fn))
        except Exception:
            pass

    def _poll_net_task(self, task: Any, on_ok: Any, on_err: Any | None = None) -> None:
        """Non-blocking .NET Task waiter on the WinForms STA message pump (zero deadlocks)."""
        timer = self._net["WinTimer"]()
        timer.Interval = 40
        self._active_timers.append(timer)

        def on_tick(_sender: Any, _args: Any) -> None:
            if not task.IsCompleted:
                return
            timer.Stop()
            try:
                self._active_timers.remove(timer)
            except ValueError:
                pass
            timer.Dispose()
            if task.IsFaulted:
                if on_err:
                    on_err(task.Exception)
                return
            if task.IsCanceled:
                return
            try:
                on_ok(task)
            except Exception as exc:  # noqa: BLE001
                if on_err:
                    on_err(exc)

        timer.Tick += on_tick
        timer.Start()

    # ---------------- EmbeddedHostController Public Interface ----------------

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "supported": True,
                "visible": self._embedded_visible,
                "active_profile_id": self._active_profile_id,
                "running_ids": list(self._embedded_controls.keys()),
                "suspended_ids": [
                    pid for pid, e in self._embedded_controls.items() if e.get("suspended")
                ],
                "sidebar_open": self._sidebar_open,
                "drawer_open": self._drawer_open,
                "drawer_pinned": self._drawer_pinned,
            }

    def is_running(self, profile_id: str) -> bool:
        with self._lock:
            return profile_id in self._embedded_controls

    def get_active_profile_id(self) -> str | None:
        with self._lock:
            return self._active_profile_id

    def get_active_nav_state(self) -> dict[str, Any]:
        with self._lock:
            pid = self._active_profile_id
            if not pid or pid not in self._embedded_controls:
                return {
                    "current_url": "",
                    "can_go_back": False,
                    "can_go_forward": False,
                    "relay_label": "",
                    "timezone_id": "",
                    "app_id": "",
                    "home_url": "",
                }
            e = self._embedded_controls[pid]
            return {
                "current_url": e.get("current_url") or e.get("last_requested_url") or "",
                "can_go_back": bool(e.get("can_go_back", False)),
                "can_go_forward": bool(e.get("can_go_forward", False)),
                "relay_label": e.get("relay_label", ""),
                "timezone_id": e.get("timezone_id", ""),
                "app_id": e.get("app_id", ""),
                "home_url": e.get("home_url", ""),
            }

    def notify_ui_refresh(self) -> None:
        self._post_to_ui(self._notify_ui_refresh_on_ui)

    def update_settings(
        self,
        *,
        bg_suspend_enabled: bool | None = None,
        minimize_to_tray: bool | None = None,
        close_action: str | None = None,
        pin_enabled: bool | None = None,
        embedded_sidebar_open: bool | None = None,
        embedded_drawer_pinned: bool | None = None,
    ) -> None:
        if bg_suspend_enabled is not None:
            self._bg_suspend_enabled = bool(bg_suspend_enabled)
        if close_action is not None:
            norm = str(close_action).strip().lower()
            if norm in ("tray", "taskbar", "exit"):
                self._close_action = norm
                self._minimize_to_tray = norm == "tray"
        elif minimize_to_tray is not None:
            self._minimize_to_tray = bool(minimize_to_tray)
            self._close_action = "tray" if self._minimize_to_tray else "exit"
        if pin_enabled is not None:
            self._pin_enabled = bool(pin_enabled)
        layout_changed = False
        if embedded_sidebar_open is not None:
            self._sidebar_open = bool(embedded_sidebar_open)
            layout_changed = True
        if embedded_drawer_pinned is not None:
            self._drawer_pinned = bool(embedded_drawer_pinned)
            if self._drawer_pinned:
                self._drawer_open = True
            layout_changed = True

        def _sync() -> None:
            if self._tray_lock_item is not None:
                self._tray_lock_item.Visible = bool(self._pin_enabled)
            if layout_changed and self._embedded_visible:
                self._apply_split_layout(True)
            # Apply suspend/resume immediately according to updated bg_suspend_enabled
            if self._bg_suspend_enabled:
                self._suspend_hidden_embedded_on_ui()
            else:
                for entry in self._embedded_controls.values():
                    self._resume_entry_on_ui(entry)
                self._notify_ui_refresh_on_ui()

        self._post_to_ui(_sync)

    def request_exit(self) -> None:
        """Gracefully force-close the desktop shell (bypasses tray/taskbar interception)."""
        self._force_exit = True

        def _exit_on_ui() -> None:
            self._hide_popover_on_ui()
            if self._tray_icon is not None:
                try:
                    self._tray_icon.Visible = False
                except Exception:
                    pass
            if self._form is not None and not self._form.IsDisposed:
                try:
                    # Hide immediately so no unpainted ghost window frame lingers during WebView2 teardown
                    self._form.Hide()
                except Exception:
                    pass
                self._form.Close()
            try:
                self._net["Application"].ExitThread()
            except Exception:
                pass

        self._post_to_ui(_exit_on_ui)

    def bring_to_front(self) -> None:
        """Restore the window from system tray or taskbar and bring it to foreground."""
        self._post_to_ui(self._restore_from_tray_on_ui)

    def set_window_mode(self, mode: str) -> dict[str, Any]:
        """Support workbench vs left-dock mode for independent fingerprint-chromium profiles."""
        def _apply() -> dict[str, Any]:
            from core.window_manager import WindowManager

            self._hide_popover_on_ui()
            work = WindowManager().get_work_area()
            if mode == "dock":
                self._apply_split_layout(False)
                self._form.Location = self._net["Point"](work.left, work.top)
                self._form.Size = self._net["Size"](332, max(600, work.height))
            else:
                width = min(1380, max(1060, work.width - 100))
                height = min(860, max(660, work.height - 80))
                x = work.left + max(0, (work.width - width) // 2)
                y = work.top + max(0, (work.height - height) // 2)
                self._form.Location = self._net["Point"](x, y)
                self._form.Size = self._net["Size"](width, height)
            return {"ok": True, "mode": mode}

        return self._run_on_ui(_apply) or {"ok": False, "mode": mode}

    def apply_theme(self, theme: str) -> None:
        self._theme = "light" if theme == "light" else "dark"
        if self._form is not None and not self._closed:
            self._post_to_ui(self._apply_native_palette)

    def set_embedded_visible(self, show: bool) -> dict[str, Any]:
        def _apply() -> dict[str, Any]:
            self._hide_popover_on_ui()
            has_active = self._active_profile_id in self._embedded_controls
            want_show = bool(show and has_active)
            self._apply_split_layout(want_show)
            return {
                "ok": True,
                "visible": self._embedded_visible,
                "sidebar_open": self._sidebar_open,
                "drawer_open": self._drawer_open,
                "drawer_pinned": self._drawer_pinned,
            }

        return self._run_on_ui(_apply) or {"ok": False, "visible": False}

    def set_split_panes(
        self,
        *,
        sidebar_open: bool | None = None,
        drawer_open: bool | None = None,
        drawer_pinned: bool | None = None,
    ) -> dict[str, Any]:
        """Expand/collapse left sidebar and right plugin drawer in embedded browser mode."""
        def _apply() -> dict[str, Any]:
            self._hide_popover_on_ui()
            if sidebar_open is not None:
                self._sidebar_open = bool(sidebar_open)
            if drawer_pinned is not None:
                self._drawer_pinned = bool(drawer_pinned)
                if drawer_open is None and self._drawer_pinned:
                    self._drawer_open = True
            if drawer_open is not None:
                self._drawer_open = bool(drawer_open)
            if self._embedded_visible:
                self._apply_split_layout(True)
            else:
                self._notify_ui_refresh_on_ui()
            return {
                "ok": True,
                "visible": self._embedded_visible,
                "sidebar_open": self._sidebar_open,
                "drawer_open": self._drawer_open,
                "drawer_pinned": self._drawer_pinned,
            }

        return self._run_on_ui(_apply) or {
            "ok": False,
            "sidebar_open": self._sidebar_open,
            "drawer_open": self._drawer_open,
            "drawer_pinned": self._drawer_pinned,
        }

    def open_plugin_workbench_in_ui(
        self,
        plugin_id: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Open a plugin's full workbench modal inside the main UI WebView."""
        def _apply() -> dict[str, Any]:
            self._hide_popover_on_ui()
            if self._embedded_visible:
                self._apply_split_layout(False)
            if (
                self._ui_wv is not None
                and not self._ui_wv.IsDisposed
                and self._ui_wv.CoreWebView2 is not None
            ):
                pid_js = json.dumps(str(plugin_id))
                params_js = json.dumps(params if isinstance(params, dict) else {})
                self._ui_wv.CoreWebView2.ExecuteScriptAsync(
                    f"window.openPluginWorkbenchFromHost && window.openPluginWorkbenchFromHost({pid_js}, {params_js});"
                )
            return {"ok": True, "plugin_id": plugin_id}

        return self._run_on_ui(_apply) or {"ok": False, "plugin_id": plugin_id}

    def set_popover(
        self,
        *,
        show: bool,
        x: int = 160,
        width: int = 120,
        meter_count: int = 1,
        mode: str = "quota",
        height: int = 0,
    ) -> dict[str, Any]:
        """Show or hide the non-activating modern Win11 rounded popover (quota details or quick switcher)."""
        def _apply() -> dict[str, Any]:
            if not show or not self._embedded_visible or self._popover_form is None:
                self._hide_popover_on_ui()
                return {"ok": True, "visible": False, "mode": mode}
            self._show_popover_on_ui(
                x=x,
                anchor_width=width,
                meter_count=meter_count,
                mode=mode,
                explicit_height=height,
            )
            return {"ok": True, "visible": True, "mode": mode}

        return self._run_on_ui(_apply) or {"ok": False, "visible": False}

    def release_background(self) -> dict[str, Any]:
        """Unload all hidden/non-active embedded WebView2 containers while keeping active session intact."""
        def _release() -> dict[str, Any]:
            released: list[str] = []
            for pid in list(self._embedded_controls.keys()):
                if pid == self._active_profile_id:
                    continue
                if self._dispose_embedded_on_ui(pid):
                    released.append(pid)
            self._notify_ui_refresh_on_ui()
            return {"released_count": len(released), "released_ids": released}

        return self._run_on_ui(_release) or {"released_count": 0, "released_ids": []}

    def open_profile(
        self,
        *,
        profile_id: str,
        profile_name: str,
        user_data_dir: str,
        browser_args: str,
        url: str,
        app_id: str = "",
        home_url: str = "",
        lang: str = "en-US",
        timezone_id: str = "",
        relay_label: str = "",
        network_bucket: str = "default-network",
        quota_url_patterns: list[str] | None = None,
        pending_cookies: list[dict[str, Any]] | None = None,
        on_passive_response: Callable[[str, str, str, int, str], bool] | None = None,
        on_cookies_applied: Callable[[], None] | None = None,
        max_concurrent: int = 4,
        same_network_max: int = 1,
    ) -> dict[str, Any]:
        def _open() -> dict[str, Any]:
            evicted: str | None = None
            reused = False
            self._hide_popover_on_ui()

            if profile_id in self._embedded_controls:
                reused = True
                entry = self._embedded_controls[profile_id]
                entry["profile_name"] = profile_name
                entry["app_id"] = app_id or entry.get("app_id", "")
                entry["home_url"] = home_url or entry.get("home_url", url)
                entry["relay_label"] = relay_label
                entry["timezone_id"] = timezone_id
                entry["network_bucket"] = network_bucket
                if quota_url_patterns is not None:
                    entry["quota_url_patterns"] = list(quota_url_patterns)
                if on_passive_response is not None:
                    entry["on_passive_response"] = on_passive_response

                self._resume_entry_on_ui(entry)

                if pending_cookies and entry.get("ready") and entry["wv"].CoreWebView2 is not None:
                    self._inject_cookies_on_ui(entry["wv"].CoreWebView2, pending_cookies)
                    if on_cookies_applied:
                        try:
                            on_cookies_applied()
                        except Exception:
                            pass
                    entry["wv"].CoreWebView2.Reload()
                elif url and entry.get("ready") and entry.get("last_requested_url") != url:
                    entry["last_requested_url"] = url
                    entry["wv"].CoreWebView2.Navigate(url)
            else:
                # 1. Per-network / same-exit-IP concurrency guard (prevents same-IP concurrent risk)
                same_bucket_ids = [
                    pid
                    for pid, e in self._embedded_controls.items()
                    if e.get("network_bucket", "default-network") == network_bucket
                ]
                if len(same_bucket_ids) >= max(1, int(same_network_max)):
                    victim_id = same_bucket_ids[0]
                    self._dispose_embedded_on_ui(victim_id)
                    evicted = victim_id

                # 2. Global memory cap across distinct exits
                if len(self._embedded_controls) >= max(1, int(max_concurrent)):
                    oldest_id = next(iter(self._embedded_controls.keys()))
                    self._dispose_embedded_on_ui(oldest_id)
                    evicted = oldest_id

                wv = self._net["WebView2"]()
                wv.Dock = self._net["DockStyle"].Fill
                wv.Visible = False
                wv.DefaultBackgroundColor = self._rgb(THEME_BG.get(self._theme, THEME_BG["dark"]))
                self._stage_panel.Controls.Add(wv)

                entry = {
                    "profile_id": profile_id,
                    "profile_name": profile_name,
                    "app_id": app_id,
                    "home_url": home_url or url,
                    "relay_label": relay_label,
                    "timezone_id": timezone_id,
                    "network_bucket": network_bucket,
                    "lang": lang,
                    "last_requested_url": url,
                    "current_url": url,
                    "can_go_back": False,
                    "can_go_forward": False,
                    "quota_url_patterns": list(quota_url_patterns or []),
                    "pending_cookies": list(pending_cookies or []),
                    "on_passive_response": on_passive_response,
                    "on_cookies_applied": on_cookies_applied,
                    "wv": wv,
                    "ready": False,
                    "suspended": False,
                }
                self._embedded_controls[profile_id] = entry
                self._init_isolated_webview(entry, user_data_dir, browser_args, url, lang, timezone_id)

            self._switch_active_embedded_on_ui(profile_id)
            return {
                "reused": reused,
                "evicted": evicted,
                "active_profile_id": profile_id,
                "visible": self._embedded_visible,
            }

        return self._run_on_ui(_open) or {"reused": False, "evicted": None}

    def navigate(self, profile_id: str, url: str) -> dict[str, Any]:
        def _nav() -> dict[str, Any]:
            pid = profile_id or self._active_profile_id
            if not pid or pid not in self._embedded_controls:
                return {"ok": False, "reason": "embedded-not-running"}
            entry = self._embedded_controls[pid]
            self._resume_entry_on_ui(entry)
            norm_url = url if "://" in url else f"https://{url}"
            entry["last_requested_url"] = norm_url
            if entry["ready"] and entry["wv"].CoreWebView2 is not None:
                entry["wv"].CoreWebView2.Navigate(norm_url)
            self._notify_ui_refresh_on_ui()
            return {"ok": True, "url": norm_url}

        return self._run_on_ui(_nav) or {"ok": False}

    def nav_action(self, action: str, profile_id: str | None = None) -> dict[str, Any]:
        def _act() -> dict[str, Any]:
            self._hide_popover_on_ui()
            pid = profile_id or self._active_profile_id
            if not pid or pid not in self._embedded_controls:
                return {"ok": False, "reason": "embedded-not-running"}
            entry = self._embedded_controls[pid]
            if not entry.get("ready") or entry["wv"].CoreWebView2 is None:
                return {"ok": False, "reason": "webview-initializing"}
            self._resume_entry_on_ui(entry)
            core = entry["wv"].CoreWebView2
            if action == "back":
                if core.CanGoBack:
                    core.GoBack()
            elif action == "forward":
                if core.CanGoForward:
                    core.GoForward()
            elif action == "reload":
                core.Reload()
            elif action == "hard_reload":
                try:
                    core.CallDevToolsProtocolMethodAsync("Network.clearBrowserCache", "{}")
                    core.CallDevToolsProtocolMethodAsync("Page.reload", '{"ignoreCache":true}')
                except Exception:
                    core.Reload()
            elif action == "home":
                target = entry.get("home_url") or entry.get("last_requested_url") or ""
                if target:
                    entry["last_requested_url"] = target
                    core.Navigate(target)
            entry["can_go_back"] = bool(core.CanGoBack)
            entry["can_go_forward"] = bool(core.CanGoForward)
            self._notify_ui_refresh_on_ui()
            return {"ok": True, "action": action, "url": entry.get("current_url", "")}

        return self._run_on_ui(_act) or {"ok": False}

    def apply_cookies(self, profile_id: str, cookies: list[dict[str, Any]]) -> bool:
        """Inject parsed cookies live into a running embedded WebView2 session."""
        if not cookies:
            return False

        def _apply() -> bool:
            entry = self._embedded_controls.get(profile_id)
            if not entry:
                return False
            if not entry.get("ready") or entry["wv"].CoreWebView2 is None:
                entry["pending_cookies"] = list(cookies)
                return False
            self._resume_entry_on_ui(entry)
            core = entry["wv"].CoreWebView2
            self._inject_cookies_on_ui(core, cookies)
            core.Reload()
            return True

        return bool(self._run_on_ui(_apply))

    def export_cookies(
        self,
        profile_id: str,
        *,
        user_data_dir: str = "",
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        """Export cookies from a live or offline isolated WebView2 container via official CookieManager."""
        done = threading.Event()
        box: dict[str, Any] = {"cookies": [], "source": "empty", "error": ""}

        def _start() -> None:
            try:
                entry = self._embedded_controls.get(profile_id)
                if entry and entry.get("ready") and entry["wv"].CoreWebView2 is not None:
                    was_suspended = bool(entry.get("suspended"))
                    if was_suspended:
                        self._resume_entry_on_ui(entry)
                    cm = entry["wv"].CoreWebView2.CookieManager
                    if cm is None:
                        box["error"] = "CookieManager 不可用"
                        done.set()
                        return
                    task = cm.GetCookiesAsync("")

                    def on_live_ok(t: Any) -> None:
                        try:
                            box["cookies"] = self._serialize_wv2_cookies_on_ui(t.Result)
                            box["source"] = "live_session"
                        except Exception as exc:  # noqa: BLE001
                            box["error"] = str(exc)
                        finally:
                            if was_suspended and self._active_profile_id != profile_id:
                                try:
                                    self._suspend_hidden_embedded_on_ui()
                                except Exception:
                                    pass
                            done.set()

                    def on_live_err(exc: Any) -> None:
                        box["error"] = str(exc)
                        done.set()

                    self._poll_net_task(task, on_live_ok, on_live_err)
                    return

                # Offline container: read via temporary offscreen WebView2 (zero navigation, zero flicker)
                udd = Path(user_data_dir) if user_data_dir else None
                if udd is None or not (udd / "EBWebView").exists():
                    box["source"] = "empty"
                    done.set()
                    return

                temp_wv = self._net["WebView2"]()
                temp_wv.Location = self._net["Point"](-200, -200)
                temp_wv.Size = self._net["Size"](1, 1)
                temp_wv.Visible = True
                self._form.Controls.Add(temp_wv)
                temp_wv.CreateControl()

                def _cleanup_temp() -> None:
                    try:
                        self._form.Controls.Remove(temp_wv)
                    except Exception:
                        pass
                    try:
                        if not temp_wv.IsDisposed:
                            temp_wv.Dispose()
                    except Exception:
                        pass

                def on_fail(exc: Any) -> None:
                    box["error"] = str(exc)
                    _cleanup_temp()
                    done.set()

                opts = self._net["CoreWebView2EnvironmentOptions"]()
                env_task = self._net["CoreWebView2Environment"].CreateAsync(None, str(udd), opts)

                def on_env(t_env: Any) -> None:
                    if temp_wv.IsDisposed:
                        on_fail("临时容器已释放")
                        return
                    init_task = temp_wv.EnsureCoreWebView2Async(t_env.Result)

                    def on_init(_t_init: Any) -> None:
                        if temp_wv.IsDisposed or temp_wv.CoreWebView2 is None:
                            on_fail("CoreWebView2 初始化未完成")
                            return
                        cm = temp_wv.CoreWebView2.CookieManager
                        if cm is None:
                            on_fail("CookieManager 不可用")
                            return
                        ck_task = cm.GetCookiesAsync("")

                        def on_ck(t_ck: Any) -> None:
                            try:
                                box["cookies"] = self._serialize_wv2_cookies_on_ui(t_ck.Result)
                                box["source"] = "offline_webview2"
                            except Exception as exc:  # noqa: BLE001
                                box["error"] = str(exc)
                            finally:
                                _cleanup_temp()
                                done.set()

                        self._poll_net_task(ck_task, on_ck, on_fail)

                    self._poll_net_task(init_task, on_init, on_fail)

                self._poll_net_task(env_task, on_env, on_fail)
            except Exception as exc:  # noqa: BLE001
                box["error"] = str(exc)
                done.set()

        self._post_to_ui(_start)
        if not done.wait(timeout=max(2.0, float(timeout))):
            return {"cookies": [], "source": "timeout", "error": "读取容器 Cookie 超时，请稍后重试。"}
        return box

    def close_profile(self, profile_id: str) -> bool:
        def _close() -> bool:
            self._hide_popover_on_ui()
            return self._dispose_embedded_on_ui(profile_id)

        return bool(self._run_on_ui(_close))

    def close_all(self) -> int:
        def _close_all() -> int:
            self._hide_popover_on_ui()
            ids = list(self._embedded_controls.keys())
            count = 0
            for pid in ids:
                if self._dispose_embedded_on_ui(pid):
                    count += 1
            return count

        return int(self._run_on_ui(_close_all) or 0)

    # ---------------- Native Suspend / Resume & Popover Helpers ----------------

    def _suspend_entry_on_ui(self, entry: dict[str, Any]) -> None:
        if not entry.get("ready") or entry.get("suspended"):
            return
        wv = entry.get("wv")
        if wv is None or wv.IsDisposed or wv.CoreWebView2 is None:
            return
        # WebView2 requires the control to be hidden before TrySuspendAsync succeeds
        if wv.Visible and self._embedded_visible and self._form.Visible:
            return
        try:
            task = wv.CoreWebView2.TrySuspendAsync()

            def on_done(t: Any) -> None:
                try:
                    if bool(t.Result):
                        entry["suspended"] = True
                        self._notify_ui_refresh_on_ui()
                except Exception:
                    pass

            self._poll_net_task(task, on_done)
        except Exception:
            pass

    def _resume_entry_on_ui(self, entry: dict[str, Any]) -> None:
        if not entry.get("suspended"):
            return
        wv = entry.get("wv")
        if wv is None or wv.IsDisposed or wv.CoreWebView2 is None:
            entry["suspended"] = False
            return
        try:
            wv.CoreWebView2.Resume()
        except Exception:
            pass
        entry["suspended"] = False

    def _suspend_hidden_embedded_on_ui(self, *, suspend_all: bool = False) -> None:
        if not self._bg_suspend_enabled:
            return
        for pid, entry in self._embedded_controls.items():
            if suspend_all or not self._embedded_visible or pid != self._active_profile_id:
                self._suspend_entry_on_ui(entry)

    def _show_popover_on_ui(
        self,
        *,
        x: int,
        anchor_width: int,
        meter_count: int,
        mode: str = "quota",
        explicit_height: int = 0,
    ) -> None:
        pf = self._popover_form
        if pf is None or pf.IsDisposed or not self._form.Visible:
            return
        try:
            scale = float(self._form.DeviceDpi) / 96.0
        except Exception:
            scale = 1.0

        if mode == "switcher":
            pop_w = int(round(332 * scale))
            est_h = max(140, min(430, int(explicit_height or 280)))
        else:
            pop_w = int(round(344 * scale))
            est_h = int(explicit_height) if explicit_height > 0 else (112 + max(1, min(4, int(meter_count))) * 76)
        pop_h = int(round(est_h * scale))

        anchor_px_x = int(round(x * scale))
        anchor_px_y = int(round((TOPBAR_HEIGHT + 4) * scale))
        screen_pt = self._nav_bar.PointToScreen(self._net["Point"](anchor_px_x, anchor_px_y))

        work = self._net["Screen"].FromControl(self._form).WorkingArea
        px = min(max(work.Left + 8, screen_pt.X), max(work.Left + 8, work.Right - pop_w - 8))
        py = min(max(work.Top + 8, screen_pt.Y), max(work.Top + 8, work.Bottom - pop_h - 8))

        if not pf.IsHandleCreated:
            pf.CreateControl()
        hwnd = int(pf.Handle.ToInt64())
        _apply_win11_rounded_corners(hwnd)
        self._notify_popover_only_on_ui()
        _show_window_no_activate(hwnd, px, py, pop_w, pop_h)
        pf.Visible = True
        self._popover_visible = True

    def _hide_popover_on_ui(self) -> None:
        if self._popover_form is not None and not self._popover_form.IsDisposed:
            try:
                if self._popover_form.Visible:
                    self._popover_form.Hide()
            except Exception:
                pass
        self._popover_visible = False

    def _create_app_icon(self) -> Any:
        """Render a crisp 32x32 PrismDock diamond icon programmatically (zero external .ico file)."""
        net = self._net
        bmp = net["Bitmap"](32, 32)
        g = net["Graphics"].FromImage(bmp)
        try:
            g.SmoothingMode = net["SmoothingMode"].AntiAlias
            rect = net["Rectangle"](2, 2, 28, 28)
            brush = net["LinearGradientBrush"](
                rect,
                net["Color"].FromArgb(75, 123, 255),
                net["Color"].FromArgb(124, 92, 255),
                45.0,
            )
            try:
                g.FillEllipse(brush, 2, 2, 28, 28)
            finally:
                brush.Dispose()

            white = net["SolidBrush"](net["Color"].White)
            try:
                pts = [
                    net["PointF"](16.0, 7.0),
                    net["PointF"](24.0, 16.0),
                    net["PointF"](16.0, 25.0),
                    net["PointF"](8.0, 16.0),
                ]
                g.FillPolygon(white, pts)
            finally:
                white.Dispose()
        finally:
            g.Dispose()

        icon = net["Icon"].FromHandle(bmp.GetHicon())
        bmp.Dispose()
        return icon

    def _restore_from_tray_on_ui(self) -> None:
        if self._form is None or self._form.IsDisposed:
            return
        self._form.Show()
        if self._form.WindowState == self._net["FormWindowState"].Minimized:
            self._form.WindowState = self._net["FormWindowState"].Normal
        self._was_minimized = False
        try:
            self._form.TopMost = True
            self._form.TopMost = False
        except Exception:
            pass
        self._form.Activate()
        if self._embedded_visible and self._active_profile_id in self._embedded_controls:
            self._resume_entry_on_ui(self._embedded_controls[self._active_profile_id])
        self._notify_ui_refresh_on_ui()

    def handle_tray_action(self, action: str) -> dict[str, Any]:
        """Dispatch an action clicked inside the modern Win11 HTML system tray popup menu."""
        act = str(action or "").strip().lower()

        def _exec() -> dict[str, Any]:
            self._hide_tray_menu_on_ui()
            if act == "hide":
                return {"ok": True, "action": "hide"}
            if act == "show":
                self._restore_from_tray_on_ui()
                return {"ok": True, "action": "show"}
            if act == "release_bg":
                released: list[str] = []
                for pid in list(self._embedded_controls.keys()):
                    if pid == self._active_profile_id:
                        continue
                    if self._dispose_embedded_on_ui(pid):
                        released.append(pid)
                self._notify_ui_refresh_on_ui()
                return {"ok": True, "action": "release_bg", "released_count": len(released)}
            if act == "lock":
                if self._lock_callback is not None:
                    try:
                        self._lock_callback()
                    except Exception:
                        pass
                self._restore_from_tray_on_ui()
                return {"ok": True, "action": "lock"}
            if act == "exit":
                self._force_exit = True
                self._hide_popover_on_ui()
                if self._tray_icon is not None:
                    try:
                        self._tray_icon.Visible = False
                    except Exception:
                        pass
                if self._form is not None and not self._form.IsDisposed:
                    try:
                        self._form.Hide()
                    except Exception:
                        pass
                    self._form.Close()
                try:
                    self._net["Application"].ExitThread()
                except Exception:
                    pass
                return {"ok": True, "action": "exit"}
            return {"ok": False, "error": f"unknown tray action: {act}"}

        if act == "exit":
            self._post_to_ui(_exec)
            return {"ok": True, "action": "exit"}
        return self._run_on_ui(_exec) or {"ok": False}

    def _hide_tray_menu_on_ui(self) -> None:
        if self._tray_menu_form is not None and not self._tray_menu_form.IsDisposed:
            try:
                self._tray_menu_form.Hide()
            except Exception:
                pass

    def _show_tray_menu_on_ui(self) -> None:
        mf = self._tray_menu_form
        if mf is None or mf.IsDisposed:
            return
        try:
            scale = float(self._form.DeviceDpi) / 96.0
        except Exception:
            scale = 1.0
        menu_w = int(round(238 * scale))
        menu_h = int(round((194 if self._pin_enabled else 160) * scale))

        pos = self._net["Cursor"].Position
        work = self._net["Screen"].FromPoint(pos).WorkingArea
        px = min(max(work.Left + 8, pos.X - menu_w + 18), max(work.Left + 8, work.Right - menu_w - 8))
        py = pos.Y - menu_h - 6
        if py < work.Top + 8:
            py = min(work.Bottom - menu_h - 8, pos.Y + 6)
        py = max(work.Top + 8, py)

        mf.Size = self._net["Size"](menu_w, menu_h)
        mf.Location = self._net["Point"](int(px), int(py))
        if not mf.IsHandleCreated:
            mf.CreateControl()
        hwnd = int(mf.Handle.ToInt64())
        _apply_win11_rounded_corners(hwnd)

        # Sync live theme & container counts into the tray popup before showing
        running_cnt = len(self._embedded_controls)
        bg_cnt = max(0, running_cnt - (1 if (self._embedded_visible and self._active_profile_id in self._embedded_controls) else 0))
        payload = json.dumps(
            {
                "theme": self._theme,
                "running_count": running_cnt,
                "bg_count": bg_cnt,
                "pin_enabled": bool(self._pin_enabled),
            }
        )
        try:
            if self._tray_menu_wv is not None and not self._tray_menu_wv.IsDisposed and self._tray_menu_wv.CoreWebView2 is not None:
                self._tray_menu_wv.CoreWebView2.ExecuteScriptAsync(
                    f"window.updateTrayState && window.updateTrayState({payload});"
                )
        except Exception:
            pass

        mf.Show()
        try:
            ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        except Exception:
            pass
        mf.Activate()

    def _build_tray_icon(self) -> None:
        net = self._net
        tray = net["NotifyIcon"]()
        tray.Text = "PrismDock — 通用多身份隔离工作台"
        tray.Icon = self._app_icon
        tray.Visible = True
        tray.DoubleClick += lambda _s, _e: self._restore_from_tray_on_ui()

        def on_tray_mouse_up(_s: Any, args: Any) -> None:
            try:
                if args.Button == net["MouseButtons"].Right:
                    self._show_tray_menu_on_ui()
            except Exception:
                pass

        tray.MouseUp += on_tray_mouse_up
        self._tray_icon = tray
        self._tray_lock_item = None

    # ---------------- Internal UI Thread Helpers ----------------

    def _serialize_wv2_cookies_on_ui(self, cookie_list: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if cookie_list is None:
            return out
        for c in cookie_list:
            try:
                name = str(c.Name or "").strip()
                domain = str(c.Domain or "").strip()
                if not name:
                    continue
                same_raw = str(c.SameSite).lower()
                if "strict" in same_raw:
                    same_site = "strict"
                elif "lax" in same_raw:
                    same_site = "lax"
                else:
                    same_site = "no_restriction"
                item: dict[str, Any] = {
                    "name": name,
                    "value": str(c.Value or ""),
                    "domain": domain,
                    "path": str(c.Path or "/"),
                    "httpOnly": bool(c.IsHttpOnly),
                    "secure": bool(c.IsSecure),
                    "sameSite": same_site,
                }
                if not bool(c.IsSession):
                    try:
                        exp_dt = c.Expires
                        if exp_dt is not None and 1971 <= int(exp_dt.Year) <= 9998:
                            dt = datetime(
                                int(exp_dt.Year),
                                int(exp_dt.Month),
                                int(exp_dt.Day),
                                int(exp_dt.Hour),
                                int(exp_dt.Minute),
                                int(exp_dt.Second),
                                tzinfo=timezone.utc,
                            )
                            item["expirationDate"] = int(dt.timestamp())
                    except Exception:
                        pass
                out.append(item)
            except Exception:
                continue
        return out

    def _inject_cookies_on_ui(self, core: Any, cookies: list[dict[str, Any]]) -> int:
        cm = core.CookieManager
        if cm is None:
            return 0
        dto = self._net["DateTimeOffset"]
        count = 0
        for item in cookies:
            try:
                name = str(item.get("name") or "").strip()
                domain = str(item.get("domain") or "").strip()
                if not name or not domain:
                    continue
                value = str(item.get("value") or "")
                path = str(item.get("path") or "/")
                cookie = cm.CreateCookie(name, value, domain, path)
                cookie.IsHttpOnly = bool(item.get("http_only", False))
                cookie.IsSecure = bool(item.get("secure", True))
                exp = item.get("expires")
                if isinstance(exp, (int, float)) and exp > 0:
                    try:
                        cookie.Expires = dto.FromUnixTimeSeconds(int(exp)).UtcDateTime
                    except Exception:
                        pass
                cm.AddOrUpdateCookie(cookie)
                count += 1
            except Exception:
                continue
        return count

    def _attach_passive_quota_listener(self, core: Any, entry: dict[str, Any]) -> None:
        """Passively inspect strictly plugin-whitelisted HTTP responses for quota snapshots."""
        StreamReader = self._net["StreamReader"]
        Encoding = self._net["Encoding"]

        def on_response_received(_sender: Any, args: Any) -> None:
            try:
                patterns = entry.get("quota_url_patterns") or []
                callback = entry.get("on_passive_response")
                if not patterns or callback is None:
                    return

                req_uri = str(args.Request.Uri or "")
                if not req_uri or _is_static_asset_url(req_uri):
                    return
                if not any(pat in req_uri for pat in patterns):
                    return

                status = int(args.Response.StatusCode)
                if status < 200 or status >= 300:
                    return

                try:
                    headers = args.Response.Headers
                    if headers.Contains("Content-Type"):
                        ctype = str(headers.GetHeader("Content-Type") or "").lower()
                        if ctype.startswith(SKIP_CONTENT_TYPE_PREFIXES):
                            return
                except Exception:
                    pass

                content_task = args.Response.GetContentAsync()

                def on_stream_ready(completed_task: Any) -> None:
                    stream = None
                    reader = None
                    try:
                        stream = completed_task.Result
                        if stream is None:
                            return
                        reader = StreamReader(stream, Encoding.UTF8)
                        body_text = str(reader.ReadToEnd())
                    except Exception:
                        return
                    finally:
                        try:
                            if reader is not None:
                                reader.Dispose()
                            elif stream is not None:
                                stream.Dispose()
                        except Exception:
                            pass

                    if not body_text:
                        return

                    pid = entry["profile_id"]
                    aid = entry.get("app_id", "")

                    def _dispatch_bg() -> None:
                        try:
                            updated = bool(callback(pid, aid, req_uri, status, body_text))
                            if updated:
                                self.notify_ui_refresh()
                        except Exception:
                            pass

                    threading.Thread(target=_dispatch_bg, daemon=True).start()

                self._poll_net_task(content_task, on_stream_ready)
            except Exception:
                pass

        core.WebResourceResponseReceived += on_response_received

    def _init_isolated_webview(
        self,
        entry: dict[str, Any],
        user_data_dir: str,
        browser_args: str,
        url: str,
        lang: str,
        timezone_id: str,
    ) -> None:
        opts = self._net["CoreWebView2EnvironmentOptions"]()
        opts.AdditionalBrowserArguments = browser_args
        opts.Language = lang or "en-US"

        env_task = self._net["CoreWebView2Environment"].CreateAsync(None, user_data_dir, opts)

        def on_env_ready(completed_env_task: Any) -> None:
            if entry["profile_id"] not in self._embedded_controls:
                return
            env = completed_env_task.Result
            wv = entry["wv"]
            if wv.IsDisposed:
                return
            init_task = wv.EnsureCoreWebView2Async(env)

            def on_core_ready(_completed_init: Any) -> None:
                if entry["profile_id"] not in self._embedded_controls or wv.IsDisposed:
                    return
                core = wv.CoreWebView2
                if core is None:
                    return
                entry["ready"] = True

                if timezone_id:
                    try:
                        core.CallDevToolsProtocolMethodAsync(
                            "Emulation.setTimezoneOverride",
                            json.dumps({"timezoneId": timezone_id}),
                        )
                    except Exception:
                        pass
                if lang:
                    try:
                        core.CallDevToolsProtocolMethodAsync(
                            "Emulation.setLocaleOverride",
                            json.dumps({"locale": lang}),
                        )
                    except Exception:
                        pass

                pending = entry.get("pending_cookies") or []
                if pending:
                    injected = self._inject_cookies_on_ui(core, pending)
                    entry["pending_cookies"] = []
                    cb = entry.get("on_cookies_applied")
                    if injected > 0 and cb is not None:
                        try:
                            cb()
                        except Exception:
                            pass

                self._attach_passive_quota_listener(core, entry)

                def on_new_window(_s: Any, args: Any) -> None:
                    try:
                        target_uri = str(args.Uri)
                        args.Handled = True
                        if target_uri:
                            core.Navigate(target_uri)
                    except Exception:
                        pass

                def on_nav_state_changed(_s: Any, _args: Any) -> None:
                    try:
                        cur = str(wv.Source) if wv.Source is not None else ""
                        entry["current_url"] = cur
                        entry["can_go_back"] = bool(core.CanGoBack)
                        entry["can_go_forward"] = bool(core.CanGoForward)
                        if self._active_profile_id == entry["profile_id"]:
                            self._notify_topbar_only_on_ui()
                    except Exception:
                        pass

                core.NewWindowRequested += on_new_window
                core.HistoryChanged += on_nav_state_changed
                wv.SourceChanged += on_nav_state_changed
                core.Navigate(entry["last_requested_url"])
                self._notify_ui_refresh_on_ui()

            self._poll_net_task(init_task, on_core_ready)

        self._poll_net_task(env_task, on_env_ready)

    def _switch_active_embedded_on_ui(self, profile_id: str) -> None:
        self._active_profile_id = profile_id
        for pid, entry in self._embedded_controls.items():
            visible = pid == profile_id
            if visible:
                self._resume_entry_on_ui(entry)
            entry["wv"].Visible = visible
            if visible:
                entry["wv"].BringToFront()

        self._apply_split_layout(True)
        self._suspend_hidden_embedded_on_ui()

    def _dispose_embedded_on_ui(self, profile_id: str) -> bool:
        entry = self._embedded_controls.pop(profile_id, None)
        if not entry:
            return False
        wv = entry["wv"]
        try:
            self._stage_panel.Controls.Remove(wv)
            wv.Dispose()
        except Exception:
            pass
        if self._active_profile_id == profile_id:
            if self._embedded_controls:
                next_id = next(reversed(self._embedded_controls.keys()))
                self._switch_active_embedded_on_ui(next_id)
            else:
                self._active_profile_id = None
                self._apply_split_layout(False)
        else:
            self._notify_ui_refresh_on_ui()
        return True

    def _apply_split_layout(self, show_embedded: bool) -> None:
        was_visible = self._embedded_visible
        self._embedded_visible = bool(show_embedded and self._active_profile_id in self._embedded_controls)
        if not was_visible and self._embedded_visible and self._drawer_pinned:
            self._drawer_open = True
        DockStyle = self._net["DockStyle"]

        if not self._embedded_visible:
            self._hide_popover_on_ui()

        self._form.SuspendLayout()
        try:
            if self._embedded_visible:
                min_w = 960
                if self._sidebar_open and self._drawer_open:
                    min_w = 1280
                if self._form.Width < min_w:
                    self._form.Width = max(1360, min_w)

                self._ui_panel.Dock = DockStyle.Left
                self._ui_panel.Width = SIDEBAR_SPLIT_WIDTH
                self._ui_panel.Visible = bool(self._sidebar_open)

                if self._drawer_panel is not None:
                    self._drawer_panel.Dock = DockStyle.Right
                    self._drawer_panel.Width = DRAWER_SPLIT_WIDTH
                    self._drawer_panel.Visible = bool(self._drawer_open)

                self._right_panel.Visible = True
                self._right_panel.Dock = DockStyle.Fill

                # WinForms docks higher-index (Back) controls first, and index 0 (Front) fills remainder
                self._ui_panel.SendToBack()
                if self._drawer_panel is not None:
                    self._drawer_panel.SendToBack()
                self._right_panel.BringToFront()

                if self._active_profile_id in self._embedded_controls:
                    self._resume_entry_on_ui(self._embedded_controls[self._active_profile_id])
            else:
                self._right_panel.Visible = False
                if self._drawer_panel is not None:
                    self._drawer_panel.Visible = False
                self._ui_panel.Visible = True
                self._ui_panel.Dock = DockStyle.Fill
                self._ui_panel.BringToFront()
        finally:
            self._form.ResumeLayout(True)

        if self._embedded_visible:
            self._suspend_hidden_embedded_on_ui()
        else:
            self._suspend_hidden_embedded_on_ui(suspend_all=True)

        self._notify_ui_refresh_on_ui()

    def _notify_drawer_only_on_ui(self) -> None:
        try:
            if (
                self._drawer_wv is not None
                and not self._drawer_wv.IsDisposed
                and self._drawer_wv.CoreWebView2 is not None
            ):
                self._drawer_wv.CoreWebView2.ExecuteScriptAsync(
                    "window.refreshDrawer && window.refreshDrawer();"
                )
        except Exception:
            pass

    def _notify_topbar_only_on_ui(self) -> None:
        try:
            if (
                self._topbar_wv is not None
                and not self._topbar_wv.IsDisposed
                and self._topbar_wv.CoreWebView2 is not None
            ):
                self._topbar_wv.CoreWebView2.ExecuteScriptAsync(
                    "window.refreshTopbar && window.refreshTopbar();"
                )
        except Exception:
            pass

    def _notify_popover_only_on_ui(self) -> None:
        try:
            if (
                self._popover_wv is not None
                and not self._popover_wv.IsDisposed
                and self._popover_wv.CoreWebView2 is not None
            ):
                self._popover_wv.CoreWebView2.ExecuteScriptAsync(
                    "window.refreshPopover && window.refreshPopover();"
                )
        except Exception:
            pass

    def _notify_ui_refresh_on_ui(self) -> None:
        self._notify_topbar_only_on_ui()
        self._notify_drawer_only_on_ui()
        if self._popover_visible:
            self._notify_popover_only_on_ui()
        try:
            if (
                self._ui_wv is not None
                and not self._ui_wv.IsDisposed
                and self._ui_wv.CoreWebView2 is not None
            ):
                self._ui_wv.CoreWebView2.ExecuteScriptAsync(
                    "window.refreshBootstrap && window.refreshBootstrap(true);"
                )
        except Exception:
            pass

    def _rgb(self, rgb: tuple[int, int, int]) -> Any:
        return self._net["Color"].FromArgb(rgb[0], rgb[1], rgb[2])

    def _apply_native_palette(self) -> None:
        bg = self._rgb(THEME_BG.get(self._theme, THEME_BG["dark"]))
        pop_bg = self._rgb(THEME_POPOVER_BG.get(self._theme, THEME_POPOVER_BG["dark"]))
        self._form.BackColor = bg
        self._nav_bar.BackColor = bg
        self._stage_panel.BackColor = bg
        if self._drawer_panel is not None:
            self._drawer_panel.BackColor = bg
        try:
            if self._ui_wv is not None and not self._ui_wv.IsDisposed:
                self._ui_wv.DefaultBackgroundColor = bg
            if self._topbar_wv is not None and not self._topbar_wv.IsDisposed:
                self._topbar_wv.DefaultBackgroundColor = bg
                if self._topbar_wv.CoreWebView2 is not None:
                    self._topbar_wv.CoreWebView2.ExecuteScriptAsync(
                        f"window.applyTopbarTheme && window.applyTopbarTheme('{self._theme}');"
                    )
            if self._drawer_wv is not None and not self._drawer_wv.IsDisposed:
                self._drawer_wv.DefaultBackgroundColor = bg
                if self._drawer_wv.CoreWebView2 is not None:
                    self._drawer_wv.CoreWebView2.ExecuteScriptAsync(
                        f"window.applyDrawerTheme && window.applyDrawerTheme('{self._theme}');"
                    )
            if self._popover_form is not None and not self._popover_form.IsDisposed:
                self._popover_form.BackColor = pop_bg
            if self._popover_wv is not None and not self._popover_wv.IsDisposed:
                self._popover_wv.DefaultBackgroundColor = pop_bg
                if self._popover_wv.CoreWebView2 is not None:
                    self._popover_wv.CoreWebView2.ExecuteScriptAsync(
                        f"window.applyPopoverTheme && window.applyPopoverTheme('{self._theme}');"
                    )
            if self._tray_menu_form is not None and not self._tray_menu_form.IsDisposed:
                self._tray_menu_form.BackColor = pop_bg
            if self._tray_menu_wv is not None and not self._tray_menu_wv.IsDisposed:
                self._tray_menu_wv.DefaultBackgroundColor = pop_bg
                if self._tray_menu_wv.CoreWebView2 is not None:
                    self._tray_menu_wv.CoreWebView2.ExecuteScriptAsync(
                        f"window.applyTrayTheme && window.applyTrayTheme('{self._theme}');"
                    )
        except Exception:
            pass

    def _build_form(self) -> Any:
        net = self._net
        DockStyle = net["DockStyle"]
        Size = net["Size"]

        from core.window_manager import WindowManager

        work = WindowManager().get_work_area()
        init_w = min(1380, max(1060, work.width - 100))
        init_h = min(860, max(660, work.height - 80))

        self._app_icon = self._create_app_icon()

        form = net["Form"]()
        form.Text = "PrismDock — 多平台隔离工作台"
        form.Icon = self._app_icon
        form.StartPosition = net["FormStartPosition"].CenterScreen
        form.Size = Size(init_w, init_h)
        form.MinimumSize = Size(320, 540)
        self._form = form

        # Left / Full UI Host Panel
        ui_panel = net["Panel"]()
        ui_panel.Dock = DockStyle.Fill
        self._ui_panel = ui_panel

        ui_wv = net["WebView2"]()
        ui_wv.Dock = DockStyle.Fill
        ui_panel.Controls.Add(ui_wv)
        self._ui_wv = ui_wv

        # Right Embedded Browser Panel
        right_panel = net["Panel"]()
        right_panel.Dock = DockStyle.Fill
        right_panel.Visible = False
        self._right_panel = right_panel

        # Modern 42px HTML/CSS Topbar (shares UI CoreWebView2Environment)
        nav_bar = net["Panel"]()
        nav_bar.Dock = DockStyle.Top
        nav_bar.Height = TOPBAR_HEIGHT
        self._nav_bar = nav_bar

        topbar_wv = net["WebView2"]()
        topbar_wv.Dock = DockStyle.Fill
        nav_bar.Controls.Add(topbar_wv)
        self._topbar_wv = topbar_wv

        stage_panel = net["Panel"]()
        stage_panel.Dock = DockStyle.Fill
        self._stage_panel = stage_panel

        right_panel.Controls.Add(stage_panel)
        right_panel.Controls.Add(nav_bar)
        nav_bar.SendToBack()
        stage_panel.BringToFront()

        # Right Collapsible Plugin Drawer Panel (visible beside embedded browser)
        drawer_panel = net["Panel"]()
        drawer_panel.Dock = DockStyle.Right
        drawer_panel.Width = DRAWER_SPLIT_WIDTH
        drawer_panel.Visible = False
        self._drawer_panel = drawer_panel

        drawer_wv = net["WebView2"]()
        drawer_wv.Dock = DockStyle.Fill
        drawer_panel.Controls.Add(drawer_wv)
        self._drawer_wv = drawer_wv

        form.Controls.Add(right_panel)
        form.Controls.Add(drawer_panel)
        form.Controls.Add(ui_panel)
        ui_panel.BringToFront()

        # Owned Borderless Floating Quota Popover Form (shares UI CoreWebView2Environment)
        popover_form = net["Form"]()
        popover_form.FormBorderStyle = getattr(net["FormBorderStyle"], "None")
        popover_form.ShowInTaskbar = False
        popover_form.StartPosition = net["FormStartPosition"].Manual
        popover_form.Size = Size(344, 200)
        popover_form.Owner = form
        self._popover_form = popover_form

        popover_wv = net["WebView2"]()
        popover_wv.Dock = DockStyle.Fill
        popover_form.Controls.Add(popover_wv)
        self._popover_wv = popover_wv

        # Modern Win11 Rounded Borderless System Tray Popup Menu (shares UI CoreWebView2Environment)
        tray_menu_form = net["Form"]()
        tray_menu_form.FormBorderStyle = getattr(net["FormBorderStyle"], "None")
        tray_menu_form.ShowInTaskbar = False
        tray_menu_form.TopMost = True
        tray_menu_form.StartPosition = net["FormStartPosition"].Manual
        tray_menu_form.Size = Size(238, 168)
        tray_menu_form.Deactivate += lambda _s, _e: self._hide_tray_menu_on_ui()
        self._tray_menu_form = tray_menu_form

        tray_menu_wv = net["WebView2"]()
        tray_menu_wv.Dock = DockStyle.Fill
        tray_menu_form.Controls.Add(tray_menu_wv)
        self._tray_menu_wv = tray_menu_wv

        self._build_tray_icon()
        self._apply_native_palette()

        # Dismiss floating popover cleanly when main window moves, resizes, or deactivates
        form.LocationChanged += lambda _s, _e: self._hide_popover_on_ui()

        def on_size_changed(_s: Any, _e: Any) -> None:
            self._hide_popover_on_ui()
            is_min = form.WindowState == net["FormWindowState"].Minimized
            if is_min:
                self._was_minimized = True
            elif self._was_minimized:
                self._was_minimized = False
                if self._embedded_visible and self._active_profile_id in self._embedded_controls:
                    self._resume_entry_on_ui(self._embedded_controls[self._active_profile_id])
                self._notify_ui_refresh_on_ui()

        form.SizeChanged += on_size_changed
        form.Deactivate += lambda _s, _e: self._hide_popover_on_ui()

        def on_closing(_s: Any, args: Any) -> None:
            if self._force_exit:
                return
            if self._close_action == "tray":
                args.Cancel = True
                self._hide_popover_on_ui()
                form.Hide()
                self._suspend_hidden_embedded_on_ui(suspend_all=True)
                if not self._tray_tip_shown and self._tray_icon is not None:
                    self._tray_tip_shown = True
                    if self._on_tray_tip_shown is not None:
                        try:
                            self._on_tray_tip_shown()
                        except Exception:
                            pass
                    try:
                        self._tray_icon.ShowBalloonTip(
                            2200,
                            "PrismDock 已收进系统托盘",
                            "双击托盘图标可随时恢复，右键可彻底退出或释放后台内存。",
                            net["ToolTipIcon"].Info,
                        )
                    except Exception:
                        pass
            elif self._close_action == "taskbar":
                args.Cancel = True
                self._hide_popover_on_ui()
                self._was_minimized = True
                form.WindowState = net["FormWindowState"].Minimized
                self._suspend_hidden_embedded_on_ui(suspend_all=True)

        def on_shown(_s: Any, _e: Any) -> None:
            ui_opts = net["CoreWebView2EnvironmentOptions"]()
            ui_env_task = net["CoreWebView2Environment"].CreateAsync(
                None,
                str(self.ui_storage_dir),
                ui_opts,
            )

            ui_event_refs: list[Any] = []
            self._ui_event_refs = ui_event_refs

            def _apply_native_app_ui_settings(wv: Any, *, allow_text_menu: bool = False) -> None:
                core = getattr(wv, "CoreWebView2", None)
                if core is None:
                    return
                devtools_enabled = os.environ.get("PRISMDOCK_DEVTOOLS", "").strip() == "1"
                try:
                    settings = core.Settings
                    for attr, val in (
                        ("IsStatusBarEnabled", False),
                        ("IsZoomControlEnabled", False),
                        ("IsPinchZoomEnabled", False),
                        ("IsSwipeNavigationEnabled", False),
                        ("AreDevToolsEnabled", devtools_enabled),
                        ("AreBrowserAcceleratorKeysEnabled", devtools_enabled),
                        ("AreDefaultContextMenusEnabled", bool(allow_text_menu or devtools_enabled)),
                    ):
                        try:
                            setattr(settings, attr, val)
                        except Exception:
                            pass
                except Exception:
                    pass

                if allow_text_menu and not devtools_enabled:
                    try:
                        def _on_ctx_requested(_sender: Any, args: Any) -> None:
                            try:
                                target = args.ContextMenuTarget
                                is_editable = bool(getattr(target, "IsEditable", False))
                                has_selection = bool(getattr(target, "HasSelection", False))
                                if not is_editable and not has_selection:
                                    args.Handled = True
                                    return
                                items = args.MenuItems
                                for idx in range(int(items.Count) - 1, -1, -1):
                                    item = items[idx]
                                    name = str(getattr(item, "Name", "") or "").strip().lower()
                                    if name not in APP_UI_ALLOWED_CTX_ITEMS:
                                        items.RemoveAt(idx)
                                if int(items.Count) == 0:
                                    args.Handled = True
                            except Exception:
                                try:
                                    args.Handled = True
                                except Exception:
                                    pass

                        ui_event_refs.append(_on_ctx_requested)
                        core.ContextMenuRequested += _on_ctx_requested
                    except Exception:
                        pass

            def on_ui_env(t: Any) -> None:
                env = t.Result
                if not ui_wv.IsDisposed:
                    init_ui = ui_wv.EnsureCoreWebView2Async(env)

                    def on_ui_ready(_it: Any) -> None:
                        if not ui_wv.IsDisposed and ui_wv.CoreWebView2 is not None:
                            _apply_native_app_ui_settings(ui_wv, allow_text_menu=True)
                            ui_wv.CoreWebView2.Navigate(self._ui_url)
                            self._ready_event.set()

                    self._poll_net_task(init_ui, on_ui_ready)

                if not topbar_wv.IsDisposed:
                    init_tb = topbar_wv.EnsureCoreWebView2Async(env)

                    def on_tb_ready(_it: Any) -> None:
                        if not topbar_wv.IsDisposed and topbar_wv.CoreWebView2 is not None:
                            _apply_native_app_ui_settings(topbar_wv, allow_text_menu=False)
                            topbar_url = f"{self._ui_url.rstrip('/')}/topbar.html"
                            topbar_wv.CoreWebView2.Navigate(topbar_url)

                    self._poll_net_task(init_tb, on_tb_ready)

                if not drawer_wv.IsDisposed:
                    init_dr = drawer_wv.EnsureCoreWebView2Async(env)

                    def on_dr_ready(_it: Any) -> None:
                        if not drawer_wv.IsDisposed and drawer_wv.CoreWebView2 is not None:
                            _apply_native_app_ui_settings(drawer_wv, allow_text_menu=True)
                            drawer_url = f"{self._ui_url.rstrip('/')}/drawer.html"
                            drawer_wv.CoreWebView2.Navigate(drawer_url)

                    self._poll_net_task(init_dr, on_dr_ready)

                if not popover_wv.IsDisposed:
                    init_pop = popover_wv.EnsureCoreWebView2Async(env)

                    def on_pop_ready(_it: Any) -> None:
                        if not popover_wv.IsDisposed and popover_wv.CoreWebView2 is not None:
                            _apply_native_app_ui_settings(popover_wv, allow_text_menu=False)
                            popover_url = f"{self._ui_url.rstrip('/')}/popover.html"
                            popover_wv.CoreWebView2.Navigate(popover_url)

                    self._poll_net_task(init_pop, on_pop_ready)

                if not tray_menu_wv.IsDisposed:
                    init_tm = tray_menu_wv.EnsureCoreWebView2Async(env)

                    def on_tm_ready(_it: Any) -> None:
                        if not tray_menu_wv.IsDisposed and tray_menu_wv.CoreWebView2 is not None:
                            _apply_native_app_ui_settings(tray_menu_wv, allow_text_menu=False)
                            tray_menu_url = f"{self._ui_url.rstrip('/')}/tray_menu.html"
                            tray_menu_wv.CoreWebView2.Navigate(tray_menu_url)

                    self._poll_net_task(init_tm, on_tm_ready)

            self._poll_net_task(ui_env_task, on_ui_env)

        def on_closed(_s: Any, _e: Any) -> None:
            self._closed = True
            self._hide_popover_on_ui()
            self._hide_tray_menu_on_ui()
            if self._tray_icon is not None:
                try:
                    self._tray_icon.Visible = False
                    self._tray_icon.Dispose()
                except Exception:
                    pass
                self._tray_icon = None
            for aux_f in (self._popover_form, self._tray_menu_form):
                if aux_f is not None and not aux_f.IsDisposed:
                    try:
                        aux_f.Dispose()
                    except Exception:
                        pass
            for t in list(self._active_timers):
                try:
                    t.Stop()
                    t.Dispose()
                except Exception:
                    pass
            self._active_timers.clear()
            for pid in list(self._embedded_controls.keys()):
                self._dispose_embedded_on_ui(pid)
            for wv in (self._ui_wv, self._topbar_wv, self._drawer_wv, self._popover_wv, self._tray_menu_wv):
                if wv is not None:
                    try:
                        if not wv.IsDisposed:
                            wv.Dispose()
                    except Exception:
                        pass
            try:
                net["Application"].ExitThread()
            except Exception:
                pass

        form.FormClosing += on_closing
        form.Shown += on_shown
        form.FormClosed += on_closed
        return form

    def run(self, ui_url: str) -> int:
        """Start the WinForms STA thread and block until the main window closes."""
        self._ui_url = ui_url
        _enable_high_dpi()
        self._net = _load_clr_webview2()
        net = self._net

        exit_box: dict[str, Any] = {"error": None}

        def sta_main() -> None:
            try:
                net["Application"].EnableVisualStyles()
                net["Application"].SetCompatibleTextRenderingDefault(False)
                form = self._build_form()
                net["Application"].Run(form)
            except BaseException as exc:  # noqa: BLE001
                exit_box["error"] = exc

        sta_thread = net["NetThread"](net["ThreadStart"](sta_main))
        sta_thread.SetApartmentState(net["ApartmentState"].STA)
        sta_thread.Start()
        sta_thread.Join()

        if exit_box["error"] is not None:
            raise exit_box["error"]
        return 0
