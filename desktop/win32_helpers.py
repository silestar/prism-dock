"""Win32 DPI/DWM helpers, CLR WebView2 loader, app icon renderer, and App-UI WebView2 hardening."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Any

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
# so PrismDock's own UI feels like a native Windows desktop application, while user site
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
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


def enable_high_dpi() -> None:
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


def apply_win11_dark_titlebar(hwnd: int, dark: bool) -> None:
    """Sync native Windows 10/11 titlebar color with PrismDock's active theme."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        val = ctypes.c_int(1 if dark else 0)
        for attr in (DWMWA_USE_IMMERSIVE_DARK_MODE, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
            if res == 0:
                break
    except Exception:
        pass


def apply_win11_rounded_corners(hwnd: int) -> None:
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


def show_window_no_activate(hwnd: int, x: int, y: int, w: int, h: int) -> None:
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


def set_foreground_window(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
    except Exception:
        pass


def is_static_asset_url(url: str) -> bool:
    base = url.split("?", 1)[0].split("#", 1)[0].lower()
    return base.endswith(SKIP_STATIC_EXTENSIONS)


def load_clr_webview2() -> dict[str, Any]:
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


def create_app_icon(net: dict[str, Any]) -> Any:
    """Render a crisp 32x32 PrismDock diamond icon programmatically (zero external .ico file)."""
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


def configure_app_ui_webview(
    wv: Any,
    event_refs: list[Any],
    *,
    allow_text_menu: bool = False,
) -> None:
    """Configure an internal PrismDock UI WebView2 to look and behave like a native desktop app."""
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

            event_refs.append(_on_ctx_requested)
            core.ContextMenuRequested += _on_ctx_requested
        except Exception:
            pass
