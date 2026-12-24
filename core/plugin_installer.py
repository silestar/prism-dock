"""Hot plugin installer & uninstaller for PrismDock (ZIP upload / local path / HTTPS URL).

Security & Reliability Guarantees:
- Strict Zip Slip traversal protection & symlink rejection
- Optional SHA-256 verification before extraction
- Manifest validation (`id`, `name`, `version`, `entry`, `min_prismdock_version`)
- Config-safe upgrades honoring `preserve_on_upgrade` (e.g. `settings.json`, `workspace/`)
- Reuses PrismDock's global download proxy channel (`update_proxy_id`) for URL downloads
- Refuses to uninstall bundled built-in plugins (only `data/plugins/` user plugins)
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import socket
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from core import __version__
from core.catalog_meta import (
    ICON_PORT,
    CatalogIconCache,
    build_catalog_extras,
    host_is_ip_literal,
    is_public_ip,
    parse_https_url,
    sanitize_cookie_domains,
    sanitize_icon_url,
    sanitize_ui_icon,
)
from core.database import PrismDatabase
from core.paths import PrismPaths
from core.plugin_signing import verify_official_plugin_signature
from core.plugin_api import describe_permissions
from core.plugin_system import PLUGIN_ICON_MAX_BYTES, PluginRegistry
from core.relay_service import RelayService

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_PLUGIN_ZIP_BYTES = 30 * 1024 * 1024  # 30 MB hard safety cap
MAX_REGISTRY_BYTES = 2 * 1024 * 1024  # 2 MB safety cap for registry.json
REGISTRIES_SETTING_KEY = "plugin_registries"
DEFAULT_OFFICIAL_REGISTRIES: list[dict[str, Any]] = [
    {
        "id": "official-store",
        "name": "PrismDock 官方插件商店 (Cloudflare CDN)",
        "url": "https://plugins.prismdock.163290.xyz/registry.json",
        "enabled": True,
        "auth_header": "",
    },
    {
        "id": "official-store-github",
        "name": "PrismDock 官方插件商店备用源 (GitHub)",
        "url": "https://raw.githubusercontent.com/silestar/prism-dock-store/main/registry.json",
        "enabled": False,
        "auth_header": "",
    },
]


def _parse_semver(ver: str) -> tuple[int, ...]:
    cleaned = str(ver or "").strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _safe_color(val: Any) -> str:
    """Catalog colors end up in inline styles: only plain hex colors pass (no url(), no ';')."""
    text = str(val or "").strip()
    return text if _COLOR_RE.match(text) else "#5b8cff"


def _safe_permissions(val: Any) -> list[str]:
    """Catalog / manifest permission lists: only non-empty strings survive."""
    if not isinstance(val, list):
        return []
    return [x.strip() for x in val if isinstance(x, str) and x.strip()]


def _safe_int(val: Any) -> int:
    """Catalog numbers are untrusted: anything that is not a non-negative int becomes 0."""
    if isinstance(val, bool):
        return 0
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PluginInstaller:
    """Installs, upgrades, and uninstalls user plugins inside `data/plugins/`."""

    def __init__(
        self,
        paths: PrismPaths,
        db: PrismDatabase,
        plugins: PluginRegistry,
        relays: RelayService | None = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.plugins = plugins
        self.relays = relays
        # Store icons are downloaded by the host (update proxy channel), never by the UI
        self.icon_cache = CatalogIconCache(paths.data_dir / "cache" / "catalog_icons", self._fetch_icon_bytes)

    def _icon_channels(self) -> list[tuple[str, str | None]]:
        """Proxy channels for store icons: no direct-connect fallback behind configured proxies.

        Direct is used only when it is the user's chosen channel (or no proxy exists at all),
        i.e. exactly when the catalog itself was fetched directly.
        """
        cands = self._resolve_proxy_candidates()
        proxied = [c for c in cands if c[1]]
        return proxied or [c for c in cands if not c[1]][:1]

    @staticmethod
    def _resolve_public_ips(host: str) -> list[str]:
        """Resolve `host`; every address must be public, else ValueError (no partial trust)."""
        if host_is_ip_literal(host):
            if not is_public_ip(host):
                raise ValueError("icon host is not a public address")
            return [host]
        infos = socket.getaddrinfo(host, ICON_PORT, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(str(info[4][0]) for info in infos))
        if not ips or not all(is_public_ip(ip) for ip in ips):
            raise ValueError("icon host resolves to a non-public address")
        return ips

    def _fetch_icon_bytes(self, url: str, *, timeout: float = 8.0) -> bytes:
        """Download a store icon, capped at 64 KB.

        - the URL is re-validated with the same strict parser as the catalog check (https,
          port 443, no userinfo, public IP literal only);
        - through a proxy: the proxy channels are tried in order, a non-200 / oversized answer
          moves on to the next channel; no direct fallback when proxies are configured;
        - direct: the host is resolved first, all addresses must be public, and the request
          is pinned to the checked address (TLS SNI + certificate check still use the host
          name), so a DNS answer that changes between check and connect cannot redirect it;
        - redirects are never followed and the body is read in chunks.
        """
        if not sanitize_icon_url(url, [url]):
            raise ValueError("icon url rejected")
        parsed = parse_https_url(url)
        assert parsed is not None
        _, host, _port = parsed
        last_err: Exception | None = None
        for _label, proxy_url in self._icon_channels():
            try:
                client_kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False, "trust_env": False}
                headers = {"Accept": "image/png,image/webp,image/svg+xml"}
                target = url
                extensions: dict[str, Any] = {}
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url
                else:
                    ip = self._resolve_public_ips(host)[0]
                    split = urlparse(url)
                    ip_host = f"[{ip}]" if ":" in ip else ip
                    target = split._replace(netloc=f"{ip_host}:{ICON_PORT}").geturl()
                    headers["Host"] = host
                    extensions["sni_hostname"] = host
                with httpx.Client(**client_kwargs) as client:
                    req = client.build_request("GET", target, headers=headers, extensions=extensions)
                    resp = client.send(req, stream=True)
                    try:
                        if resp.status_code != 200:
                            raise ValueError(f"HTTP {resp.status_code}")
                        declared = resp.headers.get("content-length")
                        if declared and declared.isdigit() and int(declared) > PLUGIN_ICON_MAX_BYTES:
                            raise ValueError("icon too large")
                        buf = bytearray()
                        for chunk in resp.iter_bytes():
                            buf.extend(chunk)
                            if len(buf) > PLUGIN_ICON_MAX_BYTES:
                                raise ValueError("icon too large")
                        return bytes(buf)
                    finally:
                        resp.close()
            except Exception as exc:  # noqa: BLE001 - try the next channel
                last_err = exc
                continue
        raise RuntimeError(f"icon download failed: {last_err or 'unreachable'}")

    def _resolve_proxy_candidates(self, proxy_id: str | None = None) -> list[tuple[str, str | None]]:
        pref = (proxy_id or str(self.db.get_setting("update_proxy_id", "auto") or "auto")).strip()
        custom_url = str(self.db.get_setting("update_custom_proxy", "") or "").strip()
        if pref == "direct":
            return [("直连", None)]
        if pref == "custom":
            if custom_url:
                return [(f"自定义代理: {custom_url}", custom_url)]
            pref = "auto"

        nodes = self.plugins.get_proxy_pool_nodes() if self.plugins is not None else []
        if pref != "auto":
            for n in nodes:
                if n["id"] == pref and n.get("url"):
                    return [(n["name"], n["url"])]
            return [("直连", None)]

        ordered = sorted(
            [n for n in nodes if n.get("url")],
            key=lambda n: (0 if n.get("healthy") else 1, n.get("latency_ms") or 99999),
        )
        cands: list[tuple[str, str | None]] = []
        if custom_url:
            cands.append((f"自定义代理: {custom_url}", custom_url))
        cands.extend((n["name"], n["url"]) for n in ordered[:3])
        cands.append(("直连", None))
        return cands

    def _validate_download_url(self, url: str) -> str:
        clean = str(url or "").strip()
        parsed = urlparse(clean)
        host = (parsed.hostname or "").lower()
        if parsed.scheme == "https":
            return clean
        if parsed.scheme == "http" and host in ("127.0.0.1", "localhost"):
            return clean
        raise ValueError("仅支持从 https://（或本地调试 127.0.0.1）地址安装插件包。")

    def _locate_manifest_prefix(
        self,
        zf: zipfile.ZipFile,
        *,
        enforce_min_version: bool = True,
    ) -> tuple[str, dict[str, Any]]:
        """Locate manifest.json at zip root or inside a single top-level directory."""
        names = [info.filename for info in zf.infolist() if not info.is_dir()]
        if not names:
            raise ValueError("插件压缩包为空。")

        for info in zf.infolist():
            fname = info.filename.replace("\\", "/")
            if fname.startswith("/") or re.match(r"^[A-Za-z]:", fname):
                raise ValueError(f"检测到非法绝对路径：{info.filename}")
            parts = [p for p in fname.split("/") if p]
            if ".." in parts:
                raise ValueError(f"检测到路径穿越风险：{info.filename}")
            # Reject Unix symlinks stored in zip external attributes
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"出于安全考虑，插件包禁止包含符号链接：{info.filename}")

        if "manifest.json" in names:
            prefix = ""
            manifest_name = "manifest.json"
        else:
            top_dirs = {n.split("/", 1)[0] for n in names if "/" in n}
            if len(top_dirs) != 1:
                raise ValueError("插件压缩包结构无效：根目录未找到 manifest.json。")
            only_dir = next(iter(top_dirs))
            candidate = f"{only_dir}/manifest.json"
            if candidate not in names:
                raise ValueError(f"插件压缩包缺少 {candidate}。")
            prefix = f"{only_dir}/"
            manifest_name = candidate

        try:
            manifest = json.loads(zf.read(manifest_name).decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"manifest.json 解析失败：{exc}") from exc
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json 格式无效。")

        plugin_id = str(manifest.get("id") or "").strip()
        if not PLUGIN_ID_RE.match(plugin_id):
            raise ValueError(f"插件 ID 不合法：{plugin_id!r}（仅允许小写字母、数字与 ._-）")
        if not str(manifest.get("name") or "").strip():
            raise ValueError("manifest.json 缺少 name 字段。")
        entry = str(manifest.get("entry") or "plugin.py").strip().lstrip("/")
        if f"{prefix}{entry}" not in names:
            raise ValueError(f"插件压缩包缺少入口文件：{entry}")

        min_ver = str(manifest.get("min_prismdock_version") or "").strip()
        if enforce_min_version and min_ver and _parse_semver(__version__) < _parse_semver(min_ver):
            raise ValueError(
                f"该插件要求 PrismDock >= v{min_ver}，当前版本为 v{__version__}，请先升级主程序。"
            )
        return prefix, manifest

    def inspect_zip_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_sha256: str = "",
        expected_signature: str = "",
    ) -> dict[str, Any]:
        """Inspect a plugin .zip archive without extracting or executing any code."""
        if not raw_bytes:
            raise ValueError("插件包内容为空。")
        if len(raw_bytes) > MAX_PLUGIN_ZIP_BYTES:
            raise ValueError(f"插件包体积超出限制（最大 {MAX_PLUGIN_ZIP_BYTES // (1024 * 1024)} MB）。")

        actual_sha = _sha256_bytes(raw_bytes)
        if expected_sha256 and actual_sha.lower() != expected_sha256.strip().lower():
            raise ValueError("插件包 SHA-256 校验失败，文件可能已损坏或被篡改。")

        try:
            zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
        except zipfile.BadZipFile as exc:
            raise ValueError("无法解压：请选择有效的 .zip 插件包。") from exc

        with zf:
            _, manifest = self._locate_manifest_prefix(zf, enforce_min_version=False)

        pid = str(manifest["id"]).strip()
        ver = str(manifest.get("version") or "0.1.0").strip()
        min_ver = str(manifest.get("min_prismdock_version") or "").strip()
        compatible = not min_ver or _parse_semver(__version__) >= _parse_semver(min_ver)
        sig_ok = bool(
            expected_signature
            and verify_official_plugin_signature(pid, ver, actual_sha, expected_signature)
        )
        existing = self.plugins.get_record(pid)
        kind = str(manifest.get("kind") or "extension")
        category = str(manifest.get("category") or "").strip().lower() or (
            "platform" if kind == "app" else "tools"
        )
        return {
            "id": pid,
            "name": str(manifest.get("name") or pid),
            "version": ver,
            "description": str(manifest.get("description") or ""),
            "kind": kind,
            "category": category,
            "target_app": str(manifest.get("target_app") or "global").lower(),
            "permissions": [str(x) for x in (manifest.get("permissions") or []) if str(x).strip()],
            "cookie_domains": sanitize_cookie_domains(manifest.get("cookie_domains")),
            "capabilities": [str(x) for x in (manifest.get("capabilities") or []) if str(x).strip()],
            "min_prismdock_version": min_ver,
            "compatible": compatible,
            "sha256": actual_sha,
            "size_bytes": len(raw_bytes),
            "signature_verified": sig_ok,
            "already_installed": existing is not None,
            "installed_version": existing.manifest.version if existing else "",
        }

    def install_from_zip_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_sha256: str = "",
        expected_signature: str = "",
        source_label: str = "local_zip",
    ) -> dict[str, Any]:
        if not raw_bytes:
            raise ValueError("插件包内容为空。")
        if len(raw_bytes) > MAX_PLUGIN_ZIP_BYTES:
            raise ValueError(f"插件包体积超出限制（最大 {MAX_PLUGIN_ZIP_BYTES // (1024 * 1024)} MB）。")

        actual_sha = _sha256_bytes(raw_bytes)
        if expected_sha256:
            if actual_sha.lower() != expected_sha256.strip().lower():
                raise ValueError("插件包 SHA-256 校验失败，文件可能已损坏或被篡改。")

        try:
            zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
        except zipfile.BadZipFile as exc:
            raise ValueError("无法解压：请选择有效的 .zip 插件包。") from exc

        signature_verified = False
        sig_clean = str(expected_signature or "").strip()
        with zf:
            prefix, manifest = self._locate_manifest_prefix(zf)
            plugin_id = str(manifest["id"]).strip()
            plugin_ver = str(manifest.get("version") or "0.1.0").strip()
            if sig_clean:
                if not verify_official_plugin_signature(plugin_id, plugin_ver, actual_sha, sig_clean):
                    raise ValueError("官方 Ed25519 数字签名校验失败，插件包可能被篡改或来源不匹配！")
                signature_verified = True

            # Check if upgrading an existing user plugin (preserve user config/data)
            target_root = self.paths.data_plugins_dir
            target_root.mkdir(parents=True, exist_ok=True)
            existing_rec = self.plugins.get_record(plugin_id)
            target_dir = (
                existing_rec.manifest.plugin_dir
                if (existing_rec and existing_rec.manifest.source == "user" and existing_rec.manifest.plugin_dir)
                else (target_root / plugin_id)
            )
            upgraded = target_dir.exists()

            preserve_list = manifest.get("preserve_on_upgrade")
            if not isinstance(preserve_list, list):
                preserve_list = ["settings.json", "workspace/"]

            with tempfile.TemporaryDirectory(prefix="pdk_plg_") as tmp_str:
                tmp_root = Path(tmp_str)
                stage_dir = tmp_root / "stage"
                stage_dir.mkdir(parents=True, exist_ok=True)
                preserve_backup = tmp_root / "preserve"

                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    rel_raw = info.filename.replace("\\", "/")
                    if prefix and not rel_raw.startswith(prefix):
                        continue
                    rel = rel_raw[len(prefix) :] if prefix else rel_raw
                    if not rel or rel.endswith("/"):
                        continue
                    dest = (stage_dir / rel).resolve()
                    try:
                        dest.relative_to(stage_dir.resolve())
                    except ValueError as exc:
                        raise ValueError(f"检测到非法解压目标：{info.filename}") from exc
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info.filename))

                # Unload active plugins before swapping directory on Windows
                if existing_rec is not None:
                    self.plugins.shutdown()

                # Backup preserved user config files if upgrading
                if target_dir.exists():
                    for rel_item in preserve_list:
                        clean_rel = str(rel_item or "").strip().strip("/\\")
                        if not clean_rel or ".." in clean_rel.split("/"):
                            continue
                        src_p = target_dir / clean_rel
                        if src_p.exists():
                            dst_p = preserve_backup / clean_rel
                            dst_p.parent.mkdir(parents=True, exist_ok=True)
                            if src_p.is_dir():
                                shutil.copytree(src_p, dst_p, dirs_exist_ok=True)
                            else:
                                shutil.copy2(src_p, dst_p)
                    shutil.rmtree(target_dir)

                shutil.copytree(stage_dir, target_dir)

                # Restore preserved user config files on top of extracted plugin
                if preserve_backup.exists():
                    for item in preserve_backup.rglob("*"):
                        if not item.is_file():
                            continue
                        rel_p = item.relative_to(preserve_backup)
                        dst_p = target_dir / rel_p
                        dst_p.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(item, dst_p)

        # Auto-enable newly installed plugin and record install metadata
        saved_states = self.db.list_plugin_states()
        prev = saved_states.get(plugin_id)
        prev_enabled = prev["enabled"] if prev is not None else True
        prev_cfg = dict(prev["config"]) if (prev is not None and isinstance(prev.get("config"), dict)) else {}
        prev_cfg["_install"] = {
            "source": source_label,
            "sha256": actual_sha,
            "version": str(manifest.get("version", "0.1.0")),
            "signature_verified": signature_verified,
            "signature_ed25519": sig_clean if signature_verified else "",
            "installed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        self.db.set_plugin_state(plugin_id, prev_enabled, prev_cfg)

        self.plugins.discover_and_load()
        loaded = self.plugins.get_record(plugin_id)
        if not loaded:
            raise RuntimeError(f"插件解压成功但加载失败：{plugin_id}")
        return {
            "installed": True,
            "upgraded": upgraded,
            "source": source_label,
            "sha256": actual_sha,
            "signature_verified": signature_verified,
            "plugin": loaded.to_dict(),
        }

    def install_from_local_zip(
        self,
        zip_path: Path,
        *,
        expected_sha256: str = "",
        expected_signature: str = "",
    ) -> dict[str, Any]:
        p = Path(zip_path).expanduser().resolve()
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"找不到插件包文件：{p}")
        return self.install_from_zip_bytes(
            p.read_bytes(),
            expected_sha256=expected_sha256,
            expected_signature=expected_signature,
            source_label=str(p.name),
        )

    def install_from_url(
        self,
        url: str,
        *,
        expected_sha256: str = "",
        expected_signature: str = "",
        auth_header: str = "",
        proxy_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        clean_url = self._validate_download_url(url)
        candidates = self._resolve_proxy_candidates(proxy_id)
        headers: dict[str, str] = {}
        if auth_header:
            headers["Authorization"] = auth_header
        last_err: Exception | None = None

        for label, proxy_url in candidates:
            try:
                client_kwargs: dict[str, Any] = {
                    "timeout": timeout,
                    "follow_redirects": True,
                    "trust_env": False,
                }
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url
                with httpx.Client(**client_kwargs) as client:
                    with client.stream("GET", clean_url, headers=headers) as resp:
                        if resp.status_code != 200:
                            raise RuntimeError(f"HTTP {resp.status_code}")
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes(chunk_size=32768):
                            total += len(chunk)
                            if total > MAX_PLUGIN_ZIP_BYTES:
                                raise ValueError(
                                    f"远程插件包超过 {MAX_PLUGIN_ZIP_BYTES // (1024 * 1024)} MB 大小上限。"
                                )
                            chunks.append(chunk)
                        data = b"".join(chunks)
                res = self.install_from_zip_bytes(
                    data,
                    expected_sha256=expected_sha256,
                    expected_signature=expected_signature,
                    source_label=f"url:{clean_url}",
                )
                res["channel"] = label
                return res
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                continue

        raise RuntimeError(f"下载插件包失败：{last_err or '网络不可达'}")

    def uninstall_plugin(self, plugin_id: str) -> dict[str, Any]:
        rec = self.plugins.get_record(plugin_id)
        if not rec:
            raise KeyError(f"未找到插件：{plugin_id}")
        if rec.manifest.source != "user" or rec.manifest.plugin_dir is None:
            raise PermissionError(f"插件 '{plugin_id}' 为内置基础插件，仅可停用，不可卸载。")

        target_dir = rec.manifest.plugin_dir.resolve()
        allowed_roots = (
            self.paths.data_plugins_dir.resolve(),
            self.paths.user_plugins_dir.resolve(),
        )
        if not any(
            target_dir != root and root in target_dir.parents
            for root in allowed_roots
        ):
            raise PermissionError("拒绝卸载非用户插件目录中的文件。")

        self.plugins.shutdown()
        if target_dir.exists():
            shutil.rmtree(target_dir)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM plugin_state WHERE plugin_id = ?", (plugin_id,))
        self.plugins.discover_and_load()
        return {"uninstalled": True, "plugin_id": plugin_id}

    # ---------------- Multi-Registry Catalog & Online Plugin Updates ----------------

    def list_registries(self) -> list[dict[str, Any]]:
        raw = self.db.get_setting(REGISTRIES_SETTING_KEY)
        if raw is None:
            raw = DEFAULT_OFFICIAL_REGISTRIES
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            out.append(
                {
                    "id": str(item.get("id") or f"reg_{idx + 1}").strip(),
                    "name": str(item.get("name") or f"插件源 #{idx + 1}").strip(),
                    "url": url,
                    "enabled": bool(item.get("enabled", True)),
                    "auth_header": str(item.get("auth_header") or "").strip(),
                }
            )
        return out

    def save_registries(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for idx, item in enumerate(items or []):
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            validated_url = self._validate_download_url(url)
            if validated_url in seen_urls:
                continue
            seen_urls.add(validated_url)
            cleaned.append(
                {
                    "id": str(item.get("id") or f"reg_{idx + 1}").strip(),
                    "name": str(item.get("name") or urlparse(validated_url).hostname or f"插件源 #{idx + 1}").strip(),
                    "url": validated_url,
                    "enabled": bool(item.get("enabled", True)),
                    "auth_header": str(item.get("auth_header") or "").strip(),
                }
            )
        self.db.set_setting(REGISTRIES_SETTING_KEY, cleaned)
        return self.list_registries()

    def _fetch_json_via_channel(
        self,
        url: str,
        *,
        auth_header: str = "",
        proxy_id: str | None = None,
        timeout: float = 12.0,
    ) -> tuple[dict[str, Any], str]:
        clean_url = self._validate_download_url(url)
        candidates = self._resolve_proxy_candidates(proxy_id)
        headers: dict[str, str] = {"Accept": "application/json"}
        if auth_header:
            headers["Authorization"] = auth_header
        last_err: Exception | None = None

        for label, proxy_url in candidates:
            try:
                client_kwargs: dict[str, Any] = {
                    "timeout": timeout,
                    "follow_redirects": True,
                    "trust_env": False,
                }
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url
                with httpx.Client(**client_kwargs) as client:
                    resp = client.get(clean_url, headers=headers)
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    if len(resp.content) > MAX_REGISTRY_BYTES:
                        raise ValueError("插件索引文件超出大小限制。")
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise ValueError("registry.json 格式无效（根节点必须为对象）。")
                    return data, label
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                continue

        raise RuntimeError(f"获取插件源失败：{last_err or '网络不可达'}")

    def check_catalog_and_updates(
        self,
        *,
        proxy_id: str | None = None,
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        """Fetch all enabled plugin registries and compute available installs & online updates."""
        registries = [r for r in self.list_registries() if r.get("enabled")]
        installed_map = {p["id"]: p for p in self.plugins.list_plugins()}
        catalog_by_id: dict[str, dict[str, Any]] = {}
        errors: list[dict[str, str]] = []

        for reg in registries:
            reg_url = reg["url"]
            try:
                payload, channel = self._fetch_json_via_channel(
                    reg_url,
                    auth_header=reg.get("auth_header", ""),
                    proxy_id=proxy_id,
                    timeout=timeout,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append({"registry_id": reg["id"], "name": reg["name"], "error": str(exc)})
                continue

            raw_plugins = payload.get("plugins")
            if not isinstance(raw_plugins, list):
                continue

            for entry in raw_plugins:
                if not isinstance(entry, dict):
                    continue
                pid = str(entry.get("id") or "").strip()
                if not PLUGIN_ID_RE.match(pid):
                    continue
                remote_ver = str(entry.get("version") or "0.1.0").strip()
                dl_url = str(entry.get("download_url") or "").strip()
                if not dl_url and entry.get("archive"):
                    dl_url = urljoin(reg_url, str(entry["archive"]).strip())
                if not dl_url:
                    continue
                min_ver = str(entry.get("min_prismdock_version") or "").strip()
                compatible = not min_ver or _parse_semver(__version__) >= _parse_semver(min_ver)
                inst = installed_map.get(pid)
                inst_ver = str(inst["version"]) if inst else ""
                has_update = bool(inst and compatible and _parse_semver(remote_ver) > _parse_semver(inst_ver))

                kind = str(entry.get("kind") or "extension")
                category = str(entry.get("category") or "").strip().lower() or (
                    "platform" if kind == "app" else "tools"
                )
                sha_hex = str(entry.get("sha256") or "").strip()
                sig_b64 = str(entry.get("signature_ed25519") or "").strip()
                sig_ok = verify_official_plugin_signature(pid, remote_ver, sha_hex, sig_b64)

                item = {
                    "id": pid,
                    "name": str(entry.get("name") or pid),
                    "version": remote_ver,
                    "min_prismdock_version": min_ver,
                    "compatible": compatible,
                    "target_app": str(entry.get("target_app") or "global").lower(),
                    "kind": kind,
                    "category": category,
                    "badge": str(entry.get("badge") or ""),
                    "color": _safe_color(entry.get("color")),
                    "summary": str(entry.get("summary") or entry.get("description") or ""),
                    "changelog": str(entry.get("changelog") or "").strip(),
                    "pricing": str(entry.get("pricing") or "free").strip().lower(),
                    "permissions": _safe_permissions(entry.get("permissions")),
                    "download_url": dl_url,
                    "sha256": sha_hex,
                    "signature_ed25519": sig_b64,
                    "signature_verified": sig_ok,
                    "size_bytes": _safe_int(entry.get("size_bytes")),
                    "verified": sig_ok,
                    "registry_id": reg["id"],
                    "registry_name": reg["name"],
                    "channel": channel,
                    "installed": inst is not None,
                    "installed_version": inst_ver,
                    "has_update": has_update,
                }
                # Icons: same origin as the catalog URL only (download_url is not trusted for it)
                item.update(build_catalog_extras(entry, origin_urls=[reg_url], icon_cache=self.icon_cache))
                if inst is not None:
                    if not item["cookie_domains"]:
                        item["cookie_domains"] = sanitize_cookie_domains(inst.get("cookie_domains"))
                    if not item["ui_icon"]:
                        item["ui_icon"] = sanitize_ui_icon(inst.get("ui_icon"))
                item["permission_details"] = describe_permissions(item["permissions"])
                existing = catalog_by_id.get(pid)
                if existing is None or _parse_semver(remote_ver) > _parse_semver(existing["version"]):
                    catalog_by_id[pid] = item

        # Also check standalone per-plugin manifest `update_url` if declared
        for pid, inst in installed_map.items():
            upd_url = str(inst.get("update_url") or "").strip()
            if not upd_url or pid in catalog_by_id:
                continue
            try:
                payload, channel = self._fetch_json_via_channel(upd_url, proxy_id=proxy_id, timeout=timeout)
                remote_ver = str(payload.get("version") or "").strip()
                dl_url = str(payload.get("download_url") or "").strip()
                if not dl_url and payload.get("archive"):
                    dl_url = urljoin(upd_url, str(payload["archive"]).strip())
                if remote_ver and dl_url:
                    min_ver = str(payload.get("min_prismdock_version") or "").strip()
                    compatible = not min_ver or _parse_semver(__version__) >= _parse_semver(min_ver)
                    has_update = compatible and _parse_semver(remote_ver) > _parse_semver(inst["version"])
                    sha_hex = str(payload.get("sha256") or "").strip()
                    sig_b64 = str(payload.get("signature_ed25519") or "").strip()
                    sig_ok = verify_official_plugin_signature(pid, remote_ver, sha_hex, sig_b64)
                    kind = inst.get("kind", "extension")
                    category = str(payload.get("category") or inst.get("category") or "").strip().lower() or (
                        "platform" if kind == "app" else "tools"
                    )
                    catalog_by_id[pid] = {
                        "id": pid,
                        "name": str(payload.get("name") or inst["name"]),
                        "version": remote_ver,
                        "min_prismdock_version": min_ver,
                        "compatible": compatible,
                        "target_app": inst.get("target_app", "global"),
                        "kind": kind,
                        "category": category,
                        "badge": inst.get("badge", ""),
                        "color": _safe_color(inst.get("color")),
                        "summary": str(payload.get("summary") or inst.get("description") or ""),
                        "changelog": str(payload.get("changelog") or "").strip(),
                        "pricing": str(payload.get("pricing") or "free").strip().lower(),
                        "permissions": _safe_permissions(payload.get("permissions"))
                        if isinstance(payload.get("permissions"), list)
                        else _safe_permissions(inst.get("permissions")),
                        "download_url": dl_url,
                        "sha256": sha_hex,
                        "signature_ed25519": sig_b64,
                        "signature_verified": sig_ok,
                        "size_bytes": _safe_int(payload.get("size_bytes")),
                        "verified": sig_ok,
                        "registry_id": "plugin_update_url",
                        "registry_name": "插件自有更新源",
                        "channel": channel,
                        "installed": True,
                        "installed_version": str(inst["version"]),
                        "has_update": has_update,
                    }
                    extras = build_catalog_extras(payload, origin_urls=[upd_url], icon_cache=self.icon_cache)
                    extras["cookie_domains"] = extras["cookie_domains"] or sanitize_cookie_domains(inst.get("cookie_domains"))
                    extras["ui_icon"] = extras["ui_icon"] or sanitize_ui_icon(inst.get("ui_icon"))
                    catalog_by_id[pid].update(extras)
                    catalog_by_id[pid]["permission_details"] = describe_permissions(
                        catalog_by_id[pid]["permissions"]
                    )
            except Exception as exc:  # noqa: BLE001
                errors.append({"registry_id": pid, "name": inst["name"], "error": str(exc)})

        catalog = sorted(catalog_by_id.values(), key=lambda x: (0 if x["has_update"] else 1, x["name"]))
        updates = [c for c in catalog if c["has_update"]]
        return {
            "checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "registries_count": len(registries),
            "catalog": catalog,
            "updates_available": updates,
            "errors": errors,
        }
