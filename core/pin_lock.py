"""Local Privacy PIN Lock (4-8 digits, PBKDF2-HMAC-SHA256, zero plaintext storage)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Any

from core.database import PrismDatabase

PIN_SETTING_KEY = "pin_lock_record"
PIN_PATTERN = re.compile(r"^\d{4,8}$")
PBKDF2_ITERATIONS = 200_000


def validate_pin_format(pin: str) -> str:
    cleaned = (pin or "").strip()
    if not PIN_PATTERN.match(cleaned):
        raise ValueError("PIN 密码必须为 4 到 8 位纯数字。")
    return cleaned


def hash_pin(pin: str, *, salt_hex: str | None = None) -> dict[str, Any]:
    cleaned = validate_pin_format(pin)
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        cleaned.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return {
        "algo": "pbkdf2_hmac_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt.hex(),
        "hash": digest.hex(),
    }


def verify_pin_record(pin: str, record: dict[str, Any] | None) -> bool:
    if not record or not isinstance(record, dict):
        return False
    salt_hex = str(record.get("salt") or "")
    expected_hex = str(record.get("hash") or "")
    iterations = int(record.get("iterations") or PBKDF2_ITERATIONS)
    if not salt_hex or not expected_hex:
        return False
    try:
        salt = bytes.fromhex(salt_hex)
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            (pin or "").strip().encode("utf-8"),
            salt,
            iterations,
        )
        return hmac.compare_digest(digest.hex(), expected_hex)
    except Exception:
        return False


class PinLockManager:
    """Manages local PBKDF2-hashed PIN lock state for the desktop workbench."""

    def __init__(self, db: PrismDatabase) -> None:
        self.db = db
        self._locked: bool = self.is_enabled()

    def is_enabled(self) -> bool:
        rec = self.db.get_setting(PIN_SETTING_KEY)
        return bool(isinstance(rec, dict) and rec.get("hash"))

    def is_locked(self) -> bool:
        return self._locked if self.is_enabled() else False

    def get_status(self) -> dict[str, Any]:
        enabled = self.is_enabled()
        return {
            "enabled": enabled,
            "locked": self._locked if enabled else False,
        }

    def set_pin(self, new_pin: str, *, current_pin: str = "") -> dict[str, Any]:
        if self.is_enabled():
            if not self.verify(current_pin):
                raise ValueError("当前 PIN 密码不正确。")
        rec = hash_pin(new_pin)
        self.db.set_setting(PIN_SETTING_KEY, rec)
        self._locked = False
        return self.get_status()

    def disable_pin(self, current_pin: str) -> dict[str, Any]:
        if not self.is_enabled():
            self._locked = False
            return self.get_status()
        if not self.verify(current_pin):
            raise ValueError("当前 PIN 密码不正确。")
        self.db.set_setting(PIN_SETTING_KEY, None)
        self._locked = False
        return self.get_status()

    def verify(self, pin: str) -> bool:
        rec = self.db.get_setting(PIN_SETTING_KEY)
        return verify_pin_record(pin, rec)

    def lock(self) -> dict[str, Any]:
        if not self.is_enabled():
            raise ValueError("尚未设置应用隐私锁 PIN。")
        self._locked = True
        return self.get_status()

    def unlock(self, pin: str) -> dict[str, Any]:
        if not self.is_enabled():
            self._locked = False
            return {"ok": True, **self.get_status()}
        if not self.verify(pin):
            raise ValueError("PIN 密码错误，请重试。")
        self._locked = False
        return {"ok": True, **self.get_status()}
