"""Minimal reference plugin demonstrating the PrismDock BasePlugin contract."""

from __future__ import annotations

from typing import Any

from core.plugin_system import BasePlugin, PluginManifest


class ExampleReferencePlugin(BasePlugin):
    """Reference implementation for custom app-scoped or global PrismDock plugins."""

    def get_response_url_patterns(self) -> list[str]:
        return []

    def get_panel_state(self, profile: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "plugin_id": self.manifest.id,
            "title": self.manifest.name,
            "target_app": self.manifest.target_app,
            "cards": [
                {
                    "title": "PrismDock 插件扩展契约就绪",
                    "body": (
                        f"当前档案：{profile['name'] if profile else '未选择'}。"
                        "新增任意应用适配或功能扩展插件时，"
                        "只需打包 manifest.json 与 plugin.py 并通过插件中心安装即可热生效。"
                    ),
                }
            ],
        }

    def handle_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if action_id == "ping":
            return {"ok": True, "plugin_id": self.manifest.id, "echo": payload}
        return super().handle_action(action_id, payload, profile)


def create_plugin(manifest: PluginManifest) -> BasePlugin:
    return ExampleReferencePlugin(manifest)
