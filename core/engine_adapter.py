"""Pluggable browser EngineAdapter abstraction and SessionManager with concurrency guard.

Default primary engine: `adryfish/fingerprint-chromium` (verified baseline 148.0.7778.215).
Launches as a clean, standard human-operated browser process (zero automation flags,
zero auto-login or verification bypasses) while enforcing deterministic per-profile
fingerprint seeds, proxy routing, timezone alignment, WebRTC leak prevention,
and bounded disk cache sizes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.database import PrismDatabase, utc_now_iso
from core.paths import PrismPaths
from core.profile_manager import normalize_accept_lang

APP_START_URLS: dict[str, str] = {}

DISK_CACHE_LIMIT_BYTES = 32 * 1024 * 1024   # 32 MB
MEDIA_CACHE_LIMIT_BYTES = 16 * 1024 * 1024  # 16 MB


def resolve_network_bucket(
    profile: dict[str, Any],
    relay_node: dict[str, Any] | None = None,
) -> str:
    """Group sessions that share the same outbound exit IP / network proxy.

    Accounts bound to distinct Clash exit ports (different exit IPs) get separate
    buckets so they can stay warm simultaneously without triggering same-IP risk.
    """
    if relay_node:
        exit_ip = str(relay_node.get("exit_ip") or "").strip()
        if exit_ip:
            return f"ip:{exit_ip}"
        url = str(relay_node.get("url") or "").strip().lower()
        if url:
            return f"proxy:{url}"
        rid = str(relay_node.get("id") or "").strip()
        if rid:
            return f"relay:{rid}"
    relay_id = str(profile.get("relay_id") or "").strip()
    if relay_id:
        return f"relay:{relay_id}"
    custom = str(profile.get("custom_proxy") or "").strip().lower()
    if custom:
        return f"proxy:{custom}"
    return "default-network"


@dataclass
class RunningSession:
    profile_id: str
    engine_id: str
    pid: int
    started_at: str
    relay_id: str = ""
    proxy_url: str = ""
    timezone: str = ""
    network_bucket: str = "default-network"
    command: list[str] = field(default_factory=list)
    _process: subprocess.Popen[Any] | None = field(default=None, repr=False)

    def is_alive(self) -> bool:
        if self._process is None:
            return False
        return self._process.poll() is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "engine_id": self.engine_id,
            "pid": self.pid,
            "started_at": self.started_at,
            "relay_id": self.relay_id,
            "proxy_url": self.proxy_url,
            "timezone": self.timezone,
            "network_bucket": self.network_bucket,
            "alive": self.is_alive(),
        }


class EngineAdapter(ABC):
    """Abstract contract for pluggable browser engines (Chromium / future Camoufox)."""

    engine_id: str
    display_name: str

    @abstractmethod
    def get_executable_path(self) -> Path | None:
        """Return the resolved executable path if installed locally."""

    def is_available(self) -> bool:
        # Dev aid: PRISMDOCK_SIMULATE_MISSING_ENGINE=fingerprint-chromium makes the
        # engine report as not installed, to test the "kernel missing" UI locally.
        simulated = os.environ.get("PRISMDOCK_SIMULATE_MISSING_ENGINE", "")
        if self.engine_id in {s.strip() for s in simulated.split(",") if s.strip()}:
            return False
        exe = self.get_executable_path()
        return bool(exe and exe.exists())

    @abstractmethod
    def build_launch_command(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
    ) -> list[str]:
        """Build the deterministic CLI invocation for launching this profile."""

    @abstractmethod
    def launch(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
    ) -> RunningSession:
        """Launch a visible isolated browser window for interactive user operation."""

    def close(self, session: RunningSession, timeout: float = 5.0) -> None:
        proc = session._process
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()


class FingerprintChromiumAdapter(EngineAdapter):
    """Primary Chrome-ecosystem engine using adryfish/fingerprint-chromium."""

    engine_id = "fingerprint-chromium"
    display_name = "Fingerprint-Chromium (Chrome 内核)"

    def __init__(self, paths: PrismPaths) -> None:
        self.paths = paths

    def get_engine_meta(self) -> dict[str, Any]:
        if not self.paths.engine_meta_path.exists():
            return {}
        try:
            return json.loads(self.paths.engine_meta_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def get_executable_path(self) -> Path | None:
        meta = self.get_engine_meta()
        raw = meta.get("executable_path")
        if raw:
            exe = Path(raw)
            if exe.exists():
                return exe
        root = self.paths.engines_dir / "fingerprint-chromium"
        if root.exists():
            matches = sorted(root.rglob("chrome.exe"), key=lambda p: len(p.parts))
            if matches:
                return matches[0]
        return None

    def resolve_urls(self, profile: dict[str, Any], start_urls: list[str] | None = None) -> list[str]:
        if start_urls:
            return start_urls
        configured = [str(u).strip() for u in (profile.get("start_urls") or []) if str(u).strip()]
        if configured:
            return configured
        urls: list[str] = []
        app_id = (profile.get("app_id") or "").strip().lower()
        if app_id and app_id in APP_START_URLS:
            urls.append(APP_START_URLS[app_id])
        for aid in profile.get("apps", []):
            url = APP_START_URLS.get(str(aid).lower())
            if url and url not in urls:
                urls.append(url)
        return urls or ["about:blank"]

    def build_launch_command(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
    ) -> list[str]:
        exe = self.get_executable_path()
        if not exe:
            raise FileNotFoundError(
                "未检测到本地 fingerprint-chromium 内核，请先运行引擎下载器。"
            )

        seed = int(profile["fingerprint_seed"])
        user_data_dir = str(Path(profile["browser_data_path"]).resolve())
        lang = profile.get("lang") or "en-US"
        accept_lang = normalize_accept_lang(lang, profile.get("accept_lang"))

        tz = (profile.get("custom_timezone") or "").strip()
        if not tz and relay_node and relay_node.get("timezone"):
            tz = str(relay_node["timezone"])

        cmd = [
            str(exe),
            f"--user-data-dir={user_data_dir}",
            f"--fingerprint={seed}",
            "--fingerprint-platform=windows",
            f"--lang={lang}",
            f"--accept-lang={accept_lang}",
            "--disable-non-proxied-udp",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            f"--disk-cache-size={DISK_CACHE_LIMIT_BYTES}",
            f"--media-cache-size={MEDIA_CACHE_LIMIT_BYTES}",
            "--no-first-run",
            "--no-default-browser-check",
        ]

        if tz:
            cmd.append(f"--timezone={tz}")

        proxy_url = (relay_node or {}).get("url") or (profile.get("custom_proxy") or "").strip()
        if proxy_url:
            cmd.append(f"--proxy-server={proxy_url}")

        cmd.extend(self.resolve_urls(profile, start_urls))
        return cmd

    def launch(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
    ) -> RunningSession:
        Path(profile["browser_data_path"]).mkdir(parents=True, exist_ok=True)
        cmd = self.build_launch_command(profile, relay_node=relay_node, start_urls=start_urls)

        creationflags = 0
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP

        proc = subprocess.Popen(cmd, creationflags=creationflags)
        tz = (profile.get("custom_timezone") or (relay_node or {}).get("timezone") or "")
        proxy_url = (relay_node or {}).get("url") or (profile.get("custom_proxy") or "").strip()
        return RunningSession(
            profile_id=profile["id"],
            engine_id=self.engine_id,
            pid=proc.pid,
            started_at=utc_now_iso(),
            relay_id=(relay_node or {}).get("id", ""),
            proxy_url=str(proxy_url),
            timezone=str(tz),
            command=cmd,
            _process=proc,
        )


class WebView2EmbeddedAdapter(EngineAdapter):
    """Single-window native Edge WebView2 isolated single-app container adapter.

    Hosted directly inside PrismDock's Windows native hybrid shell via isolated
    per-profile CoreWebView2Environment instances (separate UserDataFolder,
    per-account Clash/custom proxy, WebRTC non-proxied UDP blocking, bounded cache,
    passive plugin-scoped quota capture, and CDP timezone alignment).
    """

    engine_id = "webview2-embedded"
    display_name = "内置单窗 (Edge WebView2 · 单应用隔离工作区)"

    def __init__(self, paths: PrismPaths) -> None:
        self.paths = paths

    def get_executable_path(self) -> Path | None:
        return None

    def is_available(self) -> bool:
        return sys.platform == "win32"

    def resolve_user_data_dir(self, profile: dict[str, Any]) -> Path:
        bdata = Path(profile["browser_data_path"]).resolve()
        if bdata.name == "webview2_data":
            return bdata
        return bdata.parent / "webview2_data"

    def resolve_start_url(
        self,
        profile: dict[str, Any],
        start_urls: list[str] | None = None,
        app_plugin: dict[str, Any] | None = None,
    ) -> str:
        if start_urls:
            return start_urls[0]
        if app_plugin and app_plugin.get("home_url"):
            return str(app_plugin["home_url"])
        custom_home = str(profile.get("home_url") or "").strip()
        if custom_home:
            return custom_home
        prof_starts = profile.get("start_urls") or []
        if prof_starts:
            return str(prof_starts[0])
        app_id = (profile.get("app_id") or "").strip().lower()
        if app_id and app_id in APP_START_URLS:
            return APP_START_URLS[app_id]
        return "about:blank"

    def build_browser_arguments(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
    ) -> str:
        args = [
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            f"--disk-cache-size={DISK_CACHE_LIMIT_BYTES}",
            f"--media-cache-size={MEDIA_CACHE_LIMIT_BYTES}",
        ]
        proxy_url = (relay_node or {}).get("url") or (profile.get("custom_proxy") or "").strip()
        if proxy_url:
            args.append(f"--proxy-server={proxy_url}")
        return " ".join(args)

    def build_launch_command(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
    ) -> list[str]:
        return [
            "webview2-embedded",
            f"--user-data-dir={self.resolve_user_data_dir(profile)}",
            *self.build_browser_arguments(profile, relay_node=relay_node).split(),
            self.resolve_start_url(profile, start_urls),
        ]

    def launch(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
    ) -> RunningSession:
        raise RuntimeError(
            "webview2-embedded profiles are launched inside the PrismDock hybrid desktop shell."
        )


class EngineRegistry:
    """Registry holding pluggable browser engine adapters."""

    def __init__(self, paths: PrismPaths) -> None:
        self._adapters: dict[str, EngineAdapter] = {}
        self.register(FingerprintChromiumAdapter(paths))
        self.register(WebView2EmbeddedAdapter(paths))

    def register(self, adapter: EngineAdapter) -> None:
        self._adapters[adapter.engine_id] = adapter

    def get(self, engine_id: str) -> EngineAdapter:
        if engine_id not in self._adapters:
            raise KeyError(f"Engine adapter not registered: {engine_id}")
        return self._adapters[engine_id]

    def list_engines(self) -> list[dict[str, Any]]:
        out = []
        for adapter in self._adapters.values():
            exe = adapter.get_executable_path()
            out.append(
                {
                    "engine_id": adapter.engine_id,
                    "display_name": adapter.display_name,
                    "available": adapter.is_available(),
                    "executable_path": str(exe) if exe else None,
                }
            )
        return out


class SessionManager:
    """Tracks live browser sessions and enforces per-network + global concurrency caps."""

    def __init__(
        self,
        db: PrismDatabase,
        engines: EngineRegistry,
        default_max_concurrent: int = 4,
        default_same_network_max: int = 1,
    ) -> None:
        self.db = db
        self.engines = engines
        self._lock = threading.RLock()
        self._sessions: dict[str, RunningSession] = {}
        if self.db.get_setting("max_concurrent") is None:
            self.db.set_setting("max_concurrent", default_max_concurrent)
        if self.db.get_setting("same_network_max_concurrent") is None:
            self.db.set_setting("same_network_max_concurrent", default_same_network_max)

    @property
    def max_concurrent(self) -> int:
        val = self.db.get_setting("max_concurrent", 4)
        try:
            return max(1, int(val))
        except (TypeError, ValueError):
            return 4

    @property
    def same_network_max_concurrent(self) -> int:
        val = self.db.get_setting("same_network_max_concurrent", 1)
        try:
            return max(1, int(val))
        except (TypeError, ValueError):
            return 1

    def _reap_dead(self) -> None:
        dead = [pid for pid, sess in self._sessions.items() if not sess.is_alive()]
        for pid in dead:
            self._sessions.pop(pid, None)

    def list_running(self) -> list[dict[str, Any]]:
        with self._lock:
            self._reap_dead()
            return [s.to_dict() for s in self._sessions.values()]

    def is_running(self, profile_id: str) -> bool:
        with self._lock:
            self._reap_dead()
            return profile_id in self._sessions

    def get_session(self, profile_id: str) -> RunningSession | None:
        with self._lock:
            self._reap_dead()
            return self._sessions.get(profile_id)

    def launch_profile(
        self,
        profile: dict[str, Any],
        *,
        relay_node: dict[str, Any] | None = None,
        start_urls: list[str] | None = None,
        enforce_cap: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            self._reap_dead()
            pid = profile["id"]
            if pid in self._sessions:
                return {"session": self._sessions[pid].to_dict(), "reused": True, "evicted": None}

            bucket = resolve_network_bucket(profile, relay_node)
            evicted_id: str | None = None
            if enforce_cap:
                # 1. Per-network / same-exit-IP concurrency guard (prevents same-IP multi-account risk)
                same_bucket = [s for s in self._sessions.values() if s.network_bucket == bucket]
                if len(same_bucket) >= self.same_network_max_concurrent:
                    victim = same_bucket[0]
                    self._sessions.pop(victim.profile_id, None)
                    adapter = self.engines.get(victim.engine_id)
                    adapter.close(victim)
                    evicted_id = victim.profile_id

                # 2. Global memory cap across all distinct exits
                if len(self._sessions) >= self.max_concurrent:
                    oldest_id = next(iter(self._sessions.keys()))
                    oldest = self._sessions.pop(oldest_id)
                    adapter = self.engines.get(oldest.engine_id)
                    adapter.close(oldest)
                    evicted_id = oldest_id

            adapter = self.engines.get(profile.get("engine_id", "fingerprint-chromium"))
            session = adapter.launch(profile, relay_node=relay_node, start_urls=start_urls)
            session.network_bucket = bucket
            self._sessions[pid] = session
            self.db.touch_profile_launched(pid)
            return {"session": session.to_dict(), "reused": False, "evicted": evicted_id}

    def close_profile(self, profile_id: str) -> bool:
        with self._lock:
            self._reap_dead()
            session = self._sessions.pop(profile_id, None)
            if not session:
                return False
            adapter = self.engines.get(session.engine_id)
            adapter.close(session)
            return True

    def close_all(self) -> int:
        with self._lock:
            self._reap_dead()
            count = 0
            for pid in list(self._sessions.keys()):
                if self.close_profile(pid):
                    count += 1
            return count
