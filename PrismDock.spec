# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build specification for PrismDock standalone Windows desktop app.

Builds a fast-startup portable `--onedir` package at `dist/PrismDock/PrismDock.exe`
(zero console window, zero Python/venv dependency, zero Electron bloat).
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

REPO_ROOT = Path(SPECPATH).resolve()
ICON_PATH = REPO_ROOT / "assets" / "prismdock.ico"

datas = [
    (str(REPO_ROOT / "ui"), "ui"),
    (str(REPO_ROOT / "plugins"), "plugins"),
    (str(REPO_ROOT / "config" / "relay.example.json"), "config"),
]
datas += collect_data_files("webview")
datas += collect_data_files("pythonnet")
datas += collect_data_files("clr_loader")
datas += collect_data_files("certifi")

binaries = []
binaries += collect_dynamic_libs("webview")
binaries += collect_dynamic_libs("pythonnet")
binaries += collect_dynamic_libs("clr_loader")

hiddenimports = [
    "clr",
    "pythonnet",
    "clr_loader",
    "webview",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "bottle",
    "proxy_tools",
    "httpx",
    "httpcore",
    "socksio",
    "h11",
    "anyio",
    "certifi",
    "idna",
    "cffi",
    "core",
    "core.api_server",
    "core.backup_manager",
    "core.cookie_parser",
    "core.database",
    "core.engine_adapter",
    "core.engine_installer",
    "core.paths",
    "core.pin_lock",
    "core.plugin_installer",
    "core.plugin_signing",
    "core.plugin_system",
    "core.profile_manager",
    "core.relay_service",
    "core.runtime",
    "core.secrets_store",
    "core.single_instance",
    "core.skill_engine",
    "core.updater",
    "core.window_manager",
    "desktop.embedded_cookies",
    "desktop.hybrid_shell",
    "desktop.tray_controller",
    "desktop.win32_helpers",
]

excludes = [
    "patchright",
    "playwright",
    "tkinter",
    "pytest",
    "matplotlib",
    "numpy",
    "scipy",
    "PIL",
]

a = Analysis(
    [str(REPO_ROOT / "desktop" / "app.py")],
    pathex=[str(REPO_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PrismDock",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON_PATH) if ICON_PATH.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PrismDock",
)
