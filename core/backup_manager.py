"""End-to-End Encrypted Full Backup & Cross-Machine Restore (`.pdbackup`) for PrismDock.

Security design:
- Uses PBKDF2-HMAC-SHA256 (310,000 iterations, random 16-byte salt) to derive a 256-bit key
  from the user's chosen backup master password.
- Encrypts the zlib-compressed JSON bundle with Windows native CNG (`bcrypt.dll`) AES-256-GCM
  using a random 12-byte nonce and full header AAD (Additional Authenticated Data) so even
  1-bit tampering or a wrong password fails authenticated decryption immediately.
- Zero plaintext secrets or cookies ever touch disk during export or restore; restored secrets
  are immediately re-encrypted with the destination machine's Windows DPAPI vault.
- Excludes regenerable browser caches (`UserData`), browser engine binaries (`engines/`),
  and local machine PIN lock hashes so moving between PCs is fast, tiny, and lockout-free.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import shutil
import struct
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path
from contextlib import nullcontext
from typing import Any, Callable

from core import __version__
from core.profile_guard import RestoreBlockedError
from core.paths import PrismPaths, atomic_write_bytes
from core.pin_lock import PIN_SETTING_KEY

BACKUP_MAGIC = b"PDKBKP01"
BACKUP_SCHEMA_VERSION = 1
PBKDF2_ITERATIONS = 310_000
MIN_PASSWORD_LEN = 6
MAX_BACKUP_BYTES = 80 * 1024 * 1024  # 80 MB safety cap
MAX_PLUGIN_FILE_BYTES = 5 * 1024 * 1024  # 5 MB per plugin asset file

EXCLUDED_SETTINGS_KEYS = frozenset({PIN_SETTING_KEY, "tray_tip_shown"})
EXCLUDED_PLUGIN_PARTS = frozenset({"__pycache__", ".pytest_cache", ".git", "tmp"})
EXCLUDED_PLUGIN_SUFFIXES = frozenset({".pyc", ".pyo", ".log", ".tmp"})


class _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.ULONG),
        ("dwInfoVersion", wintypes.ULONG),
        ("pbNonce", ctypes.c_void_p),
        ("cbNonce", wintypes.ULONG),
        ("pbAuthData", ctypes.c_void_p),
        ("cbAuthData", wintypes.ULONG),
        ("pbTag", ctypes.c_void_p),
        ("cbTag", wintypes.ULONG),
        ("pbMacContext", ctypes.c_void_p),
        ("cbMacContext", wintypes.ULONG),
        ("cbAAD", wintypes.ULONG),
        ("cbData", ctypes.c_ulonglong),
        ("dwFlags", wintypes.ULONG),
    ]


def _cng_aes256_gcm_encrypt(key: bytes, nonce: bytes, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    if sys.platform != "win32":
        raise RuntimeError("Windows CNG AES-256-GCM requires win32.")
    bcrypt = ctypes.windll.bcrypt
    alg = ctypes.c_void_p()
    hkey = ctypes.c_void_p()
    status = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "AES", None, 0)
    if status != 0:
        raise RuntimeError(f"BCryptOpenAlgorithmProvider failed: 0x{status & 0xFFFFFFFF:08X}")
    try:
        mode = ctypes.create_unicode_buffer("ChainingModeGCM")
        status = bcrypt.BCryptSetProperty(alg, "ChainingMode", mode, ctypes.sizeof(mode), 0)
        if status != 0:
            raise RuntimeError(f"BCryptSetProperty(GCM) failed: 0x{status & 0xFFFFFFFF:08X}")
        key_buf = ctypes.create_string_buffer(key, len(key))
        status = bcrypt.BCryptGenerateSymmetricKey(alg, ctypes.byref(hkey), None, 0, key_buf, len(key), 0)
        if status != 0:
            raise RuntimeError(f"BCryptGenerateSymmetricKey failed: 0x{status & 0xFFFFFFFF:08X}")

        nonce_buf = ctypes.create_string_buffer(nonce, len(nonce))
        aad_buf = ctypes.create_string_buffer(aad, len(aad)) if aad else None
        tag_buf = (ctypes.c_ubyte * 16)()
        pt_buf = ctypes.create_string_buffer(plaintext, len(plaintext)) if plaintext else None
        ct_buf = (ctypes.c_ubyte * max(1, len(plaintext)))()
        out_len = wintypes.ULONG(0)

        info = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(
            cbSize=ctypes.sizeof(_BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO),
            dwInfoVersion=1,
            pbNonce=ctypes.addressof(nonce_buf),
            cbNonce=len(nonce),
            pbAuthData=ctypes.addressof(aad_buf) if aad_buf is not None else 0,
            cbAuthData=len(aad),
            pbTag=ctypes.addressof(tag_buf),
            cbTag=16,
        )
        status = bcrypt.BCryptEncrypt(
            hkey,
            pt_buf,
            len(plaintext),
            ctypes.byref(info),
            None,
            0,
            ct_buf,
            len(plaintext),
            ctypes.byref(out_len),
            0,
        )
        if status != 0:
            raise RuntimeError(f"BCryptEncrypt failed: 0x{status & 0xFFFFFFFF:08X}")
        return bytes(ct_buf[: out_len.value]), bytes(tag_buf)
    finally:
        if hkey.value:
            bcrypt.BCryptDestroyKey(hkey)
        if alg.value:
            bcrypt.BCryptCloseAlgorithmProvider(alg, 0)


def _cng_aes256_gcm_decrypt(key: bytes, nonce: bytes, ciphertext: bytes, tag: bytes, aad: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Windows CNG AES-256-GCM requires win32.")
    bcrypt = ctypes.windll.bcrypt
    alg = ctypes.c_void_p()
    hkey = ctypes.c_void_p()
    status = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "AES", None, 0)
    if status != 0:
        raise RuntimeError(f"BCryptOpenAlgorithmProvider failed: 0x{status & 0xFFFFFFFF:08X}")
    try:
        mode = ctypes.create_unicode_buffer("ChainingModeGCM")
        status = bcrypt.BCryptSetProperty(alg, "ChainingMode", mode, ctypes.sizeof(mode), 0)
        if status != 0:
            raise RuntimeError(f"BCryptSetProperty(GCM) failed: 0x{status & 0xFFFFFFFF:08X}")
        key_buf = ctypes.create_string_buffer(key, len(key))
        status = bcrypt.BCryptGenerateSymmetricKey(alg, ctypes.byref(hkey), None, 0, key_buf, len(key), 0)
        if status != 0:
            raise RuntimeError(f"BCryptGenerateSymmetricKey failed: 0x{status & 0xFFFFFFFF:08X}")

        nonce_buf = ctypes.create_string_buffer(nonce, len(nonce))
        aad_buf = ctypes.create_string_buffer(aad, len(aad)) if aad else None
        tag_buf = ctypes.create_string_buffer(tag, len(tag))
        ct_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext)) if ciphertext else None
        pt_buf = (ctypes.c_ubyte * max(1, len(ciphertext)))()
        out_len = wintypes.ULONG(0)

        info = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(
            cbSize=ctypes.sizeof(_BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO),
            dwInfoVersion=1,
            pbNonce=ctypes.addressof(nonce_buf),
            cbNonce=len(nonce),
            pbAuthData=ctypes.addressof(aad_buf) if aad_buf is not None else 0,
            cbAuthData=len(aad),
            pbTag=ctypes.addressof(tag_buf),
            cbTag=len(tag),
        )
        status = bcrypt.BCryptDecrypt(
            hkey,
            ct_buf,
            len(ciphertext),
            ctypes.byref(info),
            None,
            0,
            pt_buf,
            len(ciphertext),
            ctypes.byref(out_len),
            0,
        )
        if status != 0:
            raise ValueError("主密码错误或备份文件已损坏/被篡改（AES-256-GCM 校验失败）")
        return bytes(pt_buf[: out_len.value])
    finally:
        if hkey.value:
            bcrypt.BCryptDestroyKey(hkey)
        if alg.value:
            bcrypt.BCryptCloseAlgorithmProvider(alg, 0)


def encrypt_backup_payload(payload: dict[str, Any], password: str) -> bytes:
    """Compress & encrypt a JSON backup dictionary into `.pdbackup` binary envelope."""
    pwd = str(password or "")
    if len(pwd) < MIN_PASSWORD_LEN:
        raise ValueError(f"备份主密码长度不能少于 {MIN_PASSWORD_LEN} 位。")
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt, PBKDF2_ITERATIONS, dklen=32)
    header = {
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": PBKDF2_ITERATIONS,
        "cipher": "aes-256-gcm",
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "app_version": __version__,
    }
    header_bytes = json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    prefix = BACKUP_MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw_json, level=6)
    ciphertext, tag = _cng_aes256_gcm_encrypt(key, nonce, compressed, aad=prefix)
    return prefix + tag + ciphertext


def decrypt_backup_payload(raw_bytes: bytes, password: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify & decrypt a `.pdbackup` binary envelope; returns `(header, payload)`."""
    if not raw_bytes or len(raw_bytes) < len(BACKUP_MAGIC) + 4 + 16:
        raise ValueError("无效的 PrismDock 备份文件（文件过小或格式不符）。")
    if len(raw_bytes) > MAX_BACKUP_BYTES:
        raise ValueError("备份文件超过 80 MB 安全上限，已拒绝加载。")
    if not raw_bytes.startswith(BACKUP_MAGIC):
        raise ValueError("无法识别的备份文件头：请选择正确的 .pdbackup 文件。")

    hdr_len = struct.unpack(">I", raw_bytes[len(BACKUP_MAGIC) : len(BACKUP_MAGIC) + 4])[0]
    hdr_start = len(BACKUP_MAGIC) + 4
    hdr_end = hdr_start + hdr_len
    if hdr_len <= 0 or hdr_len > 65536 or hdr_end + 16 > len(raw_bytes):
        raise ValueError("备份文件头损坏或被截断。")

    prefix = raw_bytes[:hdr_end]
    try:
        header = json.loads(raw_bytes[hdr_start:hdr_end].decode("utf-8"))
    except Exception as exc:
        raise ValueError("备份文件头 JSON 解析失败。") from exc
    if not isinstance(header, dict):
        raise ValueError("备份文件头格式无效。")

    try:
        salt = base64.b64decode(str(header["salt_b64"]))
        nonce = base64.b64decode(str(header["nonce_b64"]))
        iterations = int(header.get("iterations", PBKDF2_ITERATIONS))
    except Exception as exc:
        raise ValueError("备份加密参数缺失或无效。") from exc
    if len(salt) != 16 or len(nonce) != 12 or iterations < 50_000 or iterations > 2_000_000:
        raise ValueError("备份加密参数超出安全允许范围。")

    pwd = str(password or "")
    if not pwd:
        raise ValueError("请输入备份主密码以解密还原。")

    key = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt, iterations, dklen=32)
    tag = raw_bytes[hdr_end : hdr_end + 16]
    ciphertext = raw_bytes[hdr_end + 16 :]
    compressed = _cng_aes256_gcm_decrypt(key, nonce, ciphertext, tag, aad=prefix)
    try:
        payload = json.loads(zlib.decompress(compressed).decode("utf-8"))
    except Exception as exc:
        raise ValueError("备份正文解压或解析失败。") from exc
    if not isinstance(payload, dict) or int(payload.get("schema_version") or 0) != BACKUP_SCHEMA_VERSION:
        raise ValueError("不支持的备份数据结构版本。")
    return header, payload


def _is_safe_rel_path(rel_str: str) -> Path | None:
    clean = str(rel_str or "").replace("\\", "/").strip()
    if not clean or clean.startswith("/") or ":" in clean:
        return None
    p = Path(clean)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        return None
    return p


SKIP_PROFILE_RUNNING_REASON = "运行中，已跳过（该身份的配置、凭据与 Cookie 保持不变，停止后可再次恢复）"
SKIP_RELAY_RUNNING_REASON = "节点正被运行中的身份使用，已跳过（节点地址保持不变）"


class BackupManager:
    """Manages end-to-end encrypted `.pdbackup` export, inspection, and cross-machine restore."""

    def __init__(
        self,
        paths: PrismPaths,
        db: Any,
        secrets: Any,
        profiles: Any,
        relays: Any,
        plugins: Any,
        plugin_installer: Any,
    ) -> None:
        self.paths = paths
        self.db = db
        self.secrets = secrets
        self.profiles = profiles
        self.relays = relays
        self.plugins = plugins
        self.plugin_installer = plugin_installer
        # Set by PrismRuntime (P-11 #3): restore never rewrites a running / starting profile
        self.run_guard: Any = None

    @property
    def backups_dir(self) -> Path:
        return self.paths.data_dir / "backups"

    def list_local_backups(self) -> list[dict[str, Any]]:
        bdir = self.backups_dir
        if not bdir.exists():
            return []
        items: list[dict[str, Any]] = []
        for f in sorted(bdir.glob("*.pdbackup"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                st = f.stat()
                items.append(
                    {
                        "filename": f.name,
                        "path": str(f),
                        "size_bytes": st.st_size,
                        "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
                        .isoformat()
                        .replace("+00:00", "Z"),
                    }
                )
            except OSError:
                continue
        return items[:20]

    def _collect_user_skills(self) -> dict[str, str]:
        out: dict[str, str] = {}
        root = self.paths.user_skills_dir
        if not root.exists():
            return out
        for f in sorted(root.rglob("*.md")):
            if not f.is_file():
                continue
            try:
                rel = f.relative_to(root).as_posix()
                out[rel] = f.read_text(encoding="utf-8")
            except Exception:
                continue
        return out

    def _collect_data_plugins(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        root = self.paths.data_plugins_dir
        if not root.exists():
            return out
        for child in sorted(root.iterdir()):
            if not child.is_dir() or not (child / "manifest.json").exists():
                continue
            files_map: dict[str, str] = {}
            for fp in sorted(child.rglob("*")):
                if not fp.is_file():
                    continue
                rel = fp.relative_to(child)
                if any(part in EXCLUDED_PLUGIN_PARTS for part in rel.parts):
                    continue
                if fp.suffix.lower() in EXCLUDED_PLUGIN_SUFFIXES:
                    continue
                try:
                    if fp.stat().st_size > MAX_PLUGIN_FILE_BYTES:
                        continue
                    files_map[rel.as_posix()] = base64.b64encode(fp.read_bytes()).decode("ascii")
                except Exception:
                    continue
            if files_map:
                out[child.name] = files_map
        return out

    def _summarize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        plugins_map = payload.get("data_plugins") or {}
        cookies_map = payload.get("exported_cookies") or {}
        return {
            "profiles": len(payload.get("profiles") or []),
            "relays": len(payload.get("relays") or []),
            "settings": len(payload.get("settings") or {}),
            "secrets": len(payload.get("secrets") or {}),
            "cookie_profiles": len(cookies_map),
            "skills": len(payload.get("user_skills") or {}),
            "plugins": len(plugins_map),
            "plugin_dirs": sorted(str(k) for k in plugins_map.keys()),
            "registries": len(payload.get("plugin_registries") or []),
        }

    def export_backup(
        self,
        password: str,
        *,
        include_cookies: bool = True,
        include_plugins: bool = True,
        include_skills: bool = True,
        export_cookies_fn: Callable[[str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        profiles = self.db.list_profiles()
        clean_profiles = []
        for p in profiles:
            item = dict(p)
            # Target machine always generates its own local UserData directory
            item.pop("browser_data_path", None)
            clean_profiles.append(item)

        relays = self.db.list_relay_nodes()
        all_settings = self.db.get_all_settings()
        safe_settings = {k: v for k, v in all_settings.items() if k not in EXCLUDED_SETTINGS_KEYS}
        plugin_states = self.db.list_plugin_states()
        registries = self.plugin_installer.list_registries() if self.plugin_installer else []
        secrets_map = self.secrets.export_all_plaintext()

        exported_cookies: dict[str, list[dict[str, Any]]] = {}
        if include_cookies and export_cookies_fn is not None:
            for p in profiles:
                pid = str(p.get("id") or "")
                if not pid:
                    continue
                try:
                    res = export_cookies_fn(pid)
                    ck_list = list((res or {}).get("cookies") or [])
                    if ck_list:
                        exported_cookies[pid] = ck_list
                except Exception:
                    continue

        user_skills = self._collect_user_skills() if include_skills else {}
        data_plugins = self._collect_data_plugins() if include_plugins else {}

        payload: dict[str, Any] = {
            "schema_version": BACKUP_SCHEMA_VERSION,
            "meta": {
                "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "app_version": __version__,
                "include_cookies": bool(include_cookies),
                "include_plugins": bool(include_plugins),
                "include_skills": bool(include_skills),
            },
            "profiles": clean_profiles,
            "relays": relays,
            "settings": safe_settings,
            "plugin_states": plugin_states,
            "plugin_registries": registries,
            "secrets": secrets_map,
            "exported_cookies": exported_cookies,
            "user_skills": user_skills,
            "data_plugins": data_plugins,
        }

        blob = encrypt_backup_payload(payload, password)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        filename = f"PrismDock-backup-{ts}.pdbackup"
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.backups_dir / filename
        atomic_write_bytes(out_path, blob)
        digest = hashlib.sha256(blob).hexdigest()

        return {
            "ok": True,
            "filename": filename,
            "path": str(out_path),
            "backups_dir": str(self.backups_dir),
            "size_bytes": len(blob),
            "sha256": digest,
            "summary": self._summarize_payload(payload),
        }

    def inspect_backup(self, raw_bytes: bytes, password: str) -> dict[str, Any]:
        header, payload = decrypt_backup_payload(raw_bytes, password)
        return {
            "ok": True,
            "app_version": header.get("app_version") or (payload.get("meta") or {}).get("app_version") or "",
            "created_at": header.get("created_at") or (payload.get("meta") or {}).get("created_at") or "",
            "summary": self._summarize_payload(payload),
        }

    def restore_backup(
        self,
        raw_bytes: bytes,
        password: str,
        *,
        mode: str = "merge",
        import_cookies_fn: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        norm_mode = str(mode or "merge").strip().lower()
        if norm_mode not in ("merge", "replace"):
            raise ValueError("还原模式必须为 merge（合并）或 replace（覆盖）。")

        header, payload = decrypt_backup_payload(raw_bytes, password)

        guard = self.run_guard
        # New launches are refused for the whole restore (both modes): a profile that is not
        # running when it is checked stays stopped until its data has been written.
        with guard.blocking_launches() if guard is not None else nullcontext():
            if norm_mode == "replace":
                backup_ids = [
                    str(p.get("id")) for p in (payload.get("profiles") or []) if isinstance(p, dict) and p.get("id")
                ]
                local_ids = [str(p["id"]) for p in self.db.list_profiles()]
                if guard is not None:
                    running = guard.running_among([*local_ids, *backup_ids])
                    if running:
                        raise RestoreBlockedError(running)
                    # Hold every profile lock while the tables are wiped and rewritten
                    with guard.holding([*local_ids, *backup_ids]):
                        return self._restore_payload(header, payload, norm_mode, import_cookies_fn)
                return self._restore_payload(header, payload, norm_mode, import_cookies_fn)
            return self._restore_payload(header, payload, norm_mode, import_cookies_fn)

    def _restore_payload(
        self,
        header: dict[str, Any],
        payload: dict[str, Any],
        norm_mode: str,
        import_cookies_fn: Callable[[str, str], dict[str, Any]] | None,
    ) -> dict[str, Any]:
        guard = self.run_guard
        skipped: list[dict[str, str]] = []
        skipped_pids: set[str] = set()

        if norm_mode == "replace":
            self.plugins.shutdown()
            self.db.clear_tables_for_replace_restore(keep_settings={PIN_SETTING_KEY})
            if self.paths.data_plugins_dir.exists():
                for child in list(self.paths.data_plugins_dir.iterdir()):
                    try:
                        if child.is_dir():
                            shutil.rmtree(child)
                        else:
                            child.unlink(missing_ok=True)
                    except OSError:
                        pass

        # 1. Restore relays first so profiles' relay_id references stay valid. Merge mode never
        #    re-points a node that a running profile is bound to.
        relays_restored = 0
        for node in payload.get("relays") or []:
            if isinstance(node, dict) and node.get("id") and node.get("url"):
                rid = str(node["id"])
                if norm_mode == "merge" and guard is not None:
                    current = self.db.get_relay_node(rid)
                    if current and str(current.get("url") or "") != str(node.get("url") or ""):
                        bound_running = [
                            p for p in self.db.list_profiles()
                            if str(p.get("relay_id") or "") == rid and guard.is_running(str(p["id"]))
                        ]
                        if bound_running:
                            skipped.append({
                                "kind": "relay",
                                "id": rid,
                                "name": str(current.get("name") or rid),
                                "reason": SKIP_RELAY_RUNNING_REASON,
                            })
                            continue
                self.db.upsert_relay_node(node)
                relays_restored += 1

        # 2. Restore profiles with safe local UserData paths. Merge mode checks each profile
        #    under its lock: running / starting ones are skipped (with their secrets & cookies).
        profiles_restored = 0
        for raw_p in payload.get("profiles") or []:
            if not isinstance(raw_p, dict) or not raw_p.get("id") or not raw_p.get("name"):
                continue
            pid = str(raw_p["id"])
            with guard.lock_for(pid) if guard is not None else nullcontext():
                if norm_mode == "merge" and guard is not None and guard.is_running(pid):
                    current = self.db.get_profile(pid) or {}
                    skipped.append({
                        "kind": "profile",
                        "id": pid,
                        "name": str(current.get("name") or raw_p.get("name") or pid),
                        "reason": SKIP_PROFILE_RUNNING_REASON,
                    })
                    skipped_pids.add(pid)
                    continue
                existing = self.db.get_profile(pid)
                p_copy = dict(raw_p)
                if existing and existing.get("browser_data_path"):
                    p_copy["browser_data_path"] = existing["browser_data_path"]
                else:
                    local_dir = self.paths.profiles_dir / pid
                    local_dir.mkdir(parents=True, exist_ok=True)
                    p_copy["browser_data_path"] = str(local_dir)
                self.db.upsert_profile(p_copy)
                profiles_restored += 1

        # 3. Restore safe settings (never overwrite local PIN lock)
        settings_restored = 0
        for k, v in (payload.get("settings") or {}).items():
            key = str(k)
            if key in EXCLUDED_SETTINGS_KEYS:
                continue
            self.db.set_setting(key, v)
            settings_restored += 1

        # 4. Restore DPAPI secrets (re-encrypted under this machine's Windows user DPAPI!)
        raw_secrets = payload.get("secrets") or {}
        secrets_restored = 0
        if isinstance(raw_secrets, dict):
            if skipped_pids:
                # Credentials of skipped (running) profiles stay as they are on this machine
                raw_secrets = {
                    k: v for k, v in raw_secrets.items()
                    if not any(str(k).startswith(f"profile:{pid}:") for pid in skipped_pids)
                }
            secrets_restored = self.secrets.merge_all_plaintext(
                raw_secrets,
                replace=(norm_mode == "replace"),
            )

        # 5. Restore plugin registries
        regs = payload.get("plugin_registries")
        if isinstance(regs, list) and self.plugin_installer is not None:
            try:
                self.plugin_installer.save_registries(regs)
            except Exception:
                pass

        # 6. Restore installed data/plugins/<dir> safely (path traversal protected)
        plugins_restored = 0
        data_plugins = payload.get("data_plugins") or {}
        if isinstance(data_plugins, dict):
            self.paths.data_plugins_dir.mkdir(parents=True, exist_ok=True)
            for dir_name, files_map in data_plugins.items():
                safe_dir = _is_safe_rel_path(str(dir_name))
                if safe_dir is None or len(safe_dir.parts) != 1 or not isinstance(files_map, dict):
                    continue
                target_root = (self.paths.data_plugins_dir / safe_dir.parts[0]).resolve()
                if not str(target_root).startswith(str(self.paths.data_plugins_dir.resolve())):
                    continue
                target_root.mkdir(parents=True, exist_ok=True)
                wrote_any = False
                for rel_str, b64_data in files_map.items():
                    safe_rel = _is_safe_rel_path(str(rel_str))
                    if safe_rel is None:
                        continue
                    dest = (target_root / safe_rel).resolve()
                    if not str(dest).startswith(str(target_root)):
                        continue
                    try:
                        raw_file = base64.b64decode(str(b64_data))
                        atomic_write_bytes(dest, raw_file)
                        wrote_any = True
                    except Exception:
                        continue
                if wrote_any:
                    plugins_restored += 1

        # 7. Restore plugin enabled states & configs, then hot-reload plugin registry!
        for plg_id, st in (payload.get("plugin_states") or {}).items():
            if isinstance(st, dict):
                self.db.set_plugin_state(
                    str(plg_id),
                    bool(st.get("enabled", True)),
                    st.get("config") if isinstance(st.get("config"), dict) else {},
                )

        # 8. Restore user SKILL.md files
        skills_restored = 0
        user_skills = payload.get("user_skills") or {}
        if isinstance(user_skills, dict):
            self.paths.user_skills_dir.mkdir(parents=True, exist_ok=True)
            for rel_str, content in user_skills.items():
                safe_rel = _is_safe_rel_path(str(rel_str))
                if safe_rel is None or safe_rel.suffix.lower() != ".md":
                    continue
                dest = (self.paths.user_skills_dir / safe_rel).resolve()
                if not str(dest).startswith(str(self.paths.user_skills_dir.resolve())):
                    continue
                try:
                    atomic_write_bytes(dest, str(content).encode("utf-8"))
                    skills_restored += 1
                except Exception:
                    continue

        # Hot-reload plugins BEFORE cookie import so app cookie_domains are registered!
        self.plugins.discover_and_load()

        # 9. Restore exported WebView2 cookies as pending DPAPI (or live apply if running)
        cookies_restored = 0
        exported_cookies = payload.get("exported_cookies") or {}
        if isinstance(exported_cookies, dict):
            for pid, ck_list in exported_cookies.items():
                if not isinstance(ck_list, list) or not ck_list:
                    continue
                if not self.db.get_profile(str(pid)) or str(pid) in skipped_pids:
                    continue
                try:
                    if import_cookies_fn is not None:
                        res = import_cookies_fn(str(pid), json.dumps(ck_list, ensure_ascii=False))
                        if (res or {}).get("imported"):
                            cookies_restored += 1
                    else:
                        self.profiles.save_pending_cookies(str(pid), ck_list)
                        cookies_restored += 1
                except Exception:
                    continue

        return {
            "ok": True,
            "mode": norm_mode,
            "source_version": header.get("app_version") or "",
            "created_at": header.get("created_at") or "",
            "restored": {
                "profiles": profiles_restored,
                "relays": relays_restored,
                "settings": settings_restored,
                "secrets": secrets_restored,
                "plugins": plugins_restored,
                "skills": skills_restored,
                "cookie_profiles": cookies_restored,
            },
            # Items left untouched because they were in use (merge mode), with the reason
            "skipped": skipped,
        }
