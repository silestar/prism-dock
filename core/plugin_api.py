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

# Capabilities no manifest can grant: raw core internals reached through deprecated
# passthroughs, and global settings outside the plugin's own namespace.
INTERNAL_CAPABILITY = "core:internal"
NON_GRANTABLE = frozenset({INTERNAL_CAPABILITY, "db:read_global", "db:write_global"})

# Global settings a plugin can never write, in any mode.
PROTECTED_SETTINGS = frozenset({"plugin_permission_mode", "pin_lock_record", "plugin_registries"})

# Every global setting key the host itself owns. None of them can be declared as a
# plugin legacy key. tests/test_plugin_api.py checks that every literal key the core
# reads or writes is listed here.
HOST_SETTINGS = frozenset(
    {
        "auto_check_update", "bg_suspend_enabled", "close_action", "disabled_skills",
        "embedded_drawer_pinned", "embedded_sidebar_open", "max_concurrent", "minimize_to_tray",
        "pinned_profile_ids", "plugin_permission_mode", "plugin_registries", "pin_lock_record",
        "same_network_max_concurrent", "theme", "tray_tip_shown", "update_custom_proxy",
        "update_proxy_id",
    }
)

# Host settings shared with plugins through an explicit permission (read and write).
SHARED_HOST_SETTINGS: dict[str, str] = {"disabled_skills": "skills:write"}

# Profile fields a plugin can never change, even with profiles:write.
PROFILE_IMMUTABLE_FIELDS = frozenset(
    {"id", "fingerprint_seed", "browser_data_path", "created_at", "updated_at", "engine_id"}
)

# Fields a plugin may still change while the profile is running (P-11 #3). Closed whitelist:
# tags / notes are display-only and never take part in a launch, so auto-tagging plugins keep
# working; every other field is refused until the profile is stopped.
PROFILE_RUNNING_WRITABLE_FIELDS = frozenset({"tags", "notes"})

# Risk levels shown in the plugin store / install confirmation (P-11 #1).
RISK_READ = "read"
RISK_WRITE = "write"
RISK_SENSITIVE = "sensitive"
RISK_LEVELS: dict[str, dict[str, Any]] = {
    RISK_READ: {"label": "只读", "order": 2},
    RISK_WRITE: {"label": "写入", "order": 1},
    RISK_SENSITIVE: {"label": "敏感", "order": 0},
}

# Single source of the v1.5 permission table for the UI: plain-language explanation and risk
# level per declarable permission (aliases included). The frontend reads this through
# /api/bootstrap (`plugin_permission_catalog`) and never keeps its own copy.
PERMISSION_CATALOG: dict[str, dict[str, str]] = {
    "profiles:read": {"label": "读取本地身份档案列表、运行状态与额度快照", "risk": RISK_READ},
    "profiles:write": {"label": "修改身份档案信息（名称、邮箱、标签、备注、代理等；种子与数据目录不可改）", "risk": RISK_WRITE},
    "profiles:write_tags": {"label": "只修改身份档案的分组标签", "risk": RISK_WRITE},
    "cookies:read": {"label": "读取声明域名下的待注入 Cookie（登录凭据）", "risk": RISK_SENSITIVE},
    "cookies:write": {"label": "向身份写入声明域名下的 Cookie（如 OAuth 登录）", "risk": RISK_SENSITIVE},
    "relays:read": {"label": "读取代理节点列表与健康状态", "risk": RISK_READ},
    "relays:write": {"label": "增删代理节点、导入代理配置、执行测活与端口扫描", "risk": RISK_SENSITIVE},
    "proxy:read": {"label": "读取代理节点列表与健康状态（relays:read 旧名）", "risk": RISK_READ},
    "proxy:write": {"label": "维护代理节点与导入配置（relays:write 旧名）", "risk": RISK_SENSITIVE},
    "metrics:write": {"label": "上报或记录账号额度与指标数据", "risk": RISK_WRITE},
    "quota:write": {"label": "上报或记录账号额度与指标数据（metrics:write 旧名）", "risk": RISK_WRITE},
    "quota:subscribe": {"label": "接收所有账号的额度更新广播", "risk": RISK_READ},
    "secrets:scoped": {"label": "读写该插件独享的加密凭据空间（与其他插件隔离）", "risk": RISK_SENSITIVE},
    "filesystem:skills_dir": {"label": "读写本地 SKILL.md 技能库目录（磁盘文件）", "risk": RISK_SENSITIVE},
    "skills:write": {"label": "读写本地技能库目录（filesystem:skills_dir 旧名）", "risk": RISK_SENSITIVE},
    "network": {"label": "对外发起 HTTP/HTTPS 网络请求（进程内无法强制限制）", "risk": RISK_SENSITIVE},
}

UNKNOWN_PERMISSION_LABEL = "未知权限"


def describe_permission(name: str) -> dict[str, Any]:
    """Explain one declared permission. Anything outside the table is shown as sensitive."""
    key = str(name or "").strip()
    meta = PERMISSION_CATALOG.get(key)
    if meta is None:
        return {"name": key, "label": UNKNOWN_PERMISSION_LABEL, "risk": RISK_SENSITIVE, "known": False}
    return {"name": key, "label": meta["label"], "risk": meta["risk"], "known": True}


def describe_permissions(names: Iterable[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in names or []:
        key = str(raw or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(describe_permission(key))
    out.sort(key=lambda d: RISK_LEVELS[d["risk"]]["order"])
    return out


def permission_catalog_payload() -> dict[str, Any]:
    return {
        "permissions": {k: dict(v) for k, v in PERMISSION_CATALOG.items()},
        "risk_levels": {k: {"label": v["label"], "order": v["order"]} for k, v in RISK_LEVELS.items()},
        "unknown": {"label": UNKNOWN_PERMISSION_LABEL, "risk": RISK_SENSITIVE},
        "cookie_permissions": ["cookies:read", "cookies:write"],
    }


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
                self.events.append({"at": _now_iso(), "kind": "deprecated", "name": name})
        if first:
            log.warning("Plugin '%s' uses deprecated context attribute '%s'", self.plugin_id, name)

    def note_violation(self, capability: str, detail: str, blocked: bool) -> None:
        with self._lock:
            first = capability not in self.violations
            self.violations[capability] = self.violations.get(capability, 0) + 1
            if first or blocked:
                self.events.append(
                    {"at": _now_iso(), "kind": "violation", "name": capability, "detail": detail, "blocked": blocked}
                )
        if first or blocked:
            log.warning(
                "Plugin '%s' called '%s' without permission (%s)%s",
                self.plugin_id, capability, detail, " - blocked" if blocked else "",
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
        # Only capabilities in the table can be granted; anything else (including the
        # audit-only db:*_global and core:internal markers) is never satisfied by a manifest.
        grants = CAPABILITY_PERMISSIONS.get(capability)
        if not grants or capability in NON_GRANTABLE:
            return False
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
    """Forwards attributes outside the facade to the raw object.

    Every forwarded attribute is noted as deprecated and gated: `_passthrough_caps`
    maps known raw methods to the capability they need; anything unmapped needs
    the non-grantable `core:internal`, so enforce mode refuses it.
    """

    _raw: Any
    _gate: PermissionGate
    _label: str
    _passthrough_caps: dict[str, str] = {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raw = object.__getattribute__(self, "_raw")
        if raw is None:
            raise AttributeError(name)
        gate = object.__getattribute__(self, "_gate")
        label = f"{object.__getattribute__(self, '_label')}.{name}"
        gate.audit.note_deprecated(label)
        gate.check(type(self)._passthrough_caps.get(name, INTERNAL_CAPABILITY), label)
        return getattr(raw, name)


class ProfilesAPI(_DeprecatedPassthrough):
    _passthrough_caps = {
        "calculate_storage": "profiles:read",
        "get_download_dir": "profiles:read",
        "prune_profile_cache": "profiles:write",
    }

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
        if getattr(self._raw, "run_guard", None) is not None:
            # While the profile runs only tags / notes may change; anything else raises
            # ProfileRunningError (checked atomically with the write under the profile lock).
            return dict(
                self._raw.update_profile(
                    profile_id, clean, running_allowed_fields=PROFILE_RUNNING_WRITABLE_FIELDS
                )
            )
        return dict(self._raw.update_profile(profile_id, clean))

    # Cookie access stays on `profiles` for compatibility; it is gated by cookies:* permissions.
    def get_pending_cookies(self, profile_id: str) -> list[dict[str, Any]]:
        self._gate.check("cookies:read", "profiles.get_pending_cookies")
        if not self._cookie_domains:
            return []  # fail closed: no declared cookie_domains, no cookies
        cookies = list(self._raw.get_pending_cookies(profile_id) or [])
        return [c for c in cookies if _domain_allowed(c.get("domain", ""), self._cookie_domains)]

    def save_pending_cookies(self, profile_id: str, cookies: list[dict[str, Any]]) -> int:
        self._gate.check("cookies:write", "profiles.save_pending_cookies")
        if not self._cookie_domains:
            return 0  # fail closed
        items = [c for c in list(cookies or []) if _domain_allowed(c.get("domain", ""), self._cookie_domains)]
        if not items:
            return 0
        return int(self._raw.save_pending_cookies(profile_id, items))

    def has_pending_cookies(self, profile_id: str) -> bool:
        return bool(self.get_pending_cookies(profile_id))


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
        gate.check(INTERNAL_CAPABILITY, f"relays.{name}")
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
    """Plugin-private settings under `plugin:<id>:<key>`, read-only core keys, permission-shared host keys,
    and read-only migration access to legacy global keys the manifest declares."""

    def __init__(
        self, db: Any, plugin_id: str, gate: PermissionGate, legacy_keys: Iterable[str] = ()
    ) -> None:
        self._db = db
        self._prefix = f"plugin:{plugin_id}:"
        self._gate = gate
        self._legacy_keys = filter_legacy_setting_keys(legacy_keys)

    def _key(self, key: str) -> str:
        k = str(key or "").strip()
        if not k or ":" in k:
            raise ValueError(f"Invalid plugin setting key: {key!r}")
        return self._prefix + k

    def read_legacy(self, legacy_key: str, default: Any = None) -> Any:
        """Read-only migration access to a pre-namespace global key declared in the manifest."""
        if legacy_key not in self._legacy_keys:
            self._gate.check("db:read_global", f"legacy setting {legacy_key}")
            return default
        self._gate.audit.note_deprecated(f"legacy:{legacy_key}")
        return self._db.get_setting(legacy_key, default)

    def get(self, key: str, default: Any = None, *, legacy_key: str | None = None) -> Any:
        sentinel = object()
        val = self._db.get_setting(self._key(key), sentinel)
        if val is sentinel and legacy_key:
            val = self.read_legacy(legacy_key, sentinel)
        return default if val is sentinel else val

    def set(self, key: str, value: Any) -> None:
        self._db.set_setting(self._key(key), value)

    def get_core(self, key: str, default: Any = None) -> Any:
        if key not in CORE_READABLE_SETTINGS:
            raise PluginPermissionError(f"Core setting '{key}' is not readable by plugins")
        return self._db.get_setting(key, default)

    def get_host(self, key: str, default: Any = None) -> Any:
        """Host setting shared through a permission, e.g. `disabled_skills` with filesystem:skills_dir."""
        cap = SHARED_HOST_SETTINGS.get(key)
        if cap is None:
            raise PluginPermissionError(f"Host setting '{key}' is not shared with plugins")
        self._gate.check(cap, f"settings.get_host({key})")
        return self._db.get_setting(key, default)

    def set_host(self, key: str, value: Any) -> None:
        cap = SHARED_HOST_SETTINGS.get(key)
        if cap is None:
            raise PluginPermissionError(f"Host setting '{key}' is not shared with plugins")
        self._gate.check(cap, f"settings.set_host({key})")
        self._db.set_setting(key, value)


def filter_legacy_setting_keys(keys: Iterable[str]) -> frozenset[str]:
    """Legacy keys a manifest may declare: plain names the host does not own."""
    return frozenset(
        k
        for k in (str(x).strip() for x in keys)
        if k and ":" not in k and k not in HOST_SETTINGS and k not in PROTECTED_SETTINGS
    )


class DatabaseShim(_DeprecatedPassthrough):
    """Deprecated `context.db`: keeps the calls official plugins made, routed through the gate."""

    def __init__(self, raw: Any, gate: PermissionGate, settings: SettingsAPI, quotas: QuotasAPI) -> None:
        self._raw = raw
        self._gate = gate
        self._label = "db"
        self._settings = settings
        self._quotas = quotas
        self._own_prefix = f"plugin:{gate.plugin_id}:"

    def get_setting(self, key: str, default: Any = None) -> Any:
        self._gate.audit.note_deprecated("db.get_setting")
        key = str(key)
        if key in CORE_READABLE_SETTINGS or key.startswith(self._own_prefix):
            return self._raw.get_setting(key, default)
        if key in SHARED_HOST_SETTINGS:
            return self._settings.get_host(key, default)
        if key in self._settings._legacy_keys:
            return self._settings.read_legacy(key, default)
        self._gate.check("db:read_global", f"db.get_setting({key})")
        return self._raw.get_setting(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._gate.audit.note_deprecated("db.set_setting")
        key = str(key)
        if key.startswith(self._own_prefix):
            self._raw.set_setting(key, value)
            return
        if key in PROTECTED_SETTINGS or key.startswith("plugin:"):
            # Never writable by plugins, whatever the mode
            self._gate.audit.note_violation("db:write_global", f"db.set_setting({key})", True)
            raise PluginPermissionError(f"Plugin '{self._gate.plugin_id}' cannot write setting '{key}'")
        if key in SHARED_HOST_SETTINGS:
            self._settings.set_host(key, value)
            return
        # Legacy keys are read-only; any other global write is an audit-only, non-grantable capability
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


class PluginPathsView:
    """Narrow view of PrismPaths for plugins.

    Exposes the plugin-relevant directories; any other attribute (db_path,
    secrets_path, profiles_dir, ...) is an internal capability.
    """

    _CAPS = {
        "user_skills_dir": "skills:write",
        "relay_local_config": "relays:write",
        "data_plugins_dir": None,  # deprecated: use context.workspace_dir
    }

    def __init__(self, raw: Any, gate: PermissionGate) -> None:
        self._raw = raw
        self._gate = gate

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raw = object.__getattribute__(self, "_raw")
        gate = object.__getattribute__(self, "_gate")
        caps = type(self)._CAPS
        if name in caps:
            cap = caps[name]
            if cap is None:
                gate.audit.note_deprecated(f"paths.{name}")
            else:
                gate.check(cap, f"paths.{name}")
            return getattr(raw, name)
        gate.check(INTERNAL_CAPABILITY, f"paths.{name}")
        return getattr(raw, name)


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
