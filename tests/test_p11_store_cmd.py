"""P-11 (T-15): running-profile edit guard, plugin tags/notes whitelist, malicious store catalogs.

Required automated test categories from the spec:
  1. malicious catalog rendering      -> TestMaliciousCatalog (+ tests/js markdown / UI helpers)
  2. PIN-locked command palette       -> tests/js/command_palette.test.mjs (run by TestJsUnitSuites)
  3. concurrent edit vs. launch       -> TestRunGuardConcurrency
  4. plugin running-time whitelist    -> TestPluginRunningWhitelist
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.api_server import LocalApiServer
from core.catalog_meta import (
    CHANGELOG_HISTORY_MAX_ITEMS,
    DESCRIPTION_MD_MAX_CHARS,
    CatalogIconCache,
    build_catalog_extras,
    detect_icon_type,
    sanitize_icon_url,
)
from core.engine_adapter import EngineAdapter, RunningSession
from core.plugin_api import PROFILE_RUNNING_WRITABLE_FIELDS, describe_permissions
from core.plugin_system import PLUGIN_ICON_MAX_BYTES
from core.profile_guard import ProfileRunGuard, ProfileRunningError
from core.runtime import PrismRuntime


def _png_bytes() -> bytes:
    raw = b"\x00\xff\x00\x00"
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


SVG_OK = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><rect width="16" height="16"/></svg>'


class _FakeProc:
    def __init__(self) -> None:
        self.alive = True

    def poll(self):
        return None if self.alive else 0

    def terminate(self) -> None:
        self.alive = False

    def wait(self, timeout=None):
        return 0

    def kill(self) -> None:
        self.alive = False


class _SlowFakeChromium(EngineAdapter):
    """Stands in for fingerprint-chromium: slow launch, records the config it launched with."""

    engine_id = "fingerprint-chromium"
    display_name = "fake"

    def __init__(self, delay: float = 0.25) -> None:
        self.delay = delay
        self.launched: list[dict[str, Any]] = []

    def get_executable_path(self):
        return None

    def build_launch_command(self, profile, *, relay_node=None, start_urls=None):
        return ["fake"]

    def launch(self, profile, *, relay_node=None, start_urls=None) -> RunningSession:
        time.sleep(self.delay)
        self.launched.append(dict(profile))
        return RunningSession(
            profile_id=profile["id"],
            engine_id=self.engine_id,
            pid=4242,
            started_at=datetime.now(timezone.utc).isoformat(),
            _process=_FakeProc(),  # type: ignore[arg-type]
        )


class _SlowEmbeddedHost:
    """Minimal embedded host: open_profile is slow and records the profile it opened."""

    def __init__(self, delay: float = 0.25) -> None:
        self.delay = delay
        self.running: dict[str, dict] = {}
        self.opened: list[dict] = []

    def get_status(self) -> dict:
        return {"supported": True, "visible": False, "active_profile_id": None,
                "running_ids": list(self.running), "suspended_ids": []}

    def is_running(self, pid: str) -> bool:
        return pid in self.running

    def get_active_profile_id(self):
        return None

    def notify_ui_refresh(self) -> None:
        return

    def update_settings(self, **_kw) -> None:
        return

    def open_profile(self, **kwargs) -> dict:
        time.sleep(self.delay)
        self.opened.append(dict(kwargs))
        self.running[kwargs["profile_id"]] = kwargs
        return {"reused": False, "evicted": None}

    def close_profile(self, pid: str) -> bool:
        return self.running.pop(pid, None) is not None

    def close_all(self) -> int:
        n = len(self.running)
        self.running.clear()
        return n


class _RuntimeCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.runtime = PrismRuntime(repo_root=REPO_ROOT, data_dir=Path(self._tmp.name) / "data")
        self.runtime.bootstrap(adopt_legacy=False)
        self.fake_fp = _SlowFakeChromium()
        self.runtime.engines.register(self.fake_fp)
        self.embedded = _SlowEmbeddedHost()
        self.server = LocalApiServer(self.runtime, ui_dir=REPO_ROOT / "ui", port=0, embedded_host=self.embedded)
        self.base_url = self.server.start()
        self.client = httpx.Client(base_url=self.base_url, trust_env=False, timeout=10.0)
        self.headers = {"X-Prism-Token": self.server.token}

    def tearDown(self) -> None:
        self.client.close()
        self.server.stop()
        self._tmp.cleanup()

    def _fp_profile(self, name: str = "并发测试号") -> dict:
        return self.runtime.profiles.create_profile(
            name=name, engine_id="fingerprint-chromium", custom_proxy="http://127.0.0.1:9001"
        )

    def _emb_profile(self, name: str = "内置测试号") -> dict:
        return self.runtime.profiles.create_profile(
            name=name, engine_id="webview2-embedded", home_url="https://example.org"
        )


class TestProfileRunGuardUnit(unittest.TestCase):
    def test_starting_reservation_blocks_edit_and_is_released(self) -> None:
        guard = ProfileRunGuard()
        with guard.launching("p1"):
            self.assertTrue(guard.is_running("p1"))
            with self.assertRaises(ProfileRunningError):
                with guard.editing("p1"):
                    pass
        self.assertFalse(guard.is_running("p1"))
        with guard.editing("p1"):
            pass

    def test_reservation_released_when_launch_fails(self) -> None:
        guard = ProfileRunGuard()
        with self.assertRaises(RuntimeError):
            with guard.launching("p1"):
                raise RuntimeError("boom")
        self.assertFalse(guard.is_starting("p1"))

    def test_probes_decide_running(self) -> None:
        live = {"p2"}
        guard = ProfileRunGuard([lambda pid: pid in live])
        self.assertTrue(guard.is_running("p2"))
        self.assertFalse(guard.is_running("p3"))
        live.clear()
        self.assertFalse(guard.is_running("p2"))


class TestRunningProfileApi(_RuntimeCase):
    def test_update_and_delete_refused_while_running_then_allowed_after_stop(self) -> None:
        p = self._fp_profile()
        pid = p["id"]
        res = self.client.post(f"/api/profiles/{pid}/launch", headers=self.headers, json={"preflight": False, "dock_right": False})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(self.client.get(f"/api/profiles/{pid}/run-state", headers=self.headers).json()["running"])

        upd = self.client.put(f"/api/profiles/{pid}", headers=self.headers, json={"name": "改名", "custom_proxy": "http://x:1"})
        self.assertEqual(upd.status_code, 409)
        self.assertEqual(upd.json()["code"], "profile_running")
        dele = self.client.delete(f"/api/profiles/{pid}", headers=self.headers)
        self.assertEqual(dele.status_code, 409)
        stored = self.runtime.profiles.get_profile(pid)
        self.assertEqual(stored["name"], "并发测试号")
        self.assertEqual(stored["custom_proxy"], "http://127.0.0.1:9001")
        self.assertTrue(self.runtime.sessions.is_running(pid), "delete must not stop the session implicitly")

        self.client.post(f"/api/profiles/{pid}/close", headers=self.headers, json={})
        self.assertFalse(self.client.get(f"/api/profiles/{pid}/run-state", headers=self.headers).json()["running"])
        upd2 = self.client.put(f"/api/profiles/{pid}", headers=self.headers, json={"name": "改名"})
        self.assertEqual(upd2.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/profiles/{pid}", headers=self.headers).json()["deleted"], True)

    def test_embedded_session_counts_as_running(self) -> None:
        p = self._emb_profile()
        pid = p["id"]
        self.client.post("/api/embedded/open", headers=self.headers, json={"profile_id": pid, "preflight": False})
        self.assertEqual(self.client.put(f"/api/profiles/{pid}", headers=self.headers, json={"name": "x"}).status_code, 409)
        prof = next(x for x in self.client.get("/api/profiles", headers=self.headers).json()["profiles"] if x["id"] == pid)
        self.assertTrue(prof["running"])
        self.client.post("/api/embedded/close", headers=self.headers, json={"profile_id": pid})
        self.assertEqual(self.client.put(f"/api/profiles/{pid}", headers=self.headers, json={"name": "x"}).status_code, 200)

    def test_batch_tag_and_relay_skip_running_with_reason(self) -> None:
        running = self._fp_profile("运行中号")
        idle = self._fp_profile("空闲号")
        self.client.post(f"/api/profiles/{running['id']}/launch", headers=self.headers, json={"preflight": False, "dock_right": False})
        for body in (
            {"action": "assign_tag", "tag": "主力"},
            {"action": "assign_relay", "relay_id": "", "custom_proxy": "socks5://127.0.0.1:1080"},
        ):
            res = self.client.post(
                "/api/profiles/batch", headers=self.headers,
                json={"profile_ids": [running["id"], idle["id"]], **body},
            ).json()
            self.assertEqual(res["updated_ids"], [idle["id"]])
            self.assertEqual([s["id"] for s in res["skipped"]], [running["id"]])
            self.assertIn("运行中", res["skipped"][0]["reason"])
        self.assertEqual(self.runtime.profiles.get_profile(running["id"])["tags"], [])
        self.assertEqual(self.runtime.profiles.get_profile(running["id"])["custom_proxy"], "http://127.0.0.1:9001")
        self.assertEqual(self.runtime.profiles.get_profile(idle["id"])["tags"], ["主力"])

    def test_bootstrap_carries_permission_catalog(self) -> None:
        boot = self.client.get("/api/bootstrap", headers=self.headers).json()
        cat = boot["plugin_permission_catalog"]
        self.assertEqual(cat["permissions"]["cookies:read"]["risk"], "sensitive")
        self.assertEqual(cat["permissions"]["profiles:read"]["risk"], "read")
        self.assertEqual(cat["unknown"]["risk"], "sensitive")


class TestRunGuardConcurrency(_RuntimeCase):
    """Category 3: updates racing a launch never change the configuration of a running session."""

    def _race(self, pid: str, launch_call, launched_records: list[dict]) -> None:
        barrier = threading.Barrier(9)
        outcomes: list[tuple[str, str]] = []
        lock = threading.Lock()

        def updater(i: int) -> None:
            barrier.wait()
            time.sleep(0.002 * i)
            try:
                self.runtime.profiles.update_profile(pid, {"custom_proxy": f"http://127.0.0.1:{9100 + i}", "name": f"n{i}"})
                with lock:
                    outcomes.append(("ok", f"http://127.0.0.1:{9100 + i}"))
            except ProfileRunningError:
                with lock:
                    outcomes.append(("refused", ""))

        def launcher() -> None:
            barrier.wait()
            launch_call()

        threads = [threading.Thread(target=updater, args=(i,)) for i in range(8)]
        threads.append(threading.Thread(target=launcher))
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(len(launched_records), 1)
        launched = launched_records[0]
        stored = self.runtime.profiles.get_profile(pid)
        # The launch saw exactly the stored configuration: nothing was written after it started
        self.assertEqual(stored["custom_proxy"], launched["custom_proxy"])
        self.assertEqual(stored["name"], launched["name"])
        self.assertEqual(len(outcomes), 8)
        # Edits after the reservation are refused; at least one lost the race in practice
        self.assertTrue(any(o == "refused" for o, _ in outcomes), outcomes)
        # And while it keeps running, a further edit is refused as well
        with self.assertRaises(ProfileRunningError):
            self.runtime.profiles.update_profile(pid, {"custom_proxy": "http://127.0.0.1:1"})

    def test_concurrent_updates_vs_fingerprint_launch(self) -> None:
        pid = self._fp_profile()["id"]
        launched: list[dict] = []
        self.fake_fp.launched = launched
        self._race(
            pid,
            lambda: self.server.launch_profile_with_preflight(pid, preflight=False, dock_right=False),
            launched,
        )

    def test_concurrent_updates_vs_embedded_open(self) -> None:
        pid = self._emb_profile()["id"]
        records: list[dict] = []

        def open_call() -> None:
            self.server.open_embedded_with_preflight(pid, preflight=False)
            # Read back what the launch used (open_embedded reads the profile inside the reservation)
            records.append(self.launch_snapshot)

        original = self.server._open_embedded_with_preflight_impl

        def spy(profile_id, **kw):
            self.launch_snapshot = dict(self.runtime.profiles.get_profile(profile_id))
            return original(profile_id, **kw)

        self.server._open_embedded_with_preflight_impl = spy  # type: ignore[method-assign]
        self._race(pid, open_call, records)

    def test_launch_waits_for_inflight_edit(self) -> None:
        """An edit that already holds the profile lock completes before the launch reads the profile."""
        pid = self._fp_profile()["id"]
        guard = self.runtime.profile_guard
        lock = guard.lock_for(pid)
        started = threading.Event()

        def launch() -> None:
            started.set()
            self.server.launch_profile_with_preflight(pid, preflight=False, dock_right=False)

        with lock:
            t = threading.Thread(target=launch)
            t.start()
            started.wait(2)
            time.sleep(0.1)
            self.assertFalse(guard.is_starting(pid), "launch must wait for the edit lock")
            self.runtime.profiles.update_profile(pid, {"custom_proxy": "http://127.0.0.1:9555"})
        t.join(5)
        self.assertEqual(self.fake_fp.launched[-1]["custom_proxy"], "http://127.0.0.1:9555")


PLUGIN_SRC = '''
from core.plugin_system import BasePlugin

class P(BasePlugin):
    def handle_action(self, action_id, payload, profile=None):
        return self.context.profiles.update_profile(payload["pid"], payload["updates"])

def create_plugin(manifest):
    return P(manifest)
'''


class TestPluginRunningWhitelist(_RuntimeCase):
    """Category 4: while a profile runs, a plugin may change only tags / notes."""

    def _install_plugin(self) -> None:
        pdir = self.runtime.paths.data_plugins_dir / "probe-writer"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "manifest.json").write_text(json.dumps({
            "id": "probe-writer", "name": "probe-writer", "version": "1.0.0", "target_app": "global",
            "permissions": ["profiles:read", "profiles:write"], "entry": "plugin.py", "default_enabled": True,
        }), encoding="utf-8")
        (pdir / "plugin.py").write_text(PLUGIN_SRC, encoding="utf-8")
        self.runtime.plugins.discover_and_load()

    def _call(self, pid: str, updates: dict):
        return self.runtime.plugins.dispatch_action("probe-writer", "w", {"pid": pid, "updates": updates})

    def test_whitelist_is_tags_and_notes(self) -> None:
        self.assertEqual(PROFILE_RUNNING_WRITABLE_FIELDS, frozenset({"tags", "notes"}))

    def test_running_profile_accepts_only_tags_and_notes(self) -> None:
        self._install_plugin()
        p = self._fp_profile()
        pid = p["id"]
        self.server.launch_profile_with_preflight(pid, preflight=False, dock_right=False)
        self.assertTrue(self.runtime.profile_guard.is_running(pid))

        self._call(pid, {"tags": ["自动", "额度低"]})
        self._call(pid, {"notes": "插件写的备注"})
        self._call(pid, {"tags": ["自动"], "notes": "两个一起"})
        stored = self.runtime.profiles.get_profile(pid)
        self.assertEqual(stored["tags"], ["自动"])
        self.assertEqual(stored["notes"], "两个一起")

        for bad in (
            {"name": "插件改名"},
            {"custom_proxy": "http://evil:1"},
            {"relay_id": "x"},
            {"tags": ["ok"], "lang": "ja-JP"},  # mixed: whole update refused
            {"home_url": "https://evil.example"},
            {"some_new_field": 1, "custom_timezone": "UTC"},
        ):
            with self.assertRaises(ProfileRunningError, msg=str(bad)):
                self._call(pid, bad)
        stored = self.runtime.profiles.get_profile(pid)
        self.assertEqual(stored["name"], "并发测试号")
        self.assertEqual(stored["custom_proxy"], "http://127.0.0.1:9001")
        self.assertEqual(stored["tags"], ["自动"], "mixed update must not apply its tags part")
        self.assertEqual(stored["lang"], p["lang"])

        # Echoing unchanged values back is not a change and stays allowed
        self._call(pid, {"name": stored["name"], "tags": ["自动", "回写"]})
        self.assertEqual(self.runtime.profiles.get_profile(pid)["tags"], ["自动", "回写"])

        self.runtime.sessions.close_profile(pid)
        self._call(pid, {"name": "停止后可改"})
        self.assertEqual(self.runtime.profiles.get_profile(pid)["name"], "停止后可改")

    def test_ui_path_has_no_whitelist(self) -> None:
        p = self._fp_profile()
        self.server.launch_profile_with_preflight(p["id"], preflight=False, dock_right=False)
        with self.assertRaises(ProfileRunningError):
            self.runtime.profiles.update_profile(p["id"], {"tags": ["x"]})


class TestMaliciousCatalog(unittest.TestCase):
    """Category 1 (backend half): hostile registry.json values are bounded and never fatal."""

    REG = "https://store.example.com/registry.json"
    DL = "https://cdn.example.net/plugins/demo-1.0.0.zip"

    def test_icon_url_rules(self) -> None:
        # Review round 1: icons are same-origin with the catalog URL only (not download_url)
        origins = [self.REG]
        self.assertEqual(sanitize_icon_url("https://store.example.com/icons/a.png", origins), "https://store.example.com/icons/a.png")
        self.assertEqual(sanitize_icon_url("https://cdn.example.net/a.svg", origins), "")
        for bad in (
            "http://store.example.com/a.png",          # not https
            "https://evil.example.org/a.png",          # cross-origin
            "https://store.example.com:8443/a.png",    # other port = other origin
            "javascript:alert(1)",
            "data:image/svg+xml;base64,PHN2Zz4=",
            "//store.example.com/a.png",
            "https://store.example.com/a b.png",
            123,
            None,
            ["https://store.example.com/a.png"],
        ):
            self.assertEqual(sanitize_icon_url(bad, origins), "", repr(bad))

    def test_icon_type_and_size_checks(self) -> None:
        self.assertEqual(detect_icon_type(_png_bytes()), "png")
        self.assertEqual(detect_icon_type(SVG_OK), "svg")
        self.assertEqual(detect_icon_type(b"RIFF\x10\x00\x00\x00WEBPVP8 abcdefgh"), "webp")
        self.assertIsNone(detect_icon_type(b"\x89PNG\r\n\x1a\nbroken"))
        self.assertIsNone(detect_icon_type(b"GIF89a......"))
        self.assertIsNone(detect_icon_type(b"<html><script>alert(1)</script></html>"))
        self.assertIsNone(detect_icon_type(b""))
        big = SVG_OK[:-6] + b"<!--" + b"a" * PLUGIN_ICON_MAX_BYTES + b"--></svg>"
        self.assertIsNone(detect_icon_type(big))

    def test_icon_cache_fetches_validates_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls: list[str] = []
            payloads = {
                "https://store.example.com/ok.png": _png_bytes(),
                "https://store.example.com/bad.png": b"not an image",
                "https://store.example.com/huge.svg": b"<svg>" + b"a" * (PLUGIN_ICON_MAX_BYTES + 10) + b"</svg>",
            }

            def fetcher(url: str) -> bytes:
                calls.append(url)
                if url.endswith("down.png"):
                    raise RuntimeError("network down")
                return payloads[url]

            cache = CatalogIconCache(Path(td), fetcher)
            ok = cache.register("https://store.example.com/ok.png")
            self.assertTrue(ok.startswith("/catalog-icon/"))
            token = ok.rsplit("/", 1)[1]
            data, ctype = cache.get(token)
            self.assertEqual(ctype, "image/png")
            cache.get(token)
            self.assertEqual(calls.count("https://store.example.com/ok.png"), 1, "served from disk cache")
            for name in ("bad.png", "huge.svg", "down.png"):
                tok = cache.register(f"https://store.example.com/{name}").rsplit("/", 1)[1]
                self.assertIsNone(cache.get(tok))
                self.assertIsNone(cache.get(tok))
                self.assertEqual(calls.count(f"https://store.example.com/{name}"), 1, "failures are remembered")
            self.assertIsNone(cache.get("../../etc/passwd"))
            self.assertIsNone(cache.get("0" * 32), "unregistered tokens never fetch")

    def test_extras_bound_untrusted_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = CatalogIconCache(Path(td), lambda u: b"")
            entry = {
                "icon_url": "https://evil.example.org/x.svg",
                "description_md": "<script>alert(1)</script>[x](javascript:alert(1))" + "长" * (DESCRIPTION_MD_MAX_CHARS + 50),
                "changelog_history": [
                    {"version": "1.0.0", "date": "2026-12-01", "notes": "初版"},
                    {"version": 2, "notes": "bad type"},
                    "garbage",
                    {"version": "0.9", "notes": ""},
                    {"version": "0.8", "date": 20261101, "notes": "bad date"},
                    *({"version": f"0.{i}", "notes": "n" * 5000} for i in range(20)),
                ],
                "cookie_domains": ["example.com", "<b>x</b>", 5, ".auth.example.com", "example.com"],
                "ui_icon": "<img src=x onerror=alert(1)>",
                "author": {"evil": True},
                "homepage": "javascript:alert(1)",
            }
            ex = build_catalog_extras(entry, origin_urls=[self.REG], icon_cache=cache)
            self.assertEqual(ex["icon_url"], "")
            self.assertTrue(ex["description_md_truncated"])
            self.assertEqual(len(ex["description_md"]), DESCRIPTION_MD_MAX_CHARS)
            self.assertLessEqual(len(ex["changelog_history"]), CHANGELOG_HISTORY_MAX_ITEMS)
            self.assertEqual(ex["changelog_history"][0], {"version": "1.0.0", "date": "2026-12-01", "notes": "初版"})
            self.assertTrue(all(len(c["notes"]) <= 2000 for c in ex["changelog_history"]))
            self.assertNotIn("bad type", json.dumps(ex["changelog_history"], ensure_ascii=False))
            self.assertEqual(ex["cookie_domains"], ["example.com", ".auth.example.com"])
            self.assertEqual(ex["ui_icon"], "")
            self.assertEqual(ex["author"], "")
            self.assertEqual(ex["homepage"], "")
            # Old catalogs: every optional field missing -> empty values, no error
            old = build_catalog_extras({}, origin_urls=[self.REG], icon_cache=cache)
            self.assertEqual(old["icon_url"], "")
            self.assertEqual(old["changelog_history"], [])
            self.assertEqual(old["description_md"], "")

    def test_unknown_permissions_are_sensitive(self) -> None:
        details = describe_permissions(["profiles:read", "evil:rootkit", "cookies:write", "relays:write", "profiles:read"])
        by_name = {d["name"]: d for d in details}
        self.assertEqual(len(details), 4)
        self.assertEqual(by_name["evil:rootkit"]["risk"], "sensitive")
        self.assertFalse(by_name["evil:rootkit"]["known"])
        self.assertEqual(by_name["cookies:write"]["risk"], "sensitive")
        self.assertEqual(by_name["relays:write"]["risk"], "sensitive")
        self.assertEqual(by_name["profiles:read"]["risk"], "read")
        self.assertEqual(details[-1]["name"], "profiles:read", "sensitive first, read-only last")

    def test_check_catalog_with_hostile_registry_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = PrismRuntime(repo_root=REPO_ROOT, data_dir=Path(td) / "data")
            rt.bootstrap(adopt_legacy=False)
            inst = rt.plugin_installer
            inst.list_registries = lambda: [  # type: ignore[method-assign]
                {"id": "r1", "name": "恶意源", "url": self.REG, "enabled": True, "auth_header": ""}
            ]
            hostile = {
                "plugins": [
                    {
                        "id": "evil-plugin",
                        "name": "<img src=x onerror=alert(1)>",
                        "version": "9.9.9",
                        "download_url": self.DL,
                        "size_bytes": "lots",
                        "color": "red;background:url(https://tracker.example/p)",
                        "permissions": ["network", {"x": 1}, "evil:rootkit"],
                        "icon_url": "https://store.example.com/icon.png",
                        "description_md": "<script>alert(1)</script>",
                        "changelog_history": "not a list",
                        "min_prismdock_version": "99.0.0",
                    },
                    {"id": "old-style", "name": "旧目录插件", "version": "1.0.0", "download_url": self.DL},
                    "garbage",
                ]
            }
            inst._fetch_json_via_channel = lambda url, **kw: (hostile, "直连")  # type: ignore[method-assign]
            fetched: list[str] = []

            def fake_icon(url: str, **_kw) -> bytes:
                fetched.append(url)
                return _png_bytes()

            inst.icon_cache.fetcher = fake_icon
            res = inst.check_catalog_and_updates()
            items = {c["id"]: c for c in res["catalog"]}
            evil = items["evil-plugin"]
            self.assertEqual(evil["size_bytes"], 0)
            self.assertEqual(evil["color"], "#5b8cff")
            self.assertEqual(evil["permissions"], ["network", "evil:rootkit"])
            self.assertFalse(evil["compatible"])
            self.assertEqual(evil["changelog_history"], [])
            self.assertTrue(evil["icon_url"].startswith("/catalog-icon/"))
            self.assertEqual(fetched, [], "icons are fetched lazily by the host, not during catalog parsing")
            risks = {d["name"]: d["risk"] for d in evil["permission_details"]}
            self.assertEqual(risks, {"network": "sensitive", "evil:rootkit": "sensitive"})
            old = items["old-style"]
            self.assertEqual(old["icon_url"], "")
            self.assertEqual(old["description_md"], "")
            self.assertEqual(old["changelog_history"], [])
            self.assertEqual(old["cookie_domains"], [])

            server = LocalApiServer(rt, ui_dir=REPO_ROOT / "ui", port=0)
            base = server.start()
            try:
                with httpx.Client(base_url=base, trust_env=False, timeout=5.0) as c:
                    r = c.get(evil["icon_url"])  # no token needed, like /plugin-ui/
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.headers["content-type"], "image/png")
                    self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
                    inst.icon_cache.fetcher = lambda url, **_kw: b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
                    tok = inst.icon_cache.register("https://store.example.com/x.svg")
                    r2 = c.get(tok)
                    self.assertEqual(r2.headers["content-type"], "image/svg+xml")
                    self.assertIn("sandbox", r2.headers["content-security-policy"])
                    self.assertEqual(c.get("/catalog-icon/" + "f" * 32).status_code, 404)
                    self.assertEqual(c.get("/catalog-icon/..%2F..%2Fsecrets").status_code, 404)
            finally:
                server.stop()


class TestJsUnitSuites(unittest.TestCase):
    """Runs tests/js/*.test.mjs (markdown renderer, store helpers, command palette) under node."""

    def test_js_suites(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js_dir = REPO_ROOT / "tests" / "js"
        files = sorted(js_dir.glob("*.test.mjs"))
        self.assertTrue(files, "expected JS test files")
        for f in files:
            proc = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=60, cwd=str(REPO_ROOT))
            self.assertEqual(proc.returncode, 0, f"{f.name} failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
