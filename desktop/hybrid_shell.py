"""PrismDock Native Windows Hybrid Single-Window Shell (Edge WebView2 Multi-Container).

Provides a native Windows single-window dual-engine workspace using Microsoft's
official WebView2 WinForms SDK (bundled with pywebview) with ZERO Electron bloat:
- Left pane: PrismDock UI (316px sidebar in embedded split mode; expands to 100%
  width for Workbench management, independent browser profiles, modals, and PIN lock).
- Right top strip: 42px modern HTML/CSS topbar (`ui/topbar.html`) sharing the
  main UI CoreWebView2Environment + native Win11 rounded floating popover
  (`ui/popover.html`, shown via SWP_NOACTIVATE for quota details & Alt+S quick switcher).
- Right stage: Isolated per-profile CoreWebView2Environment containers, each with
  independent UserDataFolder, independent proxy, concurrency guard, native idle suspend,
  WebRTC leak guard, CDP timezone/locale alignment, CookieManager injection/export,
  and passive plugin-whitelisted response capture.

Delegates Win32/CLR/UI hardening to `desktop.win32_helpers`, CookieManager & passive
listeners to `desktop.embedded_cookies`, and system tray popup to `desktop.tray_controller`.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable

from desktop.embedded_cookies import (
    attach_passive_quota_listener,
    export_container_cookies,
    inject_wv2_cookies,
)
from desktop.tray_controller import TrayController
from desktop.win32_helpers import (
    DRAWER_SPLIT_WIDTH,
    SIDEBAR_SPLIT_WIDTH,
    THEME_BG,
    THEME_POPOVER_BG,
    TOPBAR_HEIGHT,
    apply_win11_dark_titlebar,
    apply_win11_rounded_corners,
    configure_app_ui_webview,
    create_app_icon,
    enable_high_dpi,
    load_clr_webview2,
    show_window_no_activate,
)

# Backwards-compatible symbol re-export used by desktop/app.py selftest
_load_clr_webview2 = load_clr_webview2


# Floating popover height cap in CSS px (spec 5.7); popover.js scrolls inside beyond this
POPOVER_MAX_CSS_HEIGHT = 480

class HybridDesktopShell:
    """Single-window WinForms + multi-CoreWebView2Environment host controller."""

    # Seconds a caller waits for a UI-thread dispatch before giving up (the dispatched work
    # may still run later; see the opening / stopping bookkeeping in open_profile / dispose)
    UI_DISPATCH_TIMEOUT = 10.0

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
        self._app_icon: Any = None
        self._tray = TrayController(
            self,
            tray_tip_shown=tray_tip_shown,
            on_tray_tip_shown=on_tray_tip_shown,
        )
        self._sidebar_open = bool(embedded_sidebar_open)
        self._drawer_pinned = bool(embedded_drawer_pinned)
        self._drawer_open = bool(embedded_drawer_pinned)
        self._force_exit = False
        self._active_timers: list[Any] = []
        self._ui_event_refs: list[Any] = []

        self._lock = threading.RLock()
        self._embedded_controls: dict[str, dict[str, Any]] = {}
        # P-11 #3: an embedded session that is being opened (dispatch posted to the UI thread,
        # possibly after the caller timed out) or disposed still counts as running, so the
        # profile edit guard never sees a gap while WebView2 is created or torn down.
        self._opening: dict[str, int] = {}
        self._stopping: dict[str, int] = {}
        self._active_profile_id: str | None = None
        self._embedded_visible = False
        self._ui_url: str = ""
        self._ready_event = threading.Event()
        self._closed = False

    def set_lock_callback(self, callback: Callable[[], Any] | None) -> None:
        self._lock_callback = callback

    def _create_app_icon(self) -> Any:
        return create_app_icon(self._net)

    # ---------------- Thread-safe UI Thread Marshaling ----------------

    def _run_on_ui(self, fn: Any, timeout: float | None = None) -> Any:
        if timeout is None:
            timeout = self.UI_DISPATCH_TIMEOUT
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
        """Registered session, an open still pending on the UI thread, or a dispose in progress."""
        with self._lock:
            return (
                profile_id in self._embedded_controls
                or self._opening.get(profile_id, 0) > 0
                or self._stopping.get(profile_id, 0) > 0
            )

    def _mark(self, table: dict[str, int], profile_id: str, delta: int) -> None:
        with self._lock:
            left = table.get(profile_id, 0) + delta
            if left > 0:
                table[profile_id] = left
            else:
                table.pop(profile_id, None)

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
            if layout_changed and self._embedded_visible:
                self._apply_split_layout(True)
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
            self._tray.hide_icon()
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

        self._post_to_ui(_exit_on_ui)

    def bring_to_front(self) -> None:
        """Restore the window from system tray or taskbar and bring it to foreground."""
        self._post_to_ui(self._restore_from_tray_on_ui)

    def handle_tray_action(self, action: str) -> dict[str, Any]:
        return self._tray.handle_action(action)

    def set_window_mode(self, mode: str) -> dict[str, Any]:
        """Support workbench vs left-dock mode for independent browser profiles."""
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

    def resize_popover(self, height: int) -> dict[str, Any]:
        """Fit the open popover to its content height (CSS px), keeping its position."""
        def _apply() -> dict[str, Any]:
            pf = self._popover_form
            if pf is None or pf.IsDisposed or not self._popover_visible:
                return {"ok": False, "visible": False}
            try:
                scale = float(self._form.DeviceDpi) / 96.0
            except Exception:
                scale = 1.0
            css_h = max(120, min(POPOVER_MAX_CSS_HEIGHT, int(height)))
            pop_h = int(round(css_h * scale))
            work = self._net["Screen"].FromControl(self._form).WorkingArea
            py = min(int(pf.Top), max(work.Top + 8, work.Bottom - pop_h - 8))
            show_window_no_activate(int(pf.Handle.ToInt64()), int(pf.Left), py, int(pf.Width), pop_h)
            return {"ok": True, "visible": True, "height": css_h}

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
                    inject_wv2_cookies(self._net, entry["wv"].CoreWebView2, pending_cookies)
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
                same_bucket_ids = [
                    pid
                    for pid, e in self._embedded_controls.items()
                    if e.get("network_bucket", "default-network") == network_bucket
                ]
                if len(same_bucket_ids) >= max(1, int(same_network_max)):
                    victim_id = same_bucket_ids[0]
                    self._dispose_embedded_on_ui(victim_id)
                    evicted = victim_id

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

        return self._dispatch_open(profile_id, _open)

    def _dispatch_open(self, profile_id: str, open_fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Run `open_fn` on the UI thread with an "opening" mark that lives until it settles.

        If the dispatch times out, the posted open may still run later and register the
        session; the mark is therefore kept until that callback actually finishes (it clears
        itself in `tracked`), not dropped when the caller gives up.
        """
        ran = {"started": False}

        def tracked() -> dict[str, Any]:
            ran["started"] = True
            try:
                return open_fn()
            finally:
                self._mark(self._opening, profile_id, -1)

        self._mark(self._opening, profile_id, +1)
        try:
            result = self._run_on_ui(tracked)
        except TimeoutError:
            raise  # still posted: `tracked` clears the mark when it runs
        except BaseException:
            if not ran["started"]:
                self._mark(self._opening, profile_id, -1)
            raise
        if not ran["started"]:
            # Never dispatched (shell closed / form disposed): nothing will clear the mark
            self._mark(self._opening, profile_id, -1)
        return result or {"reused": False, "evicted": None}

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
            inject_wv2_cookies(self._net, core, cookies)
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
        return export_container_cookies(
            self,
            profile_id,
            user_data_dir=user_data_dir,
            timeout=timeout,
        )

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
            est_h = max(140, min(POPOVER_MAX_CSS_HEIGHT, int(explicit_height or 280)))
        else:
            pop_w = int(round(344 * scale))
            # Initial guess only; popover.js measures the rendered content and calls resize_popover
            est_h = max(
                120,
                min(
                    POPOVER_MAX_CSS_HEIGHT,
                    int(explicit_height) if explicit_height > 0 else (112 + max(1, min(4, int(meter_count))) * 76),
                ),
            )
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
        apply_win11_rounded_corners(hwnd)
        self._notify_popover_only_on_ui()
        show_window_no_activate(hwnd, px, py, pop_w, pop_h)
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

    # ---------------- Isolated Container Lifecycle ----------------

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
                    injected = inject_wv2_cookies(self._net, core, pending)
                    entry["pending_cookies"] = []
                    cb = entry.get("on_cookies_applied")
                    if injected > 0 and cb is not None:
                        try:
                            cb()
                        except Exception:
                            pass

                attach_passive_quota_listener(self, core, entry)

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
        # The session leaves the registry before Dispose (other UI code must not touch a
        # disposing control) but stays "running" through the stopping mark until Dispose is done
        with self._lock:
            entry = self._embedded_controls.pop(profile_id, None)
            if not entry:
                return False
            self._stopping[profile_id] = self._stopping.get(profile_id, 0) + 1
        try:
            wv = entry["wv"]
            try:
                self._stage_panel.Controls.Remove(wv)
                wv.Dispose()
            except Exception:
                pass
        finally:
            self._mark(self._stopping, profile_id, -1)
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
                min_w = 1280 if (self._sidebar_open and self._drawer_open) else 960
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

    # ---------------- UI WebView Refresh & Native Palette ----------------

    def _exec_ui_script(self, wv: Any, script: str) -> None:
        try:
            if wv is not None and not wv.IsDisposed and wv.CoreWebView2 is not None:
                wv.CoreWebView2.ExecuteScriptAsync(script)
        except Exception:
            pass

    def _notify_drawer_only_on_ui(self) -> None:
        self._exec_ui_script(self._drawer_wv, "window.refreshDrawer && window.refreshDrawer();")

    def _notify_topbar_only_on_ui(self) -> None:
        self._exec_ui_script(self._topbar_wv, "window.refreshTopbar && window.refreshTopbar();")

    def _notify_popover_only_on_ui(self) -> None:
        self._exec_ui_script(self._popover_wv, "window.refreshPopover && window.refreshPopover();")

    def _notify_ui_refresh_on_ui(self) -> None:
        self._notify_topbar_only_on_ui()
        self._notify_drawer_only_on_ui()
        if self._popover_visible:
            self._notify_popover_only_on_ui()
        self._exec_ui_script(self._ui_wv, "window.refreshBootstrap && window.refreshBootstrap(true);")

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
            if self._form.IsHandleCreated:
                apply_win11_dark_titlebar(int(self._form.Handle.ToInt64()), self._theme == "dark")
        except Exception:
            pass
        try:
            if self._ui_wv is not None and not self._ui_wv.IsDisposed:
                self._ui_wv.DefaultBackgroundColor = bg
            for wv, fn_name, color in (
                (self._topbar_wv, "applyTopbarTheme", bg),
                (self._drawer_wv, "applyDrawerTheme", bg),
                (self._popover_wv, "applyPopoverTheme", pop_bg),
            ):
                if wv is not None and not wv.IsDisposed:
                    wv.DefaultBackgroundColor = color
                    self._exec_ui_script(wv, f"window.{fn_name} && window.{fn_name}('{self._theme}');")
            if self._popover_form is not None and not self._popover_form.IsDisposed:
                self._popover_form.BackColor = pop_bg
            self._tray.apply_palette(pop_bg, self._theme)
        except Exception:
            pass

    # ---------------- WinForms Main Window Construction ----------------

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

        ui_panel = net["Panel"]()
        ui_panel.Dock = DockStyle.Fill
        self._ui_panel = ui_panel

        ui_wv = net["WebView2"]()
        ui_wv.Dock = DockStyle.Fill
        ui_panel.Controls.Add(ui_wv)
        self._ui_wv = ui_wv

        right_panel = net["Panel"]()
        right_panel.Dock = DockStyle.Fill
        right_panel.Visible = False
        self._right_panel = right_panel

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

        self._tray.build(self._app_icon)
        self._apply_native_palette()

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
                self._tray.show_minimize_balloon_once()
            elif self._close_action == "taskbar":
                args.Cancel = True
                self._hide_popover_on_ui()
                self._was_minimized = True
                form.WindowState = net["FormWindowState"].Minimized
                self._suspend_hidden_embedded_on_ui(suspend_all=True)

        def on_shown(_s: Any, _e: Any) -> None:
            try:
                if self._form.IsHandleCreated:
                    apply_win11_dark_titlebar(int(self._form.Handle.ToInt64()), self._theme == "dark")
            except Exception:
                pass
            ui_opts = net["CoreWebView2EnvironmentOptions"]()
            ui_env_task = net["CoreWebView2Environment"].CreateAsync(
                None,
                str(self.ui_storage_dir),
                ui_opts,
            )
            self._ui_event_refs = []

            def _init_aux_wv(wv: Any, env: Any, url: str, allow_text_menu: bool, mark_ready: bool = False) -> None:
                if wv is None or wv.IsDisposed:
                    return
                init_t = wv.EnsureCoreWebView2Async(env)

                def on_ready(_it: Any) -> None:
                    if not wv.IsDisposed and wv.CoreWebView2 is not None:
                        configure_app_ui_webview(wv, self._ui_event_refs, allow_text_menu=allow_text_menu)
                        wv.CoreWebView2.Navigate(url)
                        if mark_ready:
                            self._ready_event.set()

                self._poll_net_task(init_t, on_ready)

            def on_ui_env(t: Any) -> None:
                env = t.Result
                base = self._ui_url.rstrip("/")
                _init_aux_wv(ui_wv, env, self._ui_url, allow_text_menu=True, mark_ready=True)
                _init_aux_wv(topbar_wv, env, f"{base}/topbar.html", allow_text_menu=False)
                _init_aux_wv(drawer_wv, env, f"{base}/drawer.html", allow_text_menu=True)
                _init_aux_wv(popover_wv, env, f"{base}/popover.html", allow_text_menu=False)
                self._tray.init_webview(env, self._ui_url, self._ui_event_refs)

            self._poll_net_task(ui_env_task, on_ui_env)

        def on_closed(_s: Any, _e: Any) -> None:
            self._closed = True
            self._hide_popover_on_ui()
            self._tray.dispose()
            if self._popover_form is not None and not self._popover_form.IsDisposed:
                try:
                    self._popover_form.Dispose()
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
            for wv in (self._ui_wv, self._topbar_wv, self._drawer_wv, self._popover_wv):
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
        enable_high_dpi()
        self._net = load_clr_webview2()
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
