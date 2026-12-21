"""Plugin image icons: manifest icon_image / drawer_icon_image resolution and serving."""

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
from core.plugin_system import PLUGIN_ICON_MAX_BYTES, PluginRegistry

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><rect width="16" height="16"/></svg>'


class TestPluginIcons(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.paths = PrismPaths.from_root(repo_root=REPO_ROOT, data_dir=Path(self._tmp.name) / "data")
        self.paths.ensure_dirs()
        self.db = PrismDatabase(self.paths.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install(self, pid: str, manifest_extra: dict, files: dict[str, bytes], enabled: bool = True) -> PluginRegistry:
        pdir = self.paths.data_plugins_dir / pid
        pdir.mkdir(parents=True, exist_ok=True)
        for rel, data in files.items():
            f = pdir / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
        manifest = {
            "id": pid,
            "name": pid,
            "version": "1.2.0",
            "target_app": "global",
            "entry": "plugin.py",
            "ui_icon": "🧪",
            "drawer_entry": "ui/drawer.html",
            "default_enabled": enabled,
            **manifest_extra,
        }
        (pdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (pdir / "plugin.py").write_text(
            "from core.plugin_system import BasePlugin\n"
            "class P(BasePlugin):\n    pass\n"
            "def create_plugin(m):\n    return P(m)\n",
            encoding="utf-8",
        )
        (pdir / "ui").mkdir(exist_ok=True)
        (pdir / "ui" / "drawer.html").write_text("<html></html>", encoding="utf-8")
        reg = PluginRegistry(self.paths, self.db)
        reg.discover_and_load()
        return reg

    def _item(self, reg: PluginRegistry, pid: str) -> dict:
        return next(p for p in reg.list_plugins() if p["id"] == pid)

    def test_valid_icon_resolves_to_versioned_url(self) -> None:
        reg = self._install("ico-ok", {"icon_image": "ui/icon.svg"}, {"ui/icon.svg": SVG})
        item = self._item(reg, "ico-ok")
        self.assertEqual(item["icon_url"], "/plugin-ui/ico-ok/ui/icon.svg?v=1.2.0")
        self.assertEqual(item["drawer_icon_url"], item["icon_url"], "drawer falls back to icon_image")
        self.assertEqual(item["ui_icon"], "🧪", "emoji kept as fallback")

    def test_drawer_icon_image_overrides_and_scopes(self) -> None:
        reg = self._install(
            "ico-scope",
            {
                "icon_image": "ui/icon.svg",
                "drawer_icon_image": "ui/tab.png",
                "profile_drawer": {"entry": "ui/drawer.html", "mode": "tab", "icon_image": "ui/profile.webp"},
            },
            {"ui/icon.svg": SVG, "ui/tab.png": b"\x89PNG\r\n\x1a\n", "ui/profile.webp": b"RIFF0000WEBP"},
        )
        item = self._item(reg, "ico-scope")
        self.assertTrue(item["drawer_icon_url"].startswith("/plugin-ui/ico-scope/ui/tab.png"))
        prof_panels = reg.get_panels_for_profile({"name": "P", "app_id": "", "apps": []}, view_scope="profile")
        ov_panels = reg.get_panels_for_profile(None, view_scope="overview")
        self.assertIn("ui/profile.webp", prof_panels[0]["drawer_icon_url"])
        self.assertIn("ui/tab.png", ov_panels[0]["drawer_icon_url"])
        self.assertIn("ui/icon.svg", prof_panels[0]["ui_icon_url"])

    def test_invalid_icons_fall_back_to_emoji(self) -> None:
        big = b"<svg>" + b" " * (PLUGIN_ICON_MAX_BYTES + 1) + b"</svg>"
        cases = {
            "ico-ext": ({"icon_image": "ui/icon.gif"}, {"ui/icon.gif": b"GIF89a"}),
            "ico-big": ({"icon_image": "ui/icon.svg"}, {"ui/icon.svg": big}),
            "ico-missing": ({"icon_image": "ui/none.svg"}, {}),
            "ico-escape": ({"icon_image": "../ico-ext/ui/icon.gif"}, {}),
        }
        for pid, (extra, files) in cases.items():
            reg = self._install(pid, extra, files)
            item = self._item(reg, pid)
            self.assertEqual(item["icon_url"], "", pid)
            self.assertEqual(item["ui_icon"], "🧪", pid)

    def test_disabled_plugin_serves_only_declared_icon(self) -> None:
        reg = self._install(
            "ico-off", {"icon_image": "ui/icon.svg"}, {"ui/icon.svg": SVG, "ui/other.svg": SVG}, enabled=False
        )
        self.assertIsNotNone(reg.get_plugin_ui_asset("ico-off", "ui/icon.svg"))
        self.assertIsNone(reg.get_plugin_ui_asset("ico-off", "ui/other.svg"))
        self.assertIsNone(reg.get_plugin_ui_asset("ico-off", "ui/drawer.html"))


if __name__ == "__main__":
    unittest.main()
