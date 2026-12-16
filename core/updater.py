"""PrismDock Online Auto-Updater (GitHub Releases).

Features:
- Checks `https://api.github.com/repos/<owner>/<repo>/releases/latest` (open-source repo).
- Semantic version comparison (`v1.0.1 > v1.0.0 > v1.0.0-rc.1 > v0.3.0-m1`).
- Automatic distribution mode detection:
  * `installed` (Inno Setup install containing `unins*.exe`) -> prefers `*-setup.exe`
  * `portable` (PyInstaller standalone dir) -> prefers `*-portable.zip`
  * `source` (dev Python checkout) -> downloads package to `data/updates/` for inspection
- Smart network routing: direct first, automatic fallback to system proxy or healthy
  nodes in PrismDock's proxy pool (or explicit user-selected route).
- Streaming download with live progress + automatic SHA-256 verification against
  published `SHA256SUMS.txt` (when available).
- Safe detached apply-and-restart helper that NEVER touches `data/`, `config/`,
  `engines/`, or external `plugins/`.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from core import __version__
from core.database import PrismDatabase
from core.paths import PrismPaths
from core.relay_service import RelayService

DEFAULT_GITHUB_REPO = "silestar/prism-dock"
GITHUB_API_BASE = "https://api.github.com"

_SEMVER_RE = re.compile(
    r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$"
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_version(ver: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]:
    """Parse semver string into a comparable tuple.

    Stable releases rank higher than prereleases of the same major.minor.patch:
    `1.0.0` -> `(1, 0, 0, 1, ())`
    `1.0.0-rc.1` -> `(1, 0, 0, 0, ((1, 'rc'), (0, 1)))`
    `0.3.0-m1` -> `(0, 3, 0, 0, ((1, 'm1'),))`
    """
    m = _SEMVER_RE.match(str(ver or "").strip())
    if not m:
        return (0, 0, 0, 0, ())
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    pre_raw = m.group(4) or ""
    if not pre_raw:
        return (major, minor, patch, 1, ())
    pre_parts: list[tuple[int, int | str]] = []
    for token in re.split(r"[.-]+", pre_raw):
        if token.isdigit():
            pre_parts.append((0, int(token)))
        else:
            pre_parts.append((1, token.lower()))
    return (major, minor, patch, 0, tuple(pre_parts))


def is_newer_version(latest: str, current: str) -> bool:
    """Return True iff `latest` is strictly newer than `current`."""
    return parse_version(latest) > parse_version(current)


def detect_install_mode(app_root: Path, *, frozen: bool | None = None) -> str:
    """Detect whether PrismDock is running as `installed`, `portable`, or `source`."""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    if not is_frozen:
        return "source"
    try:
        if any(app_root.glob("unins*.exe")):
            return "installed"
    except OSError:
        pass
    return "portable"


def select_release_assets(
    assets: list[dict[str, Any]],
    install_mode: str,
) -> dict[str, dict[str, Any] | None]:
    """Identify setup EXE, portable ZIP, checksums file, and preferred asset for mode."""
    setup_asset: dict[str, Any] | None = None
    portable_asset: dict[str, Any] | None = None
    checksums_asset: dict[str, Any] | None = None

    for item in assets or []:
        name = str(item.get("name") or "").strip()
        low = name.lower()
        dl_url = str(item.get("browser_download_url") or "").strip()
        if not name or not dl_url:
            continue
        info = {
            "name": name,
            "size": int(item.get("size") or 0),
            "url": dl_url,
            "content_type": str(item.get("content_type") or ""),
        }
        if low in ("sha256sums.txt", "checksums.txt") or ("sha256" in low and low.endswith(".txt")):
            checksums_asset = info
        elif low.endswith(".exe") and ("setup" in low or "installer" in low or "prismdock" in low):
            if setup_asset is None or "setup" in low:
                setup_asset = info
        elif low.endswith(".zip") and ("portable" in low or "prismdock" in low):
            if portable_asset is None or "portable" in low:
                portable_asset = info

    if install_mode == "installed":
        preferred = setup_asset or portable_asset
    else:
        preferred = portable_asset or setup_asset

    return {
        "preferred": preferred,
        "setup": setup_asset,
        "portable": portable_asset,
        "checksums": checksums_asset,
    }


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse standard `SHA256SUMS.txt` (`<hex>  <filename>`) into `{filename_lower: hex}`."""
    mapping: dict[str, str] = {}
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", s)
        if m:
            digest = m.group(1).lower()
            fname = Path(m.group(2).strip()).name.lower()
            mapping[fname] = digest
    return mapping


def _safe_extract_zip(zip_path: Path, staging_dir: Path) -> Path:
    """Safely extract a portable release ZIP and return the directory containing PrismDock.exe."""
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = staging_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = Path(member.filename)
            # Never extract user data directories even if present in an archive
            parts_low = [p.lower() for p in member_path.parts]
            if any(p in ("data", "config", "engines") for p in parts_low):
                continue
            target = (staging_dir / member_path).resolve()
            try:
                target.relative_to(root_resolved)
            except ValueError as exc:
                raise ValueError(f"不安全的压缩包路径: {member.filename}") from exc
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    if (staging_dir / "PrismDock.exe").exists():
        return staging_dir
    for candidate in staging_dir.iterdir():
        if candidate.is_dir() and (candidate / "PrismDock.exe").exists():
            return candidate
    raise ValueError("下载的便携更新包中未找到 PrismDock.exe，已中止更新。")


class UpdateManager:
    """Thread-safe online update checker, downloader, verifier, and applier."""

    def __init__(
        self,
        paths: PrismPaths,
        db: PrismDatabase,
        relays: RelayService,
        *,
        current_version: str = __version__,
        repo: str = DEFAULT_GITHUB_REPO,
        api_base: str = GITHUB_API_BASE,
        frozen: bool | None = None,
        plugins: Any = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.relays = relays
        self.plugins = plugins
        self.current_version = str(current_version or __version__)
        self.repo = str(repo or DEFAULT_GITHUB_REPO).strip().strip("/")
        self.api_base = str(api_base or GITHUB_API_BASE).rstrip("/")
        self.install_mode = detect_install_mode(paths.app_root, frozen=frozen)
        self.updates_dir = paths.data_dir / "updates"

        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._download_thread: threading.Thread | None = None
        self._active_client: httpx.Client | None = None
        self._download_gen: int = 0
        self._last_route_proxy: str | None = None
        self._last_route_trust_env: bool = False
        self._last_route_label: str = ""

        self._status: dict[str, Any] = {
            "state": "idle",  # idle | checking | available | up_to_date | downloading | ready | applying | error
            "current_version": self.current_version,
            "install_mode": self.install_mode,
            "repo": self.repo,
            "repo_url": f"https://github.com/{self.repo}",
            "releases_url": f"https://github.com/{self.repo}/releases",
            "latest_version": "",
            "release_name": "",
            "release_notes": "",
            "release_url": f"https://github.com/{self.repo}/releases",
            "published_at": "",
            "no_release_yet": False,
            "has_update": False,
            "asset_name": "",
            "asset_size": 0,
            "asset_url": "",
            "asset_kind": "",  # setup | portable | ""
            "all_assets": {"setup": None, "portable": None},
            "checksums_url": "",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "speed_bps": 0,
            "downloaded_path": "",
            "sha256": "",
            "sha256_verified": None,  # True | False | None (no checksum file)
            "last_checked_at": "",
            "route_used": "",
            "message": "",
            "error": "",
        }

    # ---------------- Status & Network Routes ----------------

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._status)
            snap["all_assets"] = {
                "setup": dict(self._status["all_assets"]["setup"])
                if self._status["all_assets"].get("setup")
                else None,
                "portable": dict(self._status["all_assets"]["portable"])
                if self._status["all_assets"].get("portable")
                else None,
            }
            snap["auto_check_update"] = bool(self.db.get_setting("auto_check_update", True))
            snap["update_proxy_id"] = str(self.db.get_setting("update_proxy_id", "auto") or "auto")
            return snap

    def _get_pool_nodes(self) -> list[dict[str, Any]]:
        if self.plugins is not None:
            return list(self.plugins.get_proxy_pool_nodes())
        return self.relays.list_nodes()

    def _get_pool_node(self, node_id: str) -> dict[str, Any] | None:
        if self.plugins is not None:
            return self.plugins.get_proxy_pool_node(node_id)
        return self.relays.get_node(node_id)

    def _build_routes(self, override_proxy_id: str | None = None) -> list[tuple[str, str | None, bool]]:
        """Return candidate network routes as `(label, proxy_url, trust_env)`."""
        mode = str(
            override_proxy_id
            if override_proxy_id is not None
            else (self.db.get_setting("update_proxy_id", "auto") or "auto")
        ).strip()
        custom_url = str(self.db.get_setting("update_custom_proxy", "") or "").strip()

        if mode == "direct":
            return [("直连", None, False)]

        if mode == "custom":
            if custom_url:
                return [(f"自定义代理: {custom_url}", custom_url, False)]
            mode = "auto"

        if mode and mode != "auto":
            node = self._get_pool_node(mode)
            if node and node.get("url"):
                return [(f"代理: {node['name']}", str(node["url"]), False)]
            # Fallback to auto if referenced node was deleted or proxy-pool plugin not active
            mode = "auto"

        routes: list[tuple[str, str | None, bool]] = []
        # If a previous route just succeeded in this session, try it first
        if self._last_route_label:
            routes.append((self._last_route_label, self._last_route_proxy, self._last_route_trust_env))

        def _append_unique(label: str, proxy_url: str | None, trust_env: bool) -> None:
            key = (proxy_url, trust_env)
            if all((p, te) != key for _, p, te in routes):
                routes.append((label, proxy_url, trust_env))

        _append_unique("直连", None, False)
        _append_unique("系统代理", None, True)
        if custom_url:
            _append_unique(f"自定义代理: {custom_url}", custom_url, False)

        nodes = self._get_pool_nodes()
        # Prioritize healthy nodes, then main node, then remaining configured proxies
        ranked = sorted(
            nodes,
            key=lambda n: (
                0 if n.get("healthy") else 1,
                0 if n.get("is_main") else 1,
                n.get("latency_ms") or 99999,
            ),
        )
        for node in ranked[:3]:
            if node.get("url"):
                _append_unique(f"代理: {node['name']}", str(node["url"]), False)

        return routes

    def _http_get_with_fallback(
        self,
        url: str,
        *,
        headers: dict[str, str],
        timeout: float = 8.0,
        override_proxy_id: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
        track_active_client: bool = False,
    ) -> tuple[httpx.Response, str]:
        routes = self._build_routes(override_proxy_id=override_proxy_id)
        last_exc: Exception | None = None
        for label, proxy_url, trust_env in routes:
            if cancel_check and cancel_check():
                raise InterruptedError("已取消下载")
            try:
                client_kwargs: dict[str, Any] = {
                    "timeout": timeout,
                    "follow_redirects": True,
                    "trust_env": trust_env,
                }
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url
                with httpx.Client(**client_kwargs) as client:
                    if track_active_client:
                        with self._lock:
                            if cancel_check and cancel_check():
                                raise InterruptedError("已取消下载")
                            self._active_client = client
                    try:
                        resp = client.get(url, headers=headers)
                    finally:
                        if track_active_client:
                            with self._lock:
                                if self._active_client is client:
                                    self._active_client = None
                if cancel_check and cancel_check():
                    raise InterruptedError("已取消下载")
                # Remember working route for subsequent downloads
                self._last_route_label = label
                self._last_route_proxy = proxy_url
                self._last_route_trust_env = trust_env
                return resp, label
            except InterruptedError:
                raise
            except Exception as exc:  # noqa: BLE001
                if cancel_check and cancel_check():
                    raise InterruptedError("已取消下载") from exc
                last_exc = exc
                continue
        raise RuntimeError(f"无法连接 GitHub（已尝试 {len(routes)} 条路径）：{last_exc}")

    # ---------------- Check for Updates ----------------

    def check_for_updates(self, *, timeout: float = 8.0) -> dict[str, Any]:
        with self._lock:
            if self._status["state"] == "downloading":
                return self.get_status()
            self._status["state"] = "checking"
            self._status["error"] = ""
            self._status["message"] = "正在连接 GitHub 检查最新版本..."

        api_url = f"{self.api_base}/repos/{self.repo}/releases/latest"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PrismDock/{self.current_version}",
        }

        try:
            resp, route_label = self._http_get_with_fallback(api_url, headers=headers, timeout=timeout)
            now_iso = utc_now_iso()

            if resp.status_code == 404:
                with self._lock:
                    self._status.update(
                        {
                            "state": "up_to_date",
                            "latest_version": self.current_version,
                            "release_name": "",
                            "release_notes": "",
                            "release_url": f"https://github.com/{self.repo}/releases",
                            "published_at": "",
                            "no_release_yet": True,
                            "has_update": False,
                            "asset_name": "",
                            "asset_size": 0,
                            "asset_url": "",
                            "asset_kind": "",
                            "all_assets": {"setup": None, "portable": None},
                            "checksums_url": "",
                            "last_checked_at": now_iso,
                            "route_used": route_label,
                            "message": f"当前已是最新版本 v{self.current_version}（仓库暂未发布更高正式版）",
                            "error": "",
                        }
                    )
                return self.get_status()

            if resp.status_code == 403:
                # GitHub anonymous API rate limit (60 req/hr on shared proxy IPs):
                # seamlessly fall back to public web redirect `github.com/<repo>/releases/latest` (no rate limit!)
                fallback = self._check_via_web_redirect(timeout=timeout)
                if fallback is not None:
                    return fallback
                raise RuntimeError("GitHub API 请求频率受限（403），请稍后再试或切换更新代理通道。")

            if resp.status_code >= 400:
                raise RuntimeError(f"GitHub 返回 HTTP {resp.status_code}")

            payload = resp.json()
            tag_name = str(payload.get("tag_name") or "").strip()
            latest_clean = tag_name.lstrip("vV") or self.current_version
            release_name = str(payload.get("name") or tag_name or f"v{latest_clean}").strip()
            release_notes = str(payload.get("body") or "").strip()
            release_url = str(payload.get("html_url") or f"https://github.com/{self.repo}/releases").strip()
            published_at = str(payload.get("published_at") or "").strip()

            picked = select_release_assets(payload.get("assets") or [], self.install_mode)
            preferred = picked["preferred"]
            checksums = picked["checksums"]
            has_update = is_newer_version(latest_clean, self.current_version)

            asset_kind = ""
            if preferred:
                asset_kind = "setup" if preferred["name"].lower().endswith(".exe") else "portable"

            with self._lock:
                # Preserve ready state if the exact same asset was already downloaded
                existing_dl = Path(self._status.get("downloaded_path") or "")
                already_ready = (
                    has_update
                    and preferred is not None
                    and existing_dl.is_file()
                    and existing_dl.name == preferred["name"]
                    and self._status.get("sha256_verified") is not False
                )

                self._status.update(
                    {
                        "state": "ready" if already_ready else ("available" if has_update else "up_to_date"),
                        "latest_version": latest_clean,
                        "release_name": release_name,
                        "release_notes": release_notes,
                        "release_url": release_url,
                        "published_at": published_at,
                        "no_release_yet": False,
                        "has_update": has_update,
                        "asset_name": preferred["name"] if preferred else "",
                        "asset_size": preferred["size"] if preferred else 0,
                        "asset_url": preferred["url"] if preferred else "",
                        "asset_kind": asset_kind,
                        "all_assets": {
                            "setup": picked["setup"],
                            "portable": picked["portable"],
                        },
                        "checksums_url": checksums["url"] if checksums else "",
                        "last_checked_at": now_iso,
                        "route_used": route_label,
                        "message": (
                            f"发现新版本 v{latest_clean}（通过 {route_label}）"
                            if has_update
                            else f"当前已是最新版本 v{self.current_version}（通过 {route_label}）"
                        ),
                        "error": "",
                    }
                )
                if not already_ready:
                    self._status.update(
                        {
                            "downloaded_bytes": 0,
                            "total_bytes": preferred["size"] if preferred else 0,
                            "percent": 0.0,
                            "speed_bps": 0,
                            "downloaded_path": "",
                            "sha256": "",
                            "sha256_verified": None,
                        }
                    )
            return self.get_status()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._status.update(
                    {
                        "state": "error",
                        "last_checked_at": utc_now_iso(),
                        "error": str(exc),
                        "message": "",
                    }
                )
            return self.get_status()

    def _check_via_web_redirect(self, *, timeout: float = 8.0) -> dict[str, Any] | None:
        """Rate-limit-free fallback via `https://github.com/<repo>/releases/latest` redirect."""
        web_url = f"https://github.com/{self.repo}/releases/latest"
        headers = {"User-Agent": f"PrismDock/{self.current_version}"}
        try:
            resp, route_label = self._http_get_with_fallback(web_url, headers=headers, timeout=timeout)
            final_url = str(resp.url)
            m = re.search(r"/releases/tag/([^/?#]+)", final_url)
            if not m:
                return None
            tag = m.group(1).strip()
            latest_clean = tag.lstrip("vV")
            has_update = is_newer_version(latest_clean, self.current_version)
            dl_base = f"https://github.com/{self.repo}/releases/download/{tag}"
            setup_asset = {
                "name": f"PrismDock-{latest_clean}-win64-setup.exe",
                "size": 0,
                "url": f"{dl_base}/PrismDock-{latest_clean}-win64-setup.exe",
                "content_type": "application/octet-stream",
            }
            portable_asset = {
                "name": f"PrismDock-{latest_clean}-win64-portable.zip",
                "size": 0,
                "url": f"{dl_base}/PrismDock-{latest_clean}-win64-portable.zip",
                "content_type": "application/zip",
            }
            preferred = setup_asset if self.install_mode == "installed" else portable_asset
            asset_kind = "setup" if preferred is setup_asset else "portable"
            now_iso = utc_now_iso()
            with self._lock:
                self._status.update(
                    {
                        "state": "available" if has_update else "up_to_date",
                        "latest_version": latest_clean,
                        "release_name": f"PrismDock {tag}",
                        "release_notes": "",
                        "release_url": final_url,
                        "published_at": "",
                        "no_release_yet": False,
                        "has_update": has_update,
                        "asset_name": preferred["name"],
                        "asset_size": 0,
                        "asset_url": preferred["url"],
                        "asset_kind": asset_kind,
                        "all_assets": {"setup": setup_asset, "portable": portable_asset},
                        "checksums_url": f"{dl_base}/SHA256SUMS.txt",
                        "downloaded_bytes": 0,
                        "total_bytes": 0,
                        "percent": 0.0,
                        "speed_bps": 0,
                        "downloaded_path": "",
                        "sha256": "",
                        "sha256_verified": None,
                        "last_checked_at": now_iso,
                        "route_used": f"{route_label} (Web)",
                        "message": (
                            f"发现新版本 v{latest_clean}（通过 {route_label}）"
                            if has_update
                            else f"当前已是最新版本 v{self.current_version}（通过 {route_label}）"
                        ),
                        "error": "",
                    }
                )
            return self.get_status()
        except Exception:
            return None

    # ---------------- Download & Verify ----------------

    def start_download(self, *, preferred_kind: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self._status["state"] == "downloading":
                return self.get_status()

            asset_url = self._status.get("asset_url") or ""
            asset_name = self._status.get("asset_name") or ""
            asset_size = int(self._status.get("asset_size") or 0)
            asset_kind = self._status.get("asset_kind") or ""

            if preferred_kind in ("setup", "portable"):
                chosen = (self._status.get("all_assets") or {}).get(preferred_kind)
                if chosen:
                    asset_url = chosen["url"]
                    asset_name = chosen["name"]
                    asset_size = int(chosen.get("size") or 0)
                    asset_kind = preferred_kind

            if not asset_url or not asset_name:
                raise ValueError("当前新版本未找到可下载的 Windows 更新包，请先检查更新或前往 GitHub Release 下载。")

            checksums_url = str(self._status.get("checksums_url") or "")
            self._cancel_event.clear()
            self._download_gen += 1
            gen = self._download_gen
            self._status.update(
                {
                    "state": "downloading",
                    "asset_name": asset_name,
                    "asset_size": asset_size,
                    "asset_url": asset_url,
                    "asset_kind": asset_kind,
                    "downloaded_bytes": 0,
                    "total_bytes": asset_size,
                    "percent": 0.0,
                    "speed_bps": 0,
                    "route_used": "",
                    "downloaded_path": "",
                    "sha256": "",
                    "sha256_verified": None,
                    "error": "",
                    "message": f"正在下载 {asset_name}...",
                }
            )

        t = threading.Thread(
            target=self._download_worker,
            args=(asset_url, asset_name, asset_size, checksums_url, gen),
            name="prismdock-updater-download",
            daemon=True,
        )
        self._download_thread = t
        t.start()
        return self.get_status()

    def cancel_download(self) -> dict[str, Any]:
        self._cancel_event.set()
        client_to_close: httpx.Client | None = None
        with self._lock:
            self._download_gen += 1
            client_to_close = self._active_client
            self._active_client = None
            if self._status["state"] == "downloading":
                self._status.update(
                    {
                        "state": "available",
                        "downloaded_bytes": 0,
                        "percent": 0.0,
                        "speed_bps": 0,
                        "message": "已取消下载",
                        "error": "",
                    }
                )
        if client_to_close is not None:
            try:
                client_to_close.close()
            except Exception:
                pass
        return self.get_status()

    def _download_worker(
        self,
        asset_url: str,
        asset_name: str,
        expected_size: int,
        checksums_url: str,
        gen: int,
    ) -> None:
        self.updates_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(asset_name).name
        part_path = self.updates_dir / f"{safe_name}.{gen}.part"
        final_path = self.updates_dir / safe_name

        headers = {"User-Agent": f"PrismDock/{self.current_version}"}
        routes = self._build_routes()
        last_exc: Exception | None = None

        def _is_cancelled() -> bool:
            return self._cancel_event.is_set() or self._download_gen != gen

        try:
            # Optionally fetch SHA256SUMS.txt first (fast tiny text file)
            expected_sha256: str | None = None
            if checksums_url:
                try:
                    c_resp, _ = self._http_get_with_fallback(
                        checksums_url,
                        headers=headers,
                        timeout=6.0,
                        cancel_check=_is_cancelled,
                        track_active_client=True,
                    )
                    if c_resp.status_code == 200:
                        sums = parse_sha256sums(c_resp.text)
                        expected_sha256 = sums.get(safe_name.lower())
                except InterruptedError:
                    raise
                except Exception:
                    if _is_cancelled():
                        raise InterruptedError("已取消下载")
                    expected_sha256 = None

            succeeded = False
            used_route = ""
            actual_sha256 = ""

            for label, proxy_url, trust_env in routes:
                if _is_cancelled():
                    raise InterruptedError("已取消下载")
                try:
                    client_kwargs: dict[str, Any] = {
                        "timeout": httpx.Timeout(connect=8.0, read=30.0, write=15.0, pool=8.0),
                        "follow_redirects": True,
                        "trust_env": trust_env,
                    }
                    if proxy_url:
                        client_kwargs["proxy"] = proxy_url

                    hasher = hashlib.sha256()
                    downloaded = 0
                    started_at = time.monotonic()

                    with httpx.Client(**client_kwargs) as client:
                        with self._lock:
                            if _is_cancelled():
                                raise InterruptedError("已取消下载")
                            self._active_client = client
                        try:
                            with client.stream("GET", asset_url, headers=headers) as resp:
                                if resp.status_code >= 400:
                                    raise RuntimeError(f"下载失败：HTTP {resp.status_code}")
                                total = int(resp.headers.get("content-length") or expected_size or 0)
                                with self._lock:
                                    if _is_cancelled():
                                        raise InterruptedError("已取消下载")
                                    self._status["total_bytes"] = total
                                    self._status["route_used"] = label

                                with part_path.open("wb") as fh:
                                    for chunk in resp.iter_bytes(chunk_size=32768):
                                        if _is_cancelled():
                                            raise InterruptedError("已取消下载")
                                        if not chunk:
                                            continue
                                        fh.write(chunk)
                                        hasher.update(chunk)
                                        downloaded += len(chunk)
                                        elapsed = max(0.05, time.monotonic() - started_at)
                                        pct = round((downloaded / total) * 100.0, 1) if total > 0 else 0.0
                                        with self._lock:
                                            if _is_cancelled():
                                                raise InterruptedError("已取消下载")
                                            self._status["downloaded_bytes"] = downloaded
                                            self._status["percent"] = min(100.0, pct)
                                            self._status["speed_bps"] = int(downloaded / elapsed)
                        finally:
                            with self._lock:
                                if self._active_client is client:
                                    self._active_client = None

                    if _is_cancelled():
                        raise InterruptedError("已取消下载")
                    actual_sha256 = hasher.hexdigest().lower()
                    used_route = label
                    succeeded = True
                    break
                except InterruptedError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    part_path.unlink(missing_ok=True)
                    if _is_cancelled():
                        raise InterruptedError("已取消下载") from exc
                    last_exc = exc
                    continue

            if _is_cancelled():
                raise InterruptedError("已取消下载")

            if not succeeded:
                raise RuntimeError(f"更新包下载失败：{last_exc}")

            # Verify SHA-256 checksum if published
            sha_verified: bool | None = None
            if expected_sha256:
                if actual_sha256 != expected_sha256:
                    part_path.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"安装包 SHA-256 校验不匹配（预期 {expected_sha256[:12]}...，实际 {actual_sha256[:12]}...），已删除受损文件。"
                    )
                sha_verified = True

            if _is_cancelled():
                raise InterruptedError("已取消下载")

            os.replace(part_path, final_path)
            with self._lock:
                if _is_cancelled():
                    return
                self._status.update(
                    {
                        "state": "ready",
                        "percent": 100.0,
                        "speed_bps": 0,
                        "downloaded_path": str(final_path),
                        "sha256": actual_sha256,
                        "sha256_verified": sha_verified,
                        "route_used": used_route,
                        "message": (
                            "更新包已下载并通过 SHA-256 完整性校验，点击下方按钮立即安装并重启。"
                            if sha_verified
                            else "更新包已下载完成，点击下方按钮立即安装并重启。"
                        ),
                        "error": "",
                    }
                )
        except InterruptedError:
            part_path.unlink(missing_ok=True)
            with self._lock:
                if self._download_gen == gen:
                    self._status.update(
                        {
                            "state": "available",
                            "downloaded_bytes": 0,
                            "percent": 0.0,
                            "speed_bps": 0,
                            "message": "已取消下载",
                            "error": "",
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            part_path.unlink(missing_ok=True)
            if _is_cancelled():
                return
            with self._lock:
                if self._download_gen != gen:
                    return
                self._status.update(
                    {
                        "state": "error",
                        "speed_bps": 0,
                        "error": str(exc),
                        "message": "",
                    }
                )

    # ---------------- Apply & Restart ----------------

    def apply_update(self, *, exit_callback: Callable[[], None] | None = None) -> dict[str, Any]:
        with self._lock:
            dl_str = str(self._status.get("downloaded_path") or "")
            asset_kind = str(self._status.get("asset_kind") or "")
            latest_ver = str(self._status.get("latest_version") or "latest")
            if self._status["state"] != "ready" or not dl_str:
                raise ValueError("尚未完成更新包下载，请先下载更新。")

        dl_path = Path(dl_str)
        if not dl_path.is_file():
            raise ValueError(f"更新包文件不存在：{dl_path}")

        if self.install_mode == "source":
            return {
                "applied": False,
                "source_mode": True,
                "downloaded_path": str(dl_path),
                "message": f"当前为源码运行模式，更新包已保存在 {dl_path}；正式打包版（安装版/便携版）支持一键自动替换并重启。",
            }

        if sys.platform != "win32":
            raise ValueError("自动安装重启仅支持 Windows 平台。")

        app_root = self.paths.app_root.resolve()
        pid = os.getpid()
        self.updates_dir.mkdir(parents=True, exist_ok=True)
        script_path = self.updates_dir / "apply_update.ps1"
        log_path = self.updates_dir / "update.log"

        if asset_kind == "setup" or dl_path.suffix.lower() == ".exe":
            script_text = self._build_setup_apply_ps1(
                pid=pid,
                setup_exe=dl_path,
                app_root=app_root,
                log_path=log_path,
            )
        else:
            staging_root = self.updates_dir / f"staging_{re.sub(r'[^0-9A-Za-z._-]', '_', latest_ver)}"
            staged_app_dir = _safe_extract_zip(dl_path, staging_root)
            script_text = self._build_portable_apply_ps1(
                pid=pid,
                staged_dir=staged_app_dir,
                staging_root=staging_root,
                app_root=app_root,
                log_path=log_path,
            )

        # Write UTF-8 with BOM so Windows PowerShell 5.1 always decodes Chinese paths accurately
        script_path.write_text(script_text, encoding="utf-8-sig")

        # Never combine CREATE_NO_WINDOW with DETACHED_PROCESS (mutually exclusive in Win32 CreateProcessW).
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            cwd=str(self.updates_dir),
            creationflags=creationflags,
            close_fds=True,
        )

        with self._lock:
            self._status["state"] = "applying"
            self._status["message"] = "正在关闭当前进程并应用更新，完成后将自动重启..."

        if exit_callback is not None:
            t = threading.Timer(0.35, exit_callback)
            t.daemon = True
            t.start()

        return {
            "applied": True,
            "source_mode": False,
            "restarting": True,
            "log_path": str(log_path),
            "message": "更新程序已启动，PrismDock 将立即关闭并自动完成升级重启。",
        }

    @staticmethod
    def _ps_quote(value: str | Path) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    @classmethod
    def _build_setup_apply_ps1(
        cls,
        *,
        pid: int,
        setup_exe: Path,
        app_root: Path,
        log_path: Path,
    ) -> str:
        exe_target = app_root / "PrismDock.exe"
        return (
            "$ErrorActionPreference = 'Continue'\r\n"
            f"$OldPid = {int(pid)}\r\n"
            f"$SetupExe = {cls._ps_quote(setup_exe)}\r\n"
            f"$AppRoot = {cls._ps_quote(app_root)}\r\n"
            f"$ExeTarget = {cls._ps_quote(exe_target)}\r\n"
            f"$LogFile = {cls._ps_quote(log_path)}\r\n"
            "function Log($m) { Add-Content -Path $LogFile -Value ('[' + (Get-Date -Format 'HH:mm:ss') + '] ' + $m) -Encoding UTF8 }\r\n"
            "Set-Content -Path $LogFile -Value ('=== PrismDock Setup Update ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ===') -Encoding UTF8\r\n"
            "Log ('Waiting for PID ' + $OldPid + ' to exit...')\r\n"
            "try { Wait-Process -Id $OldPid -Timeout 12 -ErrorAction SilentlyContinue } catch {}\r\n"
            "if (Get-Process -Id $OldPid -ErrorAction SilentlyContinue) {\r\n"
            "  Log 'Old process still alive after 12s, stopping forcefully...'\r\n"
            "  Stop-Process -Id $OldPid -Force -ErrorAction SilentlyContinue\r\n"
            "  Start-Sleep -Milliseconds 600\r\n"
            "}\r\n"
            "Start-Sleep -Milliseconds 600\r\n"
            "Log ('Running installer: ' + $SetupExe)\r\n"
            "$argsList = @('/SP-', '/SILENT', '/CLOSEAPPLICATIONS', '/NORESTART', ('/DIR=' + $AppRoot))\r\n"
            "$proc = Start-Process -FilePath $SetupExe -ArgumentList $argsList -Wait -PassThru\r\n"
            "Log ('Installer exited with code ' + $proc.ExitCode)\r\n"
            "Start-Sleep -Milliseconds 400\r\n"
            "if (Test-Path $ExeTarget) {\r\n"
            "  Log ('Relaunching ' + $ExeTarget)\r\n"
            "  Start-Process -FilePath $ExeTarget -WorkingDirectory $AppRoot -WindowStyle Normal\r\n"
            "}\r\n"
            "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\r\n"
        )

    @classmethod
    def _build_portable_apply_ps1(
        cls,
        *,
        pid: int,
        staged_dir: Path,
        staging_root: Path,
        app_root: Path,
        log_path: Path,
    ) -> str:
        exe_target = app_root / "PrismDock.exe"
        return (
            "$ErrorActionPreference = 'Continue'\r\n"
            f"$OldPid = {int(pid)}\r\n"
            f"$StagedDir = {cls._ps_quote(staged_dir)}\r\n"
            f"$StagingRoot = {cls._ps_quote(staging_root)}\r\n"
            f"$AppRoot = {cls._ps_quote(app_root)}\r\n"
            f"$ExeTarget = {cls._ps_quote(exe_target)}\r\n"
            f"$LogFile = {cls._ps_quote(log_path)}\r\n"
            "function Log($m) { Add-Content -Path $LogFile -Value ('[' + (Get-Date -Format 'HH:mm:ss') + '] ' + $m) -Encoding UTF8 }\r\n"
            "Set-Content -Path $LogFile -Value ('=== PrismDock Portable Update ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ===') -Encoding UTF8\r\n"
            "Log ('Waiting for PID ' + $OldPid + ' to exit...')\r\n"
            "try { Wait-Process -Id $OldPid -Timeout 12 -ErrorAction SilentlyContinue } catch {}\r\n"
            "if (Get-Process -Id $OldPid -ErrorAction SilentlyContinue) {\r\n"
            "  Log 'Old process still alive after 12s, stopping forcefully...'\r\n"
            "  Stop-Process -Id $OldPid -Force -ErrorAction SilentlyContinue\r\n"
            "  Start-Sleep -Milliseconds 700\r\n"
            "}\r\n"
            "Start-Sleep -Milliseconds 700\r\n"
            "Log ('Copying updated binaries via robocopy from ' + $StagedDir + ' to ' + $AppRoot)\r\n"
            "$XdDirs = @(\r\n"
            "  (Join-Path $AppRoot 'data'),\r\n"
            "  (Join-Path $AppRoot 'config'),\r\n"
            "  (Join-Path $AppRoot 'engines'),\r\n"
            "  (Join-Path $AppRoot 'plugins'),\r\n"
            "  (Join-Path $StagedDir 'data'),\r\n"
            "  (Join-Path $StagedDir 'config'),\r\n"
            "  (Join-Path $StagedDir 'engines'),\r\n"
            "  (Join-Path $StagedDir 'plugins')\r\n"
            ")\r\n"
            "& robocopy $StagedDir $AppRoot /E /R:8 /W:1 /NFL /NDL /NJH /NJS /XD @XdDirs | Out-Null\r\n"
            "$rc = $LASTEXITCODE\r\n"
            "Log ('robocopy exit code: ' + $rc)\r\n"
            "if ($rc -lt 8) {\r\n"
            "  Remove-Item -LiteralPath $StagingRoot -Recurse -Force -ErrorAction SilentlyContinue\r\n"
            "}\r\n"
            "Start-Sleep -Milliseconds 400\r\n"
            "if (Test-Path $ExeTarget) {\r\n"
            "  Log ('Relaunching ' + $ExeTarget)\r\n"
            "  Start-Process -FilePath $ExeTarget -WorkingDirectory $AppRoot -WindowStyle Normal\r\n"
            "} else {\r\n"
            "  Log ('ERROR: PrismDock.exe not found at ' + $ExeTarget)\r\n"
            "}\r\n"
            "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\r\n"
        )

    # ---------------- Safe Convenience Helpers ----------------

    def open_release_page(self) -> dict[str, Any]:
        with self._lock:
            url = str(self._status.get("release_url") or f"https://github.com/{self.repo}/releases")
        if not url.startswith("https://github.com/"):
            url = f"https://github.com/{self.repo}/releases"
        webbrowser.open(url)
        return {"opened": True, "url": url}

    def open_updates_folder(self) -> dict[str, Any]:
        self.updates_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dl_str = str(self._status.get("downloaded_path") or "")
        target = Path(dl_str) if dl_str and Path(dl_str).exists() else self.updates_dir
        if sys.platform == "win32":
            if target.is_file():
                subprocess.Popen(["explorer.exe", f"/select,{target}"])
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]
        return {"opened": True, "path": str(target)}
