"""Comprehensive unit tests for PrismDock M1-1 core foundation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.cookie_parser import extract_root_domain, parse_and_filter_cookies
from core.database import PrismDatabase
from core.engine_adapter import (
    DISK_CACHE_LIMIT_BYTES,
    MEDIA_CACHE_LIMIT_BYTES,
    FingerprintChromiumAdapter,
    WebView2EmbeddedAdapter,
    resolve_network_bucket,
)
from core.paths import PrismPaths, atomic_write_json
from core.pin_lock import PIN_SETTING_KEY, PinLockManager
from core.plugin_system import PluginRegistry
from core.profile_manager import ProfileManager, normalize_accept_lang
from core.relay_service import RelayService, normalize_proxy_url, parse_smart_proxy_text
from core.runtime import PrismRuntime
from core.secrets_store import ScopedSecretsProxy, SecretsVault
from core.skill_engine import SkillEngine


class TestPrismDockCoreM1(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.paths = PrismPaths.from_root(repo_root=REPO_ROOT, data_dir=self.tmp_root / "data")
        self.paths.ensure_dirs()
        self.db = PrismDatabase(self.paths.db_path)
        self.secrets = SecretsVault(self.paths.secrets_path)
        self.profiles = ProfileManager(self.paths, self.db, self.secrets)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_atomic_write_and_sqlite_wal_mode(self) -> None:
        target = self.tmp_root / "atomic.json"
        atomic_write_json(target, {"ok": True, "zh": "棱镜停靠坞"})
        loaded = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(loaded["zh"], "棱镜停靠坞")

        with self.db.connect() as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(str(mode).lower(), "wal")

    @unittest.skipUnless(sys.platform == "win32", "DPAPI test requires Windows")
    def test_dpapi_secrets_vault_encrypts_on_disk(self) -> None:
        secret_val = "sk_live_prismdock_super_secret_987654321"
        self.secrets.set("profile:p1:openapi_key", secret_val)

        # Raw vault bytes on disk must NEVER contain plaintext secret
        raw_bytes = self.paths.secrets_path.read_bytes()
        self.assertNotIn(secret_val.encode("utf-8"), raw_bytes)
        self.assertNotIn(b"openapi_key", raw_bytes)

        # Round-trip decrypt via fresh vault instance
        reloaded = SecretsVault(self.paths.secrets_path)
        self.assertEqual(reloaded.get("profile:p1:openapi_key"), secret_val)
        self.assertEqual(reloaded.list_keys(), ["profile:p1:openapi_key"])
        self.assertTrue(reloaded.delete("profile:p1:openapi_key"))
        self.assertIsNone(reloaded.get("profile:p1:openapi_key"))

    def test_profile_seed_is_immutable_and_accept_lang_clean(self) -> None:
        self.assertEqual(normalize_accept_lang("en-US", "en-US,en;q=0.9"), "en-US,en")
        self.assertEqual(normalize_accept_lang("ja-JP", "ja-JP,ja;q=0.9,en-US;q=0.8"), "ja-JP,ja,en-US")

        created = self.profiles.create_profile(
            name="主力身份 A",
            email="dev@example.com",
            apps=["alpha", "beta"],
            seed=123456789,
            lang="en-US",
            accept_lang="en-US,en;q=0.9",
        )
        self.assertEqual(created["fingerprint_seed"], 123456789)
        self.assertEqual(created["accept_lang"], "en-US,en")
        self.assertEqual(created["apps"], ["alpha", "beta"])

        # Attempting to mutate fingerprint_seed must be ignored
        updated = self.profiles.update_profile(
            created["id"],
            {"name": "主力身份 A-改", "fingerprint_seed": 999999999, "apps": ["alpha"]},
        )
        self.assertEqual(updated["name"], "主力身份 A-改")
        self.assertEqual(updated["fingerprint_seed"], 123456789)
        self.assertEqual(updated["apps"], ["alpha"])

    def test_safe_cache_pruning_preserves_cookies_and_sessions(self) -> None:
        prof = self.profiles.create_profile(name="缓存瘦身测试", seed=222333444)
        bdata = Path(prof["browser_data_path"])

        # Populate regenerable caches
        cache_file = bdata / "Default" / "Cache" / "blob_001"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_bytes(b"X" * 204800)

        code_cache = bdata / "Default" / "Code Cache" / "js" / "bundle.bin"
        code_cache.parent.mkdir(parents=True, exist_ok=True)
        code_cache.write_bytes(b"Y" * 102400)

        # Populate critical session & login artifacts that MUST NOT be deleted
        cookies = bdata / "Default" / "Network" / "Cookies"
        cookies.parent.mkdir(parents=True, exist_ok=True)
        cookies.write_bytes(b"CRITICAL_COOKIE_DB")

        local_storage = bdata / "Default" / "Local Storage" / "leveldb" / "000001.ldb"
        local_storage.parent.mkdir(parents=True, exist_ok=True)
        local_storage.write_bytes(b"CRITICAL_LOCAL_STORAGE")

        indexed_db = bdata / "Default" / "IndexedDB" / "site.db"
        indexed_db.parent.mkdir(parents=True, exist_ok=True)
        indexed_db.write_bytes(b"CRITICAL_INDEXEDDB")

        prefs = bdata / "Default" / "Preferences"
        prefs.write_text('{"profile":{"name":"test"}}', encoding="utf-8")

        meta_file = bdata.parent / "meta.json"
        self.assertTrue(meta_file.exists())

        before = self.profiles.calculate_storage(prof["id"])
        self.assertGreaterEqual(before.reclaimable_bytes, 307200)

        res = self.profiles.prune_profile_cache(prof["id"])
        self.assertGreaterEqual(res["freed_bytes"], 307200)
        self.assertFalse(cache_file.exists())
        self.assertFalse(code_cache.exists())

        # All critical auth/session files must remain 100% intact
        self.assertEqual(cookies.read_bytes(), b"CRITICAL_COOKIE_DB")
        self.assertEqual(local_storage.read_bytes(), b"CRITICAL_LOCAL_STORAGE")
        self.assertEqual(indexed_db.read_bytes(), b"CRITICAL_INDEXEDDB")
        self.assertTrue(prefs.exists())
        self.assertTrue(meta_file.exists())

    def test_quota_snapshots_latest_per_app(self) -> None:
        prof = self.profiles.create_profile(name="双应用测试", apps=["alpha", "beta"], seed=555666777)
        self.db.record_quota_snapshot(
            {
                "profile_id": prof["id"],
                "app_id": "alpha",
                "plan_name": "Alpha Pro",
                "remaining_pct": 98.7,
                "daily_used": 100333,
                "daily_limit": 8000000,
                "pool_used": 100333,
                "pool_limit": 40000000,
            }
        )
        self.db.record_quota_snapshot(
            {
                "profile_id": prof["id"],
                "app_id": "alpha",
                "plan_name": "Alpha Pro",
                "remaining_pct": 75.0,
                "daily_used": 2000000,
                "daily_limit": 8000000,
            }
        )
        self.db.record_quota_snapshot(
            {
                "profile_id": prof["id"],
                "app_id": "beta",
                "plan_name": "Beta Free",
                "remaining_pct": 100.0,
                "quota_status": "SUFFICIENT",
            }
        )

        latest = {q["app_id"]: q for q in self.db.get_latest_quotas(prof["id"])}
        self.assertEqual(set(latest.keys()), {"alpha", "beta"})
        self.assertEqual(latest["alpha"]["remaining_pct"], 75.0)
        self.assertEqual(latest["beta"]["quota_status"], "SUFFICIENT")

    def test_engine_adapter_builds_expected_compliant_flags(self) -> None:
        fake_chrome = self.tmp_root / "chrome.exe"
        fake_chrome.write_bytes(b"")
        fake_meta = self.tmp_root / "engine.local.json"
        atomic_write_json(fake_meta, {"executable_path": str(fake_chrome)})

        custom_paths = PrismPaths(
            **{**self.paths.__dict__, "engine_meta_path": fake_meta},
        )
        adapter = FingerprintChromiumAdapter(custom_paths)
        prof = self.profiles.create_profile(
            name="Flag 验证",
            start_urls=["https://alpha.example.com", "https://beta.example.org"],
            seed=888777666,
            lang="en-US",
            accept_lang="en-US,en;q=0.9",
        )
        relay = {
            "id": "proxy-us-1",
            "url": "http://127.0.0.1:20001",
            "timezone": "America/Los_Angeles",
        }
        cmd = adapter.build_launch_command(prof, relay_node=relay)
        self.assertEqual(cmd[0], str(fake_chrome))
        self.assertIn("--fingerprint=888777666", cmd)
        self.assertIn("--fingerprint-platform=windows", cmd)
        self.assertIn("--lang=en-US", cmd)
        self.assertIn("--accept-lang=en-US,en", cmd)
        self.assertIn("--timezone=America/Los_Angeles", cmd)
        self.assertIn("--proxy-server=http://127.0.0.1:20001", cmd)
        self.assertIn("--disable-non-proxied-udp", cmd)
        self.assertIn(f"--disk-cache-size={DISK_CACHE_LIMIT_BYTES}", cmd)
        self.assertIn(f"--media-cache-size={MEDIA_CACHE_LIMIT_BYTES}", cmd)
        self.assertIn("https://alpha.example.com", cmd)
        self.assertIn("https://beta.example.org", cmd)
        # Ensure zero automation flags leak into native launch mode
        self.assertFalse(any("enable-automation" in arg or "remote-debugging" in arg for arg in cmd))

    def test_relay_duplicate_ip_detection(self) -> None:
        summary = RelayService.summarize_nodes(
            [
                {"id": "main", "is_main": True, "healthy": True, "exit_ip": "1.1.1.1"},
                {"id": "v1", "is_main": False, "healthy": True, "exit_ip": "2.2.2.2"},
                {"id": "v2", "is_main": False, "healthy": True, "exit_ip": "2.2.2.2"},
                {"id": "v3", "is_main": False, "healthy": True, "exit_ip": "3.3.3.3"},
            ]
        )
        self.assertEqual(summary["summary"]["healthy_vps"], 3)
        self.assertEqual(summary["summary"]["unique_exit_ips"], 2)
        self.assertEqual(len(summary["summary"]["duplicate_ips"]), 1)
        self.assertEqual(summary["summary"]["duplicate_ips"][0]["ip"], "2.2.2.2")

    def _write_mock_app_plugin(
        self,
        plugin_id: str,
        target_app: str,
        name: str,
        home_url: str,
        cookie_domains: list[str],
        url_pattern: str,
    ) -> Path:
        pdir = self.paths.data_plugins_dir / plugin_id
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": plugin_id,
                    "name": name,
                    "version": "1.1.0",
                    "target_app": target_app,
                    "kind": "app",
                    "badge": target_app.upper(),
                    "color": "#38bdf8",
                    "home_url": home_url,
                    "cookie_domains": cookie_domains,
                    "quota_url_patterns": [url_pattern],
                    "supports_metrics": True,
                    "metrics_placeholder": f"等待同步 {name} 状态",
                    "sort_metrics": [
                        {"id": "remaining_score", "label": "🔋 剩余指标高 → 低", "direction": "desc"}
                    ],
                    "permissions": ["profiles:read", "metrics:write"],
                    "entry": "plugin.py",
                    "default_enabled": True,
                }
            ),
            encoding="utf-8",
        )
        (pdir / "plugin.py").write_text(
            "import json\n"
            "from core.plugin_system import BasePlugin\n"
            "class MockAppPlugin(BasePlugin):\n"
            "    def parse_response(self, profile_id, url, status, body_text):\n"
            "        if status != 200:\n"
            "            return None\n"
            "        data = json.loads(body_text)\n"
            "        used_pct = float(data.get('used_pct', 0))\n"
            "        rem_pct = round(max(0.0, 100.0 - used_pct), 1)\n"
            "        return {\n"
            "            'profile_id': profile_id,\n"
            "            'app_id': self.manifest.target_app,\n"
            "            'plan_name': data.get('plan', self.manifest.name),\n"
            "            'remaining_pct': rem_pct,\n"
            "            'extra': {\n"
            "                'meters': [{\n"
            "                    'key': 'main',\n"
            "                    'label': '主指标',\n"
            "                    'used_pct': used_pct,\n"
            "                    'remaining_pct': rem_pct,\n"
            "                    'value_text': f'已使用 {used_pct:g}%',\n"
            "                    'short_value': f'已用 {used_pct:g}%',\n"
            "                }]\n"
            "            },\n"
            "        }\n"
            "def create_plugin(m): return MockAppPlugin(m)\n",
            encoding="utf-8",
        )
        return pdir

    def test_plugin_registry_discovery_presentation_and_scoped_secrets(self) -> None:
        self._write_mock_app_plugin(
            "app-alpha", "alpha", "Alpha App", "https://alpha.example.com", ["alpha.example.com"], "alpha.example.com/api/usage"
        )
        self._write_mock_app_plugin(
            "app-beta", "beta", "Beta App", "https://beta.example.org", ["beta.example.org"], "beta.example.org/api/status"
        )
        registry = PluginRegistry(self.paths, self.db, secrets=self.secrets, profiles=self.profiles)
        found = registry.discover_and_load()
        ids = [p["id"] for p in found]
        self.assertIn("example-reference", ids)
        self.assertIn("app-alpha", ids)
        self.assertIn("app-beta", ids)

        app_ids = [a["target_app"] for a in registry.list_app_providers(enabled_only=True)]
        self.assertEqual(set(app_ids), {"alpha", "beta"})

        # ScopedSecretsProxy isolates plugin secrets strictly to plugin:<id>:*
        self.secrets.set("profile:p1:openapi_key", "core-secret")
        proxy_a = ScopedSecretsProxy(self.secrets, "app-alpha")
        proxy_a.set("token", "alpha-tok")
        self.assertEqual(proxy_a.get("token"), "alpha-tok")
        self.assertEqual(proxy_a.get("plugin:app-alpha:token"), "alpha-tok")
        self.assertEqual(proxy_a.list_keys(), ["plugin:app-alpha:token"])
        with self.assertRaises(PermissionError):
            proxy_a.get("profile:p1:openapi_key")
        with self.assertRaises(PermissionError):
            proxy_a.get("plugin:app-beta:token")

        # Single-app scoping: alpha profile gets app-alpha (never app-beta)
        alpha_panels = registry.get_panels_for_profile({"name": "P1", "app_id": "alpha", "apps": ["alpha"]})
        self.assertEqual({p["plugin_id"] for p in alpha_panels}, {"app-alpha"})
        beta_panels = registry.get_panels_for_profile({"name": "P2", "app_id": "beta", "apps": ["beta"]})
        self.assertEqual({p["plugin_id"] for p in beta_panels}, {"app-beta"})

        # Enable global example -> hot-loads plugin and responds to ping
        enabled = registry.set_enabled("example-reference", True)
        self.assertTrue(enabled["enabled"])
        self.assertTrue(enabled["loaded"])
        resp = registry.dispatch_action("example-reference", "ping", {"hello": "world"})
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["echo"]["hello"], "world")

    def test_app_plugins_passive_metrics_and_presentation_slots(self) -> None:
        self._write_mock_app_plugin(
            "app-alpha", "alpha", "Alpha App", "https://alpha.example.com", ["alpha.example.com"], "alpha.example.com/api/usage"
        )
        registry = PluginRegistry(self.paths, self.db, secrets=self.secrets, profiles=self.profiles)
        registry.discover_and_load()

        alpha_prof = self.profiles.create_profile(
            name="Alpha 指标测试",
            engine_id="webview2-embedded",
            app_id="alpha",
        )
        web_prof = self.profiles.create_profile(
            name="通用站点容器",
            engine_id="webview2-embedded",
            app_id="",
            home_url="https://docs.example.co.uk/guide",
        )
        self.assertEqual(web_prof["app_id"], "")
        self.assertEqual(web_prof["home_url"], "https://docs.example.co.uk/guide")

        # Before passive sync: alpha shows plugin placeholder, generic web shows no plugin slot
        pres_before = registry.collect_profile_presentations(
            [
                {**alpha_prof, "quotas": {}},
                {**web_prof, "quotas": {}},
            ]
        )
        self.assertEqual(pres_before[alpha_prof["id"]]["card_slot"]["placeholder"], "等待同步 Alpha App 状态")
        self.assertIsNone(pres_before[web_prof["id"]]["card_slot"])
        self.assertIsNone(pres_before[web_prof["id"]]["topbar_status"])

        # Passive response capture persists metric snapshot and populates all presentation slots
        res = registry.dispatch_response(
            alpha_prof["id"],
            ["alpha"],
            "https://alpha.example.com/api/usage",
            200,
            json.dumps({"plan": "Alpha Pro", "used_pct": 22.5}),
        )
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["data"]["remaining_pct"], 77.5)
        latest = {q["app_id"]: q for q in self.db.get_latest_quotas(alpha_prof["id"])}
        pres_after = registry.collect_profile_presentations([{**alpha_prof, "quotas": latest}])
        pa = pres_after[alpha_prof["id"]]
        self.assertEqual(len(pa["card_slot"]["meters"]), 1)
        self.assertEqual(pa["sort_values"]["remaining_score"], 77.5)
        self.assertTrue(pa["topbar_status"]["visible"])
        self.assertEqual(pa["detail_sections"][0]["type"], "meters")
        self.assertTrue(any(m["id"] == "remaining_score" for m in registry.list_sort_metrics()))

    def test_cookie_parser_multi_format_and_domain_filtering(self) -> None:
        self.assertEqual(extract_root_domain("https://app.example.com/chat"), "example.com")
        self.assertEqual(extract_root_domain("https://sub.portal.co.uk/home"), "portal.co.uk")
        self.assertEqual(extract_root_domain("http://127.0.0.1:8080"), "127.0.0.1")

        # 1. JSON array with mixed unrelated domains -> keeps only alpha.example.com
        json_raw = json.dumps(
            [
                {"name": "al_sess", "value": "abc", "domain": ".alpha.example.com", "httpOnly": True, "secure": True},
                {"name": "sub_tok", "value": "def", "domain": "api.alpha.example.com", "secure": True},
                {"name": "NID", "value": "skip1", "domain": ".google.com"},
                {"name": "gh_sess", "value": "skip2", "domain": "github.com"},
            ]
        )
        r_json = parse_and_filter_cookies(json_raw, ["alpha.example.com"])
        self.assertEqual(r_json["format"], "json")
        self.assertEqual(r_json["total_parsed"], 4)
        self.assertEqual(r_json["matched_count"], 2)
        self.assertEqual(r_json["skipped_count"], 2)
        self.assertEqual([c["name"] for c in r_json["matched"]], ["al_sess", "sub_tok"])

        # 2. Netscape cookies.txt -> keeps beta.example.org and auth.example.org, drops unrelated
        netscape_raw = (
            "# Netscape HTTP Cookie File\n"
            ".beta.example.org\tTRUE\t/\tTRUE\t1893456000\tbeta_sid\tval1\n"
            ".auth.example.org\tTRUE\t/\tTRUE\t1893456000\tc_user\tval2\n"
            ".other.net\tTRUE\t/\tFALSE\t1893456000\tnoise\tval3\n"
        )
        r_ns = parse_and_filter_cookies(netscape_raw, ["beta.example.org", "auth.example.org"])
        self.assertEqual(r_ns["format"], "netscape")
        self.assertEqual(r_ns["matched_count"], 2)
        self.assertEqual(r_ns["skipped_count"], 1)

        # 3. Raw HTTP Cookie header -> defaults to primary app domain
        r_hdr = parse_and_filter_cookies("Cookie: session=s1; theme=dark", ["alpha.example.com"])
        self.assertEqual(r_hdr["format"], "header")
        self.assertEqual(r_hdr["matched_count"], 2)
        self.assertEqual(r_hdr["matched"][0]["domain"], ".alpha.example.com")

    def test_v1_database_schema_migration_preserves_rows(self) -> None:
        import sqlite3

        legacy_db_path = self.tmp_root / "legacy_v1.db"
        conn = sqlite3.connect(str(legacy_db_path))
        conn.executescript(
            """
            CREATE TABLE profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT DEFAULT '',
                project TEXT DEFAULT '默认空间',
                role TEXT DEFAULT 'general',
                apps_json TEXT NOT NULL DEFAULT '["alpha","beta"]',
                engine_id TEXT NOT NULL DEFAULT 'fingerprint-chromium',
                fingerprint_seed INTEGER NOT NULL,
                relay_id TEXT DEFAULT '',
                lang TEXT NOT NULL DEFAULT 'en-US',
                accept_lang TEXT NOT NULL DEFAULT 'en-US,en',
                custom_timezone TEXT DEFAULT '',
                browser_data_path TEXT NOT NULL,
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_launched_at TEXT
            );
            INSERT INTO profiles VALUES (
                'prof_old_emb', '旧内置号', '', '默认空间', 'general',
                '["alpha","beta"]', 'webview2-embedded', 111222333, 'proxy-us-1',
                'en-US', 'en-US,en', '', 'C:/tmp/wv', '', '2026-01-01T00:00:00Z',
                '2026-01-01T00:00:00Z', NULL
            );
            """
        )
        conn.commit()
        conn.close()

        migrated_db = PrismDatabase(legacy_db_path)
        prof = migrated_db.get_profile("prof_old_emb")
        self.assertIsNotNone(prof)
        assert prof is not None
        self.assertEqual(prof["app_id"], "alpha")
        self.assertEqual(prof["apps"], ["alpha"])
        self.assertEqual(prof["tags"], [])
        self.assertEqual(prof["custom_proxy"], "")
        self.assertEqual(prof["home_url"], "")
        self.assertEqual(prof["start_urls"], [])

    def test_profile_edit_engine_tags_custom_proxy_and_start_urls(self) -> None:
        created = self.profiles.create_profile(
            name="可编辑档案",
            engine_id="webview2-embedded",
            app_id="alpha",
            tags="主力，调研, 主力",
            custom_proxy="http://127.0.0.1:7897",
            seed=444555666,
        )
        self.assertEqual(created["app_id"], "alpha")
        self.assertEqual(created["apps"], ["alpha"])
        self.assertEqual(created["tags"], ["主力", "调研"])
        self.assertEqual(created["custom_proxy"], "http://127.0.0.1:7897")

        # Edit to fingerprint-chromium with custom start URLs (seed stays locked)
        updated = self.profiles.update_profile(
            created["id"],
            {
                "engine_id": "fingerprint-chromium",
                "tags": ["重要主力", "美西"],
                "start_urls": "alpha.example.com\nhttps://example.com",
                "custom_proxy": "socks5://127.0.0.1:20001",
                "fingerprint_seed": 999999999,
            },
        )
        self.assertEqual(updated["engine_id"], "fingerprint-chromium")
        self.assertEqual(updated["app_id"], "")
        self.assertEqual(updated["tags"], ["重要主力", "美西"])
        self.assertEqual(updated["start_urls"], ["https://alpha.example.com", "https://example.com"])
        self.assertEqual(updated["custom_proxy"], "socks5://127.0.0.1:20001")
        self.assertEqual(updated["fingerprint_seed"], 444555666)

    def test_skill_engine_builtin_custom_and_scope_filtering(self) -> None:
        # Core no longer bundles default skills (extracted to skill-studio plugin);
        # verify SkillEngine parses templates from builtin_skills_dir + user_skills_dir cleanly.
        builtin_dir = self.tmp_root / "skills_tpl"
        (builtin_dir / "global").mkdir(parents=True, exist_ok=True)
        (builtin_dir / "global" / "handoff.md").write_text(
            "---\nname: 交接摘要\ntrigger: /handoff\ntargetApp: global\ndescription: 跨号交接\n---\n\n请总结交接内容。\n",
            encoding="utf-8",
        )
        custom_paths = PrismPaths(**{**self.paths.__dict__, "builtin_skills_dir": builtin_dir})
        engine = SkillEngine(custom_paths, self.db)
        builtins = engine.list_skills()
        self.assertTrue(any(s["trigger"] == "/handoff" and s["target_app"] == "global" for s in builtins))

        created = engine.save_user_skill(
            trigger="/deploy-check",
            name="上线前检查",
            target_app="alpha",
            description="核查发布前变更与回滚步骤",
            body="请核查数据库迁移与回滚脚本。",
        )
        self.assertEqual(created["trigger"], "/deploy-check")
        self.assertEqual(created["target_app"], "alpha")

        alpha_skills = engine.list_skills(for_apps=["alpha"], enabled_only=True)
        beta_skills = engine.list_skills(for_apps=["beta"], enabled_only=True)
        self.assertTrue(any(s["trigger"] == "/deploy-check" for s in alpha_skills))
        self.assertFalse(any(s["trigger"] == "/deploy-check" for s in beta_skills))
        self.assertTrue(any(s["trigger"] == "/handoff" for s in beta_skills))

        # Disable and delete custom skill
        engine.set_enabled(created["id"], False)
        self.assertFalse(any(s["id"] == created["id"] for s in engine.list_skills(enabled_only=True)))
        self.assertTrue(engine.delete_user_skill(created["id"]))

    def test_webview2_embedded_adapter_and_ebwebview_cache_pruning(self) -> None:
        prof = self.profiles.create_profile(
            name="内置单窗日常号",
            engine_id="webview2-embedded",
            app_id="",
            home_url="example.com/app",
            relay_id="proxy-us-1",
        )
        self.assertTrue(prof["browser_data_path"].endswith("webview2_data"))
        self.assertEqual(prof["home_url"], "https://example.com/app")

        adapter = WebView2EmbeddedAdapter(self.paths)
        self.assertEqual(adapter.resolve_start_url(prof), "https://example.com/app")
        args = adapter.build_browser_arguments(
            prof,
            relay_node={"id": "proxy-us-1", "url": "http://127.0.0.1:20001"},
        )
        self.assertIn("--proxy-server=http://127.0.0.1:20001", args)
        self.assertIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", args)
        self.assertIn(f"--disk-cache-size={DISK_CACHE_LIMIT_BYTES}", args)

        # Verify EBWebView cache pruning preserves WebView2 cookies
        bdata = Path(prof["browser_data_path"])
        wv_cache = bdata / "EBWebView" / "Default" / "Cache" / "entry1"
        wv_cache.parent.mkdir(parents=True, exist_ok=True)
        wv_cache.write_bytes(b"Z" * 131072)

        wv_cookie = bdata / "EBWebView" / "Default" / "Network" / "Cookies"
        wv_cookie.parent.mkdir(parents=True, exist_ok=True)
        wv_cookie.write_bytes(b"WEBVIEW2_COOKIE_KEEP")

        res = self.profiles.prune_profile_cache(prof["id"])
        self.assertGreaterEqual(res["freed_bytes"], 131072)
        self.assertFalse(wv_cache.exists())
        self.assertEqual(wv_cookie.read_bytes(), b"WEBVIEW2_COOKIE_KEEP")

    def test_runtime_bootstrap(self) -> None:
        rt = PrismRuntime(repo_root=REPO_ROOT, data_dir=self.tmp_root / "rt_data")
        rt.bootstrap(adopt_legacy=False)
        self.assertEqual(rt.db.get_setting("theme"), "system")
        self.assertTrue(rt.db.get_setting("bg_suspend_enabled"))
        self.assertTrue(rt.db.get_setting("minimize_to_tray"))
        self.assertEqual(rt.db.get_setting("same_network_max_concurrent"), 1)
        self.assertGreaterEqual(len(rt.plugins.list_plugins()), 1)
        # Core starts pure: proxy-pool & skill-studio are optional store plugins
        self.assertFalse(rt.plugins.has_capability("proxy_provider"))
        self.assertFalse(rt.plugins.has_capability("skill_provider"))
        # Custom download proxy channel works even without proxy-pool plugin installed
        rt.db.set_setting("update_proxy_id", "custom")
        rt.db.set_setting("update_custom_proxy", "http://127.0.0.1:7897")
        routes = rt.updater._build_routes()
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0][1], "http://127.0.0.1:7897")

    def test_pin_lock_pbkdf2_and_lifecycle(self) -> None:
        pin_mgr = PinLockManager(self.db)
        self.assertFalse(pin_mgr.is_enabled())
        self.assertFalse(pin_mgr.is_locked())

        with self.assertRaises(ValueError):
            pin_mgr.set_pin("12a")

        st = pin_mgr.set_pin("2580")
        self.assertTrue(st["enabled"])
        self.assertFalse(st["locked"])

        # Stored record must never contain plaintext PIN
        stored = self.db.get_setting(PIN_SETTING_KEY)
        self.assertIsInstance(stored, dict)
        # Compare whole values: a random hex salt/hash can contain "2580" by chance
        self.assertNotIn("2580", [str(v) for v in stored.values()])
        self.assertNotIn("pin", {k.lower() for k in stored})

        # Fresh instance starts locked when PIN is enabled
        fresh = PinLockManager(self.db)
        self.assertTrue(fresh.is_locked())
        with self.assertRaises(ValueError):
            fresh.unlock("0000")
        self.assertTrue(fresh.is_locked())

        unlocked = fresh.unlock("2580")
        self.assertTrue(unlocked["ok"])
        self.assertFalse(fresh.is_locked())

        # Change and disable require current PIN
        with self.assertRaises(ValueError):
            fresh.set_pin("135790", current_pin="9999")
        fresh.set_pin("135790", current_pin="2580")
        self.assertTrue(fresh.verify("135790"))
        fresh.disable_pin("135790")
        self.assertFalse(fresh.is_enabled())

    def test_smart_proxy_parser_and_pool_crud(self) -> None:
        self.assertEqual(normalize_proxy_url("127.0.0.1:7897"), "http://127.0.0.1:7897")
        self.assertEqual(normalize_proxy_url("1.2.3.4:8080:alice:pwd"), "http://alice:pwd@1.2.3.4:8080")

        # Port range + named lines + plain URLs
        mixed = "\n".join(
            [
                "# comment",
                "节点1 | http://127.0.0.1:20001",
                "127.0.0.1:20002-20004",
                "socks5://127.0.0.1:10808",
            ]
        )
        parsed = parse_smart_proxy_text(mixed)
        self.assertEqual(len(parsed), 5)
        self.assertEqual(parsed[0]["name"], "节点1")
        self.assertEqual(parsed[1]["url"], "http://127.0.0.1:20002")
        self.assertEqual(parsed[3]["url"], "http://127.0.0.1:20004")
        self.assertEqual(parsed[4]["url"], "socks5://127.0.0.1:10808")

        # YAML listeners block support
        yaml_block = "listeners:\n  - name: node-a\n    type: mixed\n    port: 20005\n  - name: node-b\n    port: 20006\n"
        parsed_yaml = parse_smart_proxy_text(yaml_block)
        self.assertEqual([(p["name"], p["url"]) for p in parsed_yaml], [
            ("node-a", "http://127.0.0.1:20005"),
            ("node-b", "http://127.0.0.1:20006"),
        ])

        # Pool CRUD + deduplication + profile cleanup on delete
        relays = RelayService(self.paths, self.db)
        res = relays.add_nodes_from_text(mixed)
        self.assertEqual(res["added_count"], 5)
        res_dup = relays.add_nodes_from_text("http://127.0.0.1:20001")
        self.assertEqual(res_dup["added_count"], 0)
        self.assertEqual(res_dup["skipped_duplicate"], 1)

        first_id = res["added"][0]["id"]
        prof = self.profiles.create_profile(name="绑代理测试", relay_id=first_id)
        self.assertTrue(relays.delete_node(first_id))
        self.assertEqual(self.profiles.get_profile(prof["id"])["relay_id"], "")

    def test_network_bucket_separation_for_distinct_exits(self) -> None:
        b1 = resolve_network_bucket({"relay_id": "n1"}, {"id": "n1", "exit_ip": "1.1.1.1"})
        b2 = resolve_network_bucket({"relay_id": "n2"}, {"id": "n2", "exit_ip": "2.2.2.2"})
        b3 = resolve_network_bucket({"relay_id": "n3"}, {"id": "n3", "exit_ip": "1.1.1.1"})
        b_def = resolve_network_bucket({"relay_id": "", "custom_proxy": ""}, None)
        self.assertNotEqual(b1, b2)
        self.assertEqual(b1, b3)
        self.assertEqual(b_def, "default-network")

    def test_updater_semver_mode_assets_zip_safety_and_sha256(self) -> None:
        import hashlib
        import zipfile
        from core.updater import (
            _safe_extract_zip,
            detect_install_mode,
            is_newer_version,
            parse_sha256sums,
            select_release_assets,
        )

        # Semver ordering
        self.assertTrue(is_newer_version("1.0.1", "1.0.0"))
        self.assertTrue(is_newer_version("v1.1.0", "1.0.9"))
        self.assertTrue(is_newer_version("1.0.0", "1.0.0-rc.1"))
        self.assertTrue(is_newer_version("1.0.0", "0.3.0-m1"))
        self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
        self.assertFalse(is_newer_version("0.9.9", "1.0.0"))

        # Install mode detection
        fake_inst = self.tmp_root / "app_installed"
        fake_inst.mkdir()
        (fake_inst / "unins000.exe").write_bytes(b"stub")
        fake_port = self.tmp_root / "app_portable"
        fake_port.mkdir()
        self.assertEqual(detect_install_mode(fake_inst, frozen=False), "source")
        self.assertEqual(detect_install_mode(fake_inst, frozen=True), "installed")
        self.assertEqual(detect_install_mode(fake_port, frozen=True), "portable")

        # Release asset matching by distribution mode
        assets = [
            {"name": "PrismDock-1.1.0-win64-portable.zip", "size": 25000000, "browser_download_url": "https://example.invalid/p.zip"},
            {"name": "PrismDock-1.1.0-win64-setup.exe", "size": 22000000, "browser_download_url": "https://example.invalid/s.exe"},
            {"name": "SHA256SUMS.txt", "size": 256, "browser_download_url": "https://example.invalid/SHA256SUMS.txt"},
        ]
        p_inst = select_release_assets(assets, "installed")
        self.assertEqual(p_inst["preferred"]["name"], "PrismDock-1.1.0-win64-setup.exe")
        self.assertEqual(p_inst["checksums"]["name"], "SHA256SUMS.txt")
        p_port = select_release_assets(assets, "portable")
        self.assertEqual(p_port["preferred"]["name"], "PrismDock-1.1.0-win64-portable.zip")

        # SHA256SUMS parser
        h = hashlib.sha256(b"payload").hexdigest()
        parsed_sums = parse_sha256sums(f"{h}  PrismDock-1.1.0-win64-portable.zip\n")
        self.assertEqual(parsed_sums["prismdock-1.1.0-win64-portable.zip"], h)

        # Safe ZIP extraction skips data/ and rejects Zip Slip
        good_zip = self.tmp_root / "good.zip"
        with zipfile.ZipFile(good_zip, "w") as zf:
            zf.writestr("PrismDock/PrismDock.exe", b"EXE")
            zf.writestr("PrismDock/_internal/app.dat", b"DAT")
            zf.writestr("PrismDock/data/should_skip.db", b"SKIP")
        staged = _safe_extract_zip(good_zip, self.tmp_root / "stage_good")
        self.assertTrue((staged / "PrismDock.exe").is_file())
        self.assertTrue((staged / "_internal" / "app.dat").is_file())
        self.assertFalse((staged / "data" / "should_skip.db").exists())

        evil_zip = self.tmp_root / "evil.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../escape.txt", b"BAD")
        with self.assertRaises(ValueError):
            _safe_extract_zip(evil_zip, self.tmp_root / "stage_evil")

    def test_portable_updater_ps1_replaces_files_and_preserves_data(self) -> None:
        if sys.platform != "win32":
            return
        import subprocess
        from core.updater import UpdateManager

        app = self.tmp_root / "sim_app"
        (app / "_internal").mkdir(parents=True)
        (app / "data" / "plugins" / "custom").mkdir(parents=True)
        (app / "plugins" / "user_drop").mkdir(parents=True)
        (app / "PrismDock.exe").write_bytes(b"OLD_EXE")
        (app / "_internal" / "ver.txt").write_text("1.0.0", encoding="utf-8")
        (app / "data" / "prismdock.db").write_text("KEEP_DB", encoding="utf-8")
        (app / "data" / "plugins" / "custom" / "plugin.py").write_text("KEEP_PLUG", encoding="utf-8")
        (app / "plugins" / "user_drop" / "keep.txt").write_text("KEEP_TOP_PLUGIN", encoding="utf-8")

        stg_root = self.tmp_root / "sim_staging"
        stg = stg_root / "PrismDock"
        (stg / "_internal" / "plugins" / "new_builtin").mkdir(parents=True)
        (stg / "_internal" / "config").mkdir(parents=True)
        (stg / "PrismDock.exe").write_bytes(b"NEW_EXE_v103")
        (stg / "_internal" / "ver.txt").write_text("1.0.3", encoding="utf-8")
        (stg / "_internal" / "plugins" / "new_builtin" / "manifest.json").write_text('{"id":"new"}', encoding="utf-8")
        (stg / "_internal" / "config" / "relay.example.json").write_text("{}", encoding="utf-8")

        logp = self.tmp_root / "sim_update.log"
        ps1 = self.tmp_root / "sim_apply.ps1"
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])
        try:
            script = UpdateManager._build_portable_apply_ps1(
                pid=child.pid,
                staged_dir=stg,
                staging_root=stg_root,
                app_root=app,
                log_path=logp,
            )
            # Prevent actually launching the dummy text bytes as a Win32 executable
            script = script.replace(
                "Start-Process -FilePath $ExeTarget -WorkingDirectory $AppRoot -WindowStyle Normal",
                "Log ('SIM_RELAUNCH_OK: ' + $ExeTarget)",
            )
            ps1.write_text(script, encoding="utf-8-sig")
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((app / "PrismDock.exe").read_bytes(), b"NEW_EXE_v103")
            self.assertEqual((app / "_internal" / "ver.txt").read_text(encoding="utf-8"), "1.0.3")
            # Nested _internal/plugins and _internal/config MUST be updated while top-level plugins/ & data/ stay untouched
            self.assertTrue((app / "_internal" / "plugins" / "new_builtin" / "manifest.json").is_file())
            self.assertTrue((app / "_internal" / "config" / "relay.example.json").is_file())
            self.assertEqual((app / "plugins" / "user_drop" / "keep.txt").read_text(encoding="utf-8"), "KEEP_TOP_PLUGIN")
            self.assertEqual((app / "data" / "prismdock.db").read_text(encoding="utf-8"), "KEEP_DB")
            self.assertEqual((app / "data" / "plugins" / "custom" / "plugin.py").read_text(encoding="utf-8"), "KEEP_PLUG")
            self.assertFalse(stg_root.exists())
            self.assertFalse(ps1.exists())
            self.assertIn("SIM_RELAUNCH_OK", logp.read_text(encoding="utf-8"))
        finally:
            child.wait(timeout=5)

    def test_single_instance_mutex_blocks_duplicate_and_releases(self) -> None:
        from core.single_instance import SingleInstanceGuard

        d1 = self.tmp_root / "inst_d1"
        d2 = self.tmp_root / "inst_d2"
        g1 = SingleInstanceGuard(d1, scope="data_dir")
        g2 = SingleInstanceGuard(d1, scope="data_dir")
        g_other = SingleInstanceGuard(d2, scope="data_dir")
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g2.acquire())
            self.assertTrue(g_other.acquire())
            g1.write_instance_meta(host="127.0.0.1", port=12345)
            meta = g2.read_instance_meta()
            self.assertIsNotNone(meta)
            self.assertEqual(meta["port"], 12345)
            self.assertEqual(meta["activate_token"], g1.activate_token)
        finally:
            g1.release()
            g2.release()
            g_other.release()

        # After release, metadata is cleaned and a fresh instance acquires cleanly
        self.assertFalse((d1 / "instance.json").exists())
        g3 = SingleInstanceGuard(d1, scope="data_dir")
        try:
            self.assertTrue(g3.acquire())
        finally:
            g3.release()

    def test_updater_and_engine_cancel_interrupts_stalled_download_immediately(self) -> None:
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from core.engine_installer import EngineInstaller
        from core.updater import UpdateManager

        release_evt = threading.Event()

        class StalledHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/repos/"):
                    body = json.dumps(
                        {
                            "tag_name": "148.0.7778.215",
                            "assets": [
                                {
                                    "name": "ungoogled-chromium_148.0.7778.215-1.1_windows_x64.zip",
                                    "size": 10 * 1024 * 1024,
                                    "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/slow.zip",
                                }
                            ],
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(10 * 1024 * 1024))
                self.end_headers()
                try:
                    self.wfile.write(b"X" * 196608)
                    self.wfile.flush()
                    # Stall the socket for 15 seconds unless cancelled
                    release_evt.wait(timeout=15.0)
                except OSError:
                    pass

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        class _QuietServer(ThreadingHTTPServer):
            daemon_threads = True

        srv = _QuietServer(("127.0.0.1", 0), StalledHandler)
        port = srv.server_port
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()

        try:
            iso_paths = PrismPaths.from_root(
                repo_root=REPO_ROOT,
                app_root=self.tmp_root / "cancel_app",
                data_dir=self.tmp_root / "cancel_data",
            )
            iso_paths.ensure_dirs()
            relays = RelayService(iso_paths, self.db)
            self.db.set_setting("update_proxy_id", "direct")

            # 1) UpdateManager instant cancel on stalled stream
            upd = UpdateManager(
                iso_paths,
                self.db,
                relays,
                current_version="1.0.0",
                frozen=True,
            )
            upd._status.update(
                {
                    "state": "available",
                    "has_update": True,
                    "latest_version": "1.0.3",
                    "asset_name": "PrismDock-1.0.3-win64-portable.zip",
                    "asset_size": 10 * 1024 * 1024,
                    "asset_url": f"http://127.0.0.1:{port}/slow.zip",
                    "asset_kind": "portable",
                }
            )
            upd.start_download()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and upd.get_status()["downloaded_bytes"] == 0:
                time.sleep(0.02)
            self.assertGreater(upd.get_status()["downloaded_bytes"], 0)

            t0 = time.monotonic()
            cancelled = upd.cancel_download()
            cancel_call_dt = time.monotonic() - t0
            self.assertEqual(cancelled["state"], "available")
            self.assertLess(cancel_call_dt, 0.5)
            assert upd._download_thread is not None
            upd._download_thread.join(timeout=2.5)
            self.assertFalse(upd._download_thread.is_alive(), "Updater worker should abort immediately on cancel")
            self.assertEqual(list(upd.updates_dir.glob("*.part")), [])

            # 2) EngineInstaller instant cancel on stalled stream
            eng_inst = EngineInstaller(
                iso_paths,
                self.db,
                relays,
                api_base=f"http://127.0.0.1:{port}",
                direct_fallback_url=f"http://127.0.0.1:{port}/slow.zip",
            )
            eng_inst.start_install(proxy_id="direct")
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and eng_inst.get_status()["downloaded_bytes"] == 0:
                time.sleep(0.02)
            self.assertGreater(eng_inst.get_status()["downloaded_bytes"], 0)

            t1 = time.monotonic()
            eng_cancelled = eng_inst.cancel_install()
            eng_cancel_dt = time.monotonic() - t1
            self.assertEqual(eng_cancelled["state"], "idle")
            self.assertLess(eng_cancel_dt, 0.5)
            assert eng_inst._worker is not None
            eng_inst._worker.join(timeout=2.5)
            self.assertFalse(eng_inst._worker.is_alive(), "Engine installer worker should abort immediately on cancel")
            dl_dir = iso_paths.engines_dir / "downloads"
            self.assertEqual(list(dl_dir.glob("*.part")), [])
        finally:
            release_evt.set()
            srv.shutdown()
            srv.server_close()

    def test_v120_record_quota_broadcasts_on_quota_recorded(self) -> None:
        from core.runtime import PrismRuntime

        rt = PrismRuntime(
            repo_root=REPO_ROOT,
            app_root=self.tmp_root / "qhook_app",
            data_dir=self.tmp_root / "qhook_data",
        )
        rt.bootstrap(adopt_legacy=False)

        # Install a listener plugin inside data/plugins/
        pdir = rt.paths.data_plugins_dir / "quota_listener"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": "quota-listener",
                    "name": "Quota Listener",
                    "version": "1.0.0",
                    "target_app": "global",
                    "kind": "extension",
                    "entry": "plugin.py",
                    "default_enabled": True,
                }
            ),
            encoding="utf-8",
        )
        (pdir / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class Listener(BasePlugin):\n"
            "    def __init__(self, m):\n"
            "        super().__init__(m)\n"
            "        self.events = []\n"
            "    def on_quota_recorded(self, snap):\n"
            "        self.events.append(snap)\n"
            "    def handle_action(self, action_id, payload, profile=None):\n"
            "        return {'events': self.events}\n"
            "def create_plugin(m): return Listener(m)\n",
            encoding="utf-8",
        )
        rt.plugins.discover_and_load()

        prof = rt.profiles.create_profile(name="Direct Quota Test", engine_id="webview2-embedded")
        # Simulate an app plugin calling context.record_quota(snap) during manual offline refresh
        rt.plugins._context.record_quota(
            {
                "profile_id": prof["id"],
                "app_id": "alpha",
                "plan_name": "Pro",
                "remaining_pct": 88.5,
            }
        )
        res = rt.plugins.dispatch_action("quota-listener", "get", {})
        self.assertEqual(len(res["events"]), 1)
        self.assertEqual(res["events"][0]["profile_id"], prof["id"])
        self.assertEqual(res["events"][0]["remaining_pct"], 88.5)

    def test_v120_encrypted_backup_aes256_gcm_tamper_and_cross_machine_restore(self) -> None:
        from core.backup_manager import decrypt_backup_payload, encrypt_backup_payload
        from core.runtime import PrismRuntime

        # 1. Low-level envelope crypto + wrong password + 1-bit tamper rejection
        blob = encrypt_backup_payload({"schema_version": 1, "hello": "prism"}, "StrongPass!2026")
        hdr, data = decrypt_backup_payload(blob, "StrongPass!2026")
        self.assertEqual(hdr["cipher"], "aes-256-gcm")
        self.assertEqual(data["hello"], "prism")
        with self.assertRaises(ValueError):
            decrypt_backup_payload(blob, "WrongPass!2026")
        tampered = bytearray(blob)
        tampered[-1] ^= 0x01
        with self.assertRaises(ValueError):
            decrypt_backup_payload(bytes(tampered), "StrongPass!2026")

        # 2. Full end-to-end backup on Machine A -> restore onto fresh Machine B
        rt_a = PrismRuntime(
            repo_root=REPO_ROOT,
            app_root=self.tmp_root / "pc_a_app",
            data_dir=self.tmp_root / "pc_a_data",
        )
        rt_a.bootstrap(adopt_legacy=False)
        rt_a.pin_lock.set_pin("1357")
        relay = rt_a.relays.save_node(name="美西-1", url="http://127.0.0.1:7902")
        p1 = rt_a.profiles.create_profile(
            name="主力账号",
            email="main@example.com",
            tags=["主力", "美西"],
            engine_id="webview2-embedded",
            home_url="https://demo.example.com",
            relay_id=relay["id"],
        )
        rt_a.profiles.set_secret(p1["id"], "openapi_key", "sk-secret-abc123")
        rt_a.secrets.set("plugin:demo-p:token", "tok_xyz")
        rt_a.skills.save_user_skill(
            trigger="/brief",
            name="简报",
            target_app="global",
            description="生成简报",
            body="请输出要点。",
        )
        # Drop an installed user plugin with settings.json into Machine A data/plugins
        pdir = rt_a.paths.data_plugins_dir / "demo_p"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": "demo-p",
                    "name": "Demo P",
                    "version": "1.0.0",
                    "target_app": "global",
                    "kind": "extension",
                    "entry": "plugin.py",
                    "default_enabled": True,
                }
            ),
            encoding="utf-8",
        )
        (pdir / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class DemoP(BasePlugin): pass\n"
            "def create_plugin(m): return DemoP(m)\n",
            encoding="utf-8",
        )
        (pdir / "settings.json").write_text('{"custom":"keep_me"}', encoding="utf-8")

        exported = rt_a.backups.export_backup(
            "Migrate#2026",
            include_cookies=True,
            include_plugins=True,
            include_skills=True,
            export_cookies_fn=lambda pid: {
                "cookies": [{"name": "sid", "value": "cookie_val_1", "domain": ".demo.example.com"}]
                if pid == p1["id"]
                else []
            },
        )
        self.assertTrue(exported["ok"])
        bkp_bytes = Path(exported["path"]).read_bytes()
        # Ensure zero plaintext secret leaks in raw backup bytes
        self.assertNotIn(b"sk-secret-abc123", bkp_bytes)
        self.assertNotIn(b"cookie_val_1", bkp_bytes)

        # Fresh Machine B with its own local PIN lock ("2468")
        rt_b = PrismRuntime(
            repo_root=REPO_ROOT,
            app_root=self.tmp_root / "pc_b_app",
            data_dir=self.tmp_root / "pc_b_data",
        )
        rt_b.bootstrap(adopt_legacy=False)
        rt_b.pin_lock.set_pin("2468")

        insp = rt_b.backups.inspect_backup(bkp_bytes, "Migrate#2026")
        self.assertEqual(insp["summary"]["profiles"], 1)
        self.assertEqual(insp["summary"]["relays"], 1)
        self.assertEqual(insp["summary"]["plugins"], 1)
        self.assertEqual(insp["summary"]["cookie_profiles"], 1)

        restored = rt_b.backups.restore_backup(bkp_bytes, "Migrate#2026", mode="replace")
        self.assertTrue(restored["ok"])
        self.assertEqual(restored["restored"]["profiles"], 1)
        self.assertEqual(restored["restored"]["plugins"], 1)
        self.assertEqual(restored["restored"]["cookie_profiles"], 1)

        # Verify data restored cleanly AND Machine B's own PIN ("2468") was NOT overwritten by Machine A's PIN ("1357")
        p1_b = rt_b.profiles.get_profile(p1["id"])
        self.assertIsNotNone(p1_b)
        self.assertEqual(p1_b["tags"], ["主力", "美西"])
        self.assertEqual(rt_b.profiles.get_secret(p1["id"], "openapi_key"), "sk-secret-abc123")
        self.assertEqual(rt_b.secrets.get("plugin:demo-p:token"), "tok_xyz")
        self.assertTrue(rt_b.profiles.has_pending_cookies(p1["id"]))
        self.assertTrue(any(p["id"] == "demo-p" and p["loaded"] for p in rt_b.plugins.list_plugins()))
        self.assertEqual(
            json.loads((rt_b.paths.data_plugins_dir / "demo_p" / "settings.json").read_text(encoding="utf-8"))["custom"],
            "keep_me",
        )
        rt_b.pin_lock.lock()
        self.assertFalse(rt_b.pin_lock.unlock("2468")["locked"])

    def test_v130_ed25519_rfc8032_vectors_and_plugin_signing(self) -> None:
        import base64
        from core.plugin_signing import (
            OFFICIAL_PLUGIN_PUBLIC_KEY_B64,
            ed25519_public_key_from_seed,
            ed25519_sign,
            ed25519_verify,
            generate_ed25519_keypair,
            sign_plugin_package,
            verify_official_plugin_signature,
        )

        # Official public key is embedded and 32 bytes
        self.assertEqual(len(base64.b64decode(OFFICIAL_PLUGIN_PUBLIC_KEY_B64)), 32)

        # RFC 8032 Section 7.1 Test Vector 1 (empty message)
        tv1_seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        tv1_pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        tv1_sig = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        self.assertEqual(ed25519_public_key_from_seed(tv1_seed), tv1_pub)
        self.assertEqual(ed25519_sign(tv1_seed, b""), tv1_sig)
        self.assertTrue(ed25519_verify(tv1_pub, b"", tv1_sig))
        self.assertFalse(ed25519_verify(tv1_pub, b"tampered", tv1_sig))

        # RFC 8032 Section 7.1 Test Vector 2 (1-byte message 0x72)
        tv2_seed = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        tv2_pub = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        tv2_sig = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        self.assertEqual(ed25519_public_key_from_seed(tv2_seed), tv2_pub)
        self.assertEqual(ed25519_sign(tv2_seed, b"\x72"), tv2_sig)
        self.assertTrue(ed25519_verify(tv2_pub, b"\x72", tv2_sig))

        # Plugin package signing & tamper / ID-swap / version-swap rejection
        seed, pub = generate_ed25519_keypair()
        seed_b64 = base64.b64encode(seed).decode("ascii")
        pub_b64 = base64.b64encode(pub).decode("ascii")
        sha = "a" * 64
        sig_b64 = sign_plugin_package(seed_b64, "demo-signed", "1.2.3", sha)
        self.assertTrue(
            verify_official_plugin_signature("demo-signed", "1.2.3", sha, sig_b64, public_key_b64=pub_b64)
        )
        self.assertFalse(
            verify_official_plugin_signature("other-id", "1.2.3", sha, sig_b64, public_key_b64=pub_b64)
        )
        self.assertFalse(
            verify_official_plugin_signature("demo-signed", "1.2.4", sha, sig_b64, public_key_b64=pub_b64)
        )
        self.assertFalse(
            verify_official_plugin_signature("demo-signed", "1.2.3", "b" * 64, sig_b64, public_key_b64=pub_b64)
        )
        self.assertFalse(
            verify_official_plugin_signature("demo-signed", "1.2.3", sha, "not-valid-base64!", public_key_b64=pub_b64)
        )

    def test_v130_modular_desktop_shell_imports(self) -> None:
        from desktop import embedded_cookies, hybrid_shell, tray_controller, win32_helpers

        self.assertTrue(callable(win32_helpers.load_clr_webview2))
        self.assertTrue(callable(win32_helpers.configure_app_ui_webview))
        self.assertTrue(callable(embedded_cookies.export_container_cookies))
        self.assertTrue(callable(embedded_cookies.attach_passive_quota_listener))
        self.assertTrue(hasattr(tray_controller, "TrayController"))
        self.assertIs(hybrid_shell._load_clr_webview2, win32_helpers.load_clr_webview2)
        self.assertTrue(hasattr(hybrid_shell.HybridDesktopShell, "_create_app_icon"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
