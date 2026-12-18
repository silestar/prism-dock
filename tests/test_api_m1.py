"""End-to-end tests for PrismDock M1-2 LocalApiServer (auth, CRUD, plugins, skills)."""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.api_server import LocalApiServer
from core.runtime import PrismRuntime


class _FakeEmbeddedHost:
    def __init__(self) -> None:
        self.running: dict[str, dict] = {}
        self.active_id: str | None = None
        self.visible = False
        self.theme = "dark"
        self.applied_cookies: dict[str, list[dict]] = {}
        self.nav_actions: list[tuple[str, str | None]] = []
        self.popover_visible = False
        self.settings_syncs: list[dict] = []

    def get_status(self) -> dict:
        return {
            "supported": True,
            "visible": self.visible,
            "active_profile_id": self.active_id,
            "running_ids": list(self.running.keys()),
            "suspended_ids": [],
        }

    def is_running(self, profile_id: str) -> bool:
        return profile_id in self.running

    def get_active_profile_id(self) -> str | None:
        return self.active_id

    def get_active_nav_state(self) -> dict:
        if not self.active_id or self.active_id not in self.running:
            return {"current_url": "", "can_go_back": False, "can_go_forward": False}
        entry = self.running[self.active_id]
        return {
            "current_url": entry.get("url", ""),
            "can_go_back": True,
            "can_go_forward": False,
            "relay_label": entry.get("relay_label", ""),
            "timezone_id": entry.get("timezone_id", ""),
        }

    def apply_theme(self, theme: str) -> None:
        self.theme = theme

    def notify_ui_refresh(self) -> None:
        return

    def update_settings(self, **kwargs) -> None:
        self.settings_syncs.append(kwargs)

    def set_popover(
        self,
        *,
        show: bool,
        x: int = 0,
        width: int = 0,
        meter_count: int = 1,
        mode: str = "quota",
        height: int = 0,
    ) -> dict:
        self.popover_visible = bool(show)
        self.popover_mode = mode
        return {"ok": True, "visible": self.popover_visible, "mode": mode}

    def release_background(self) -> dict:
        released = [pid for pid in list(self.running.keys()) if pid != self.active_id]
        for pid in released:
            self.running.pop(pid, None)
        return {"released_count": len(released), "released_ids": released}

    def set_embedded_visible(self, show: bool) -> dict:
        self.visible = bool(show and self.active_id in self.running)
        return {"ok": True, "visible": self.visible}

    def open_profile(self, **kwargs) -> dict:
        pid = kwargs["profile_id"]
        self.running[pid] = kwargs
        self.active_id = pid
        self.visible = True
        if kwargs.get("pending_cookies"):
            self.applied_cookies[pid] = list(kwargs["pending_cookies"])
            if kwargs.get("on_cookies_applied"):
                kwargs["on_cookies_applied"]()
        return {"reused": False, "evicted": None, "active_profile_id": pid, "visible": True}

    def navigate(self, profile_id: str, url: str) -> dict:
        return {"ok": True, "url": url}

    def nav_action(self, action: str, profile_id: str | None = None) -> dict:
        self.nav_actions.append((action, profile_id))
        return {"ok": True, "action": action}

    def apply_cookies(self, profile_id: str, cookies: list[dict]) -> bool:
        if profile_id not in self.running:
            return False
        self.applied_cookies[profile_id] = list(cookies)
        return True

    def export_cookies(self, profile_id: str, *, user_data_dir: str = "", timeout: float = 12.0) -> dict:
        cookies = self.applied_cookies.get(profile_id, [])
        if cookies:
            return {
                "cookies": [
                    {
                        "name": c.get("name", ""),
                        "value": c.get("value", ""),
                        "domain": c.get("domain", ""),
                        "path": c.get("path", "/"),
                        "httpOnly": bool(c.get("http_only", c.get("httpOnly", False))),
                        "secure": bool(c.get("secure", True)),
                    }
                    for c in cookies
                ],
                "source": "live_session",
                "error": "",
            }
        return {"cookies": [], "source": "empty", "error": ""}

    def close_profile(self, profile_id: str) -> bool:
        removed = self.running.pop(profile_id, None) is not None
        if self.active_id == profile_id:
            self.active_id = None
            self.visible = False
        return removed

    def close_all(self) -> int:
        n = len(self.running)
        self.running.clear()
        self.active_id = None
        self.visible = False
        return n


class TestLocalApiServerM1(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.runtime = PrismRuntime(repo_root=REPO_ROOT, data_dir=self.tmp_dir / "data")
        self.runtime.bootstrap(adopt_legacy=False)
        self.mode_events: list[str] = []
        self.fake_embedded = _FakeEmbeddedHost()
        self.server = LocalApiServer(
            self.runtime,
            ui_dir=REPO_ROOT / "ui",
            port=0,
            window_mode_callback=lambda m: (self.mode_events.append(m) or {"ok": True, "mode": m}),
            embedded_host=self.fake_embedded,
        )
        self.base_url = self.server.start()
        self.client = httpx.Client(base_url=self.base_url, trust_env=False, timeout=5.0)
        self.headers = {"X-Prism-Token": self.server.token}

    def tearDown(self) -> None:
        self.client.close()
        self.server.stop()
        self._tmp.cleanup()

    def test_requires_session_token_on_api_and_injects_into_index(self) -> None:
        unauth = self.client.get("/api/bootstrap")
        self.assertEqual(unauth.status_code, 401)

        wrong = self.client.get("/api/bootstrap", headers={"X-Prism-Token": "bad-token"})
        self.assertEqual(wrong.status_code, 401)

        idx = self.client.get("/")
        self.assertEqual(idx.status_code, 200)
        self.assertIn("text/html", idx.headers["content-type"])
        m = re.search(r'<meta name="prism-token" content="([^"]+)">', idx.text)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(m.group(1), self.server.token)

        css = self.client.get("/styles.css")
        self.assertEqual(css.status_code, 200)
        js = self.client.get("/app.js")
        self.assertEqual(js.status_code, 200)

        # topbar.html, popover.html, drawer.html, and tray_menu.html all receive session token injection
        for page in ("/topbar.html", "/popover.html", "/drawer.html", "/tray_menu.html"):
            resp_pg = self.client.get(page)
            self.assertEqual(resp_pg.status_code, 200)
            m_pg = re.search(r'<meta name="prism-token" content="([^"]+)">', resp_pg.text)
            self.assertIsNotNone(m_pg)
            assert m_pg is not None
            self.assertEqual(m_pg.group(1), self.server.token)
        self.assertEqual(self.client.get("/topbar.js").status_code, 200)
        self.assertEqual(self.client.get("/popover.js").status_code, 200)
        self.assertEqual(self.client.get("/drawer_host.js").status_code, 200)
        self.assertEqual(self.client.get("/profile_modal.js").status_code, 200)
        self.assertEqual(self.client.get("/plugin_center.js").status_code, 200)
        self.assertEqual(self.client.get("/settings_modal.js").status_code, 200)

        tray_act = self.client.post("/api/embedded/tray-action", headers=self.headers, json={"action": "show"})
        self.assertEqual(tray_act.status_code, 200)
        self.assertTrue(tray_act.json()["ok"])

    def test_bootstrap_settings_and_window_mode(self) -> None:
        r = self.client.get("/api/bootstrap", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["settings"]["theme"], "system")
        self.assertEqual(data["max_concurrent"], 4)
        self.assertEqual(data["same_network_max_concurrent"], 1)
        self.assertTrue(data["settings"]["bg_suspend_enabled"])
        self.assertTrue(data["settings"]["minimize_to_tray"])

        upd = self.client.put(
            "/api/settings",
            headers=self.headers,
            json={
                "theme": "light",
                "max_concurrent": 3,
                "update_proxy_id": "custom",
                "update_custom_proxy": "http://127.0.0.1:7897",
            },
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["settings"]["theme"], "light")
        self.assertEqual(upd.json()["settings"]["update_proxy_id"], "custom")
        self.assertEqual(upd.json()["settings"]["update_custom_proxy"], "http://127.0.0.1:7897")
        self.assertEqual(self.runtime.sessions.max_concurrent, 3)

        # Capabilities report false when proxy-pool / skill-studio are not installed
        self.assertEqual(data["capabilities"], {"proxy_pool": False, "skill_studio": False})

        # Profile with legacy relay_id safely flags relay_plugin_missing & blocks direct leak
        legacy_p = self.runtime.profiles.create_profile(
            name="原绑代理池号",
            engine_id="webview2-embedded",
            app_id="",
            home_url="https://example.com",
            relay_id="old-node-1",
        )
        boot2 = self.client.get("/api/bootstrap", headers=self.headers).json()
        p_item = next(x for x in boot2["profiles"] if x["id"] == legacy_p["id"])
        self.assertTrue(p_item["relay_plugin_missing"])
        blk = self.client.post(
            "/api/embedded/open",
            headers=self.headers,
            json={"profile_id": legacy_p["id"], "preflight": True},
        )
        self.assertEqual(blk.status_code, 200)
        self.assertTrue(blk.json()["blocked"])
        self.assertEqual(blk.json().get("missing_plugin"), "proxy-pool")

        mode = self.client.post("/api/window/mode", headers=self.headers, json={"mode": "dock"})
        self.assertEqual(mode.status_code, 200)
        self.assertEqual(self.mode_events, ["dock"])

    def test_profile_crud_dpapi_secret_and_cache_prune(self) -> None:
        created_resp = self.client.post(
            "/api/profiles",
            headers=self.headers,
            json={
                "name": "API 测试身份",
                "email": "api@example.com",
                "apps": ["alpha", "beta"],
                "lang": "en-US",
                "api_key": "pk_secret_api_key_xyz789",
            },
        )
        self.assertEqual(created_resp.status_code, 201)
        prof = created_resp.json()["profile"]
        pid = prof["id"]
        self.assertTrue(prof["has_api_key"])
        # Plaintext API key must never be echoed back over HTTP
        self.assertNotIn("pk_secret_api_key_xyz789", created_resp.text)
        self.assertTrue(prof["api_key_masked"].startswith("pk_s"))

        # Add fake regenerable cache and prune via API
        cache_blob = Path(prof["browser_data_path"]) / "Default" / "Cache" / "c1.bin"
        cache_blob.parent.mkdir(parents=True, exist_ok=True)
        cache_blob.write_bytes(b"A" * 65536)

        prune = self.client.post(f"/api/profiles/{pid}/prune-cache", headers=self.headers, json={})
        self.assertEqual(prune.status_code, 200)
        self.assertGreaterEqual(prune.json()["freed_bytes"], 65536)

        # Delete record
        dele = self.client.delete(f"/api/profiles/{pid}?delete_files=true", headers=self.headers)
        self.assertEqual(dele.status_code, 200)
        self.assertTrue(dele.json()["deleted"])

    def test_plugins_and_skills_endpoints(self) -> None:
        tog = self.client.post(
            "/api/plugins/example-reference/toggle",
            headers=self.headers,
            json={"enabled": True},
        )
        self.assertEqual(tog.status_code, 200)
        self.assertTrue(tog.json()["plugin"]["loaded"])

        panels = self.client.get("/api/plugins/panels", headers=self.headers)
        self.assertEqual(panels.status_code, 200)
        panel_ids = {p["plugin_id"] for p in panels.json()["panels"]}
        self.assertIn("example-reference", panel_ids)

        act = self.client.post(
            "/api/plugins/example-reference/action",
            headers=self.headers,
            json={"action_id": "ping", "payload": {"k": 1}},
        )
        self.assertEqual(act.status_code, 200)
        self.assertTrue(act.json()["result"]["ok"])

        sk_create = self.client.post(
            "/api/skills",
            headers=self.headers,
            json={
                "trigger": "/api-test",
                "name": "API 测试技能",
                "target_app": "alpha",
                "body": "执行测试规范",
            },
        )
        self.assertEqual(sk_create.status_code, 201)
        sk_id = sk_create.json()["skill"]["id"]

        sk_del = self.client.delete(f"/api/skills/{sk_id}", headers=self.headers)
        self.assertEqual(sk_del.status_code, 200)
        self.assertTrue(sk_del.json()["deleted"])

    def _install_mock_alpha_plugin(self, version: str = "1.1.0") -> bytes:
        import io
        import json
        import zipfile

        buf = io.BytesIO()
        manifest = {
            "id": "app-alpha",
            "name": "Alpha App",
            "version": version,
            "min_prismdock_version": "1.1.0",
            "target_app": "alpha",
            "kind": "app",
            "badge": "ALPHA",
            "color": "#38bdf8",
            "home_url": "https://alpha.example.com",
            "cookie_domains": ["alpha.example.com"],
            "quota_url_patterns": ["alpha.example.com/api/summary"],
            "supports_metrics": True,
            "sort_metrics": [{"id": "remaining_score", "label": "🔋 剩余指标高 → 低", "direction": "desc"}],
            "permissions": ["profiles:read", "metrics:write"],
            "entry": "plugin.py",
            "default_enabled": True,
        }
        code = (
            "import json\n"
            "from core.plugin_system import BasePlugin\n"
            "class AlphaPlugin(BasePlugin):\n"
            "    def parse_response(self, profile_id, url, status, body_text):\n"
            "        if status != 200 or 'alpha.example.com/api/summary' not in url:\n"
            "            return None\n"
            "        d = json.loads(body_text)\n"
            "        used_pct = float(d.get('used_pct', 0))\n"
            "        rem_pct = round(max(0.0, 100.0 - used_pct), 1)\n"
            "        return {\n"
            "            'profile_id': profile_id,\n"
            "            'app_id': 'alpha',\n"
            "            'plan_name': d.get('plan', 'Alpha Pro'),\n"
            "            'remaining_pct': rem_pct,\n"
            "            'extra': {'meters': [{'key': 'daily', 'label': '日指标', 'used_pct': used_pct, 'remaining_pct': rem_pct, 'value_text': f'已使用 {used_pct:g}%', 'short_value': f'已用 {used_pct:g}%'}]},\n"
            "        }\n"
            "def create_plugin(m): return AlphaPlugin(m)\n"
        )
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("app-alpha/manifest.json", json.dumps(manifest))
            zf.writestr("app-alpha/plugin.py", code)
        return buf.getvalue()

    def test_embedded_webview2_api_flow(self) -> None:
        import base64

        # Zero bundled app plugins initially; generic web container works out of the box!
        apps_before = self.client.get("/api/apps", headers=self.headers).json()["apps"]
        self.assertEqual(apps_before, [])

        # Generic web container cookie preview auto-filters by root domain of home_url
        gen_cookies = '[{"name":"web_tok","value":"1","domain":".app.example.com"},{"name":"bad","value":"x","domain":".other.net"}]'
        gen_prev = self.client.post(
            "/api/cookies/preview",
            headers=self.headers,
            json={"app_id": "", "home_url": "https://portal.example.com/login", "raw_cookies": gen_cookies},
        )
        self.assertEqual(gen_prev.status_code, 200)
        self.assertEqual(gen_prev.json()["matched_count"], 1)
        self.assertEqual(gen_prev.json()["allowed_domains"], ["example.com"])

        # Hot-install mock app-alpha plugin via ZIP upload API
        zip_bytes = self._install_mock_alpha_plugin("1.1.0")
        inst = self.client.post(
            "/api/plugins/install",
            headers=self.headers,
            json={"zip_base64": base64.b64encode(zip_bytes).decode("ascii"), "filename": "app-alpha-1.1.0.zip"},
        )
        self.assertEqual(inst.status_code, 200)
        self.assertTrue(inst.json()["installed"])

        apps_resp = self.client.get("/api/apps", headers=self.headers)
        self.assertEqual(apps_resp.status_code, 200)
        self.assertEqual({a["target_app"] for a in apps_resp.json()["apps"]}, {"alpha"})

        # Cookie preview auto-filters unrelated domains for installed app plugin
        mixed_cookies = '[{"name":"al_tok","value":"123","domain":".alpha.example.com"},{"name":"bad","value":"x","domain":".other.com"}]'
        prev = self.client.post(
            "/api/cookies/preview",
            headers=self.headers,
            json={"app_id": "alpha", "raw_cookies": mixed_cookies},
        )
        self.assertEqual(prev.status_code, 200)
        self.assertEqual(prev.json()["matched_count"], 1)
        self.assertEqual(prev.json()["skipped_count"], 1)

        # Create single-app embedded profile with domain-filtered cookies queued in DPAPI
        created_res = self.client.post(
            "/api/profiles",
            headers=self.headers,
            json={
                "name": "内置单窗测试号",
                "engine_id": "webview2-embedded",
                "app_id": "alpha",
                "tags": "主力, 测试",
                "raw_cookies": mixed_cookies,
            },
        )
        self.assertEqual(created_res.status_code, 201)
        created = created_res.json()["profile"]
        pid = created["id"]
        self.assertEqual(created["app_id"], "alpha")
        self.assertEqual(created["apps"], ["alpha"])
        self.assertEqual(created["tags"], ["主力", "测试"])
        self.assertTrue(created["has_pending_cookies"])

        opened = self.client.post(
            "/api/embedded/open",
            headers=self.headers,
            json={"profile_id": pid, "preflight": False},
        )
        self.assertEqual(opened.status_code, 200)
        self.assertTrue(opened.json()["launched"])
        self.assertEqual(self.fake_embedded.active_id, pid)
        self.assertTrue(self.fake_embedded.visible)
        # Pending cookies were injected on open and popped from DPAPI
        self.assertEqual(len(self.fake_embedded.applied_cookies[pid]), 1)
        self.assertFalse(self.runtime.profiles.has_pending_cookies(pid))

        # Exporting cookies returns standard JSON array + HTTP header format for migration
        exp = self.client.post(
            f"/api/profiles/{pid}/cookies/export",
            headers=self.headers,
            json={"scope": "app"},
        )
        self.assertEqual(exp.status_code, 200)
        exp_data = exp.json()
        self.assertEqual(exp_data["count"], 1)
        self.assertEqual(exp_data["source"], "live_session")
        self.assertIn("al_tok", exp_data["cookies_json"])
        self.assertEqual(exp_data["header_str"], "al_tok=123")

        # Simulate passive metric capture -> populates presentation & topbar_status live!
        cb = self.fake_embedded.running[pid]["on_passive_response"]
        hit = cb(
            pid,
            "alpha",
            "https://alpha.example.com/api/summary",
            200,
            '{"plan":"Alpha Pro","used_pct":20}',
        )
        self.assertTrue(hit)

        emb_state = self.client.get("/api/embedded/state", headers=self.headers)
        self.assertEqual(emb_state.status_code, 200)
        st = emb_state.json()
        self.assertEqual(st["profile"]["app_id"], "alpha")
        self.assertEqual(st["profile"]["latest_quota"]["remaining_pct"], 80.0)
        self.assertTrue(st["profile"]["presentation"]["topbar_status"]["visible"])
        self.assertTrue(st["can_go_back"])

        # Topbar nav action routes cleanly
        act = self.client.post("/api/embedded/action", headers=self.headers, json={"action": "home"})
        self.assertEqual(act.status_code, 200)
        self.assertEqual(self.fake_embedded.nav_actions[-1][0], "home")

        # Switching to modal hides embedded view cleanly
        hide = self.client.post("/api/embedded/view", headers=self.headers, json={"show": False})
        self.assertEqual(hide.status_code, 200)
        self.assertFalse(hide.json()["visible"])

        # Theme sync hits native host
        th = self.client.post("/api/embedded/theme", headers=self.headers, json={"theme": "light"})
        self.assertEqual(th.status_code, 200)
        self.assertEqual(self.fake_embedded.theme, "light")

        # Closing releases embedded session
        closed = self.client.post("/api/embedded/close", headers=self.headers, json={"profile_id": pid})
        self.assertEqual(closed.status_code, 200)
        self.assertTrue(closed.json()["closed"])
        self.assertFalse(self.fake_embedded.is_running(pid))

    def test_pin_lock_proxy_crud_popover_and_maintenance_api(self) -> None:
        # 1. PIN Lock API never exposes hash in public settings
        s_pin = self.client.post("/api/pin/set", headers=self.headers, json={"new_pin": "6789"})
        self.assertEqual(s_pin.status_code, 200)
        self.assertTrue(s_pin.json()["enabled"])

        pub_settings = self.client.get("/api/settings", headers=self.headers).json()
        self.assertNotIn("pin_lock_record", pub_settings)

        locked = self.client.post("/api/pin/lock", headers=self.headers, json={})
        self.assertEqual(locked.status_code, 200)
        self.assertTrue(locked.json()["locked"])

        bad_unlock = self.client.post("/api/pin/unlock", headers=self.headers, json={"pin": "0000"})
        self.assertEqual(bad_unlock.status_code, 400)

        ok_unlock = self.client.post("/api/pin/unlock", headers=self.headers, json={"pin": "6789"})
        self.assertEqual(ok_unlock.status_code, 200)
        self.assertFalse(ok_unlock.json()["locked"])

        dis_pin = self.client.post("/api/pin/disable", headers=self.headers, json={"current_pin": "6789"})
        self.assertEqual(dis_pin.status_code, 200)
        self.assertFalse(dis_pin.json()["enabled"])

        # 2. Universal Proxy CRUD & Batch Import
        added = self.client.post(
            "/api/relays",
            headers=self.headers,
            json={"name": "测试节点", "url": "127.0.0.1:18888", "probe": False},
        )
        self.assertEqual(added.status_code, 201)
        nid = added.json()["node"]["id"]
        self.assertEqual(added.json()["node"]["url"], "http://127.0.0.1:18888")

        batch = self.client.post(
            "/api/relays/batch",
            headers=self.headers,
            json={"text": "节点A | 127.0.0.1:18889\n127.0.0.1:18890-18891", "probe": False},
        )
        self.assertEqual(batch.status_code, 200)
        self.assertEqual(batch.json()["added_count"], 3)

        dele = self.client.delete(f"/api/relays/{nid}", headers=self.headers)
        self.assertEqual(dele.status_code, 200)
        self.assertTrue(dele.json()["deleted"])

        # 3. Popover, Release Background & Prune All
        pop = self.client.post("/api/embedded/popover", headers=self.headers, json={"show": True, "x": 180})
        self.assertEqual(pop.status_code, 200)
        self.assertTrue(self.fake_embedded.popover_visible)

        rel_bg = self.client.post("/api/embedded/release-background", headers=self.headers, json={})
        self.assertEqual(rel_bg.status_code, 200)
        self.assertIn("released_count", rel_bg.json())

        prune_all = self.client.post("/api/storage/prune-all", headers=self.headers, json={})
        self.assertEqual(prune_all.status_code, 200)
        self.assertIn("freed_mb", prune_all.json())

    def test_close_action_and_online_updater_api(self) -> None:
        import hashlib
        import io
        import json as _json
        import threading
        import time
        import zipfile
        from http.server import BaseHTTPRequestHandler, HTTPServer

        # 1. close_action (tray / taskbar / exit) syncs minimize_to_tray + shell callback
        r1 = self.client.put("/api/settings", headers=self.headers, json={"close_action": "taskbar"})
        self.assertEqual(r1.status_code, 200)
        s1 = r1.json()["settings"]
        self.assertEqual(s1["close_action"], "taskbar")
        self.assertFalse(s1["minimize_to_tray"])
        self.assertEqual(self.fake_embedded.settings_syncs[-1]["close_action"], "taskbar")

        r2 = self.client.put("/api/settings", headers=self.headers, json={"close_action": "exit"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["settings"]["close_action"], "exit")

        bad = self.client.put("/api/settings", headers=self.headers, json={"close_action": "invalid"})
        self.assertEqual(bad.status_code, 400)

        # 2. Local mock GitHub Releases server for offline end-to-end updater test
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("PrismDock/PrismDock.exe", b"FAKE_NEW_EXE_v9")
        zip_bytes = buf.getvalue()
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        mode_box = {"mode": "404"}

        class MockGH(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):  # noqa: N802
                if self.path.endswith("/releases/latest"):
                    if mode_box["mode"] == "404":
                        self.send_response(404)
                        self.end_headers()
                        return
                    host, port = self.server.server_address
                    base = f"http://{host}:{port}"
                    payload = {
                        "tag_name": "v9.9.9",
                        "name": "PrismDock v9.9.9",
                        "body": "- Online update smoke test release",
                        "html_url": "https://github.com/silestar/prism-dock/releases/tag/v9.9.9",
                        "published_at": "2026-12-15T06:00:00Z",
                        "assets": [
                            {
                                "name": "PrismDock-9.9.9-win64-portable.zip",
                                "size": len(zip_bytes),
                                "browser_download_url": f"{base}/dl/PrismDock-9.9.9-win64-portable.zip",
                            },
                            {
                                "name": "SHA256SUMS.txt",
                                "size": 120,
                                "browser_download_url": f"{base}/dl/SHA256SUMS.txt",
                            },
                        ],
                    }
                    raw = _json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                elif self.path.endswith("/SHA256SUMS.txt"):
                    raw = f"{zip_sha}  PrismDock-9.9.9-win64-portable.zip\n".encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                elif self.path.endswith(".zip"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

        gh_srv = HTTPServer(("127.0.0.1", 0), MockGH)
        gh_thread = threading.Thread(target=gh_srv.serve_forever, daemon=True)
        gh_thread.start()
        try:
            gh_port = gh_srv.server_address[1]
            self.runtime.updater.api_base = f"http://127.0.0.1:{gh_port}"
            self.runtime.db.set_setting("update_proxy_id", "direct")

            # 404 (no release published yet) handled gracefully as up_to_date
            chk_empty = self.client.post("/api/updater/check", headers=self.headers, json={})
            self.assertEqual(chk_empty.status_code, 200)
            self.assertEqual(chk_empty.json()["state"], "up_to_date")
            self.assertTrue(chk_empty.json()["no_release_yet"])

            # Publish mock v9.9.9 release -> detect, download, verify SHA-256
            mode_box["mode"] = "release"
            chk = self.client.post("/api/updater/check", headers=self.headers, json={})
            self.assertEqual(chk.status_code, 200)
            st = chk.json()
            self.assertEqual(st["state"], "available")
            self.assertTrue(st["has_update"])
            self.assertEqual(st["latest_version"], "9.9.9")

            dl = self.client.post("/api/updater/download", headers=self.headers, json={})
            self.assertEqual(dl.status_code, 200)

            deadline = time.time() + 5.0
            final_st = dl.json()
            while time.time() < deadline and final_st["state"] == "downloading":
                time.sleep(0.05)
                final_st = self.client.get("/api/updater/status", headers=self.headers).json()

            self.assertEqual(final_st["state"], "ready")
            self.assertTrue(final_st["sha256_verified"])
            self.assertEqual(final_st["sha256"], zip_sha)

            # In source mode, apply returns graceful non-destructive message
            applied = self.client.post("/api/updater/apply", headers=self.headers, json={})
            self.assertEqual(applied.status_code, 200)
            self.assertTrue(applied.json()["source_mode"])
            self.assertFalse(applied.json()["applied"])
        finally:
            gh_srv.shutdown()
            gh_srv.server_close()

    def test_single_instance_internal_activate_wakeup(self) -> None:
        from core.single_instance import SingleInstanceGuard

        woken: list[bool] = []
        d_dir = Path(self.tmp_dir.name) / "si_data"
        g1 = SingleInstanceGuard(d_dir, scope="data_dir")
        g2 = SingleInstanceGuard(d_dir, scope="data_dir")
        self.assertTrue(g1.acquire())
        self.assertFalse(g2.acquire())

        try:
            self.server.activate_token = g1.activate_token
            self.server.activate_callback = lambda: woken.append(True)
            g1.write_instance_meta(host=self.server.host, port=self.server.port)

            # Wrong or missing token is rejected with 401
            bad = self.client.post("/api/internal/activate", headers={"X-Prism-Activate": "wrong"}, json={})
            self.assertEqual(bad.status_code, 401)
            self.assertEqual(woken, [])

            # Secondary guard wakes up the primary server cleanly
            res = g2.notify_existing(retries=1)
            self.assertTrue(res["notified"])
            self.assertEqual(woken, [True])
        finally:
            g1.release()
            g2.release()

    def test_private_data_plugin_ui_mount_and_quota_hook(self) -> None:
        # Create an isolated dummy plugin inside data/plugins/ to test generic SDK v2
        pdir = self.runtime.paths.data_plugins_dir / "demo_priv_ext"
        (pdir / "ui").mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(
            '{"id":"demo-priv-ext","name":"Demo Priv Ext","version":"0.1.0","target_app":"global",'
            '"kind":"extension","entry":"plugin.py","ui_entry":"ui/index.html","ui_label":"Demo UI",'
            '"default_enabled":true}',
            encoding="utf-8",
        )
        (pdir / "ui" / "index.html").write_text(
            "<!doctype html><html><head><title>Demo</title></head><body>OK</body></html>",
            encoding="utf-8",
        )
        (pdir / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class DemoExt(BasePlugin):\n"
            "    def __init__(self, m):\n"
            "        super().__init__(m)\n"
            "        self.seen_quotas = []\n"
            "    def on_quota_recorded(self, snap):\n"
            "        self.seen_quotas.append(snap)\n"
            "    def handle_action(self, action_id, payload, profile=None):\n"
            "        return {'count': len(self.seen_quotas), 'has_secrets': self.context.secrets is not None}\n"
            "def create_plugin(m): return DemoExt(m)\n",
            encoding="utf-8",
        )

        self.runtime.plugins.discover_and_load()
        plist = self.client.get("/api/plugins", headers=self.headers).json()["plugins"]
        meta = next((x for x in plist if x["id"] == "demo-priv-ext"), None)
        self.assertIsNotNone(meta)
        self.assertTrue(meta["is_private"])
        self.assertEqual(meta["ui_entry"], "ui/index.html")

        # Plugin UI asset serves with injected token and blocks path traversal
        ui_resp = self.client.get("/plugin-ui/demo-priv-ext/ui/index.html")
        self.assertEqual(ui_resp.status_code, 200)
        self.assertIn(self.server.token, ui_resp.text)
        self.assertIn("demo-priv-ext", ui_resp.text)
        trav = self.client.get("/plugin-ui/demo-priv-ext/../../prismdock.db")
        self.assertEqual(trav.status_code, 404)

        # Install mock alpha app plugin so passive capture triggers on_quota_recorded on private plugin
        import base64

        self.client.post(
            "/api/plugins/install",
            headers=self.headers,
            json={"zip_base64": base64.b64encode(self._install_mock_alpha_plugin("1.1.0")).decode("ascii")},
        )
        prof = self.runtime.profiles.create_profile(name="SDK Hook Test", engine_id="webview2-embedded", app_id="alpha")
        self.runtime.plugins.dispatch_response(
            prof["id"],
            ["alpha"],
            "https://alpha.example.com/api/summary",
            200,
            '{"plan":"Alpha Pro","used_pct":25}',
        )
        act = self.client.post(
            "/api/plugins/demo-priv-ext/action",
            headers=self.headers,
            json={"action_id": "check", "payload": {}},
        )
        self.assertEqual(act.status_code, 200)
        self.assertEqual(act.json()["result"]["count"], 1)
        self.assertTrue(act.json()["result"]["has_secrets"])

    def test_engine_auto_installer_and_register_local_path(self) -> None:
        import io
        import threading
        import time
        import zipfile
        from http.server import BaseHTTPRequestHandler, HTTPServer

        # Use an isolated app_root inside self.tmp_dir so tests never touch real engines/
        iso_root = self.tmp_dir / "iso_app"
        iso_rt = PrismRuntime(repo_root=REPO_ROOT, app_root=iso_root, data_dir=iso_root / "data")
        iso_rt.bootstrap(adopt_legacy=False)
        iso_srv = LocalApiServer(iso_rt, ui_dir=REPO_ROOT / "ui", port=0)
        iso_url = iso_srv.start()
        iso_headers = {"X-Prism-Token": iso_srv.token}

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("ungoogled-chromium_148/chrome.exe", b"MZ_FAKE_CHROME")
        zip_bytes = buf.getvalue()

        class MockEngGH(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):  # noqa: N802
                if self.path.endswith(".zip"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                else:
                    # Simulate 403 rate limit on API so installer exercises zero-rate-limit direct fallback!
                    self.send_response(403)
                    self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), MockEngGH)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            iso_rt.engine_installer.api_base = f"http://127.0.0.1:{port}"
            iso_rt.engine_installer.direct_fallback_url = f"http://127.0.0.1:{port}/ungoogled.zip"
            iso_rt.db.set_setting("update_proxy_id", "direct")

            with httpx.Client(base_url=iso_url, trust_env=False, timeout=5.0) as iclient:
                res = iclient.post("/api/engines/install", headers=iso_headers, json={})
                self.assertEqual(res.status_code, 200)

                deadline = time.time() + 5.0
                st = res.json()
                while time.time() < deadline and st["state"] in ("resolving", "downloading", "extracting"):
                    time.sleep(0.05)
                    st = iclient.get("/api/engines/install/status", headers=iso_headers).json()

                self.assertEqual(st["state"], "installed", st)
                self.assertTrue(Path(st["executable_path"]).is_file())
                self.assertTrue(iso_rt.engines.get("fingerprint-chromium").is_available())

                # Test manual local path registration too
                alt_exe = self.tmp_dir / "custom_chrome.exe"
                alt_exe.write_bytes(b"MZ_ALT")
                reg = iclient.post(
                    "/api/engines/register-path",
                    headers=iso_headers,
                    json={"path": str(alt_exe)},
                )
                self.assertEqual(reg.status_code, 200)
                self.assertEqual(Path(reg.json()["executable_path"]), alt_exe.resolve())
        finally:
            srv.shutdown()
            srv.server_close()
            iso_srv.stop()

    def test_drawer_hook_tab_and_box_modes_and_layout_persistence(self) -> None:
        # 1. Standalone drawer page serves with injected token
        dr = self.client.get("/drawer.html")
        self.assertEqual(dr.status_code, 200)
        self.assertIn(self.server.token, dr.text)
        dh = self.client.get("/drawer_host.js")
        self.assertEqual(dh.status_code, 200)

        # 2. Embedded 3-pane layout API persists sidebar_open & drawer_pinned
        lay = self.client.post(
            "/api/embedded/layout",
            headers=self.headers,
            json={"sidebar_open": False, "drawer_open": True, "drawer_pinned": True},
        )
        self.assertEqual(lay.status_code, 200)
        self.assertFalse(lay.json()["sidebar_open"])
        self.assertTrue(lay.json()["drawer_open"])
        self.assertTrue(lay.json()["drawer_pinned"])
        cfg = self.client.get("/api/settings", headers=self.headers).json()
        self.assertFalse(cfg["embedded_sidebar_open"])
        self.assertTrue(cfg["embedded_drawer_pinned"])

        # 3. Custom plugins can choose drawer_mode="tab" or drawer_mode="box" freely
        p_tab = self.runtime.paths.data_plugins_dir / "demo_tab_plug"
        (p_tab / "ui").mkdir(parents=True, exist_ok=True)
        (p_tab / "manifest.json").write_text(
            '{"id":"demo-tab-plug","name":"Tab Plug","version":"0.1.0","target_app":"global",'
            '"entry":"plugin.py","drawer_entry":"ui/d.html","drawer_mode":"tab","drawer_label":"MyTab","default_enabled":true}',
            encoding="utf-8",
        )
        (p_tab / "ui" / "d.html").write_text("<html><head></head><body>TAB</body></html>", encoding="utf-8")
        (p_tab / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class P(BasePlugin): pass\n"
            "def create_plugin(m): return P(m)\n",
            encoding="utf-8",
        )

        p_box = self.runtime.paths.data_plugins_dir / "demo_box_plug"
        (p_box / "ui").mkdir(parents=True, exist_ok=True)
        (p_box / "manifest.json").write_text(
            '{"id":"demo-box-plug","name":"Box Plug","version":"0.1.0","target_app":"global",'
            '"entry":"plugin.py","drawer_entry":"ui/b.html","drawer_mode":"box","drawer_height":180,"default_enabled":true}',
            encoding="utf-8",
        )
        (p_box / "ui" / "b.html").write_text("<html><head></head><body>BOX</body></html>", encoding="utf-8")
        (p_box / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class P(BasePlugin): pass\n"
            "def create_plugin(m): return P(m)\n",
            encoding="utf-8",
        )

        self.runtime.plugins.discover_and_load()
        panels = self.client.get("/api/plugins/panels", headers=self.headers).json()["panels"]
        by_id = {p["plugin_id"]: p for p in panels}
        self.assertEqual(by_id["demo-tab-plug"]["drawer_mode"], "tab")
        self.assertEqual(by_id["demo-tab-plug"]["drawer_entry"], "ui/d.html")
        self.assertEqual(by_id["demo-tab-plug"]["drawer_label"], "MyTab")
        self.assertEqual(by_id["demo-box-plug"]["drawer_mode"], "box")
        self.assertEqual(by_id["demo-box-plug"]["drawer_height"], 180)
        # Custom drawer HTML serves with injected token & plugin id
        d_html = self.client.get("/plugin-ui/demo-tab-plug/ui/d.html")
        self.assertEqual(d_html.status_code, 200)
        self.assertIn(self.server.token, d_html.text)

    def test_v110_plugin_hot_installer_online_update_and_security(self) -> None:
        import base64
        import hashlib
        import io
        import json
        import threading
        import zipfile
        from http.server import BaseHTTPRequestHandler, HTTPServer

        # 1. Zip Slip security check rejects malicious traversal archive
        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, "w") as zf:
            zf.writestr("../escape.txt", b"evil")
            zf.writestr("manifest.json", '{"id":"evil","name":"Evil","version":"1.0.0","entry":"plugin.py"}')
        bad_res = self.client.post(
            "/api/plugins/install",
            headers=self.headers,
            json={"zip_base64": base64.b64encode(bad_buf.getvalue()).decode("ascii")},
        )
        self.assertEqual(bad_res.status_code, 400)

        # 2. Install v1.1.0, write user settings.json, then online-update to v1.2.0 via mock registry
        zip_v1 = self._install_mock_alpha_plugin("1.1.0")
        zip_v2 = self._install_mock_alpha_plugin("1.2.0")
        sha_v2 = hashlib.sha256(zip_v2).hexdigest()

        inst1 = self.client.post(
            "/api/plugins/install",
            headers=self.headers,
            json={"zip_base64": base64.b64encode(zip_v1).decode("ascii")},
        )
        self.assertEqual(inst1.status_code, 200)
        user_settings = self.runtime.paths.data_plugins_dir / "app-alpha" / "settings.json"
        user_settings.write_text('{"keep":"yes"}', encoding="utf-8")

        class _StoreHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/registry.json":
                    body = json.dumps(
                        {
                            "schema_version": 1,
                            "plugins": [
                                {
                                    "id": "app-alpha",
                                    "name": "Alpha App",
                                    "version": "1.2.0",
                                    "min_prismdock_version": "1.1.0",
                                    "target_app": "alpha",
                                    "kind": "app",
                                    "verified": True,
                                    "archive": "app-alpha-1.2.0.zip",
                                    "sha256": sha_v2,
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
                if self.path == "/app-alpha-1.2.0.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(zip_v2)))
                    self.end_headers()
                    self.wfile.write(zip_v2)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        srv = HTTPServer(("127.0.0.1", 0), _StoreHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            reg_save = self.client.put(
                "/api/plugins/registries",
                headers=self.headers,
                json={"registries": [{"id": "local-test", "name": "Local Test Store", "url": f"http://127.0.0.1:{port}/registry.json", "enabled": True}]},
            )
            self.assertEqual(reg_save.status_code, 200)

            chk = self.client.post("/api/plugins/check-updates", headers=self.headers, json={"proxy_id": "direct"})
            self.assertEqual(chk.status_code, 200)
            upds = chk.json()["updates_available"]
            self.assertEqual(len(upds), 1)
            self.assertEqual(upds[0]["version"], "1.2.0")

            # One-click online upgrade preserves settings.json and updates version hot!
            upd_res = self.client.post(
                "/api/plugins/install",
                headers=self.headers,
                json={"url": upds[0]["download_url"], "sha256": upds[0]["sha256"], "proxy_id": "direct"},
            )
            self.assertEqual(upd_res.status_code, 200)
            self.assertTrue(upd_res.json()["upgraded"])
            self.assertEqual(upd_res.json()["plugin"]["version"], "1.2.0")
            self.assertEqual(json.loads(user_settings.read_text(encoding="utf-8"))["keep"], "yes")

            # Cannot uninstall built-in example-reference; CAN uninstall user-installed app-alpha
            forbid = self.client.delete("/api/plugins/example-reference", headers=self.headers)
            self.assertEqual(forbid.status_code, 403)

            # Create profile bound to alpha, then uninstall alpha -> graceful app_plugin_missing state
            bound = self.runtime.profiles.create_profile(name="已绑Alpha", engine_id="webview2-embedded", app_id="alpha")
            uninst = self.client.delete("/api/plugins/app-alpha", headers=self.headers)
            self.assertEqual(uninst.status_code, 200)
            self.assertTrue(uninst.json()["uninstalled"])

            boot = self.client.get("/api/bootstrap", headers=self.headers).json()
            bound_after = next(x for x in boot["profiles"] if x["id"] == bound["id"])
            self.assertTrue(bound_after["app_plugin_missing"])
            # Attempting to open while plugin missing is blocked cleanly with helpful message
            blk = self.client.post("/api/embedded/open", headers=self.headers, json={"profile_id": bound["id"], "preflight": False})
            self.assertTrue(blk.json()["blocked"])
            self.assertIn("插件", blk.json()["reason"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_v120_backup_api_and_embedded_switcher_endpoints(self) -> None:
        import base64

        p1 = self.runtime.profiles.create_profile(
            name="API 备份测试号",
            email="bkp@example.com",
            engine_id="webview2-embedded",
            home_url="https://example.org",
        )
        self.runtime.profiles.set_secret(p1["id"], "openapi_key", "sk-api-bkp-999")

        # 1. Export encrypted backup via HTTP API
        exp = self.client.post(
            "/api/backup/export",
            headers=self.headers,
            json={"password": "ApiBackup#123", "include_cookies": True, "include_plugins": True},
        )
        self.assertEqual(exp.status_code, 200)
        exp_data = exp.json()
        self.assertTrue(exp_data["ok"])
        bkp_path = Path(exp_data["path"])
        self.assertTrue(bkp_path.is_file())

        lst = self.client.get("/api/backup/list", headers=self.headers)
        self.assertEqual(lst.status_code, 200)
        self.assertTrue(any(x["filename"] == exp_data["filename"] for x in lst.json()["backups"]))

        # 2. Inspect via base64 upload (wrong password -> 400, right password -> 200)
        b64 = "data:application/octet-stream;base64," + base64.b64encode(bkp_path.read_bytes()).decode("ascii")
        bad_insp = self.client.post(
            "/api/backup/inspect",
            headers=self.headers,
            json={"data_base64": b64, "password": "wrong"},
        )
        self.assertEqual(bad_insp.status_code, 400)

        good_insp = self.client.post(
            "/api/backup/inspect",
            headers=self.headers,
            json={"data_base64": b64, "password": "ApiBackup#123"},
        )
        self.assertEqual(good_insp.status_code, 200)
        self.assertEqual(good_insp.json()["summary"]["profiles"], 1)

        # Delete profile then restore via API merge mode
        self.runtime.profiles.delete_profile(p1["id"], delete_files=False)
        self.assertIsNone(self.runtime.profiles.get_profile(p1["id"]))
        rest = self.client.post(
            "/api/backup/restore",
            headers=self.headers,
            json={"data_base64": b64, "password": "ApiBackup#123", "mode": "merge"},
        )
        self.assertEqual(rest.status_code, 200)
        self.assertEqual(rest.json()["restored"]["profiles"], 1)
        self.assertIsNotNone(self.runtime.profiles.get_profile(p1["id"]))

        # 3. Embedded topbar switcher popover mode + embedded_profiles list + open-external validation
        pop = self.client.post(
            "/api/embedded/popover",
            headers=self.headers,
            json={"show": True, "mode": "switcher", "x": 120, "width": 160, "height": 260},
        )
        self.assertEqual(pop.status_code, 200)
        self.assertEqual(pop.json()["mode"], "switcher")

        emb_st = self.client.get("/api/embedded/state", headers=self.headers).json()
        self.assertEqual(emb_st["popover_mode"], "switcher")
        self.assertTrue(any(ep["id"] == p1["id"] for ep in emb_st["embedded_profiles"]))

        # Reject non-http(s) external URL
        bad_ext = self.client.post(
            "/api/embedded/open-external",
            headers=self.headers,
            json={"url": "file:///C:/Windows/System32/cmd.exe"},
        )
        self.assertEqual(bad_ext.status_code, 400)

    def test_v130_plugin_inspect_and_ed25519_signed_marketplace(self) -> None:
        import base64
        import hashlib
        import json as _json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from unittest import mock

        from core.plugin_signing import (
            generate_ed25519_keypair,
            sign_plugin_package,
            verify_official_plugin_signature,
        )

        seed, pub = generate_ed25519_keypair()
        seed_b64 = base64.b64encode(seed).decode("ascii")
        pub_b64 = base64.b64encode(pub).decode("ascii")

        zip_bytes = self._install_mock_alpha_plugin("1.4.0")
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        valid_sig = sign_plugin_package(seed_b64, "app-alpha", "1.4.0", zip_sha)

        # 1. Static inspect endpoint reads manifest & permissions WITHOUT installing
        insp = self.client.post(
            "/api/plugins/inspect",
            headers=self.headers,
            json={"zip_base64": base64.b64encode(zip_bytes).decode("ascii")},
        )
        self.assertEqual(insp.status_code, 200)
        insp_data = insp.json()
        self.assertEqual(insp_data["id"], "app-alpha")
        self.assertEqual(insp_data["version"], "1.4.0")
        self.assertEqual(insp_data["sha256"], zip_sha)
        self.assertFalse(insp_data["signature_verified"])
        self.assertIsNone(self.runtime.plugins.get_record("app-alpha"))

        # 2. Tampered Ed25519 signature MUST be rejected on install
        bad_inst = self.client.post(
            "/api/plugins/install",
            headers=self.headers,
            json={
                "zip_base64": base64.b64encode(zip_bytes).decode("ascii"),
                "signature_ed25519": base64.b64encode(b"\x00" * 64).decode("ascii"),
            },
        )
        self.assertEqual(bad_inst.status_code, 400)
        self.assertIn("Ed25519", bad_inst.json()["error"])

        # 3. Signed vs unsigned marketplace catalog verification (never trust raw verified=True alone)
        class MockStore(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                base = f"http://127.0.0.1:{self.server.server_address[1]}"
                if self.path == "/registry.json":
                    body = _json.dumps(
                        {
                            "schema_version": 1,
                            "plugins": [
                                {
                                    "id": "app-alpha",
                                    "name": "Alpha Official",
                                    "version": "1.4.0",
                                    "kind": "app",
                                    "category": "platform",
                                    "changelog": "新增官方 Ed25519 签名验证",
                                    "download_url": f"{base}/alpha.zip",
                                    "sha256": zip_sha,
                                    "signature_ed25519": valid_sig,
                                    "verified": True,
                                },
                                {
                                    "id": "spoof-unsigned",
                                    "name": "Spoofed Claim",
                                    "version": "1.0.0",
                                    "kind": "extension",
                                    "download_url": f"{base}/alpha.zip",
                                    "sha256": zip_sha,
                                    "verified": True,
                                },
                            ],
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/alpha.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), MockStore)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            self.runtime.db.set_setting("update_proxy_id", "direct")
            self.runtime.plugin_installer.save_registries(
                [{"id": "test-store", "name": "Test Signed Store", "url": f"http://127.0.0.1:{port}/registry.json", "enabled": True}]
            )
            fake_verify = lambda pid, ver, sha, sig: verify_official_plugin_signature(
                pid, ver, sha, sig, public_key_b64=pub_b64
            )
            with mock.patch("core.plugin_installer.verify_official_plugin_signature", side_effect=fake_verify):
                cat = self.client.post("/api/plugins/check-updates", headers=self.headers, json={}).json()
                by_id = {c["id"]: c for c in cat["catalog"]}
                self.assertTrue(by_id["app-alpha"]["signature_verified"])
                self.assertTrue(by_id["app-alpha"]["verified"])
                self.assertEqual(by_id["app-alpha"]["category"], "platform")
                self.assertEqual(by_id["app-alpha"]["changelog"], "新增官方 Ed25519 签名验证")
                # Raw verified=True WITHOUT valid Ed25519 signature MUST evaluate to False!
                self.assertFalse(by_id["spoof-unsigned"]["signature_verified"])
                self.assertFalse(by_id["spoof-unsigned"]["verified"])

                ok_inst = self.client.post(
                    "/api/plugins/install",
                    headers=self.headers,
                    json={
                        "url": by_id["app-alpha"]["download_url"],
                        "sha256": zip_sha,
                        "signature_ed25519": valid_sig,
                    },
                )
                self.assertEqual(ok_inst.status_code, 200)
                self.assertTrue(ok_inst.json()["signature_verified"])
                self.assertTrue(ok_inst.json()["plugin"]["signature_verified"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_v140_batch_actions_and_pinned_profiles(self) -> None:
        p1 = self.runtime.profiles.create_profile(
            name="批量测试号 A",
            engine_id="webview2-embedded",
            app_id="",
            home_url="https://example.com",
        )
        p2 = self.runtime.profiles.create_profile(
            name="批量测试号 B",
            engine_id="fingerprint-chromium",
            start_urls=["https://example.org"],
        )

        # 1. Pin persistence via /api/settings
        pin_res = self.client.put(
            "/api/settings",
            headers=self.headers,
            json={"pinned_profile_ids": [p2["id"], p1["id"]]},
        )
        self.assertEqual(pin_res.status_code, 200)
        self.assertEqual(pin_res.json()["settings"]["pinned_profile_ids"], [p2["id"], p1["id"]])

        # 2. Batch assign_tag + remove_tag
        add_tag = self.client.post(
            "/api/profiles/batch",
            headers=self.headers,
            json={"action": "assign_tag", "profile_ids": [p1["id"], p2["id"]], "tag": "主力号"},
        )
        self.assertEqual(add_tag.status_code, 200)
        self.assertEqual(add_tag.json()["updated_count"], 2)
        self.assertIn("主力号", self.runtime.profiles.get_profile(p1["id"])["tags"])
        self.assertIn("主力号", self.runtime.profiles.get_profile(p2["id"])["tags"])

        rm_tag = self.client.post(
            "/api/profiles/batch",
            headers=self.headers,
            json={"action": "remove_tag", "profile_ids": [p1["id"]], "tag": "主力号"},
        )
        self.assertEqual(rm_tag.status_code, 200)
        self.assertNotIn("主力号", self.runtime.profiles.get_profile(p1["id"])["tags"])
        self.assertIn("主力号", self.runtime.profiles.get_profile(p2["id"])["tags"])

        # 3. Batch assign_relay (custom proxy -> direct reset)
        relay_res = self.client.post(
            "/api/profiles/batch",
            headers=self.headers,
            json={"action": "assign_relay", "profile_ids": [p1["id"], p2["id"]], "custom_proxy": "http://127.0.0.1:7897"},
        )
        self.assertEqual(relay_res.status_code, 200)
        self.assertEqual(self.runtime.profiles.get_profile(p1["id"])["custom_proxy"], "http://127.0.0.1:7897")

        # 4. Batch close (safe no-op on offline profiles)
        close_res = self.client.post(
            "/api/profiles/batch",
            headers=self.headers,
            json={"action": "close", "profile_ids": [p1["id"], p2["id"]]},
        )
        self.assertEqual(close_res.status_code, 200)
        self.assertEqual(close_res.json()["updated_count"], 0)

        # 5. Dual-scope plugin drawer filtering (`drawer_scopes`, `overview_drawer`, `profile_drawer`)
        import json as _json

        sc_dir = self.tmp_dir / "data" / "plugins" / "scope-test"
        sc_dir.mkdir(parents=True, exist_ok=True)
        (sc_dir / "ov.html").write_text("<html><body>ov</body></html>", encoding="utf-8")
        (sc_dir / "pf.html").write_text("<html><body>pf</body></html>", encoding="utf-8")
        (sc_dir / "manifest.json").write_text(
            _json.dumps(
                {
                    "id": "scope-test",
                    "name": "Dual Scope Panel",
                    "version": "1.0.0",
                    "target_app": "global",
                    "default_enabled": True,
                    "drawer_scopes": ["overview", "profile"],
                    "overview_drawer": {"entry": "ov.html", "mode": "box", "label": "总览视图", "height": 180},
                    "profile_drawer": {"entry": "pf.html", "mode": "tab", "label": "身份视图"},
                }
            ),
            encoding="utf-8",
        )
        (sc_dir / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class ScopePlugin(BasePlugin):\n"
            "    def get_panel_state(self, profile):\n"
            "        return {'title': 'Scope'}\n"
            "def create_plugin(m):\n"
            "    return ScopePlugin(m)\n",
            encoding="utf-8",
        )
        ov_only_dir = self.tmp_dir / "data" / "plugins" / "ov-only"
        ov_only_dir.mkdir(parents=True, exist_ok=True)
        (ov_only_dir / "manifest.json").write_text(
            _json.dumps(
                {
                    "id": "ov-only",
                    "name": "Overview Only",
                    "version": "1.0.0",
                    "target_app": "global",
                    "default_enabled": True,
                    "drawer_scopes": ["overview"],
                }
            ),
            encoding="utf-8",
        )
        (ov_only_dir / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class OvPlugin(BasePlugin):\n"
            "    def get_panel_state(self, profile):\n"
            "        return {'title': 'OvOnly'}\n"
            "def create_plugin(m):\n"
            "    return OvPlugin(m)\n",
            encoding="utf-8",
        )
        self.runtime.plugins.discover_and_load()

        ov_panels = self.client.get("/api/plugins/panels?view_scope=overview", headers=self.headers).json()["panels"]
        ov_by_id = {x["plugin_id"]: x for x in ov_panels}
        self.assertIn("ov-only", ov_by_id)
        self.assertIn("scope-test", ov_by_id)
        self.assertEqual(ov_by_id["scope-test"]["drawer_entry"], "ov.html")
        self.assertEqual(ov_by_id["scope-test"]["drawer_mode"], "box")
        self.assertEqual(ov_by_id["scope-test"]["drawer_height"], 180)

        pf_panels = self.client.get(
            f"/api/plugins/panels?view_scope=profile&profile_id={p1['id']}",
            headers=self.headers,
        ).json()["panels"]
        pf_by_id = {x["plugin_id"]: x for x in pf_panels}
        self.assertNotIn("ov-only", pf_by_id)
        self.assertIn("scope-test", pf_by_id)
        self.assertEqual(pf_by_id["scope-test"]["drawer_entry"], "pf.html")
        self.assertEqual(pf_by_id["scope-test"]["drawer_mode"], "tab")


if __name__ == "__main__":
    unittest.main(verbosity=2)
