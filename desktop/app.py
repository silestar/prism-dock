"""PrismDock Windows Desktop Entrypoint (Hybrid Dual-Engine Mode B).

Default mode on Windows:
  Launches `HybridDesktopShell` (native WinForms + multi-CoreWebView2Environment),
  giving you BOTH:
  - True single-window embedded WebView2 single-app containers with per-account
    independent UserDataFolder + independent Clash/custom proxy + passive quota sync + CDP timezone alignment;
  - Independent C++ `fingerprint-chromium` free multi-tab browsers for high-value important accounts.

Fallback flags:
  --classic  Use single-window pywebview shell (no embedded multi-container right pane)
  --browser  Open UI in system default browser
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.api_server import LocalApiServer
from core.runtime import PrismRuntime
from core.single_instance import SingleInstanceGuard


def resolve_app_roots(data_dir_override: str | None = None) -> tuple[Path, Path, Path]:
    """Resolve (bundle_root, app_root, data_dir) supporting both dev and PyInstaller frozen builds."""
    if getattr(sys, "frozen", False):
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
        app_root = Path(sys.executable).resolve().parent
    else:
        bundle_root = REPO_ROOT
        app_root = REPO_ROOT

    data_dir = Path(data_dir_override).resolve() if data_dir_override else (app_root / "data")
    return bundle_root, app_root, data_dir


def run_frozen_selftest(bundle_root: Path, app_root: Path) -> int:
    """Headless self-verification for packaged PrismDock.exe (zero GUI popups)."""
    import tempfile
    import httpx

    with tempfile.TemporaryDirectory() as tmp:
        rt = PrismRuntime(repo_root=bundle_root, app_root=app_root, data_dir=Path(tmp) / "data")
        rt.bootstrap(adopt_legacy=False)
        plugin_ids = {p["id"] for p in rt.plugins.list_plugins()}
        assert "example-reference" in plugin_ids, f"Missing built-in example-reference plugin: {plugin_ids}"

        server = LocalApiServer(rt, ui_dir=bundle_root / "ui", port=0)
        base_url = server.start()
        try:
            with httpx.Client(base_url=base_url, trust_env=False, timeout=5.0) as client:
                for page in ("/", "/topbar.html", "/popover.html", "/drawer.html", "/tray_menu.html"):
                    r = client.get(page)
                    assert r.status_code == 200 and server.token in r.text, f"Failed static check: {page}"
                for js in ("/app.js", "/profile_modal.js", "/plugin_center.js", "/settings_modal.js", "/drawer_host.js"):
                    rj = client.get(js)
                    assert rj.status_code == 200, f"Failed static JS check: {js}"
                boot = client.get("/api/bootstrap", headers={"X-Prism-Token": server.token})
                assert boot.status_code == 200, f"Bootstrap failed: {boot.status_code}"
        finally:
            server.stop()

        if sys.platform == "win32":
            from desktop.hybrid_shell import HybridDesktopShell, _load_clr_webview2

            net = _load_clr_webview2()
            sh = HybridDesktopShell(ui_storage_dir=Path(tmp) / "wv")
            sh._net = net
            icon = sh._create_app_icon()
            assert icon.Width == 32 and icon.Height == 32

    print("PRISMDOCK_SELFTEST_OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PrismDock Windows 混合双引擎桌面工作台")
    parser.add_argument("--browser", action="store_true", help="用系统默认浏览器打开")
    parser.add_argument("--classic", action="store_true", help="使用传统单窗 pywebview 壳（不含内置多容器）")
    parser.add_argument("--port", type=int, default=0, help="指定本地 127.0.0.1 监听端口（默认自动随机分配）")
    parser.add_argument("--data-dir", type=str, default="", help="指定本地数据存储目录（默认程序同级 data/）")
    parser.add_argument("--allow-multiple", action="store_true", help="允许启动多个 PrismDock 实例（默认禁止多开并唤醒已有窗口）")
    parser.add_argument("--selftest", action="store_true", help="运行打包无头自检并退出")
    parser.add_argument("--debug", action="store_true", help="开启调试模式")
    args = parser.parse_args(argv)

    bundle_root, app_root, data_dir = resolve_app_roots(args.data_dir or None)
    if args.selftest:
        return run_frozen_selftest(bundle_root, app_root)

    guard: SingleInstanceGuard | None = None
    if not args.allow_multiple:
        scope = "data_dir" if args.data_dir else "primary"
        guard = SingleInstanceGuard(data_dir, scope=scope)
        if not guard.acquire():
            res = guard.notify_existing()
            if res.get("notified"):
                print(f"[PrismDock] 已有实例正在运行 (PID {res.get('pid')})，已唤醒至前台。")
            else:
                print("[PrismDock] 检测到已有 PrismDock 实例正在运行，本次启动已取消。")
            return 0

    try:
        runtime = PrismRuntime(repo_root=bundle_root, app_root=app_root, data_dir=data_dir)
        runtime.bootstrap(adopt_legacy=True)

        # Default on Windows: true single-window native WebView2 multi-container hybrid shell
        if sys.platform == "win32" and not args.browser and not args.classic:
            from desktop.hybrid_shell import HybridDesktopShell

            close_action = runtime.get_close_action()
            shell = HybridDesktopShell(
                ui_storage_dir=runtime.paths.data_dir / "webview_shell",
                initial_theme=str(runtime.db.get_setting("theme", "dark")),
                bg_suspend_enabled=bool(runtime.db.get_setting("bg_suspend_enabled", True)),
                minimize_to_tray=(close_action == "tray"),
                close_action=close_action,
                pin_enabled=runtime.pin_lock.is_enabled(),
                tray_tip_shown=bool(runtime.db.get_setting("tray_tip_shown", False)),
                on_tray_tip_shown=lambda: runtime.db.set_setting("tray_tip_shown", True),
                embedded_sidebar_open=bool(runtime.db.get_setting("embedded_sidebar_open", True)),
                embedded_drawer_pinned=bool(runtime.db.get_setting("embedded_drawer_pinned", False)),
            )
            def _on_update_exit() -> None:
                if guard is not None:
                    try:
                        guard.release()
                    except Exception:
                        pass
                shell.request_exit()

            server = LocalApiServer(
                runtime,
                ui_dir=bundle_root / "ui",
                port=args.port,
                window_mode_callback=shell.set_window_mode,
                embedded_host=shell,
                exit_callback=_on_update_exit,
                activate_token=guard.activate_token if guard else None,
                activate_callback=shell.bring_to_front,
            )
            shell.set_lock_callback(server.lock_workspace)
            url = server.start()
            if guard is not None:
                guard.write_instance_meta(host=server.host, port=server.port)
            try:
                return shell.run(url)
            finally:
                server.stop()

        # Fallback: browser or classic pywebview shell
        window_holder: dict[str, Any] = {"window": None}

        def on_window_mode_change(mode: str) -> dict[str, Any]:
            win = window_holder.get("window")
            work = server.window_manager.get_work_area()
            if win is not None:
                if mode == "dock":
                    win.move(work.left, work.top)
                    win.resize(332, max(600, work.height))
                else:
                    width = min(1280, max(980, work.width - 120))
                    height = min(820, max(640, work.height - 80))
                    x = work.left + max(0, (work.width - width) // 2)
                    y = work.top + max(0, (work.height - height) // 2)
                    win.move(x, y)
                    win.resize(width, height)
            return {"ok": True, "mode": mode}

        def on_fallback_activate() -> None:
            win = window_holder.get("window")
            if win is not None:
                try:
                    win.restore()
                    win.show()
                except Exception:
                    pass
            elif args.browser:
                try:
                    webbrowser.open(server.base_url)
                except Exception:
                    pass

        server = LocalApiServer(
            runtime,
            ui_dir=bundle_root / "ui",
            port=args.port,
            window_mode_callback=on_window_mode_change,
            activate_token=guard.activate_token if guard else None,
            activate_callback=on_fallback_activate,
        )
        url = server.start()
        if guard is not None:
            guard.write_instance_meta(host=server.host, port=server.port)

        if args.browser:
            print(f"[PrismDock] Running in browser fallback mode at {url}")
            webbrowser.open(url)
            try:
                input("Press Enter to stop PrismDock local server...\n")
            except (EOFError, KeyboardInterrupt):
                pass
            finally:
                server.stop()
            return 0

        import webview  # type: ignore[import-not-found]

        work = server.window_manager.get_work_area()
        init_w = min(1280, max(980, work.width - 120))
        init_h = min(820, max(640, work.height - 80))
        win = webview.create_window(
            title="PrismDock",
            url=url,
            width=init_w,
            height=init_h,
            min_size=(310, 520),
            resizable=True,
        )
        window_holder["window"] = win
        shell_storage = runtime.paths.data_dir / "webview_shell"
        shell_storage.mkdir(parents=True, exist_ok=True)
        try:
            webview.start(
                gui="edgechromium" if sys.platform == "win32" else None,
                debug=args.debug,
                private_mode=False,
                storage_path=str(shell_storage),
            )
        finally:
            server.stop()
        return 0
    finally:
        if guard is not None:
            guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
