"""Windows DPAPI encrypted local secrets vault for PrismDock.

Stores per-account API keys and sensitive plugin credentials encrypted via
Windows native CryptProtectData (scoped to the current Windows user account),
so zero plaintext secrets ever hit disk and copied files cannot be decrypted
on another machine or user account.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import sys
from pathlib import Path

from core.paths import atomic_write_bytes

_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_VAULT_MAGIC = b"PDKDPAPIv1\n"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(plaintext: bytes, entropy: bytes = b"PrismDock-DPAPI-Vault-v1") -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI is only available on win32.")

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DATA_BLOB(len(plaintext), in_buf)

    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)

    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "PrismDock Local Secrets",
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError()

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes = b"PrismDock-DPAPI-Vault-v1") -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI is only available on win32.")

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    in_blob = _DATA_BLOB(len(ciphertext), in_buf)

    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)

    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError()

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


class SecretsVault:
    """DPAPI-encrypted local key-value secret store."""

    def __init__(self, vault_path: Path) -> None:
        self.vault_path = vault_path

    def _load_all(self) -> dict[str, str]:
        if not self.vault_path.exists():
            return {}
        raw = self.vault_path.read_bytes()
        if not raw.startswith(_VAULT_MAGIC):
            raise ValueError(f"Unrecognized secrets vault format: {self.vault_path}")
        encrypted = raw[len(_VAULT_MAGIC) :]
        plaintext = _dpapi_unprotect(encrypted)
        data = json.loads(plaintext.decode("utf-8"))
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items()}

    def _save_all(self, data: dict[str, str]) -> None:
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        encrypted = _dpapi_protect(payload)
        atomic_write_bytes(self.vault_path, _VAULT_MAGIC + encrypted)

    def get(self, key: str) -> str | None:
        return self._load_all().get(key)

    def set(self, key: str, value: str) -> None:
        data = self._load_all()
        data[key] = value
        self._save_all(data)

    def delete(self, key: str) -> bool:
        data = self._load_all()
        if key not in data:
            return False
        del data[key]
        self._save_all(data)
        return True

    def list_keys(self) -> list[str]:
        return sorted(self._load_all().keys())

    def export_all_plaintext(self) -> dict[str, str]:
        """Return a shallow copy of all decrypted secrets (for encrypted backup export only)."""
        return dict(self._load_all())

    def merge_all_plaintext(self, items: dict[str, str], *, replace: bool = False) -> int:
        """Import plaintext secrets into this machine's DPAPI vault (merge or replace)."""
        clean = {str(k): str(v) for k, v in items.items() if str(k).strip()}
        if replace:
            self._save_all(clean)
            return len(clean)
        data = self._load_all()
        data.update(clean)
        self._save_all(data)
        return len(clean)

    @staticmethod
    def mask(value: str | None) -> str:
        if not value:
            return ""
        if len(value) <= 6:
            return "*" * len(value)
        return f"{value[:4]}***{value[-2:]}"


class ScopedSecretsProxy:
    """Namespace-isolated facade over SecretsVault enforcing `plugin:<id>:*` ownership.

    Prevents any plugin from reading or overwriting core secrets, PIN hashes,
    profile credentials, or another plugin's DPAPI-stored secrets.
    """

    def __init__(self, vault: SecretsVault, plugin_id: str) -> None:
        clean_id = str(plugin_id or "").strip()
        if not clean_id or ":" in clean_id:
            raise ValueError(f"Invalid plugin_id for ScopedSecretsProxy: {plugin_id!r}")
        self._vault = vault
        self.plugin_id = clean_id
        self._prefix = f"plugin:{clean_id}:"

    def _resolve_key(self, key: str) -> str:
        raw = str(key or "").strip()
        if not raw:
            raise ValueError("Secret key cannot be empty")
        if raw.startswith(self._prefix):
            return raw
        if ":" in raw:
            raise PermissionError(
                f"Plugin '{self.plugin_id}' is not permitted to access secret key '{raw}' "
                f"(must stay within '{self._prefix}*')"
            )
        return f"{self._prefix}{raw}"

    def get(self, key: str) -> str | None:
        return self._vault.get(self._resolve_key(key))

    def set(self, key: str, value: str) -> None:
        self._vault.set(self._resolve_key(key), value)

    def delete(self, key: str) -> bool:
        return self._vault.delete(self._resolve_key(key))

    def list_keys(self) -> list[str]:
        return [k for k in self._vault.list_keys() if k.startswith(self._prefix)]

    @staticmethod
    def mask(value: str | None) -> str:
        return SecretsVault.mask(value)
