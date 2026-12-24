"""Unified PrismRuntime bootstrap wiring all M1 core services together."""

from __future__ import annotations

from pathlib import Path

from core.backup_manager import BackupManager
from core.database import PrismDatabase
from core.engine_adapter import EngineRegistry, SessionManager
from core.engine_installer import EngineInstaller
from core.paths import PrismPaths
from core.pin_lock import PinLockManager
from core.plugin_installer import PluginInstaller
from core.plugin_system import PluginRegistry
from core.profile_guard import ProfileRunGuard
from core.profile_manager import ProfileManager
from core.relay_service import RelayService
from core.secrets_store import SecretsVault
from core.skill_engine import SkillEngine
from core.updater import UpdateManager


class PrismRuntime:
    """Central local runtime shared by HTTP API, CLI, and desktop shell."""

    def __init__(
        self,
        repo_root: Path | None = None,
        data_dir: Path | None = None,
        app_root: Path | None = None,
    ) -> None:
        self.paths = PrismPaths.from_root(
            repo_root=repo_root,
            data_dir=data_dir,
            app_root=app_root,
        )
        self.paths.ensure_dirs()
        self.db = PrismDatabase(self.paths.db_path)
        self.secrets = SecretsVault(self.paths.secrets_path)
        self.pin_lock = PinLockManager(self.db)
        self.profiles = ProfileManager(self.paths, self.db, self.secrets)
        self.relays = RelayService(self.paths, self.db)
        self.engines = EngineRegistry(self.paths)
        self.sessions = SessionManager(self.db, self.engines)
        # Launch vs. edit mutual exclusion (P-11 #3). The desktop shell adds the embedded
        # WebView2 host as a second running probe when the API server is created.
        self.profile_guard = ProfileRunGuard([self.sessions.is_running])
        self.profiles.run_guard = self.profile_guard
        self.relays.run_guard = self.profile_guard
        self.plugins = PluginRegistry(
            self.paths,
            self.db,
            secrets=self.secrets,
            profiles=self.profiles,
            relays=self.relays,
        )
        self.engine_installer = EngineInstaller(self.paths, self.db, self.relays, plugins=self.plugins)
        self.plugin_installer = PluginInstaller(self.paths, self.db, self.plugins, self.relays)
        self.skills = SkillEngine(self.paths, self.db)
        self.updater = UpdateManager(self.paths, self.db, self.relays, plugins=self.plugins)
        self.backups = BackupManager(
            self.paths,
            self.db,
            self.secrets,
            self.profiles,
            self.relays,
            self.plugins,
            self.plugin_installer,
        )
        self.backups.run_guard = self.profile_guard

    def get_close_action(self) -> str:
        """Resolve normalized window close behavior: 'tray' | 'taskbar' | 'exit'."""
        raw = str(self.db.get_setting("close_action") or "").strip().lower()
        if raw in ("tray", "taskbar", "exit"):
            return raw
        return "tray" if bool(self.db.get_setting("minimize_to_tray", True)) else "exit"

    def bootstrap(self, *, adopt_legacy: bool = True) -> None:
        """Initialize default settings, load relays, discover plugins, and adopt M0 profiles."""
        legacy_tray = self.db.get_setting("minimize_to_tray")
        default_close = "exit" if legacy_tray is False else "tray"
        defaults = {
            "theme": "system",
            "bg_suspend_enabled": True,
            "minimize_to_tray": default_close == "tray",
            "close_action": default_close,
            "same_network_max_concurrent": 1,
            "auto_check_update": True,
            "update_proxy_id": "auto",
            "update_custom_proxy": "",
        }
        for key, val in defaults.items():
            if self.db.get_setting(key) is None:
                self.db.set_setting(key, val)
        if adopt_legacy:
            self.profiles.adopt_legacy_m0_profiles()
        self.plugins.discover_and_load()
