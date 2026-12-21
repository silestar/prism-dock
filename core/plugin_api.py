"""Permission-scoped capability facades handed to plugins through PluginContext.

Plugins run in-process, so these facades are guardrails rather than a security
boundary: they make every capability a plugin uses explicit (manifest
`permissions`), log calls outside the declared set, and in `enforce` mode refuse
them. The old raw objects (`db`, `profiles`, `relays`) are still reachable
through deprecated passthrough attributes during the transition release.

Permission model (manifest `permissions`):

- profiles:read        list/get profiles, enriched profiles, latest quota snapshots, open a profile
- profiles:write       update profile metadata (not id / seed / data path / engine)
- profiles:write_tags  update the `tags` field only
- cookies:read         read pending cookies of a profile, limited to the plugin's cookie_domains
- cookies:write        queue cookies for injection, limited to the plugin's cookie_domains
- relays:read          list/get proxy relay nodes
- relays:write         manage relay nodes (save/delete/import/probe/scan)
- metrics:write        record quota / metric snapshots (alias: quota:write)
- quota:subscribe      receive `on_quota_recorded` broadcasts (dispatch is unchanged in this release)
- secrets:scoped       read/write the plugin's own `plugin:<id>:*` DPAPI secrets
- filesystem:skills_dir  access the user SKILL.md directory (alias: skills:write)
- network              outbound HTTP(S); declared for review, not enforceable in-process
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

log = logging.getLogger("prismdock.plugins")

MODE_WARN = "warn"
MODE_ENFORCE = "enforce"
PERMISSION_MODE_SETTING = "plugin_permission_mode"
DEFAULT_PERMISSION_MODE = MODE_WARN

# Which declared permissions satisfy a capability (any one is enough).
CAPABILITY_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "profiles:read": ("profiles:read", "profiles:write", "profiles:write_tags"),
    "profiles:write": ("profiles:write",),
    "profiles:write_tags": ("profiles:write", "profiles:write_tags"),
    "cookies:read": ("cookies:read",),
    "cookies:write": ("cookies:write",),
    "relays:read": ("relays:read", "relays:write", "proxy:read", "proxy:write"),
    "relays:write": ("relays:write", "proxy:write"),
    "metrics:write": ("metrics:write", "quota:write"),
    "secrets:scoped": ("secrets:scoped",),
    "skills:write": ("filesystem:skills_dir", "skills:write"),
}

# Profile fields a plugin can never change, even with profiles:write.
PROFILE_IMMUTABLE_FIELDS = frozenset(
    {"id", "fingerprint_seed", "browser_data_path", "created_at", "updated_at", "engine_id"}
)

# Core settings a plugin may read (read-only) through SettingsAPI.get_core().
CORE_READABLE_SETTINGS = frozenset({"update_proxy_id", "update_custom_proxy", "theme"})

_RELAY_READ_METHODS = frozenset({"list_nodes", "get_node", "summarize_nodes"})
_RELAY_WRITE_METHODS = frozenset(
    {"save_node", "delete_node", "add_nodes_from_text", "import_from_config", "scan_local_ports",
     "probe_proxy_url", "probe_node", "probe_all"}
)

MAX_AUDIT_EVENTS = 50


class PluginPermissionError(PermissionError):
    """Raised in enforce mode when a plugin calls a capability it did not declare."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _domain_allowed(cookie_domain: str, allowed: Iterable[str]) -> bool:
    d = str(cookie_domain or "").strip().lstrip(".").lower()
    if not d:
        return False
    for root in allowed:
        r = str(root or "").strip().lstrip(".").lower()
        if r and (d == r or d.endswith("." + r)):
            return True
    return False


class PluginAudit:
    """Per-plugin record of deprecated attribute use and permission violations."""

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self._lock = threading.Lock()
        self.deprecated: dict[str, int] = {}
        self.violations: dict[str, int] = {}
        self.events: deque[dict[str, Any]] = deque(maxlen=MAX_AUDIT_EVENTS)

    def note_deprecated(self, name: str) -> None:
        with self._lock:
            first = name not in self.deprecated
            self.deprecated[name] = self.deprecated.get(name, 0) + 1
        if first:
            log.warning("Plugin '%s' uses deprecated context attribute '%s'", self.plugin_id, name)
            self.events.append({"at": _now_iso(), "kind": "deprecated", "name": name})

    def note_violation(self, capability: str, detail: str, blocked: bool) -> None:
        with self._lock:
            first = capability not in self.violations
            self.violations[capability] = self.violations.get(capability, 0) + 1
        if first or blocked:
            log.warning(
                "Plugin '%s' called '%s' without permission (%s)%s",
                self.plugin_id, capability, detail, " - blocked" if blocked else "",
            )
            self.events.append(
                {"at": _now_iso(), "kind": "violation", "name": capability, "detail": detail, "blocked": blocked}
            )

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "deprecated": dict(self.deprecated),
                "violations": dict(self.violations),
                "events": list(self.events),
            }


class PermissionGate:
    """Checks a capability against the plugin's declared permissions."""

    def __init__(
        self,
        plugin_id: str,
        permissions: Iterable[str],
        audit: PluginAudit,
        mode_getter: Callable[[], str],
    ) -> None:
        self.plugin_id = plugin_id
        self.permissions = frozenset(str(p).strip() for p in permissions if str(p).strip())
        self.audit = audit
        self._mode_getter = mode_getter

    @property
    def mode(self) -> str:
        try:
            m = str(self._mode_getter() or "").strip().lower()
        except Exception:  # noqa: BLE001
            m = ""
        return m if m in (MODE_WARN, MODE_ENFORCE) else DEFAULT_PERMISSION_MODE

    def has(self, capability: str) -> bool:
        grants = CAPABILITY_PERMISSIONS.get(capability, (capability,))
        return any(g in self.permissions for g in grants)

    def check(self, capability: str, detail: str = "") -> bool:
        """Return True if allowed. In warn mode a missing permission is logged and allowed."""
        if self.has(capability):
            return True
        blocked = self.mode == MODE_ENFORCE
        self.audit.note_violation(capability, detail or capability, blocked)
        if blocked:
            raise PluginPermissionError(
                f"Plugin '{self.plugin_id}' needs permission '{capability}' for {detail or capability}"
            )
        return True


class _DeprecatedPassthrough:
    """Forwards unknown attributes to the raw object, noting deprecated use."""

    _raw: Any
    _gate: PermissionGate
    _label: str

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raw = object.__getattribute__(self, "_raw")
        if raw is None:
            raise AttributeError(name)
        gate = object.__getattribute__(self, "_gate")
        gate.audit.note_deprecated(f"{object.__getattribute__(self, '_label')}.{name}")
        return getattr(raw, name)


class ProfilesAPI(_DeprecatedPassthrough):
    def __init__(self, raw: Any, gate: PermissionGate, cookie_domains: Iterable[str] = ()) -> None:
        self._raw = raw
        self._gate = gate
        self._label = "profiles"
        self._cookie_domains = tuple(cookie_domains)

    def list_profiles(self, **kwargs: Any) -> list[dict[str, Any]]:
        self._gate.check("profiles:read", "profiles.list_profiles")
        return [dict(p) for p in self._raw.list_profiles(**kwargs)]

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        self._gate.check("profiles:read", "profiles.get_profile")
        prof = self._raw.get_profile(profile_id)
        return dict(prof) if prof else None

    def update_profile(self, profile_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        clean = {k: v for k, v in dict(updates or {}).items() if k not in PROFILE_IMMUTABLE_FIELDS}
        if set(clean) <= {"tags"}:
            self._gate.check("profiles:write_tags", "profiles.update_profile(tags)")
        else:
            self._gate.check("profiles:write", f"profiles.update_profile({', '.join(sorted(clean))})")
        return dict(self._raw.update_profile(profile_id, clean))

    # Cookie access stays on `profiles` for compatibility; it is gated by cookies:* permissions.
    def get_pending_cookies(self, profile_id: str) -> list[dict[str, Any]]:
        self._gate.check("cookies:read", "profiles.get_pending_cookies")
        cookies = list(self._raw.get_pending_cookies(profile_id) or [])
        if not self._cookie_domains:
            return cookies
        return [c for c in cookies if _domain_allowed(c.get("domain", ""), self._cookie_domains)]

    def save_pending_cookies(self, profile_id: str, cookies: list[dict[str, Any]]) -> int:
        self._gate.check("cookies:write", "profiles.save_pending_cookies")
        items = list(cookies or [])
        if self._cookie_domains:
            items = [c for c in items if _domain_allowed(c.get("domain", ""), self._cookie_domains)]
        return int(self._raw.save_pending_cookies(profile_id, items))

    def has_pending_cookies(self, profile_id: str) -> bool:
        self._gate.check("cookies:read", "profiles.has_pending_cookies")
        return bool(self._raw.has_pending_cookies(profile_id))


class CookiesAPI:
    """Preferred cookie interface: `context.cookies.read(pid)` / `.write(pid, cookies)`."""

    def __init__(self, profiles_api: ProfilesAPI) -> None:
        self._profiles = profiles_api

    @property
    def domains(self) -> list[str]:
        return list(self._profiles._cookie_domains)

    def read(self, profile_id: str) -> list[dict[str, Any]]:
        return self._profiles.get_pending_cookies(profile_id)

    def write(self, profile_id: str, cookies: list[dict[str, Any]]) -> int:
        return self._profiles.save_pending_cookies(profile_id, cookies)


class RelaysAPI(_DeprecatedPassthrough):
    def __init__(self, raw: Any, gate: PermissionGate) -> None:
        self._raw = raw
        self._gate = gate
        self._label = "relays"

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raw = object.__getattribute__(self, "_raw")
        if raw is None:
            raise AttributeError(name)
        gate = object.__getattribute__(self, "_gate")
        if name in _RELAY_READ_METHODS:
            gate.check("relays:read", f"relays.{name}")
            return getattr(raw, name)
        if name in _RELAY_WRITE_METHODS:
            gate.check("relays:write", f"relays.{name}")
            return getattr(raw, name)
        gate.audit.note_deprecated(f"relays.{name}")
        gate.check("relays:write", f"relays.{name}")
        return getattr(raw, name)


class QuotasAPI:
    def __init__(self, db: Any, gate: PermissionGate, recorder: Callable[[dict[str, Any]], None] | None) -> None:
        self._db = db
        self._gate = gate
        self._recorder = recorder

    def latest(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        self._gate.check("profiles:read", "quotas.latest")
        return list(self._db.get_latest_quotas(profile_id))

    def record(self, snapshot: dict[str, Any]) -> None:
        self._gate.check("metrics:write", "record_quota")
        if self._recorder is not None:
            self._recorder(snapshot)


class SettingsAPI:
    """Plugin-private settings stored under `plugin:<id>:<key>`, plus read-only core keys."""

    def __init__(self, db: Any, plugin_id: str, gate: PermissionGate) -> None:
        self._db = db
        self._prefix = f"plugin:{plugin_id}:"
        self._gate = gate

    def _key(self, key: str) -> str:
        k = str(key or "").strip()
        if not k or ":" in k:
            raise ValueError(f"Invalid plugin setting key: {key!r}")
        return self._prefix + k

    def get(self, key: str, default: Any = None, *, legacy_key: str | None = None) -> Any:
        sentinel = object()
        val = self._db.get_setting(self._key(key), sentinel)
        if val is sentinel and legacy_key:
            # One-time read of a pre-namespace global key during migration
            val = self._db.get_setting(legacy_key, sentinel)
        return default if val is sentinel else val

    def set(self, key: str, value: Any) -> None:
        self._db.set_setting(self._key(key), value)

    def get_core(self, key: str, default: Any = None) -> Any:
        if key not in CORE_READABLE_SETTINGS:
            raise PluginPermissionError(f"Core setting '{key}' is not readable by plugins")
        return self._db.get_setting(key, default)


class DatabaseShim(_DeprecatedPassthrough):
    """Deprecated `context.db`: keeps the calls official plugins made, routed through the gate."""

    def __init__(self, raw: Any, gate: PermissionGate, settings: SettingsAPI, quotas: QuotasAPI) -> None:
        self._raw = raw
        self._gate = gate
        self._label = "db"
        self._settings = settings
        self._quotas = quotas

    def get_setting(self, key: str, default: Any = None) -> Any:
        self._gate.audit.note_deprecated("db.get_setting")
        if key not in CORE_READABLE_SETTINGS and not key.startswith(f"plugin:{self._gate.plugin_id}:"):
            self._gate.check("db:read_global", f"db.get_setting({key})")
        return self._raw.get_setting(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._gate.audit.note_deprecated("db.set_setting")
        if key.startswith(f"plugin:{self._gate.plugin_id}:"):
            self._raw.set_setting(key, value)
            return
        self._gate.check("db:write_global", f"db.set_setting({key})")
        self._raw.set_setting(key, value)

    def get_latest_quotas(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        self._gate.audit.note_deprecated("db.get_latest_quotas")
        return self._quotas.latest(profile_id)


class SecretsGate:
    """Wraps the plugin's ScopedSecretsProxy with the secrets:scoped permission."""

    def __init__(self, scoped: Any, gate: PermissionGate) -> None:
        self._scoped = scoped
        self._gate = gate

    def get(self, key: str) -> str | None:
        self._gate.check("secrets:scoped", "secrets.get")
        return self._scoped.get(key)

    def set(self, key: str, value: str) -> None:
        self._gate.check("secrets:scoped", "secrets.set")
        self._scoped.set(key, value)

    def delete(self, key: str) -> bool:
        self._gate.check("secrets:scoped", "secrets.delete")
        return self._scoped.delete(key)

    def list_keys(self) -> list[str]:
        self._gate.check("secrets:scoped", "secrets.list_keys")
        return self._scoped.list_keys()


def gated_callable(fn: Any, gate: PermissionGate, capability: str, label: str) -> Any:
    if not callable(fn):
        return fn

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        gate.check(capability, label)
        return fn(*args, **kwargs)

    _wrapped.__name__ = getattr(fn, "__name__", label)
    return _wrapped


def plugin_workspace_dir(data_plugins_dir: Path, plugin_id: str) -> Path:
    return Path(data_plugins_dir) / plugin_id / "workspace"
