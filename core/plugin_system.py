"""App-Scoped Plugin Architecture, Presentation Slots & App Provider Registry for PrismDock.

Core stays completely generic and never hardcodes platform names, URLs, or
metric parsers. Every application type or extension is registered via
`plugins/<plugin_dir>/manifest.json` + `plugin.py` (bundled or installed into `data/plugins/`).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from abc import ABC
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.database import PrismDatabase
from core.paths import PrismPaths
from core.plugin_api import (
    DEFAULT_PERMISSION_MODE,
    PERMISSION_MODE_SETTING,
    CookiesAPI,
    DatabaseShim,
    PermissionGate,
    PluginAudit,
    ProfilesAPI,
    QuotasAPI,
    RelaysAPI,
    SecretsGate,
    PluginPathsView,
    SettingsAPI,
    filter_legacy_setting_keys,
    gated_callable,
    plugin_workspace_dir,
)
from core.secrets_store import ScopedSecretsProxy, SecretsVault

# Embedded topbar status pill: how many meters its text may join (spec section 5.7)
TOPBAR_PILL_MAX_METERS = 2

# Plugin image icons (spec: plugin UI contract): small in-package files replacing the emoji
PLUGIN_ICON_EXTS = frozenset({".svg", ".png", ".webp"})
PLUGIN_ICON_MAX_BYTES = 64 * 1024


def resolve_plugin_icon_path(plugin_dir: Path | None, rel_path: str) -> Path | None:
    """Return the icon file if `rel_path` is a valid in-package svg/png/webp under the size cap."""
    rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or plugin_dir is None:
        return None
    root = Path(plugin_dir).resolve()
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if candidate.suffix.lower() not in PLUGIN_ICON_EXTS or not candidate.is_file():
        return None
    try:
        if candidate.stat().st_size > PLUGIN_ICON_MAX_BYTES:
            return None
    except OSError:
        return None
    return candidate


def plugin_icon_url(manifest: "PluginManifest", rel_path: str) -> str:
    """Local URL of a valid icon image, or "" so the UI falls back to the emoji."""
    if not resolve_plugin_icon_path(manifest.plugin_dir, rel_path):
        return ""
    rel = str(rel_path).strip().replace("\\", "/").lstrip("/")
    return f"/plugin-ui/{manifest.id}/{rel}?v={manifest.version}"


def _tone_for_used_pct(used_pct: float | int | None) -> str:
    if used_pct is None:
        return "muted"
    val = float(used_pct)
    if val >= 85:
        return "danger"
    if val >= 60:
        return "warn"
    return "ok"


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    target_app: str  # "global" | custom app id
    kind: str = "extension"  # "app" (registers an app type) | "extension"
    category: str = ""  # "platform" | "monitoring" | "network" | "tools"
    description: str = ""
    entry: str = "plugin.py"
    badge: str = ""
    color: str = "#5b8cff"
    home_url: str = ""
    cookie_domains: tuple[str, ...] = ()
    quota_url_patterns: tuple[str, ...] = ()
    custom_fields: tuple[dict[str, Any], ...] = ()
    hooks: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    legacy_setting_keys: tuple[str, ...] = ()
    min_prismdock_version: str = ""
    preserve_on_upgrade: tuple[str, ...] = ("settings.json", "workspace/")
    homepage: str = ""
    update_url: str = ""
    supports_metrics: bool = False
    metrics_placeholder: str = ""
    sort_metrics: tuple[dict[str, Any], ...] = ()
    ui_entry: str = ""
    ui_label: str = ""
    ui_icon: str = "🧩"
    icon_image: str = ""  # in-package svg/png/webp; replaces ui_icon / drawer_icon when valid
    drawer_entry: str = ""
    drawer_mode: str = ""  # "tab" | "box" | "" (auto: tab if drawer_entry else box)
    drawer_label: str = ""
    drawer_icon: str = ""
    drawer_icon_image: str = ""
    drawer_height: int = 0
    drawer_scopes: tuple[str, ...] = ("overview", "profile")
    overview_drawer: dict[str, Any] = field(default_factory=dict)
    profile_drawer: dict[str, Any] = field(default_factory=dict)
    default_enabled: bool = False
    is_example: bool = False
    is_private: bool = False
    source: str = "builtin"  # "builtin" | "user"
    plugin_dir: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "target_app": self.target_app,
            "kind": self.kind,
            "category": self.category or ("platform" if self.kind == "app" else "tools"),
            "description": self.description,
            "entry": self.entry,
            "badge": self.badge or self.target_app.upper(),
            "color": self.color,
            "home_url": self.home_url,
            "cookie_domains": list(self.cookie_domains),
            "quota_url_patterns": list(self.quota_url_patterns),
            "custom_fields": list(self.custom_fields),
            "hooks": list(self.hooks),
            "capabilities": list(self.capabilities),
            "permissions": list(self.permissions),
            "legacy_setting_keys": sorted(filter_legacy_setting_keys(self.legacy_setting_keys)),
            "min_prismdock_version": self.min_prismdock_version,
            "preserve_on_upgrade": list(self.preserve_on_upgrade),
            "homepage": self.homepage,
            "update_url": self.update_url,
            "supports_metrics": self.supports_metrics,
            "metrics_placeholder": self.metrics_placeholder,
            "sort_metrics": list(self.sort_metrics),
            "ui_entry": self.ui_entry,
            "ui_label": self.ui_label or self.name,
            "ui_icon": self.ui_icon or "🧩",
            "icon_url": plugin_icon_url(self, self.icon_image),
            "drawer_entry": self.drawer_entry,
            "drawer_mode": self.drawer_mode or ("tab" if self.drawer_entry else "box"),
            "drawer_label": self.drawer_label or self.ui_label or self.name,
            "drawer_icon": self.drawer_icon or self.ui_icon or "🧩",
            "drawer_icon_url": plugin_icon_url(self, self.drawer_icon_image) or plugin_icon_url(self, self.icon_image),
            "drawer_height": self.drawer_height,
            "drawer_scopes": list(self.drawer_scopes),
            "overview_drawer": dict(self.overview_drawer),
            "profile_drawer": dict(self.profile_drawer),
            "default_enabled": self.default_enabled,
            "is_example": self.is_example,
            "is_private": self.is_private,
            "source": self.source,
            "can_uninstall": self.source == "user",
        }


@dataclass
class PluginContext:
    """Capability facade injected into loaded plugins.

    Since v1.5 each plugin gets permission-scoped facades (see core/plugin_api.py):
    `profiles`, `cookies`, `relays`, `quotas`, `settings`, `secrets`, `record_quota`,
    `get_enriched_profiles`, `open_profile`. `db` is a deprecated shim and attribute
    access outside the facades is logged as deprecated.
    """

    paths: PrismPaths
    db: Any
    secrets: Any = None
    profiles: Any = None
    relays: Any = None
    record_quota: Any = None
    get_enriched_profiles: Any = None
    open_profile: Any = None
    cookies: Any = None
    quotas: Any = None
    settings: Any = None
    permissions: tuple[str, ...] = ()
    workspace_dir: Path | None = None


class BasePlugin(ABC):
    """Base contract every PrismDock app/extension plugin implements."""

    def __init__(self, manifest: PluginManifest) -> None:
        self.manifest = manifest
        self.context: PluginContext | None = None

    def on_load(self, context: PluginContext) -> None:
        self.context = context

    def on_unload(self) -> None:
        self.context = None

    def on_profile_switch(self, profile: dict[str, Any]) -> None:
        """Called when the active profile changes in the workspace."""

    def on_quota_recorded(self, snapshot: dict[str, Any]) -> None:
        """Called whenever a fresh quota snapshot is persisted by any plugin."""

    def get_response_url_patterns(self) -> list[str]:
        """Whitelist of URL substrings this plugin passively parses."""
        return list(self.manifest.quota_url_patterns)

    def parse_response(
        self,
        profile_id: str,
        url: str,
        status: int,
        body_text: str,
    ) -> dict[str, Any] | None:
        """Optionally parse a whitelisted response into a structured metric snapshot."""
        return None

    def get_profile_widget(self, profile: dict[str, Any]) -> dict[str, Any] | None:
        """Return declarative UI primitives for a single profile (pure in-memory, zero network I/O).

        Default adapter automatically surfaces structured `meters` from passive snapshots
        for app plugins that declare `supports_metrics` or `quota_url_patterns`.
        """
        m = self.manifest
        if m.kind != "app" or not (m.supports_metrics or m.quota_url_patterns):
            return None
        if (profile.get("app_id") or "").strip().lower() != m.target_app:
            return None

        snap = (profile.get("quotas") or {}).get(m.target_app)
        extra = (snap or {}).get("extra") or {}
        meters = extra.get("meters") if isinstance(extra.get("meters"), list) else []
        if not snap or not meters:
            return {
                "placeholder": m.metrics_placeholder or f"⚡ 打开 {m.name} 后自动同步实时指标",
                "topbar_status": {
                    "visible": True,
                    "tone": "muted",
                    "pill_text": "等待同步",
                    "primary_pct": None,
                    "meters": [],
                    "empty_text": f"打开并登录 {m.name} 后将自动被动同步实时数据（零轮询）",
                },
                "detail_sections": [
                    {
                        "title": f"{m.name} 实时状态（被动同步）",
                        "badge": "等待首次同步",
                        "type": "notice",
                        "body": f"在内置单窗中打开并登录 {m.name} 后，插件将自动被动解析返回数据并同步到此处及总览卡片。",
                    }
                ],
            }

        timed = [x for x in meters if not x.get("never_expires")]
        source_for_score = timed or meters
        rem_vals = [
            float(x["remaining_pct"])
            if x.get("remaining_pct") is not None
            else max(0.0, 100.0 - float(x.get("used_pct") or 0.0))
            for x in source_for_score
        ]
        max_used = max(float(x.get("used_pct") or 0.0) for x in source_for_score)
        primary_used = float(meters[0].get("used_pct") or 0.0)
        plan_name = str(snap.get("plan_name") or m.name)
        sort_values: dict[str, float] = {}
        if rem_vals and m.sort_metrics:
            first_sort_id = str(m.sort_metrics[0].get("id") or "").strip()
            if first_sort_id:
                sort_values[first_sort_id] = round(min(rem_vals), 2)

        return {
            "meters": meters,
            "sort_values": sort_values,
            "topbar_status": {
                "visible": True,
                "tone": _tone_for_used_pct(max_used),
                # Topbar pill shows at most the first two meters; the hover popover lists all of them
                "pill_text": " · ".join(
                    str(x.get("short_value") or x.get("value_text") or "") for x in meters[:TOPBAR_PILL_MAX_METERS]
                ),
                "primary_pct": primary_used,
                "plan_name": plan_name,
                "captured_at": snap.get("captured_at") or "",
                "meters": meters,
            },
            "detail_sections": [
                {
                    "title": f"{m.name} 实时状态（{plan_name}）",
                    "captured_at": snap.get("captured_at") or "",
                    "type": "meters",
                    "meters": meters,
                }
            ],
        }

    def get_profile_widgets(self, profiles: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Batch presentation hook for Overview/Bootstrap (override for O(1) cache lookups)."""
        out: dict[str, dict[str, Any]] = {}
        for prof in profiles:
            pid = str(prof.get("id") or "")
            if not pid:
                continue
            widget = self.get_profile_widget(prof)
            if isinstance(widget, dict) and widget:
                out[pid] = widget
        return out

    def get_proxy_nodes(self) -> list[dict[str, Any]] | None:
        """Optional hook for `proxy_provider` plugins to supply proxy pool nodes."""
        return None

    def probe_proxy_node(self, relay_id: str, timeout: float = 8.0) -> dict[str, Any] | None:
        """Optional hook for `proxy_provider` plugins to probe a single proxy pool node."""
        return None

    def get_panel_state(self, profile: dict[str, Any] | None) -> dict[str, Any]:
        """Return declarative UI state rendered inside PrismDock's right plugin drawer."""
        return {
            "plugin_id": self.manifest.id,
            "title": self.manifest.name,
            "target_app": self.manifest.target_app,
            "cards": [],
        }

    def handle_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError(f"Plugin '{self.manifest.id}' does not handle action '{action_id}'")


@dataclass
class LoadedPluginRecord:
    manifest: PluginManifest
    enabled: bool
    instance: BasePlugin | None = None
    load_error: str | None = None
    config: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        inst_meta = self.config.get("_install") if isinstance(self.config, dict) else None
        sig_ok = bool(inst_meta.get("signature_verified", False)) if isinstance(inst_meta, dict) else False
        return {
            **self.manifest.to_dict(),
            "enabled": self.enabled,
            "loaded": self.instance is not None,
            "load_error": self.load_error,
            "config": self.config,
            "signature_verified": sig_ok,
        }


class PluginRegistry:
    """Discovers, validates, isolates, and dispatches app providers and extensions."""

    def __init__(
        self,
        paths: PrismPaths,
        db: PrismDatabase,
        *,
        secrets: Any = None,
        profiles: Any = None,
        relays: Any = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self._records: dict[str, LoadedPluginRecord] = {}
        self._audits: dict[str, PluginAudit] = {}
        self._gates: dict[str, PermissionGate] = {}
        self._context = PluginContext(
            paths=paths,
            db=db,
            secrets=secrets,
            profiles=profiles,
            relays=relays,
            record_quota=self._record_quota_and_notify,
        )

    def _record_quota_and_notify(self, snapshot: dict[str, Any]) -> None:
        """Persist a quota/metric snapshot and broadcast `on_quota_recorded` to all active plugins."""
        if not isinstance(snapshot, dict) or not snapshot.get("profile_id") or not snapshot.get("app_id"):
            return
        self.db.record_quota_snapshot(snapshot)
        self._notify_quota_recorded(snapshot)

    def bind_runtime_callbacks(
        self,
        *,
        get_enriched_profiles: Any = None,
        open_profile: Any = None,
    ) -> None:
        if get_enriched_profiles is not None:
            self._context.get_enriched_profiles = get_enriched_profiles
        if open_profile is not None:
            self._context.open_profile = open_profile
        for rec in self._records.values():
            ctx = rec.instance.context if rec.instance is not None else None
            if ctx is None:
                continue
            gate = self._gates.get(rec.manifest.id)
            if get_enriched_profiles is not None:
                ctx.get_enriched_profiles = (
                    gated_callable(get_enriched_profiles, gate, "profiles:read", "get_enriched_profiles")
                    if gate is not None
                    else get_enriched_profiles
                )
            if open_profile is not None:
                ctx.open_profile = (
                    gated_callable(open_profile, gate, "profiles:read", "open_profile")
                    if gate is not None
                    else open_profile
                )

    def permission_mode(self) -> str:
        try:
            val = str(self.db.get_setting(PERMISSION_MODE_SETTING, DEFAULT_PERMISSION_MODE) or "")
        except Exception:  # noqa: BLE001
            val = ""
        return val if val in ("warn", "enforce") else DEFAULT_PERMISSION_MODE

    def get_audit(self, plugin_id: str) -> dict[str, Any]:
        audit = self._audits.get(plugin_id)
        return audit.to_dict() if audit else {"deprecated": {}, "violations": {}, "events": []}

    def _build_plugin_context(self, manifest: PluginManifest) -> PluginContext:
        audit = self._audits.setdefault(manifest.id, PluginAudit(manifest.id))
        gate = PermissionGate(manifest.id, manifest.permissions, audit, self.permission_mode)
        self._gates[manifest.id] = gate
        base = self._context
        scoped_secrets = (
            ScopedSecretsProxy(base.secrets, manifest.id) if isinstance(base.secrets, SecretsVault) else base.secrets
        )
        profiles_api = ProfilesAPI(base.profiles, gate, manifest.cookie_domains) if base.profiles is not None else None
        quotas_api = QuotasAPI(base.db, gate, base.record_quota)
        settings_api = SettingsAPI(base.db, manifest.id, gate, manifest.legacy_setting_keys)
        return PluginContext(
            paths=PluginPathsView(base.paths, gate),
            db=DatabaseShim(base.db, gate, settings_api, quotas_api),
            secrets=SecretsGate(scoped_secrets, gate) if scoped_secrets is not None else None,
            profiles=profiles_api,
            relays=RelaysAPI(base.relays, gate) if base.relays is not None else None,
            record_quota=quotas_api.record if base.record_quota is not None else None,
            get_enriched_profiles=gated_callable(
                base.get_enriched_profiles, gate, "profiles:read", "get_enriched_profiles"
            ),
            open_profile=gated_callable(base.open_profile, gate, "profiles:read", "open_profile"),
            cookies=CookiesAPI(profiles_api) if profiles_api is not None else None,
            quotas=quotas_api,
            settings=settings_api,
            permissions=tuple(manifest.permissions),
            workspace_dir=plugin_workspace_dir(base.paths.data_plugins_dir, manifest.id),
        )

    def shutdown(self) -> None:
        """Cleanly unload all active plugins (stops background worker threads)."""
        for rec in list(self._records.values()):
            self._deactivate_record(rec)

    def discover_and_load(self) -> list[dict[str, Any]]:
        self.shutdown()
        self._records.clear()
        search_roots: list[tuple[Path, bool, str]] = []
        seen: set[Path] = set()
        for root, is_priv, source in (
            (self.paths.plugins_dir, False, "builtin"),
            (self.paths.user_plugins_dir, False, "user"),
            (self.paths.data_plugins_dir, True, "user"),
        ):
            resolved = root.resolve()
            if resolved in seen or not resolved.exists():
                continue
            seen.add(resolved)
            search_roots.append((resolved, is_priv, source))
        if not search_roots:
            return []

        saved_states = self.db.list_plugin_states()
        discovered: dict[str, PluginManifest] = {}

        for root, is_private_root, source_tag in search_roots:
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                manifest_file = child / "manifest.json"
                if not manifest_file.exists():
                    continue
                try:
                    raw = json.loads(manifest_file.read_text(encoding="utf-8"))
                    raw_patterns = raw.get("quota_url_patterns")
                    if raw_patterns is None:
                        raw_patterns = raw.get("response_url_patterns", [])
                    raw_preserve = raw.get("preserve_on_upgrade")
                    preserve_tuple = (
                        tuple(str(x) for x in raw_preserve if str(x).strip())
                        if isinstance(raw_preserve, list)
                        else ("settings.json", "workspace/")
                    )
                    raw_sort_metrics = raw.get("sort_metrics")
                    sort_metrics_tuple = (
                        tuple(x for x in raw_sort_metrics if isinstance(x, dict) and x.get("id"))
                        if isinstance(raw_sort_metrics, list)
                        else ()
                    )
                    raw_scopes = raw.get("drawer_scopes")
                    if isinstance(raw_scopes, str):
                        raw_scopes = [raw_scopes]
                    if isinstance(raw_scopes, (list, tuple)):
                        norm_scopes = tuple(
                            s for s in (str(x).strip().lower() for x in raw_scopes)
                            if s in ("overview", "profile")
                        )
                    else:
                        norm_scopes = ("overview", "profile")
                    if not norm_scopes:
                        norm_scopes = ("overview", "profile")
                    ov_drawer = dict(raw.get("overview_drawer")) if isinstance(raw.get("overview_drawer"), dict) else {}
                    pf_drawer = dict(raw.get("profile_drawer")) if isinstance(raw.get("profile_drawer"), dict) else {}

                    manifest = PluginManifest(
                        id=str(raw["id"]),
                        name=str(raw["name"]),
                        version=str(raw.get("version", "0.1.0")),
                        target_app=str(raw.get("target_app", "global")).lower(),
                        kind=str(raw.get("kind", "extension")),
                        category=str(raw.get("category", "")).strip().lower(),
                        description=str(raw.get("description", "")),
                        entry=str(raw.get("entry", "plugin.py")),
                        badge=str(raw.get("badge", "")),
                        color=str(raw.get("color", "#5b8cff")),
                        home_url=str(raw.get("home_url", "")),
                        cookie_domains=tuple(raw.get("cookie_domains", [])),
                        quota_url_patterns=tuple(raw_patterns or []),
                        custom_fields=tuple(raw.get("custom_fields", [])),
                        hooks=tuple(raw.get("hooks", [])),
                        capabilities=tuple(str(x).strip().lower() for x in raw.get("capabilities", []) if str(x).strip()),
                        permissions=tuple(str(x) for x in raw.get("permissions", []) if str(x).strip()),
                        legacy_setting_keys=tuple(
                            str(x) for x in raw.get("legacy_setting_keys", []) if str(x).strip()
                        ),
                        min_prismdock_version=str(raw.get("min_prismdock_version", "")).strip(),
                        preserve_on_upgrade=preserve_tuple,
                        homepage=str(raw.get("homepage", "")).strip(),
                        update_url=str(raw.get("update_url", "")).strip(),
                        supports_metrics=bool(raw.get("supports_metrics", bool(raw_patterns))),
                        metrics_placeholder=str(raw.get("metrics_placeholder", "")).strip(),
                        sort_metrics=sort_metrics_tuple,
                        ui_entry=str(raw.get("ui_entry", "")).strip(),
                        ui_label=str(raw.get("ui_label", "")).strip(),
                        ui_icon=str(raw.get("ui_icon", "🧩")).strip() or "🧩",
                        icon_image=str(raw.get("icon_image", "")).strip(),
                        drawer_entry=str(raw.get("drawer_entry", "")).strip(),
                        drawer_mode=str(raw.get("drawer_mode", "")).strip().lower(),
                        drawer_label=str(raw.get("drawer_label", "")).strip(),
                        drawer_icon=str(raw.get("drawer_icon", "")).strip(),
                        drawer_icon_image=str(raw.get("drawer_icon_image", "")).strip(),
                        drawer_height=int(raw.get("drawer_height", 0) or 0),
                        drawer_scopes=norm_scopes,
                        overview_drawer=ov_drawer,
                        profile_drawer=pf_drawer,
                        default_enabled=bool(raw.get("default_enabled", False)),
                        is_example=bool(raw.get("is_example", child.name.startswith("_"))),
                        is_private=bool(raw.get("is_private", is_private_root)),
                        source=source_tag,
                        plugin_dir=child,
                    )
                except Exception:
                    continue
                # Later roots (e.g. data/plugins/) cleanly override earlier roots by id
                discovered[manifest.id] = manifest

        for manifest in discovered.values():
            saved = saved_states.get(manifest.id)
            enabled = saved["enabled"] if saved is not None else manifest.default_enabled
            config = saved["config"] if saved is not None else {}

            record = LoadedPluginRecord(manifest=manifest, enabled=enabled, config=config)
            if enabled:
                self._activate_record(record)
            self._records[manifest.id] = record

        return self.list_plugins()

    def get_plugin_ui_asset(self, plugin_id: str, rel_path: str = "") -> Path | None:
        """Resolve a safe static UI asset inside an active plugin's directory."""
        rec = self._records.get(plugin_id)
        if not rec or rec.manifest.plugin_dir is None:
            return None
        if not rec.enabled:
            # Disabled plugins still show their declared icon in the plugin center
            m = rec.manifest
            declared = {m.icon_image, m.drawer_icon_image}
            declared |= {str(m.overview_drawer.get("icon_image") or ""), str(m.profile_drawer.get("icon_image") or "")}
            clean = str(rel_path or "").strip().lstrip("/")
            if clean and clean in {d.strip().lstrip("/") for d in declared if d}:
                return resolve_plugin_icon_path(m.plugin_dir, clean)
            return None
        default_entry = (
            rec.manifest.ui_entry
            or rec.manifest.drawer_entry
            or str(rec.manifest.overview_drawer.get("entry") or "").strip()
            or str(rec.manifest.profile_drawer.get("entry") or "").strip()
        )
        if not (default_entry or rel_path):
            return None
        plugin_root = rec.manifest.plugin_dir.resolve()
        target_rel = (rel_path or default_entry).lstrip("/")
        if not target_rel:
            return None
        candidate = (plugin_root / target_rel).resolve()
        try:
            candidate.relative_to(plugin_root)
        except ValueError:
            return None
        if not candidate.exists() or not candidate.is_file():
            return None
        return candidate

    def _activate_record(self, record: LoadedPluginRecord) -> None:
        if record.instance is not None:
            return
        assert record.manifest.plugin_dir is not None
        entry_path = record.manifest.plugin_dir / record.manifest.entry
        if not entry_path.exists():
            record.load_error = f"Entry module missing: {entry_path.name}"
            return
        try:
            safe_id = record.manifest.id.replace("-", "_").replace(".", "_")
            pkg_name = f"prismdock_plugin_{safe_id}"
            pkg_mod = types.ModuleType(pkg_name)
            pkg_mod.__path__ = [str(record.manifest.plugin_dir)]
            sys.modules[pkg_name] = pkg_mod
            mod_name = f"{pkg_name}._entry"
            spec = importlib.util.spec_from_file_location(mod_name, str(entry_path))
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Failed to load spec from {entry_path}")
            module = importlib.util.module_from_spec(spec)
            module.__package__ = pkg_name
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
            factory = getattr(module, "create_plugin", None)
            if not callable(factory):
                raise RuntimeError("Plugin entry must export callable create_plugin(manifest)")
            instance = factory(record.manifest)
            if not isinstance(instance, BasePlugin):
                raise TypeError("create_plugin() must return a BasePlugin instance")
            plugin_ctx = self._build_plugin_context(record.manifest)
            instance.on_load(plugin_ctx)
            record.instance = instance
            record.load_error = None
        except Exception as exc:  # noqa: BLE001
            record.instance = None
            record.load_error = str(exc)

    def _deactivate_record(self, record: LoadedPluginRecord) -> None:
        if record.instance is not None:
            try:
                record.instance.on_unload()
            except Exception:
                pass
            record.instance = None

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        if plugin_id not in self._records:
            raise KeyError(f"Plugin not found: {plugin_id}")
        record = self._records[plugin_id]
        record.enabled = enabled
        if enabled:
            self._activate_record(record)
        else:
            self._deactivate_record(record)
        self.db.set_plugin_state(plugin_id, enabled, record.config)
        return record.to_dict()

    def list_plugins(self, target_app: str | None = None) -> list[dict[str, Any]]:
        out = []
        for rec in self._records.values():
            if target_app and target_app != "ALL" and rec.manifest.target_app != target_app:
                continue
            item = rec.to_dict()
            audit = self.get_audit(rec.manifest.id)
            item["api_audit"] = {
                "deprecated": sorted(audit["deprecated"]),
                "violations": sorted(audit["violations"]),
            }
            out.append(item)
        return out

    def list_app_providers(self, *, enabled_only: bool = True) -> list[dict[str, Any]]:
        """Return registered app types (kind == 'app') that profiles can bind to."""
        apps: list[dict[str, Any]] = []
        for rec in self._records.values():
            if rec.manifest.kind != "app":
                continue
            if enabled_only and not rec.enabled:
                continue
            apps.append(rec.to_dict())
        return apps

    def get_app_provider(self, app_id: str) -> LoadedPluginRecord | None:
        key = (app_id or "").strip().lower()
        if not key:
            return None
        for rec in self._records.values():
            if rec.manifest.kind == "app" and rec.manifest.target_app == key:
                return rec
        return None

    def get_record(self, plugin_id: str) -> LoadedPluginRecord | None:
        return self._records.get(plugin_id)

    def has_capability(self, capability: str) -> bool:
        cap = str(capability or "").strip().lower()
        if not cap:
            return False
        for rec in self._records.values():
            if rec.enabled and rec.instance is not None and cap in rec.manifest.capabilities:
                return True
        return False

    def get_proxy_pool_nodes(self) -> list[dict[str, Any]]:
        """Collect proxy pool nodes from active `proxy_provider` plugins (empty if none installed)."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for rec in self._records.values():
            if not rec.enabled or rec.instance is None:
                continue
            if "proxy_provider" not in rec.manifest.capabilities:
                continue
            try:
                nodes = rec.instance.get_proxy_nodes()
            except Exception:
                continue
            if not isinstance(nodes, list):
                continue
            for n in nodes:
                if isinstance(n, dict) and n.get("id") and n["id"] not in seen:
                    seen.add(str(n["id"]))
                    out.append(n)
        return out

    def get_proxy_pool_node(self, relay_id: str) -> dict[str, Any] | None:
        rid = str(relay_id or "").strip()
        if not rid:
            return None
        for n in self.get_proxy_pool_nodes():
            if n.get("id") == rid:
                return n
        return None

    def probe_proxy_pool_node(self, relay_id: str, timeout: float = 8.0) -> dict[str, Any] | None:
        rid = str(relay_id or "").strip()
        if not rid:
            return None
        for rec in self._records.values():
            if not rec.enabled or rec.instance is None:
                continue
            if "proxy_provider" not in rec.manifest.capabilities:
                continue
            try:
                res = rec.instance.probe_proxy_node(rid, timeout=timeout)
                if isinstance(res, dict):
                    return res
            except Exception:
                continue
        return None

    def list_sort_metrics(self) -> list[dict[str, Any]]:
        """Aggregate distinct overview sort dimensions declared by currently enabled plugins."""
        by_id: dict[str, dict[str, Any]] = {}
        for rec in self._records.values():
            if not rec.enabled or rec.instance is None:
                continue
            for sm in rec.manifest.sort_metrics:
                mid = str(sm.get("id") or "").strip()
                if not mid:
                    continue
                if mid not in by_id:
                    by_id[mid] = {
                        "id": mid,
                        "label": str(sm.get("label") or mid),
                        "direction": str(sm.get("direction") or "desc").lower(),
                        "plugin_ids": [rec.manifest.id],
                    }
                else:
                    by_id[mid]["plugin_ids"].append(rec.manifest.id)
        return list(by_id.values())

    def collect_profile_presentations(
        self,
        profiles: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Collect & safely merge declarative presentation primitives across active plugins.

        Visual discipline rules:
        - Overview card middle slot (`card_slot`) & topbar pill (`topbar_status`) are owned
          by the profile's bound app provider plugin (consistent uniform card heights).
        - Global extension plugins may contribute up to 2 compact `card_badges` per profile
          and additional `detail_sections` / `sort_values`.
        """
        result: dict[str, dict[str, Any]] = {}
        app_by_pid: dict[str, str] = {}
        for p in profiles:
            pid = str(p.get("id") or "")
            if not pid:
                continue
            app_by_pid[pid] = (p.get("app_id") or "").strip().lower()
            result[pid] = {
                "card_slot": None,
                "card_badges": [],
                "sort_values": {},
                "detail_sections": [],
                "topbar_status": None,
            }
        if not result:
            return result

        # Process bound app providers first, then global/other extensions
        ordered_records = sorted(
            (r for r in self._records.values() if r.enabled and r.instance is not None),
            key=lambda r: (0 if r.manifest.kind == "app" else 1, r.manifest.id),
        )

        for rec in ordered_records:
            assert rec.instance is not None
            m = rec.manifest
            try:
                batch = rec.instance.get_profile_widgets(profiles)
            except Exception:
                continue
            if not isinstance(batch, dict):
                continue

            for pid, widget in batch.items():
                if pid not in result or not isinstance(widget, dict) or not widget:
                    continue
                p_app = app_by_pid.get(pid, "")
                if m.target_app != "global" and m.target_app != p_app:
                    continue

                pres = result[pid]
                is_owner_app = m.kind == "app" and bool(p_app) and m.target_app == p_app

                # 1. Middle card slot (owned by bound app plugin)
                if is_owner_app and pres["card_slot"] is None:
                    raw_meters = widget.get("meters") if isinstance(widget.get("meters"), list) else []
                    raw_kv = widget.get("kv_rows") if isinstance(widget.get("kv_rows"), list) else []
                    placeholder = str(widget.get("placeholder") or "").strip()
                    if raw_meters or raw_kv or placeholder:
                        pres["card_slot"] = {
                            "plugin_id": m.id,
                            "meters": raw_meters[:3],
                            "kv_rows": raw_kv[:3],
                            "placeholder": placeholder,
                        }

                # 2. Compact card badges (max 2 total per profile)
                raw_badges = widget.get("badges") if isinstance(widget.get("badges"), list) else []
                for b in raw_badges:
                    if len(pres["card_badges"]) >= 2:
                        break
                    if not isinstance(b, dict) or not str(b.get("text") or "").strip():
                        continue
                    pres["card_badges"].append(
                        {
                            "plugin_id": m.id,
                            "text": str(b["text"]).strip(),
                            "tone": str(b.get("tone") or "default").strip(),
                            "title": str(b.get("title") or "").strip(),
                        }
                    )

                # 3. Sort values
                raw_sorts = widget.get("sort_values")
                if isinstance(raw_sorts, dict):
                    for sk, sv in raw_sorts.items():
                        if isinstance(sv, (int, float)):
                            pres["sort_values"][str(sk)] = float(sv)

                # 4. Detail sections
                raw_sections = widget.get("detail_sections") if isinstance(widget.get("detail_sections"), list) else []
                for sec in raw_sections:
                    if isinstance(sec, dict) and sec.get("title"):
                        pres["detail_sections"].append({"plugin_id": m.id, **sec})

                # 5. Embedded topbar status pill & popover (owned by bound app plugin)
                if is_owner_app and pres["topbar_status"] is None:
                    tb = widget.get("topbar_status")
                    if isinstance(tb, dict) and tb.get("visible", True):
                        pres["topbar_status"] = {"plugin_id": m.id, **tb}

        return result

    def get_active_for_apps(self, app_ids: list[str]) -> list[LoadedPluginRecord]:
        allowed = {a.lower() for a in app_ids if a} | {"global"}
        return [
            rec
            for rec in self._records.values()
            if rec.enabled and rec.instance is not None and rec.manifest.target_app in allowed
        ]

    def get_response_patterns_for_app(self, app_id: str) -> list[str]:
        patterns: list[str] = []
        for rec in self.get_active_for_apps([app_id]):
            assert rec.instance is not None
            for pat in rec.instance.get_response_url_patterns():
                if pat and pat not in patterns:
                    patterns.append(pat)
        return patterns

    def get_panels_for_profile(
        self,
        profile: dict[str, Any] | None,
        *,
        app_filter: str = "",
        view_scope: str = "",
    ) -> list[dict[str, Any]]:
        clean_scope = str(view_scope or "").strip().lower()
        if clean_scope not in ("overview", "profile"):
            clean_scope = "profile" if profile else "overview"

        if not profile:
            clean_filter = str(app_filter or "").strip().lower()
            apps: list[str] = [clean_filter] if clean_filter and clean_filter != "global" else []
        else:
            app_id = (profile.get("app_id") or "").strip().lower()
            apps = [app_id] if app_id else list(profile.get("apps", []))

        panels = []
        for rec in self.get_active_for_apps(apps):
            assert rec.instance is not None
            m = rec.manifest
            try:
                raw_panel = rec.instance.get_panel_state(profile)
                if raw_panel is None or (isinstance(raw_panel, dict) and raw_panel.get("hidden")):
                    continue
                panel = dict(raw_panel) if isinstance(raw_panel, dict) else {}
            except Exception as exc:  # noqa: BLE001
                panel = {"error": str(exc), "cards": []}

            raw_scopes = (
                panel.get("drawer_scopes")
                or panel.get("scopes")
                or panel.get("drawer_scope")
                or m.drawer_scopes
            )
            if isinstance(raw_scopes, str):
                raw_scopes = [raw_scopes]
            allowed_scopes = [
                s
                for s in (str(x).strip().lower() for x in (raw_scopes or ()))
                if s in ("overview", "profile")
            ] or ["overview", "profile"]
            if clean_scope not in allowed_scopes:
                continue

            scope_cfg = (m.overview_drawer if clean_scope == "overview" else m.profile_drawer) or {}
            if isinstance(panel.get(f"{clean_scope}_drawer"), dict):
                scope_cfg = {**scope_cfg, **panel[f"{clean_scope}_drawer"]}

            scope_entry = str(
                panel.get(f"{clean_scope}_entry")
                or scope_cfg.get("entry")
                or scope_cfg.get("drawer_entry")
                or panel.get("drawer_entry")
                or m.drawer_entry
                or ""
            ).strip()
            scope_label = str(
                panel.get(f"{clean_scope}_label")
                or scope_cfg.get("label")
                or scope_cfg.get("drawer_label")
                or panel.get("drawer_label")
                or m.drawer_label
                or m.ui_label
                or m.name
            ).strip()
            scope_icon = str(
                panel.get(f"{clean_scope}_icon")
                or scope_cfg.get("icon")
                or scope_cfg.get("drawer_icon")
                or panel.get("drawer_icon")
                or m.drawer_icon
                or m.ui_icon
                or "🧩"
            ).strip()
            scope_icon_url = ""
            for cand in (
                panel.get(f"{clean_scope}_icon_image"),
                scope_cfg.get("icon_image"),
                panel.get("drawer_icon_image"),
                m.drawer_icon_image,
                m.icon_image,
            ):
                if cand:
                    scope_icon_url = plugin_icon_url(m, str(cand))
                    if scope_icon_url:
                        break
            scope_height = int(
                panel.get(f"{clean_scope}_height")
                or scope_cfg.get("height")
                or scope_cfg.get("drawer_height")
                or panel.get("drawer_height")
                or m.drawer_height
                or 0
            )
            explicit_mode = str(
                panel.get(f"{clean_scope}_mode")
                or scope_cfg.get("mode")
                or scope_cfg.get("drawer_mode")
                or panel.get("drawer_mode")
                or m.drawer_mode
                or ""
            ).strip().lower()
            if explicit_mode not in ("tab", "box"):
                explicit_mode = "tab" if scope_entry else "box"

            panel.setdefault("plugin_id", m.id)
            panel.setdefault("title", m.name)
            panel.setdefault("target_app", m.target_app)
            panel["view_scope"] = clean_scope
            panel["drawer_scopes"] = allowed_scopes
            panel["drawer_entry"] = scope_entry
            panel["drawer_label"] = scope_label
            panel["drawer_icon"] = scope_icon
            panel["drawer_icon_url"] = scope_icon_url
            panel.setdefault("ui_icon_url", plugin_icon_url(m, m.icon_image))
            panel["drawer_height"] = scope_height
            panel["drawer_mode"] = explicit_mode
            panel.setdefault("ui_entry", m.ui_entry)
            panel.setdefault("ui_label", m.ui_label or m.name)
            panel.setdefault("ui_icon", m.ui_icon or "🧩")
            panels.append(panel)
        return panels

    def dispatch_response(
        self,
        profile_id: str,
        app_ids: list[str],
        url: str,
        status: int,
        body_text: str,
    ) -> list[dict[str, Any]]:
        """Route a passively observed HTTP response strictly to matching plugins."""
        results: list[dict[str, Any]] = []
        for rec in self.get_active_for_apps(app_ids):
            assert rec.instance is not None
            try:
                patterns = rec.instance.get_response_url_patterns()
                if not any(pat in url for pat in patterns):
                    continue
                parsed = rec.instance.parse_response(profile_id, url, status, body_text)
                if parsed is not None:
                    if self._context.record_quota and parsed.get("profile_id") and parsed.get("app_id"):
                        self._context.record_quota(parsed)
                    results.append({"plugin_id": rec.manifest.id, "data": parsed})
            except Exception:
                continue
        return results

    def _notify_quota_recorded(self, snapshot: dict[str, Any]) -> None:
        for rec in list(self._records.values()):
            if rec.enabled and rec.instance is not None:
                try:
                    rec.instance.on_quota_recorded(snapshot)
                except Exception:
                    continue

    def dispatch_action(
        self,
        plugin_id: str,
        action_id: str,
        payload: dict[str, Any],
        profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        rec = self._records.get(plugin_id)
        if not rec or not rec.enabled or rec.instance is None:
            raise KeyError(f"Active plugin not found: {plugin_id}")
        return rec.instance.handle_action(action_id, payload, profile)
