"""Native Windows System Tray controller & Win11 rounded HTML tray popup menu."""

from __future__ import annotations

import json
from typing import Any, Callable

from desktop.win32_helpers import (
    apply_win11_rounded_corners,
    configure_app_ui_webview,
    set_foreground_window,
)


class TrayController:
    """Manages NotifyIcon, one-time minimize tip, and the modern Win11 HTML tray popup."""

    def __init__(
        self,
        shell: Any,
        *,
        tray_tip_shown: bool = False,
        on_tray_tip_shown: Callable[[], None] | None = None,
    ) -> None:
        self.shell = shell
        self.icon: Any = None
        self.menu_form: Any = None
        self.menu_wv: Any = None
        self._tray_tip_shown = bool(tray_tip_shown)
        self._on_tray_tip_shown = on_tray_tip_shown

    def build(self, app_icon: Any) -> None:
        """Create the borderless HTML tray popup form and WinForms NotifyIcon on the UI thread."""
        net = self.shell._net
        DockStyle = net["DockStyle"]
        Size = net["Size"]

        menu_form = net["Form"]()
        menu_form.FormBorderStyle = getattr(net["FormBorderStyle"], "None")
        menu_form.ShowInTaskbar = False
        menu_form.TopMost = True
        menu_form.StartPosition = net["FormStartPosition"].Manual
        menu_form.Size = Size(238, 168)
        menu_form.Deactivate += lambda _s, _e: self.hide_menu()
        self.menu_form = menu_form

        menu_wv = net["WebView2"]()
        menu_wv.Dock = DockStyle.Fill
        menu_form.Controls.Add(menu_wv)
        self.menu_wv = menu_wv

        tray = net["NotifyIcon"]()
        tray.Text = "PrismDock — 通用多身份隔离工作台"
        tray.Icon = app_icon
        tray.Visible = True
        tray.DoubleClick += lambda _s, _e: self.shell._restore_from_tray_on_ui()

        def on_tray_mouse_up(_s: Any, args: Any) -> None:
            try:
                if args.Button == net["MouseButtons"].Right:
                    self.show_menu()
            except Exception:
                pass

        tray.MouseUp += on_tray_mouse_up
        self.icon = tray

    def init_webview(self, env: Any, ui_url: str, event_refs: list[Any]) -> None:
        if self.menu_wv is None or self.menu_wv.IsDisposed:
            return
        init_tm = self.menu_wv.EnsureCoreWebView2Async(env)

        def on_tm_ready(_it: Any) -> None:
            if self.menu_wv is not None and not self.menu_wv.IsDisposed and self.menu_wv.CoreWebView2 is not None:
                configure_app_ui_webview(self.menu_wv, event_refs, allow_text_menu=False)
                tray_menu_url = f"{ui_url.rstrip('/')}/tray_menu.html"
                self.menu_wv.CoreWebView2.Navigate(tray_menu_url)

        self.shell._poll_net_task(init_tm, on_tm_ready)

    def apply_palette(self, pop_bg: Any, theme: str) -> None:
        try:
            if self.menu_form is not None and not self.menu_form.IsDisposed:
                self.menu_form.BackColor = pop_bg
            if self.menu_wv is not None and not self.menu_wv.IsDisposed:
                self.menu_wv.DefaultBackgroundColor = pop_bg
                if self.menu_wv.CoreWebView2 is not None:
                    self.menu_wv.CoreWebView2.ExecuteScriptAsync(
                        f"window.applyTrayTheme && window.applyTrayTheme('{theme}');"
                    )
        except Exception:
            pass

    def hide_menu(self) -> None:
        if self.menu_form is not None and not self.menu_form.IsDisposed:
            try:
                self.menu_form.Hide()
            except Exception:
                pass

    def show_menu(self) -> None:
        mf = self.menu_form
        if mf is None or mf.IsDisposed:
            return
        sh = self.shell
        net = sh._net
        try:
            scale = float(sh._form.DeviceDpi) / 96.0
        except Exception:
            scale = 1.0
        menu_w = int(round(238 * scale))
        menu_h = int(round((194 if sh._pin_enabled else 160) * scale))

        pos = net["Cursor"].Position
        work = net["Screen"].FromPoint(pos).WorkingArea
        px = min(max(work.Left + 8, pos.X - menu_w + 18), max(work.Left + 8, work.Right - menu_w - 8))
        py = pos.Y - menu_h - 6
        if py < work.Top + 8:
            py = min(work.Bottom - menu_h - 8, pos.Y + 6)
        py = max(work.Top + 8, py)

        mf.Size = net["Size"](menu_w, menu_h)
        mf.Location = net["Point"](int(px), int(py))
        if not mf.IsHandleCreated:
            mf.CreateControl()
        hwnd = int(mf.Handle.ToInt64())
        apply_win11_rounded_corners(hwnd)

        running_cnt = len(sh._embedded_controls)
        bg_cnt = max(
            0,
            running_cnt
            - (1 if (sh._embedded_visible and sh._active_profile_id in sh._embedded_controls) else 0),
        )
        payload = json.dumps(
            {
                "theme": sh._theme,
                "running_count": running_cnt,
                "bg_count": bg_cnt,
                "pin_enabled": bool(sh._pin_enabled),
            }
        )
        try:
            if (
                self.menu_wv is not None
                and not self.menu_wv.IsDisposed
                and self.menu_wv.CoreWebView2 is not None
            ):
                self.menu_wv.CoreWebView2.ExecuteScriptAsync(
                    f"window.updateTrayState && window.updateTrayState({payload});"
                )
        except Exception:
            pass

        mf.Show()
        set_foreground_window(hwnd)
        mf.Activate()

    def show_minimize_balloon_once(self) -> None:
        if self._tray_tip_shown or self.icon is None:
            return
        self._tray_tip_shown = True
        if self._on_tray_tip_shown is not None:
            try:
                self._on_tray_tip_shown()
            except Exception:
                pass
        try:
            self.icon.ShowBalloonTip(
                2200,
                "PrismDock 已收进系统托盘",
                "双击托盘图标可随时恢复，右键可彻底退出或释放后台内存。",
                self.shell._net["ToolTipIcon"].Info,
            )
        except Exception:
            pass

    def hide_icon(self) -> None:
        if self.icon is not None:
            try:
                self.icon.Visible = False
            except Exception:
                pass

    def handle_action(self, action: str) -> dict[str, Any]:
        """Dispatch an action clicked inside the modern Win11 HTML system tray popup menu."""
        act = str(action or "").strip().lower()
        sh = self.shell

        def _exec() -> dict[str, Any]:
            self.hide_menu()
            if act == "hide":
                return {"ok": True, "action": "hide"}
            if act == "show":
                sh._restore_from_tray_on_ui()
                return {"ok": True, "action": "show"}
            if act == "release_bg":
                released: list[str] = []
                for pid in list(sh._embedded_controls.keys()):
                    if pid == sh._active_profile_id:
                        continue
                    if sh._dispose_embedded_on_ui(pid):
                        released.append(pid)
                sh._notify_ui_refresh_on_ui()
                return {"ok": True, "action": "release_bg", "released_count": len(released)}
            if act == "lock":
                if sh._lock_callback is not None:
                    try:
                        sh._lock_callback()
                    except Exception:
                        pass
                sh._restore_from_tray_on_ui()
                return {"ok": True, "action": "lock"}
            if act == "exit":
                sh._force_exit = True
                sh._hide_popover_on_ui()
                self.hide_icon()
                if sh._form is not None and not sh._form.IsDisposed:
                    try:
                        sh._form.Hide()
                    except Exception:
                        pass
                    sh._form.Close()
                try:
                    sh._net["Application"].ExitThread()
                except Exception:
                    pass
                return {"ok": True, "action": "exit"}
            return {"ok": False, "error": f"unknown tray action: {act}"}

        if act == "exit":
            sh._post_to_ui(_exec)
            return {"ok": True, "action": "exit"}
        return sh._run_on_ui(_exec) or {"ok": False}

    def dispose(self) -> None:
        self.hide_menu()
        if self.icon is not None:
            try:
                self.icon.Visible = False
                self.icon.Dispose()
            except Exception:
                pass
            self.icon = None
        if self.menu_form is not None and not self.menu_form.IsDisposed:
            try:
                self.menu_form.Dispose()
            except Exception:
                pass
        if self.menu_wv is not None and not self.menu_wv.IsDisposed:
            try:
                self.menu_wv.Dispose()
            except Exception:
                pass
