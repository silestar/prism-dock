"""In-app auto-installer for the independent `fingerprint-chromium` browser engine.

Keeps PrismDock's main installer / portable ZIP lightweight (~13 MB) while
allowing users who need the independent C++ fingerprint browser engine to
download and initialize the verified stable baseline (`148.0.7778.215`) in one
click inside Settings — with live progress, smart proxy fallback, safe Zip Slip
extraction, and zero restart required.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from core.database import PrismDatabase
from core.paths import PrismPaths, atomic_write_json
from core.relay_service import RelayService

ENGINE_REPO = "adryfish/fingerprint-chromium"
RECOMMENDED_TAG = "148.0.7778.215"
RECOMMENDED_ASSET = "ungoogled-chromium_148.0.7778.215-1.1_windows_x64.zip"
RECOMMENDED_DIRECT_URL = (
    f"https://github.com/{ENGINE_REPO}/releases/download/{RECOMMENDED_TAG}/{RECOMMENDED_ASSET}"
)
# Upstream Issue #94: 150.0.7871.186 crashes renderer (SIGSEGV) on canvas pixel readback.
KNOWN_BROKEN_TAGS = {"150.0.7871.186"}


def _pick_windows_x64_zip(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    scored: list[tuple[int, dict[str, Any]]] = []
    for asset in assets or []:
        name = str(asset.get("name") or "")
        low = name.lower()
        if not low.endswith(".zip"):
            continue
        if any(bad in low for bad in ("linux", "mac", "darwin", "arm64", "aarch64", "win32", "32bit")):
            continue
        score = 0
        if "win" in low:
            score += 10
        if "64" in low or "x64" in low or "amd64" in low:
            score += 10
        if "chromium" in low or "chrome" in low or "ungoogled" in low:
            score += 5
        if "setup" in low or "installer" in low:
            score -= 5
        if score > 0:
            scored.append((score, asset))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def _safe_extract_engine_zip(zip_path: Path, target_dir: Path) -> Path:
    """Safely extract engine archive (blocking Zip Slip) and locate `chrome.exe`."""
    target_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = target_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            dest = (target_dir / member.filename).resolve()
            try:
                dest.relative_to(root_resolved)
            except ValueError as exc:
                raise ValueError(f"不安全的压缩包路径: {member.filename}") from exc
            if member.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    direct = target_dir / "chrome.exe"
    if direct.is_file():
        return direct
    matches = sorted(target_dir.rglob("chrome.exe"), key=lambda p: len(p.parts))
    if not matches:
        raise ValueError(f"解压完成但未在 {target_dir} 中找到 chrome.exe")
    return matches[0]


class EngineInstaller:
    """Thread-safe one-click downloader and registrar for `fingerprint-chromium`."""

    def __init__(
        self,
        paths: PrismPaths,
        db: PrismDatabase,
        relays: RelayService,
        *,
        api_base: str = "https://api.github.com",
        direct_fallback_url: str = RECOMMENDED_DIRECT_URL,
        plugins: Any = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.relays = relays
        self.plugins = plugins
        self.api_base = api_base.rstrip("/")
        self.direct_fallback_url = direct_fallback_url

        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._active_client: httpx.Client | None = None
        self._install_gen: int = 0
        self._status: dict[str, Any] = {
            "state": "idle",  # idle | resolving | downloading | extracting | installed | error
            "recommended_version": RECOMMENDED_TAG,
            "version": RECOMMENDED_TAG,
            "asset_name": RECOMMENDED_ASSET,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "speed_bps": 0,
            "route_used": "",
            "executable_path": "",
            "message": "",
            "error": "",
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def _get_pool_nodes(self) -> list[dict[str, Any]]:
        if self.plugins is not None:
            return list(self.plugins.get_proxy_pool_nodes())
        return self.relays.list_nodes()

    def _get_pool_node(self, node_id: str) -> dict[str, Any] | None:
        if self.plugins is not None:
            return self.plugins.get_proxy_pool_node(node_id)
        return self.relays.get_node(node_id)

    def _build_routes(self, override_proxy_id: str | None = None) -> list[tuple[str, str | None, bool]]:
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

        routes: list[tuple[str, str | None, bool]] = []

        def _add(label: str, proxy_url: str | None, trust_env: bool) -> None:
            if all((p, te) != (proxy_url, trust_env) for _, p, te in routes):
                routes.append((label, proxy_url, trust_env))

        _add("直连", None, False)
        _add("系统代理", None, True)
        if custom_url:
            _add(f"自定义代理: {custom_url}", custom_url, False)
        ranked = sorted(
            self._get_pool_nodes(),
            key=lambda n: (0 if n.get("healthy") else 1, 0 if n.get("is_main") else 1, n.get("latency_ms") or 99999),
        )
        for node in ranked[:3]:
            if node.get("url"):
                _add(f"代理: {node['name']}", str(node["url"]), False)
        return routes

    def start_install(
        self,
        *,
        version: str | None = None,
        proxy_id: str | None = None,
    ) -> dict[str, Any]:
        tag = str(version or RECOMMENDED_TAG).strip()
        if tag in KNOWN_BROKEN_TAGS:
            raise ValueError(f"版本 {tag} 存在上游 Canvas 崩溃缺陷（Issue #94），请使用稳定版 {RECOMMENDED_TAG}。")

        with self._lock:
            if self._status["state"] in ("resolving", "downloading", "extracting"):
                return self.get_status()
            self._cancel_event.clear()
            self._install_gen += 1
            gen = self._install_gen
            self._status.update(
                {
                    "state": "resolving",
                    "version": tag,
                    "asset_name": RECOMMENDED_ASSET if tag == RECOMMENDED_TAG else "",
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "percent": 0.0,
                    "speed_bps": 0,
                    "route_used": "",
                    "message": f"正在准备下载 fingerprint-chromium {tag}...",
                    "error": "",
                }
            )

        t = threading.Thread(
            target=self._install_worker,
            args=(tag, proxy_id, gen),
            name="prismdock-engine-installer",
            daemon=True,
        )
        self._worker = t
        t.start()
        return self.get_status()

    def cancel_install(self) -> dict[str, Any]:
        self._cancel_event.set()
        client_to_close: httpx.Client | None = None
        with self._lock:
            self._install_gen += 1
            client_to_close = self._active_client
            self._active_client = None
            if self._status["state"] in ("resolving", "downloading"):
                self._status.update(
                    {
                        "state": "idle",
                        "downloaded_bytes": 0,
                        "percent": 0.0,
                        "speed_bps": 0,
                        "message": "已取消内核下载",
                        "error": "",
                    }
                )
        if client_to_close is not None:
            try:
                client_to_close.close()
            except Exception:
                pass
        return self.get_status()

    def register_local_executable(self, exe_path: str) -> dict[str, Any]:
        """Bind an already-downloaded local `chrome.exe` into `engines/engine.local.json`."""
        raw = (exe_path or "").strip().strip('"')
        if not raw:
            raise ValueError("请输入本地 chrome.exe 的完整路径。")
        p = Path(raw).expanduser().resolve()
        if p.is_dir():
            cand = p / "chrome.exe"
            if not cand.is_file():
                matches = sorted(p.rglob("chrome.exe"), key=lambda x: len(x.parts))
                cand = matches[0] if matches else cand
            p = cand
        if not p.is_file() or p.suffix.lower() != ".exe":
            raise ValueError(f"未找到有效的浏览器可执行文件：{p}")

        self.paths.engines_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "engine": "fingerprint-chromium",
            "version": "custom",
            "asset": p.name,
            "executable_path": str(p),
        }
        atomic_write_json(self.paths.engine_meta_path, meta)
        with self._lock:
            self._status.update(
                {
                    "state": "installed",
                    "version": "custom",
                    "executable_path": str(p),
                    "percent": 100.0,
                    "message": f"已绑定本地内核：{p}",
                    "error": "",
                }
            )
        return self.get_status()

    def _resolve_asset(
        self,
        tag: str,
        routes: list[tuple[str, str | None, bool]],
        gen: int,
    ) -> tuple[str, str, int]:
        """Resolve `(asset_name, download_url, size)` with zero-rate-limit direct fallback."""
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "PrismDock-EngineInstaller/1.0",
        }
        api_url = f"{self.api_base}/repos/{ENGINE_REPO}/releases/tags/{tag}"

        def _is_cancelled() -> bool:
            return self._cancel_event.is_set() or self._install_gen != gen

        for _, proxy_url, trust_env in routes:
            if _is_cancelled():
                raise InterruptedError("已取消下载")
            try:
                kw: dict[str, Any] = {"timeout": 6.0, "follow_redirects": True, "trust_env": trust_env}
                if proxy_url:
                    kw["proxy"] = proxy_url
                with httpx.Client(**kw) as client:
                    with self._lock:
                        if _is_cancelled():
                            raise InterruptedError("已取消下载")
                        self._active_client = client
                    try:
                        resp = client.get(api_url, headers=headers)
                    finally:
                        with self._lock:
                            if self._active_client is client:
                                self._active_client = None
                if _is_cancelled():
                    raise InterruptedError("已取消下载")
                if resp.status_code == 200:
                    chosen = _pick_windows_x64_zip(resp.json().get("assets") or [])
                    if chosen:
                        return (
                            str(chosen["name"]),
                            str(chosen["browser_download_url"]),
                            int(chosen.get("size") or 0),
                        )
                # Rate-limited (403) or API error: fall through to direct URL when using recommended tag
                if tag == RECOMMENDED_TAG and self.direct_fallback_url:
                    return RECOMMENDED_ASSET, self.direct_fallback_url, 0
            except InterruptedError:
                raise
            except Exception as exc:
                if _is_cancelled():
                    raise InterruptedError("已取消下载") from exc
                continue

        if _is_cancelled():
            raise InterruptedError("已取消下载")
        if tag == RECOMMENDED_TAG and self.direct_fallback_url:
            return RECOMMENDED_ASSET, self.direct_fallback_url, 0
        raise RuntimeError(f"无法获取 fingerprint-chromium {tag} 的下载地址，请检查网络或代理设置。")

    def _install_worker(self, tag: str, proxy_id: str | None, gen: int) -> None:
        downloads_dir = self.paths.engines_dir / "downloads"
        extract_dir = self.paths.engines_dir / "fingerprint-chromium" / tag
        part_path: Path | None = None
        zip_path: Path | None = None

        def _is_cancelled() -> bool:
            return self._cancel_event.is_set() or self._install_gen != gen

        try:
            routes = self._build_routes(override_proxy_id=proxy_id)
            asset_name, asset_url, expected_size = self._resolve_asset(tag, routes, gen)

            if _is_cancelled():
                raise InterruptedError("已取消下载")

            downloads_dir.mkdir(parents=True, exist_ok=True)
            safe_name = Path(asset_name).name
            zip_path = downloads_dir / safe_name
            part_path = downloads_dir / f"{safe_name}.{gen}.part"

            with self._lock:
                if _is_cancelled():
                    raise InterruptedError("已取消下载")
                self._status.update(
                    {
                        "state": "downloading",
                        "asset_name": safe_name,
                        "total_bytes": expected_size,
                        "message": f"正在下载 {safe_name}...",
                    }
                )

            headers = {"User-Agent": "PrismDock-EngineInstaller/1.0"}
            succeeded = False
            used_route = ""
            last_exc: Exception | None = None

            for label, proxy_url, trust_env in routes:
                if _is_cancelled():
                    raise InterruptedError("已取消下载")
                try:
                    kw: dict[str, Any] = {
                        "timeout": httpx.Timeout(connect=8.0, read=30.0, write=15.0, pool=8.0),
                        "follow_redirects": True,
                        "trust_env": trust_env,
                    }
                    if proxy_url:
                        kw["proxy"] = proxy_url

                    downloaded = 0
                    started_at = time.monotonic()
                    with httpx.Client(**kw) as client:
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
                                        downloaded += len(chunk)
                                        elapsed = max(0.05, time.monotonic() - started_at)
                                        pct = round((downloaded / total) * 100.0, 1) if total > 0 else 0.0
                                        with self._lock:
                                            if _is_cancelled():
                                                raise InterruptedError("已取消下载")
                                            self._status["downloaded_bytes"] = downloaded
                                            self._status["percent"] = min(99.5, pct)
                                            self._status["speed_bps"] = int(downloaded / elapsed)
                        finally:
                            with self._lock:
                                if self._active_client is client:
                                    self._active_client = None
                    if _is_cancelled():
                        raise InterruptedError("已取消下载")
                    used_route = label
                    succeeded = True
                    break
                except InterruptedError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    if part_path.exists():
                        part_path.unlink(missing_ok=True)
                    if _is_cancelled():
                        raise InterruptedError("已取消下载") from exc
                    last_exc = exc
                    continue

            if _is_cancelled():
                raise InterruptedError("已取消下载")

            if not succeeded:
                raise RuntimeError(f"内核压缩包下载失败：{last_exc}")

            os.replace(part_path, zip_path)

            with self._lock:
                if _is_cancelled():
                    raise InterruptedError("已取消下载")
                self._status.update(
                    {
                        "state": "extracting",
                        "percent": 99.8,
                        "speed_bps": 0,
                        "route_used": used_route,
                        "message": "下载完成，正在解压初始化防指纹浏览器内核（约需 5–15 秒）...",
                    }
                )

            exe_path = _safe_extract_engine_zip(zip_path, extract_dir)
            # Clean up zip archive after successful extraction to save ~120 MB disk space
            try:
                zip_path.unlink(missing_ok=True)
            except OSError:
                pass

            meta = {
                "engine": "fingerprint-chromium",
                "version": tag,
                "asset": safe_name,
                "executable_path": str(exe_path),
            }
            atomic_write_json(self.paths.engine_meta_path, meta)

            with self._lock:
                if self._install_gen != gen:
                    return
                self._status.update(
                    {
                        "state": "installed",
                        "percent": 100.0,
                        "speed_bps": 0,
                        "executable_path": str(exe_path),
                        "route_used": used_route,
                        "message": f"独立防指纹内核 {tag} 安装就绪，无需重启即可使用！",
                        "error": "",
                    }
                )
        except InterruptedError:
            if part_path and part_path.exists():
                part_path.unlink(missing_ok=True)
            with self._lock:
                if self._install_gen == gen:
                    self._status.update(
                        {
                            "state": "idle",
                            "downloaded_bytes": 0,
                            "percent": 0.0,
                            "speed_bps": 0,
                            "message": "已取消内核下载",
                            "error": "",
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            if part_path and part_path.exists():
                part_path.unlink(missing_ok=True)
            if _is_cancelled():
                return
            with self._lock:
                if self._install_gen != gen:
                    return
                self._status.update(
                    {
                        "state": "error",
                        "speed_bps": 0,
                        "error": str(exc),
                        "message": "",
                    }
                )
