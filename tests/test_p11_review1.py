"""P-11 (T-15) review round 1: regression tests for the 24 findings.

Grouped by area; each test names the finding(s) it covers (F1..F24). The frontend findings
are covered by tests/js/*.test.mjs (run by test_p11_store_cmd.TestJsUnitSuites).
"""

from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import httpx

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
for p in (str(REPO_ROOT), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import core.backup_manager as backup_mod  # noqa: E402
import core.plugin_installer as installer_mod  # noqa: E402
from core.api_server import LocalApiServer  # noqa: E402
from core.catalog_meta import (  # noqa: E402
    CatalogIconCache,
    build_catalog_extras,
    detect_icon_type,
    normalize_host,
    parse_https_url,
    sanitize_icon_url,
)
from core.plugin_installer import _safe_color  # noqa: E402
from core.profile_guard import (  # noqa: E402
    LaunchBlockedError,
    ProfileRunGuard,
    ProfileRunningError,
    RestoreBlockedError,
)
from core.relay_service import RelayInUseError  # noqa: E402
from core.runtime import PrismRuntime  # noqa: E402
from desktop.hybrid_shell import HybridDesktopShell  # noqa: E402
from test_p11_store_cmd import PLUGIN_SRC, SVG_OK, _png_bytes, _RuntimeCase  # noqa: E402

import core.secrets_store as secrets_mod  # noqa: E402

REG = "https://store.example.com/registry.json"

_ORIG_DPAPI = (secrets_mod._dpapi_protect, secrets_mod._dpapi_unprotect)


def setUpModule() -> None:  # noqa: N802
    # These tests exercise profile secrets / pending cookies; off Windows the vault gets a
    # reversible stand-in for DPAPI so the guard logic around it can be tested on Linux CI.
    if sys.platform != "win32":
        secrets_mod._dpapi_protect = lambda b, entropy=b"": b"T" + bytes(x ^ 0x5A for x in b)
        secrets_mod._dpapi_unprotect = lambda b, entropy=b"": bytes(x ^ 0x5A for x in b[1:])


def tearDownModule() -> None:  # noqa: N802
    secrets_mod._dpapi_protect, secrets_mod._dpapi_unprotect = _ORIG_DPAPI
DL = "https://cdn.example.net/plugins/demo-1.0.0.zip"


# ---------------------------------------------------------------------------
# F1 / F13 / F14 / F15 / F22: store catalog & icon download hardening
# ---------------------------------------------------------------------------


class TestIconOriginAndUrlRules(unittest.TestCase):
    def test_f1_icon_only_same_origin_as_catalog_port_443_public_literal(self) -> None:
        self.assertEqual(sanitize_icon_url("https://store.example.com/i.png", [REG]), "https://store.example.com/i.png")
        self.assertEqual(sanitize_icon_url("https://cdn.example.net/i.png", [REG]), "", "download_url origin is not allowed")
        reg_port = "https://store.example.com:8443/registry.json"
        self.assertEqual(sanitize_icon_url("https://store.example.com:8443/i.png", [reg_port]), "", "non-443 port")
        for literal in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.169.254", "[::1]", "0.0.0.0", "100.64.0.1"):
            reg = f"https://{literal}/registry.json"
            self.assertEqual(sanitize_icon_url(f"https://{literal}/i.png", [reg]), "", literal)
        self.assertEqual(
            sanitize_icon_url("https://93.184.216.34/i.png", ["https://93.184.216.34/registry.json"]),
            "https://93.184.216.34/i.png",
        )

    def test_f13_userinfo_backslash_control_chars_and_idna(self) -> None:
        for bad in (
            "https://user@store.example.com/a.png",
            "https://user:pw@store.example.com/a.png",
            "https://evil.example\\@store.example.com/a.png",
            "https://store.example.com\\a.png",
            "https://store.example.com/a\x00.png",
            "https://store.example.com/a\x1f.png",
            "https://store.example.com/a\x7f.png",
            "https://store.example.com/a b.png",
            "HTTPS://store.example.com:99999/a.png",
        ):
            self.assertEqual(sanitize_icon_url(bad, [REG]), "", repr(bad))
        # trailing dot / case / IDNA spellings of the same host compare equal
        self.assertTrue(sanitize_icon_url("https://STORE.Example.com./a.png", [REG]))
        self.assertTrue(sanitize_icon_url("https://xn--fiqs8s.example/a.png", ["https://中国.example/registry.json"]))
        self.assertTrue(sanitize_icon_url("https://中国.example/a.png", ["https://xn--fiqs8s.example/r.json"]))
        self.assertEqual(normalize_host("Store.Example.COM."), "store.example.com")
        self.assertIsNone(parse_https_url("https://exa mple.com/"))

    def test_f22_homepage_color_and_svg_prolog(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = CatalogIconCache(Path(td), lambda u: b"")
            for bad in ("https://ok.example.com/ x", "https://ok.example.com/\x01", "https://u@ok.example.com/", "http://ok.example.com/"):
                self.assertEqual(build_catalog_extras({"homepage": bad}, origin_urls=[REG], icon_cache=cache)["homepage"], "", repr(bad))
            self.assertEqual(
                build_catalog_extras({"homepage": "https://ok.example.com/docs"}, origin_urls=[REG], icon_cache=cache)["homepage"],
                "https://ok.example.com/docs",
            )
        for good in ("#abc", "#abcd", "#aabbcc", "#aabbccdd"):
            self.assertEqual(_safe_color(good), good)
        for bad in ("#abcde", "#aabbccd", "#ab", "red", "#aabbccdde"):
            self.assertEqual(_safe_color(bad), "#5b8cff", bad)
        self.assertEqual(detect_icon_type(b"<!-- made by x -->\n" + SVG_OK), "svg")
        self.assertEqual(
            detect_icon_type(b'<?xml version="1.0"?>\n<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n' + SVG_OK),
            "svg",
        )
        self.assertIsNone(detect_icon_type(b'<!DOCTYPE svg [<!ENTITY x "y">]>' + SVG_OK), "internal DTD subset refused")
        self.assertIsNone(detect_icon_type(b"<!-- unterminated " + SVG_OK))


_REAL_HTTPX_CLIENT = httpx.Client


class _FakeClientFactory:
    """Replaces httpx.Client in core.plugin_installer: records proxy / URL / Host / SNI per request."""

    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs):
        factory = self
        proxy = kwargs.pop("proxy", None)

        def handler(request: httpx.Request) -> httpx.Response:
            call = {
                "proxy": proxy,
                "url": str(request.url),
                "host_header": request.headers.get("host"),
                "sni": request.extensions.get("sni_hostname"),
            }
            factory.calls.append(call)
            return factory.responder(call)

        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(**kwargs)


class TestIconDownloader(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.rt = PrismRuntime(repo_root=REPO_ROOT, data_dir=Path(self._tmp.name) / "data")
        self.rt.bootstrap(adopt_legacy=False)
        self.inst = self.rt.plugin_installer
        self._orig_client = installer_mod.httpx.Client
        self._orig_gai = socket.getaddrinfo

    def tearDown(self) -> None:
        installer_mod.httpx.Client = self._orig_client
        socket.getaddrinfo = self._orig_gai
        self._tmp.cleanup()

    def _gai(self, *ips: str):
        def fake(host, port, *a, **kw):
            return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

        socket.getaddrinfo = fake

    def test_f1_private_resolution_rejected(self) -> None:
        for ips in (("127.0.0.1",), ("10.0.0.5",), ("93.184.216.34", "192.168.0.2"), ("::1",), ("169.254.169.254",)):
            self._gai(*ips)
            with self.assertRaises(ValueError, msg=str(ips)):
                self.inst._resolve_public_ips("store.example.com")
        self._gai("93.184.216.34")
        self.assertEqual(self.inst._resolve_public_ips("store.example.com"), ["93.184.216.34"])

    def test_f1_direct_download_is_pinned_to_checked_ip(self) -> None:
        self.inst._resolve_proxy_candidates = lambda proxy_id=None: [("直连", None)]  # type: ignore[method-assign]
        self._gai("93.184.216.34")
        fake = _FakeClientFactory(lambda call: httpx.Response(200, content=_png_bytes()))
        installer_mod.httpx.Client = fake  # type: ignore[assignment]
        data = self.inst._fetch_icon_bytes("https://store.example.com/i.png")
        self.assertEqual(detect_icon_type(data), "png")
        call = fake.calls[0]
        self.assertEqual(call["url"], "https://93.184.216.34/i.png")
        self.assertEqual(call["host_header"], "store.example.com")
        self.assertEqual(call["sni"], "store.example.com")

    def test_f1_direct_download_refuses_private_target_without_request(self) -> None:
        self.inst._resolve_proxy_candidates = lambda proxy_id=None: [("直连", None)]  # type: ignore[method-assign]
        self._gai("127.0.0.1")
        fake = _FakeClientFactory(lambda call: httpx.Response(200, content=_png_bytes()))
        installer_mod.httpx.Client = fake  # type: ignore[assignment]
        with self.assertRaises(RuntimeError):
            self.inst._fetch_icon_bytes("https://store.example.com/i.png")
        self.assertEqual(fake.calls, [], "no request reaches a private address")
        with self.assertRaises(ValueError):
            self.inst._fetch_icon_bytes("https://127.0.0.1/i.png")
        with self.assertRaises(ValueError):
            self.inst._fetch_icon_bytes("https://store.example.com:8443/i.png")

    def test_f1_no_direct_fallback_behind_proxies_and_f14_status_moves_on(self) -> None:
        self.inst._resolve_proxy_candidates = lambda proxy_id=None: [  # type: ignore[method-assign]
            ("自定义代理", "http://proxy-a.example:8080"),
            ("节点B", "http://proxy-b.example:8080"),
            ("直连", None),
        ]
        self.assertEqual([c[1] for c in self.inst._icon_channels()], ["http://proxy-a.example:8080", "http://proxy-b.example:8080"])

        def responder(call):
            if call["proxy"] == "http://proxy-a.example:8080":
                return httpx.Response(502)
            return httpx.Response(200, content=_png_bytes())

        fake = _FakeClientFactory(responder)
        installer_mod.httpx.Client = fake  # type: ignore[assignment]
        self.assertEqual(detect_icon_type(self.inst._fetch_icon_bytes("https://store.example.com/i.png")), "png")
        self.assertEqual([c["proxy"] for c in fake.calls], ["http://proxy-a.example:8080", "http://proxy-b.example:8080"])

        fake_all_bad = _FakeClientFactory(lambda call: httpx.Response(404))
        installer_mod.httpx.Client = fake_all_bad  # type: ignore[assignment]
        with self.assertRaises(RuntimeError):
            self.inst._fetch_icon_bytes("https://store.example.com/i.png")
        self.assertTrue(all(c["proxy"] for c in fake_all_bad.calls), "never falls back to direct")
        self.assertEqual(len(fake_all_bad.calls), 2)

    def test_f1_catalog_with_download_origin_icon_gets_no_icon(self) -> None:
        self.inst.list_registries = lambda: [{"id": "r1", "name": "源", "url": REG, "enabled": True, "auth_header": ""}]  # type: ignore[method-assign]
        hostile = {"plugins": [
            {"id": "p1", "name": "p1", "version": "1.0.0", "download_url": "https://127.0.0.1:9/x.zip",
             "icon_url": "https://127.0.0.1:9/icon.png"},
            {"id": "p2", "name": "p2", "version": "1.0.0", "download_url": DL, "icon_url": "https://cdn.example.net/i.png"},
            {"id": "p3", "name": "p3", "version": "1.0.0", "download_url": DL, "icon_url": "https://store.example.com/i.png"},
        ]}
        self.inst._fetch_json_via_channel = lambda url, **kw: (hostile, "直连")  # type: ignore[method-assign]
        items = {c["id"]: c for c in self.inst.check_catalog_and_updates()["catalog"]}
        self.assertEqual(items["p1"]["icon_url"], "")
        self.assertEqual(items["p2"]["icon_url"], "")
        self.assertTrue(items["p3"]["icon_url"].startswith("/catalog-icon/"))

    def test_f15_installed_and_self_update_values_are_sanitized(self) -> None:
        installed = [{
            "id": "self-upd", "name": "自更新", "version": "1.0.0", "kind": "extension",
            "update_url": "https://upd.example.com/self-upd.json",
            "permissions": ["profiles:read", {"x": 1}, "", 7],
            "cookie_domains": ["<b>x</b>", "ok.example.com", 5],
            "ui_icon": "<img src=x onerror=alert(1)>",
            "color": "red;background:url(https://t.example/p)",
        }]
        self.inst.plugins.list_plugins = lambda: installed  # type: ignore[method-assign]
        self.inst.list_registries = lambda: []  # type: ignore[method-assign]
        payload = {"version": "2.0.0", "download_url": "https://upd.example.com/x.zip",
                   "permissions": ["network", None, {"a": 1}, "cookies:read"]}
        self.inst._fetch_json_via_channel = lambda url, **kw: (payload, "直连")  # type: ignore[method-assign]
        item = {c["id"]: c for c in self.inst.check_catalog_and_updates()["catalog"]}["self-upd"]
        self.assertEqual(item["permissions"], ["network", "cookies:read"])
        self.assertEqual(item["color"], "#5b8cff")
        self.assertEqual(item["cookie_domains"], ["ok.example.com"])
        self.assertEqual(item["ui_icon"], "")
        # without permissions in the update manifest: installed list, type-filtered
        payload.pop("permissions")
        item = {c["id"]: c for c in self.inst.check_catalog_and_updates()["catalog"]}["self-upd"]
        self.assertEqual(item["permissions"], ["profiles:read"])


class TestIconCacheBounds(unittest.TestCase):
    def test_f14_failure_ttl_success_ttl_and_stale_fallback(self) -> None:
        now = [1_000_000.0]
        payload: dict[str, bytes | Exception] = {"u": RuntimeError("down")}
        calls: list[str] = []

        def fetcher(url: str) -> bytes:
            calls.append(url)
            val = payload["u"]
            if isinstance(val, Exception):
                raise val
            return val

        with tempfile.TemporaryDirectory() as td:
            cache = CatalogIconCache(Path(td), fetcher, clock=lambda: now[0], failure_ttl=60, success_ttl=3600)
            tok = cache.register("https://store.example.com/i.png").rsplit("/", 1)[1]
            self.assertIsNone(cache.get(tok))
            self.assertIsNone(cache.get(tok))
            self.assertEqual(len(calls), 1, "failure remembered")
            now[0] += 61
            payload["u"] = _png_bytes()
            self.assertEqual(cache.get(tok)[1], "image/png", "failure retried after its TTL")
            self.assertEqual(len(calls), 2)
            cache.get(tok)
            self.assertEqual(len(calls), 2, "fresh copy served from disk")
            # success expires: refetched; a failing refetch still serves the stale copy
            f = next(Path(td).glob(f"{tok}.*"))
            import os

            os.utime(f, (now[0] - 7200, now[0] - 7200))
            payload["u"] = SVG_OK
            self.assertEqual(cache.get(tok)[1], "image/svg+xml", "stale icon refreshed")
            self.assertEqual(len(calls), 3)
            self.assertEqual(sorted(p.suffix for p in Path(td).glob(f"{tok}.*")), [".svg"], "old type removed")
            f = next(Path(td).glob(f"{tok}.*"))
            os.utime(f, (now[0] - 7200, now[0] - 7200))
            payload["u"] = RuntimeError("down again")
            self.assertEqual(cache.get(tok)[1], "image/svg+xml", "stale copy served while refetch fails")
            self.assertEqual(cache.stats()["inflight"], 0)

    def test_f14_tables_and_disk_are_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = CatalogIconCache(Path(td), lambda u: _png_bytes(), max_sources=5, max_disk_files=3)
            toks = [cache.register(f"https://store.example.com/{i}.png").rsplit("/", 1)[1] for i in range(12)]
            self.assertEqual(cache.stats()["sources"], 5)
            self.assertIsNone(cache.get(toks[0]), "evicted registration no longer resolves")
            for t in toks[-5:]:
                self.assertIsNotNone(cache.get(t))
            self.assertLessEqual(len(list(Path(td).iterdir())), 3)
            self.assertEqual(cache.stats()["inflight"], 0)
            failing = CatalogIconCache(Path(td) / "f", lambda u: b"", max_sources=4)
            for i in range(10):
                failing.get(failing.register(f"https://store.example.com/f{i}.png").rsplit("/", 1)[1])
            self.assertLessEqual(failing.stats()["failed"], 4)


# ---------------------------------------------------------------------------
# F2 / F16 / F9 / F17 / F23: guard and profile manager
# ---------------------------------------------------------------------------


class TestGuardUnit(unittest.TestCase):
    def test_f9_broken_probe_fails_closed(self) -> None:
        def broken(_pid: str) -> bool:
            raise RuntimeError("probe crashed")

        guard = ProfileRunGuard([lambda pid: False, broken])
        with self.assertLogs("core.profile_guard", level="WARNING"):
            self.assertTrue(guard.is_running("p1"))
        with self.assertLogs("core.profile_guard", level="WARNING"):
            with self.assertRaises(ProfileRunningError):
                with guard.editing("p1"):
                    pass

    def test_f23_lock_table_is_reclaimed_and_probes_unregister(self) -> None:
        guard = ProfileRunGuard()
        for i in range(200):
            with guard.editing(f"p{i}"):
                with guard.lock_for(f"p{i}"):  # re-entrant
                    pass
            with guard.launching(f"p{i}"):
                self.assertEqual(guard.lock_count(), 0, "reservation does not pin a lock entry")
        self.assertEqual(guard.lock_count(), 0)
        probe = lambda pid: False  # noqa: E731
        guard.add_running_probe(probe)
        guard.add_running_probe(probe)
        self.assertEqual(guard.probe_count(), 1)
        guard.remove_running_probe(probe)
        self.assertEqual(guard.probe_count(), 0)

    def test_f23_lock_still_excludes_while_held_and_waited_for(self) -> None:
        guard = ProfileRunGuard()
        order: list[str] = []
        with guard.lock_for("p"):
            t = threading.Thread(target=lambda: (guard.lock_for("p").__enter__(), order.append("other")))
            t.start()
            time.sleep(0.1)
            order.append("first")
            self.assertEqual(guard.lock_count(), 1)
        t.join(2)
        self.assertEqual(order, ["first", "other"])

    def test_f3_launch_block(self) -> None:
        guard = ProfileRunGuard()
        with guard.blocking_launches():
            with self.assertRaises(LaunchBlockedError):
                with guard.launching("p"):
                    pass
            self.assertFalse(guard.is_starting("p"))
        with guard.launching("p"):
            self.assertTrue(guard.is_starting("p"))


class TestPluginRunningDerivedFields(_RuntimeCase):
    def _install_plugin(self) -> None:
        import json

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

    def test_f2_notes_write_never_recomputes_derived_fields(self) -> None:
        self._install_plugin()
        p = self.runtime.profiles.create_profile(
            name="派生字段号", engine_id="fingerprint-chromium", apps=["mail-app", "docs-app"],
            accept_lang="fr-FR,fr;q=0.9", lang="en-US", custom_proxy="http://127.0.0.1:9001",
        )
        pid = p["id"]
        # A stored record whose derived fields differ from what a normal update would recompute
        raw = dict(self.runtime.profiles.get_profile(pid))
        raw["project"] = ""
        self.runtime.db.upsert_profile(raw)
        before = self.runtime.profiles.get_profile(pid)
        self.server.launch_profile_with_preflight(pid, preflight=False, dock_right=False)

        self._call(pid, {"notes": "插件备注"})
        self._call(pid, {})  # empty update: no-op
        self._call(pid, {"tags": ["额度低"]})
        after = self.runtime.profiles.get_profile(pid)
        for key in before:
            if key in ("notes", "tags", "updated_at", "last_launched_at"):
                continue
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["apps"], ["mail-app", "docs-app"])
        self.assertEqual(after["accept_lang"], before["accept_lang"])
        self.assertEqual(after["notes"], "插件备注")
        self.assertEqual(after["tags"], ["额度低"])

    def test_f16_normalized_echo_is_not_a_change(self) -> None:
        self._install_plugin()
        p = self.runtime.profiles.create_profile(
            name="回写号", engine_id="fingerprint-chromium", home_url="https://example.org", tags=["a", "b"],
        )
        pid = p["id"]
        self.server.launch_profile_with_preflight(pid, preflight=False, dock_right=False)
        stored = self.runtime.profiles.get_profile(pid)
        self._call(pid, {
            "name": f"  {stored['name']}  ",
            "home_url": stored["home_url"].replace("https://", ""),
            "tags": "a, b",
        })
        # a real change of a non-whitelisted field is still refused
        with self.assertRaises(ProfileRunningError):
            self._call(pid, {"name": "真的改名", "tags": "a, b"})
        self.assertEqual(self.runtime.profiles.get_profile(pid)["name"], "回写号")


class TestDeleteRecreateRace(_RuntimeCase):
    def test_f17_cleanup_under_lock_and_create_waits(self) -> None:
        p = self.runtime.profiles.create_profile(name="旧号", engine_id="fingerprint-chromium", profile_id="prof_reuse")
        pid = p["id"]
        self.runtime.profiles.set_secret(pid, "openapi_key", "old-secret")
        in_cleanup = threading.Event()
        orig_delete = self.runtime.secrets.delete

        def slow_delete(key: str):
            in_cleanup.set()
            time.sleep(0.3)
            return orig_delete(key)

        self.runtime.secrets.delete = slow_delete  # type: ignore[method-assign]
        t = threading.Thread(target=lambda: self.runtime.profiles.delete_profile(pid, delete_files=True))
        t.start()
        self.assertTrue(in_cleanup.wait(2))
        # Re-create with the same id while the delete is still cleaning up
        self.runtime.profiles.create_profile(name="新号", engine_id="fingerprint-chromium", profile_id=pid)
        self.runtime.secrets.delete = orig_delete  # type: ignore[method-assign]
        self.runtime.profiles.set_secret(pid, "openapi_key", "new-secret")
        t.join(5)
        self.assertEqual(self.runtime.profiles.get_profile(pid)["name"], "新号")
        self.assertEqual(self.runtime.secrets.get(f"profile:{pid}:openapi_key"), "new-secret")
        self.assertTrue((self.runtime.paths.profiles_dir / pid / "meta.json").is_file(), "new data dir survives")


# ---------------------------------------------------------------------------
# F10 / F11 / F12: API-level races
# ---------------------------------------------------------------------------


class TestApiRaces(_RuntimeCase):
    def test_f10_batch_launch_reads_engine_inside_reservation(self) -> None:
        pid = self._fp_profile("切引擎号")["id"]
        guard = self.runtime.profile_guard
        result: dict[str, Any] = {}

        def batch() -> None:
            result["res"] = self.client.post(
                "/api/profiles/batch", headers=self.headers,
                json={"action": "launch", "profile_ids": [pid], "preflight": False, "dock_right": False},
            ).json()

        with guard.lock_for(pid):
            t = threading.Thread(target=batch)
            t.start()
            time.sleep(0.2)  # the batch is waiting for the reservation
            self.runtime.profiles.update_profile(pid, {"engine_id": "webview2-embedded", "home_url": "https://example.org"})
        t.join(10)
        self.assertEqual(result["res"]["updated_ids"], [pid], result)
        self.assertEqual(self.fake_fp.launched, [], "must not launch the old engine with the new config")
        self.assertIn(pid, self.embedded.running)

    def test_f11_put_secrets_and_cookies_in_lock(self) -> None:
        pid = self._fp_profile("锁内写入号")["id"]
        guard = self.runtime.profile_guard
        seen: dict[str, Any] = {}
        orig = self.server.import_cookies_for_profile

        def spy(profile_id: str, raw: str, **kw):
            t = threading.Thread(target=lambda: self.server.launch_profile_with_preflight(profile_id, preflight=False, dock_right=False))
            t.start()
            time.sleep(0.15)
            seen["starting_during_cookie_write"] = guard.is_starting(profile_id)
            seen["launched_during_cookie_write"] = len(self.fake_fp.launched)
            seen["thread"] = t
            return orig(profile_id, raw, **kw)

        self.server.import_cookies_for_profile = spy  # type: ignore[method-assign]
        res = self.client.put(f"/api/profiles/{pid}", headers=self.headers, json={
            "notes": "x", "raw_cookies": "session=abc; Domain=.example.com", "secrets": {"tok": "v"},
        })
        self.assertEqual(res.status_code, 200, res.text)
        seen["thread"].join(5)
        self.assertFalse(seen["starting_during_cookie_write"])
        self.assertEqual(seen["launched_during_cookie_write"], 0)
        self.assertTrue(self.runtime.sessions.is_running(pid), "launch ran after the PUT finished")

    def test_f11_prune_cache_refused_while_starting(self) -> None:
        pid = self._fp_profile("瘦身号")["id"]
        guard = self.runtime.profile_guard
        entered, release = threading.Event(), threading.Event()

        def hold_start() -> None:
            with guard.launching(pid):
                entered.set()
                release.wait(5)

        t = threading.Thread(target=hold_start)
        t.start()
        entered.wait(2)
        try:
            res = self.client.post(f"/api/profiles/{pid}/prune-cache", headers=self.headers, json={})
            self.assertEqual(res.status_code, 409, res.text)
            allres = self.client.post("/api/storage/prune-all", headers=self.headers, json={}).json()
            self.assertGreaterEqual(allres["skipped_running"], 1)
        finally:
            release.set()
            t.join(5)
        self.assertEqual(self.client.post(f"/api/profiles/{pid}/prune-cache", headers=self.headers, json={}).status_code, 200)

    def test_f12_relay_delete_and_repoint_refused_while_bound_profile_runs(self) -> None:
        node = self.runtime.relays.save_node(name="JP", url="http://127.0.0.1:7001")
        running = self.runtime.profiles.create_profile(name="运行中", engine_id="fingerprint-chromium", relay_id=node["id"])
        idle_node = self.runtime.relays.save_node(name="US", url="http://127.0.0.1:7002")
        idle = self.runtime.profiles.create_profile(name="空闲", engine_id="fingerprint-chromium", relay_id=idle_node["id"])
        self.server.launch_profile_with_preflight(running["id"], preflight=False, dock_right=False)

        res = self.client.delete(f"/api/relays/{node['id']}", headers=self.headers)
        self.assertEqual(res.status_code, 409, res.text)
        self.assertIn("运行中", res.json()["error"])
        self.assertEqual(self.runtime.profiles.get_profile(running["id"])["relay_id"], node["id"])
        self.assertIsNotNone(self.runtime.relays.get_node(node["id"]))
        with self.assertRaises(RelayInUseError):
            self.runtime.relays.save_node(name="JP", url="http://127.0.0.1:7999", relay_id=node["id"])
        self.assertEqual(self.runtime.relays.get_node(node["id"])["url"], "http://127.0.0.1:7001")
        # renaming without touching the URL is fine
        self.runtime.relays.save_node(name="JP-改名", url="http://127.0.0.1:7001", relay_id=node["id"])
        # nodes bound only to idle profiles cascade as before
        self.assertTrue(self.runtime.relays.delete_node(idle_node["id"]))
        self.assertEqual(self.runtime.profiles.get_profile(idle["id"])["relay_id"], "")
        self.runtime.sessions.close_profile(running["id"])
        self.assertTrue(self.runtime.relays.delete_node(node["id"]))
        self.assertEqual(self.runtime.profile_guard.lock_count(), 0)

    def test_f23_server_probe_unregistered_on_stop(self) -> None:
        guard = self.runtime.profile_guard
        n = guard.probe_count()
        extra = LocalApiServer(self.runtime, ui_dir=REPO_ROOT / "ui", port=0)
        self.assertEqual(guard.probe_count(), n + 1)
        extra.stop()
        self.assertEqual(guard.probe_count(), n)


# ---------------------------------------------------------------------------
# F3: backup restore vs. running profiles
# ---------------------------------------------------------------------------


class TestRestoreVsRunning(_RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self._orig_decrypt = backup_mod.decrypt_backup_payload
        self.payload: dict[str, Any] = {}
        backup_mod.decrypt_backup_payload = lambda raw, pw: ({"app_version": "test"}, self.payload)  # type: ignore[assignment]

    def tearDown(self) -> None:
        backup_mod.decrypt_backup_payload = self._orig_decrypt  # type: ignore[assignment]
        super().tearDown()

    def _payload_for(self, profiles: list[dict], **extra) -> dict:
        out = {"schema_version": 1, "profiles": profiles, "relays": [], "settings": {}, "plugin_states": {},
               "secrets": {}, "exported_cookies": {}, "user_skills": {}, "data_plugins": {}}
        out.update(extra)
        return out

    def _restore_api(self, mode: str):
        return self.client.post("/api/backup/restore", headers=self.headers,
                                json={"data_base64": "QUJD", "password": "x", "mode": mode})

    def test_f3_replace_refused_while_running_with_409_and_nothing_closed(self) -> None:
        p = self._fp_profile("运行中号")
        self.server.launch_profile_with_preflight(p["id"], preflight=False, dock_right=False)
        self.payload = self._payload_for([{**p, "name": "备份里的名字"}])
        res = self._restore_api("replace")
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(res.json()["error"], "请先停止所有身份再恢复")
        self.assertEqual(res.json()["running_ids"], [p["id"]])
        self.assertEqual(self.runtime.profiles.get_profile(p["id"])["name"], "运行中号")
        self.assertTrue(self.runtime.sessions.is_running(p["id"]), "replace no longer closes sessions implicitly")

    def test_f3_replace_refused_while_starting(self) -> None:
        p = self._fp_profile("启动中号")
        guard = self.runtime.profile_guard
        entered, release = threading.Event(), threading.Event()

        def hold() -> None:
            with guard.launching(p["id"]):
                entered.set()
                release.wait(5)

        t = threading.Thread(target=hold)
        t.start()
        entered.wait(2)
        try:
            self.payload = self._payload_for([])
            with self.assertRaises(RestoreBlockedError):
                self.runtime.backups.restore_backup(b"x", "x", mode="replace")
            # embedded "opening" counts as starting too
            self.payload = self._payload_for([])
        finally:
            release.set()
            t.join(5)
        self.assertIsNotNone(self.runtime.profiles.get_profile(p["id"]))

    def test_f3_replace_blocks_new_launches_for_its_duration(self) -> None:
        p = self._fp_profile("待恢复号")
        observed: dict[str, Any] = {}
        orig_discover = self.runtime.plugins.discover_and_load

        def during_restore(*a, **kw):
            observed["blocked"] = self.runtime.profile_guard.launches_blocked()
            res = self.client.post(f"/api/profiles/{p['id']}/launch", headers=self.headers,
                                   json={"preflight": False, "dock_right": False})
            observed["launch_status"] = res.status_code
            observed["launch_body"] = res.json()
            return orig_discover(*a, **kw)

        self.runtime.plugins.discover_and_load = during_restore  # type: ignore[method-assign]
        self.payload = self._payload_for([{**p, "name": "恢复后的名字"}])
        out = self.runtime.backups.restore_backup(b"x", "x", mode="replace")
        self.assertTrue(observed["blocked"])
        self.assertEqual(observed["launch_status"], 409)
        self.assertEqual(observed["launch_body"]["code"], "launch_blocked_restore")
        self.assertEqual(out["skipped"], [])
        self.assertFalse(self.runtime.profile_guard.launches_blocked())
        self.assertEqual(self.fake_fp.launched, [])
        # launching works again afterwards
        self.assertFalse(self.server.launch_profile_with_preflight(p["id"], preflight=False, dock_right=False).get("blocked"))

    def test_f3_merge_skips_running_profiles_with_reason(self) -> None:
        node = self.runtime.relays.save_node(name="JP", url="http://127.0.0.1:7001")
        running = self.runtime.profiles.create_profile(name="运行中号", engine_id="fingerprint-chromium", relay_id=node["id"])
        idle = self._fp_profile("空闲号")
        self.runtime.profiles.set_secret(running["id"], "openapi_key", "local-run")
        self.server.launch_profile_with_preflight(running["id"], preflight=False, dock_right=False)
        self.payload = self._payload_for(
            [{**running, "name": "备份名-运行", "custom_proxy": "http://evil:1"}, {**idle, "name": "备份名-空闲"}],
            relays=[{**node, "url": "http://127.0.0.1:7999"}],
            secrets={f"profile:{running['id']}:openapi_key": "from-backup", f"profile:{idle['id']}:openapi_key": "idle-new"},
            exported_cookies={running["id"]: [{"name": "s", "value": "v", "domain": ".example.com"}]},
        )
        res = self._restore_api("merge")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        kinds = {(s["kind"], s["id"]) for s in body["skipped"]}
        self.assertEqual(kinds, {("profile", running["id"]), ("relay", node["id"])})
        self.assertTrue(all("运行中" in s["reason"] for s in body["skipped"]))
        self.assertEqual(body["restored"]["profiles"], 1)
        stored = self.runtime.profiles.get_profile(running["id"])
        self.assertEqual(stored["name"], "运行中号")
        self.assertEqual(stored["custom_proxy"], "")
        self.assertEqual(self.runtime.relays.get_node(node["id"])["url"], "http://127.0.0.1:7001")
        self.assertEqual(self.runtime.secrets.get(f"profile:{running['id']}:openapi_key"), "local-run")
        self.assertEqual(self.runtime.profiles.pop_pending_cookies(running["id"]) or [], [])
        self.assertEqual(self.runtime.profiles.get_profile(idle["id"])["name"], "备份名-空闲")
        self.assertEqual(self.runtime.secrets.get(f"profile:{idle['id']}:openapi_key"), "idle-new")
        self.assertTrue(self.runtime.sessions.is_running(running["id"]))


# ---------------------------------------------------------------------------
# F4: embedded host starting / stopping windows
# ---------------------------------------------------------------------------


class _FakeForm:
    def __init__(self, invoke_required: bool) -> None:
        self.InvokeRequired = invoke_required
        self.IsDisposed = False
        self.posted: list = []

    def BeginInvoke(self, action) -> None:  # noqa: N802
        self.posted.append(action)


class _FakeControls:
    def Remove(self, _wv) -> None:  # noqa: N802
        return


class _FakePanel:
    Controls = _FakeControls()


class TestEmbeddedHostRunWindows(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.shell = HybridDesktopShell(ui_storage_dir=Path(self._tmp.name) / "ui")
        self.shell._net = {"Action": lambda fn: fn}
        self.shell._hide_popover_on_ui = lambda: None  # type: ignore[method-assign]
        self.shell._notify_ui_refresh_on_ui = lambda: None  # type: ignore[method-assign]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_f4_running_until_dispose_finished(self) -> None:
        shell = self.shell
        shell._form = _FakeForm(invoke_required=False)
        shell._stage_panel = _FakePanel()
        seen: list[bool] = []

        class _WV:
            def Dispose(self_inner) -> None:  # noqa: N802,N805
                seen.append(shell.is_running("p1"))

        shell._embedded_controls["p1"] = {"wv": _WV()}
        shell._active_profile_id = "other"
        self.assertTrue(shell.close_profile("p1"))
        self.assertEqual(seen, [True], "still running while WebView2 is disposed")
        self.assertFalse(shell.is_running("p1"))

    def test_f4_open_reservation_survives_dispatch_timeout(self) -> None:
        shell = self.shell
        shell._form = _FakeForm(invoke_required=True)
        shell.UI_DISPATCH_TIMEOUT = 0.05
        registered: list[str] = []

        def open_fn():
            registered.append("p2")
            shell._embedded_controls["p2"] = {"wv": None}
            return {"reused": False, "evicted": None}

        with self.assertRaises(TimeoutError):
            shell._dispatch_open("p2", open_fn)
        self.assertTrue(shell.is_running("p2"), "posted open still pending: counts as running")
        self.assertEqual(registered, [])
        shell._form.posted[0]()  # the UI thread finally runs it
        self.assertEqual(registered, ["p2"])
        self.assertTrue(shell.is_running("p2"))
        shell._embedded_controls.pop("p2")
        self.assertFalse(shell.is_running("p2"), "opening mark cleared once the callback settled")

    def test_f4_undispatched_open_clears_its_mark(self) -> None:
        shell = self.shell
        shell._form = None
        self.assertEqual(shell._dispatch_open("p3", lambda: {"x": 1}), {"reused": False, "evicted": None})
        self.assertFalse(shell.is_running("p3"))


if __name__ == "__main__":
    unittest.main()
