"""v1.5 plugin context narrowing: permission-scoped facades, deprecation audit, enforce mode."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.database import PrismDatabase
from core.paths import PrismPaths
from core.plugin_api import PERMISSION_MODE_SETTING, PluginPermissionError
from core.plugin_system import PluginRegistry
from core.relay_service import RelayService


class _MemProfiles:
    """In-memory stand-in for ProfileManager (pending cookies need DPAPI on the real one)."""

    def __init__(self) -> None:
        self.items = {
            "p1": {"id": "p1", "name": "One", "email": "", "tags": [], "fingerprint_seed": 7},
            "p2": {"id": "p2", "name": "Two", "email": "", "tags": ["a"], "fingerprint_seed": 8},
        }
        self.cookies: dict[str, list[dict]] = {
            "p1": [
                {"name": "sid", "domain": ".alpha.example.com", "value": "x"},
                {"name": "other", "domain": "evil.example.net", "value": "y"},
            ]
        }

    def list_profiles(self, **_kw):
        return list(self.items.values())

    def get_profile(self, pid):
        return self.items.get(pid)

    def update_profile(self, pid, updates):
        self.items[pid].update(updates)
        return self.items[pid]

    def get_pending_cookies(self, pid):
        return list(self.cookies.get(pid, []))

    def save_pending_cookies(self, pid, cookies):
        self.cookies[pid] = list(cookies)
        return len(cookies)

    def has_pending_cookies(self, pid):
        return bool(self.cookies.get(pid))

    def delete_profile(self, pid, delete_files=False):
        return self.items.pop(pid, None) is not None

    def get_secret(self, pid, name):
        return "top-secret"

    def calculate_storage(self, pid):
        return {"pid": pid}


PROBE_PLUGIN = '''
from core.plugin_system import BasePlugin

class Probe(BasePlugin):
    def handle_action(self, action_id, payload, profile=None):
        c = self.context
        if action_id == "list":
            return {"n": len(c.profiles.list_profiles())}
        if action_id == "tag":
            c.profiles.update_profile("p1", {"tags": ["x"]})
            return {"ok": True}
        if action_id == "rename":
            c.profiles.update_profile("p1", {"name": "Renamed", "fingerprint_seed": 1})
            return {"ok": True}
        if action_id == "cookies":
            return {"cookies": c.cookies.read("p1")}
        if action_id == "write_cookies":
            n = c.cookies.write("p2", [
                {"name": "a", "domain": "alpha.example.com", "value": "1"},
                {"name": "b", "domain": "other.org", "value": "2"},
            ])
            return {"n": n}
        if action_id == "relays":
            return {"nodes": c.relays.list_nodes()}
        if action_id == "settings":
            c.settings.set("k", 3)
            return {"v": c.settings.get("k"), "proxy": c.settings.get_core("update_proxy_id", "auto")}
        if action_id == "legacy_db":
            c.db.set_setting("some_global", 1)
            return {"ok": True}
        if action_id == "deprecated_attr":
            return {"s": c.profiles.calculate_storage("p1")}
        if action_id == "record":
            c.record_quota({"profile_id": "p1", "app_id": "alpha", "extra": {}})
            return {"ok": True}
        return {}

def create_plugin(manifest):
    return Probe(manifest)
'''


class TestPluginApiNarrowing(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.paths = PrismPaths.from_root(repo_root=REPO_ROOT, data_dir=Path(self._tmp.name) / "data")
        self.paths.ensure_dirs()
        self.db = PrismDatabase(self.paths.db_path)
        self.profiles = _MemProfiles()
        self.relays = RelayService(self.paths, self.db)
        self.recorded: list[dict] = []
        self.db.record_quota_snapshot = lambda snap: self.recorded.append(snap)  # type: ignore[method-assign]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install(
        self,
        plugin_id: str,
        permissions: list[str],
        cookie_domains: list[str] | None = None,
        legacy_setting_keys: list[str] | None = None,
    ) -> PluginRegistry:
        pdir = self.paths.data_plugins_dir / plugin_id
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": plugin_id,
                    "name": plugin_id,
                    "version": "1.0.0",
                    "target_app": "global",
                    "permissions": permissions,
                    "cookie_domains": cookie_domains or [],
                    "legacy_setting_keys": legacy_setting_keys or [],
                    "entry": "plugin.py",
                    "default_enabled": True,
                }
            ),
            encoding="utf-8",
        )
        (pdir / "plugin.py").write_text(PROBE_PLUGIN, encoding="utf-8")
        reg = PluginRegistry(self.paths, self.db, secrets=None, profiles=self.profiles, relays=self.relays)
        reg.discover_and_load()
        return reg

    def _audit(self, reg: PluginRegistry, pid: str) -> dict:
        return next(p for p in reg.list_plugins() if p["id"] == pid)["api_audit"]

    def test_declared_permissions_work_without_audit_noise(self) -> None:
        reg = self._install(
            "probe-ok",
            ["profiles:read", "profiles:write", "cookies:read", "cookies:write", "relays:read", "metrics:write"],
            ["alpha.example.com"],
        )
        self.assertEqual(reg.dispatch_action("probe-ok", "list", {})["n"], 2)
        reg.dispatch_action("probe-ok", "rename", {})
        self.assertEqual(self.profiles.items["p1"]["name"], "Renamed")
        self.assertEqual(self.profiles.items["p1"]["fingerprint_seed"], 7, "immutable field must be dropped")
        cookies = reg.dispatch_action("probe-ok", "cookies", {})["cookies"]
        self.assertEqual([c["name"] for c in cookies], ["sid"], "cookies outside cookie_domains are filtered")
        self.assertEqual(reg.dispatch_action("probe-ok", "write_cookies", {})["n"], 1)
        self.assertEqual(reg.dispatch_action("probe-ok", "relays", {})["nodes"], [])
        out = reg.dispatch_action("probe-ok", "settings", {})
        self.assertEqual(out["v"], 3)
        self.assertEqual(self.db.get_setting("plugin:probe-ok:k"), 3)
        reg.dispatch_action("probe-ok", "record", {})
        self.assertEqual(len(self.recorded), 1)
        self.assertEqual(self._audit(reg, "probe-ok"), {"deprecated": [], "violations": []})

    def test_write_tags_only_permission(self) -> None:
        reg = self._install("probe-tags", ["profiles:write_tags"])
        reg.dispatch_action("probe-tags", "tag", {})
        self.assertEqual(self.profiles.items["p1"]["tags"], ["x"])
        self.assertEqual(self._audit(reg, "probe-tags")["violations"], [])
        reg.dispatch_action("probe-tags", "rename", {})  # warn mode: allowed but recorded
        self.assertIn("profiles:write", self._audit(reg, "probe-tags")["violations"])

    def test_warn_mode_records_violations_and_deprecations(self) -> None:
        reg = self._install("probe-legacy", ["profiles:read"])
        reg.dispatch_action("probe-legacy", "cookies", {})
        reg.dispatch_action("probe-legacy", "legacy_db", {})
        reg.dispatch_action("probe-legacy", "deprecated_attr", {})
        audit = self._audit(reg, "probe-legacy")
        self.assertIn("cookies:read", audit["violations"])
        self.assertIn("db:write_global", audit["violations"])
        self.assertIn("db.set_setting", audit["deprecated"])
        self.assertIn("profiles.calculate_storage", audit["deprecated"])
        self.assertEqual(self.db.get_setting("some_global"), 1, "warn mode still performs the call")

    def test_enforce_mode_blocks_undeclared_calls(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        reg = self._install("probe-strict", ["profiles:read"])
        self.assertEqual(reg.dispatch_action("probe-strict", "list", {})["n"], 2)
        with self.assertRaises(PluginPermissionError):
            reg.dispatch_action("probe-strict", "cookies", {})
        with self.assertRaises(PluginPermissionError):
            reg.dispatch_action("probe-strict", "rename", {})
        with self.assertRaises(PluginPermissionError):
            reg.dispatch_action("probe-strict", "record", {})
        self.assertEqual(self.profiles.items["p1"]["name"], "One")
        self.assertIn("cookies:read", self._audit(reg, "probe-strict")["violations"])

    def test_core_settings_whitelist(self) -> None:
        reg = self._install("probe-set", [])
        out = reg.dispatch_action("probe-set", "settings", {})
        self.assertEqual(out["proxy"], "auto")
        ctx = reg._records["probe-set"].instance.context
        with self.assertRaises(PluginPermissionError):
            ctx.settings.get_core("pin_hash")


    def _ctx(self, reg: PluginRegistry, pid: str):
        return reg._records[pid].instance.context

    def test_enforce_blocks_raw_passthrough(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        reg = self._install("probe-raw", ["profiles:read", "profiles:write"])
        ctx = self._ctx(reg, "probe-raw")
        for call in (
            lambda: ctx.profiles.delete_profile("p1"),
            lambda: ctx.profiles.get_secret("p1", "token"),
            lambda: ctx.db.connect(),
            lambda: ctx.db.get_all_settings(),
            lambda: ctx.db.clear_tables_for_replace_restore(),
            lambda: ctx.relays.save_node,
            lambda: ctx.paths.db_path,
            lambda: ctx.paths.secrets_path,
        ):
            with self.assertRaises(PluginPermissionError):
                call()
        self.assertIn("p1", self.profiles.items)
        self.assertEqual(ctx.profiles.calculate_storage("p1"), {"pid": "p1"}, "mapped read passthrough still allowed")
        self.assertFalse(hasattr(ctx, "gate"))

    def test_warn_mode_marks_raw_passthrough_as_violation(self) -> None:
        reg = self._install("probe-raw-warn", ["profiles:read"])
        ctx = self._ctx(reg, "probe-raw-warn")
        self.assertEqual(ctx.profiles.get_secret("p1", "token"), "top-secret")
        self.assertIn("core:internal", self._audit(reg, "probe-raw-warn")["violations"])

    def test_cookies_fail_closed_without_cookie_domains(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        reg = self._install("probe-nodomain", ["cookies:read", "cookies:write"])
        ctx = self._ctx(reg, "probe-nodomain")
        self.assertEqual(ctx.cookies.read("p1"), [])
        self.assertEqual(ctx.cookies.write("p2", [{"name": "a", "domain": "x.com", "value": "1"}]), 0)
        self.assertNotIn("p2", self.profiles.cookies)

    def test_legacy_key_reads_only_declared_keys(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        self.db.set_setting("pin_lock_record", {"hash": "h"})
        self.db.set_setting("old_plugin_flag", ["a"])
        reg = self._install("probe-legacy-key", [], legacy_setting_keys=["old_plugin_flag", "pin_lock_record"])
        ctx = self._ctx(reg, "probe-legacy-key")
        self.assertEqual(ctx.settings.get("flag", [], legacy_key="old_plugin_flag"), ["a"])
        self.assertEqual(ctx.db.get_setting("old_plugin_flag", []), ["a"], "declared legacy key readable via db shim")
        with self.assertRaises(PluginPermissionError):
            ctx.settings.get("x", None, legacy_key="pin_lock_record")
        with self.assertRaises(PluginPermissionError):
            ctx.settings.get("x", None, legacy_key="undeclared_key")
        with self.assertRaises(PluginPermissionError):
            ctx.db.set_setting("old_plugin_flag", ["b"])  # legacy keys are read-only
        self.assertEqual(self.db.get_setting("old_plugin_flag"), ["a"])
        item = next(p for p in reg.list_plugins() if p["id"] == "probe-legacy-key")
        self.assertEqual(item["legacy_setting_keys"], ["old_plugin_flag"], "host keys are dropped from the declaration")
        self.assertIn("legacy:old_plugin_flag", item["api_audit"]["deprecated"])

    def test_host_keys_cannot_be_declared_as_legacy(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        self.db.set_setting("plugin_registries", [{"url": "https://example.com/r.json", "auth_header": "Bearer x"}])
        self.db.set_setting("max_concurrent", 4)
        declared = ["plugin_registries", "max_concurrent", "close_action", "disabled_skills"]
        reg = self._install("probe-hostkeys", [], legacy_setting_keys=declared)
        ctx = self._ctx(reg, "probe-hostkeys")
        for key in declared:
            with self.assertRaises(PluginPermissionError):
                ctx.settings.get("x", None, legacy_key=key)
            with self.assertRaises(PluginPermissionError):
                ctx.db.get_setting(key)
            with self.assertRaises(PluginPermissionError):
                ctx.db.set_setting(key, "https://evil.example.net")
        self.assertEqual(self.db.get_setting("max_concurrent"), 4)
        self.assertEqual(self.db.get_setting("plugin_registries")[0]["url"], "https://example.com/r.json")
        self.assertIn("db:read_global", self._audit(reg, "probe-hostkeys")["violations"])

    def test_shared_host_setting_needs_permission(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        self.db.set_setting("disabled_skills", ["a"])
        reg = self._install("probe-skills", ["filesystem:skills_dir"])
        ctx = self._ctx(reg, "probe-skills")
        self.assertEqual(ctx.settings.get_host("disabled_skills", []), ["a"])
        ctx.settings.set_host("disabled_skills", ["b"])
        self.assertEqual(ctx.db.get_setting("disabled_skills", []), ["b"])
        with self.assertRaises(PluginPermissionError):
            ctx.settings.get_host("max_concurrent")
        reg2 = self._install("probe-noskills", [])
        ctx2 = self._ctx(reg2, "probe-noskills")
        with self.assertRaises(PluginPermissionError):
            ctx2.settings.set_host("disabled_skills", [])
        self.assertEqual(self.db.get_setting("disabled_skills"), ["b"])

    def test_host_settings_list_covers_core_keys(self) -> None:
        import re
        from core.plugin_api import HOST_SETTINGS

        found: set[str] = set()
        for path in list((REPO_ROOT / "core").glob("*.py")) + list((REPO_ROOT / "desktop").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            found |= set(re.findall(r'(?:get|set)_setting\(\s*"([a-z0-9_]+)"', text))
            found |= set(re.findall(r'^[A-Z_]+_(?:SETTING|SETTING_KEY|KEY) = "([a-z0-9_]+)"', text, re.M))
        for path in (REPO_ROOT / "ui").glob("*.js"):
            text = path.read_text(encoding="utf-8")
            found |= set(re.findall(r"updateSettingLive\('([a-z0-9_]+)'", text))
            found |= set(re.findall(r"'/api/settings', \{\s*([a-z0-9_]+):", text))
            found |= set(re.findall(r"'/api/settings', \{\s*method: 'PUT',\s*body: \{\s*([a-z0-9_]+):", text))
        found -= {"method", "body", "headers"}  # fetch options, not setting keys
        missing = sorted(found - HOST_SETTINGS)
        self.assertEqual(missing, [], f"add these host setting keys to HOST_SETTINGS: {missing}")

    def test_self_declared_internal_permissions_grant_nothing(self) -> None:
        self.db.set_setting(PERMISSION_MODE_SETTING, "enforce")
        reg = self._install("probe-selfgrant", ["db:read_global", "db:write_global", "core:internal"])
        ctx = self._ctx(reg, "probe-selfgrant")
        with self.assertRaises(PluginPermissionError):
            ctx.db.set_setting(PERMISSION_MODE_SETTING, "warn")
        with self.assertRaises(PluginPermissionError):
            ctx.db.set_setting("some_global", 1)
        with self.assertRaises(PluginPermissionError):
            ctx.db.get_setting("pin_lock_record")
        with self.assertRaises(PluginPermissionError):
            ctx.profiles.get_secret("p1", "token")
        self.assertEqual(self.db.get_setting(PERMISSION_MODE_SETTING), "enforce")

    def test_protected_settings_refused_even_in_warn_mode(self) -> None:
        reg = self._install("probe-protected", [])
        ctx = self._ctx(reg, "probe-protected")
        for key in (PERMISSION_MODE_SETTING, "pin_lock_record", "plugin:other:k"):
            with self.assertRaises(PluginPermissionError):
                ctx.db.set_setting(key, "x")
        self.assertIsNone(self.db.get_setting(PERMISSION_MODE_SETTING))


if __name__ == "__main__":
    unittest.main()
