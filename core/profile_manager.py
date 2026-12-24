"""Identity-first multi-app profile lifecycle and safe cache management."""

from __future__ import annotations

import json
import random
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from contextlib import nullcontext
from typing import Any, Iterable

from core.database import PrismDatabase, utc_now_iso
from core.paths import PrismPaths, atomic_write_json
from core.profile_guard import ProfileRunGuard, ProfileRunningError
from core.secrets_store import SecretsVault

# Only regenerable Chromium caches — NEVER includes Network/Cookies, Local Storage,
# IndexedDB, Session Storage, Sessions, Preferences, or meta.json.
SAFE_PRUNE_REL_DIRS: tuple[tuple[str, ...], ...] = (
    # Chromium / fingerprint-chromium profile layout
    ("Default", "Cache"),
    ("Default", "Code Cache"),
    ("Default", "GPUCache"),
    ("Default", "DawnWebGPUCache"),
    ("Default", "DawnGraphiteCache"),
    ("Default", "Service Worker", "CacheStorage"),
    ("Default", "Service Worker", "ScriptCache"),
    ("GrShaderCache",),
    ("ShaderCache",),
    ("GraphiteDawnCache",),
    ("Crashpad", "reports"),
    # Edge WebView2 embedded profile layout (EBWebView/Default/...)
    ("EBWebView", "Default", "Cache"),
    ("EBWebView", "Default", "Code Cache"),
    ("EBWebView", "Default", "GPUCache"),
    ("EBWebView", "Default", "DawnWebGPUCache"),
    ("EBWebView", "Default", "DawnGraphiteCache"),
    ("EBWebView", "Default", "Service Worker", "CacheStorage"),
    ("EBWebView", "Default", "Service Worker", "ScriptCache"),
    ("EBWebView", "GrShaderCache"),
    ("EBWebView", "ShaderCache"),
    ("EBWebView", "GraphiteDawnCache"),
    ("EBWebView", "Crashpad", "reports"),
)


@dataclass
class ProfileStorageStats:
    profile_id: str
    total_bytes: int
    reclaimable_bytes: int

    @property
    def total_mb(self) -> float:
        return round(self.total_bytes / (1024 * 1024), 2)

    @property
    def reclaimable_mb(self) -> float:
        return round(self.reclaimable_bytes / (1024 * 1024), 2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "total_bytes": self.total_bytes,
            "total_mb": self.total_mb,
            "reclaimable_bytes": self.reclaimable_bytes,
            "reclaimable_mb": self.reclaimable_mb,
        }


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def normalize_accept_lang(lang: str, accept_lang: str | None = None) -> str:
    """Return a pure comma-separated language list without ';q=' weights.

    adryfish/fingerprint-chromium passes --accept-lang directly into
    navigator.languages, so stripping ';q=' avoids malformed language arrays.
    """
    raw = accept_lang or (f"{lang},en" if not lang.lower().startswith("en") else f"{lang},en")
    parts: list[str] = []
    for token in raw.split(","):
        cleaned = token.split(";")[0].strip()
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    return ",".join(parts) or "en-US,en"


def normalize_tags(raw: list[str] | str | None) -> list[str]:
    """Normalize comma/Chinese-comma separated group tags into unique strings."""
    if raw is None:
        return []
    if isinstance(raw, str):
        tokens = raw.replace("，", ",").split(",")
    else:
        tokens = [str(item) for item in raw]
    out: list[str] = []
    for tok in tokens:
        cleaned = tok.strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def normalize_home_url(raw: str | None) -> str:
    """Normalize a single target website URL for generic embedded web containers."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ""
    if "://" not in cleaned and not cleaned.startswith("about:"):
        cleaned = f"https://{cleaned}"
    return cleaned


def normalize_start_urls(raw: list[str] | str | None) -> list[str]:
    """Normalize optional start URLs for free multi-tab fingerprint browsers."""
    if raw is None:
        return []
    if isinstance(raw, str):
        tokens = raw.replace("\r\n", "\n").splitlines()
    else:
        tokens = [str(item) for item in raw]
    out: list[str] = []
    for tok in tokens:
        cleaned = tok.strip()
        if not cleaned:
            continue
        if "://" not in cleaned and not cleaned.startswith("about:"):
            cleaned = f"https://{cleaned}"
        if cleaned not in out:
            out.append(cleaned)
    return out


class ProfileManager:
    """Manages isolated browser profiles, immutable fingerprint seeds, and cache pruning."""

    def __init__(
        self,
        paths: PrismPaths,
        db: PrismDatabase,
        secrets: SecretsVault | None = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.secrets = secrets
        # Set by PrismRuntime: refuses update / delete while the profile runs (see core/profile_guard.py)
        self.run_guard: ProfileRunGuard | None = None
        self.paths.ensure_dirs()

    def _generate_seed(self) -> int:
        return random.randint(100_000_000, 2_147_483_647)

    def create_profile(
        self,
        *,
        name: str,
        email: str = "",
        project: str = "默认空间",
        role: str = "general",
        app_id: str = "",
        apps: list[str] | None = None,
        tags: list[str] | str | None = None,
        relay_id: str = "",
        custom_proxy: str = "",
        home_url: str = "",
        start_urls: list[str] | str | None = None,
        engine_id: str = "fingerprint-chromium",
        lang: str = "en-US",
        accept_lang: str | None = None,
        custom_timezone: str = "",
        notes: str = "",
        seed: int | None = None,
        profile_id: str | None = None,
    ) -> dict[str, Any]:
        pid = profile_id or f"prof_{uuid.uuid4().hex[:8]}"
        # Same per-profile lock as update / delete: a create with a reused id waits for a
        # delete of that id to finish its secret / data-dir cleanup (never races it)
        with self._edit_guard(pid):
            return self._create_profile_locked(
                pid,
                name=name, email=email, project=project, role=role, app_id=app_id, apps=apps,
                tags=tags, relay_id=relay_id, custom_proxy=custom_proxy, home_url=home_url,
                start_urls=start_urls, engine_id=engine_id, lang=lang, accept_lang=accept_lang,
                custom_timezone=custom_timezone, notes=notes, seed=seed,
            )

    def _create_profile_locked(
        self,
        pid: str,
        *,
        name: str,
        email: str,
        project: str,
        role: str,
        app_id: str,
        apps: list[str] | None,
        tags: list[str] | str | None,
        relay_id: str,
        custom_proxy: str,
        home_url: str,
        start_urls: list[str] | str | None,
        engine_id: str,
        lang: str,
        accept_lang: str | None,
        custom_timezone: str,
        notes: str,
        seed: int | None,
    ) -> dict[str, Any]:
        if self.db.get_profile(pid):
            raise ValueError(f"Profile already exists: {pid}")

        profile_dir = self.paths.profiles_dir / pid
        data_subdir_name = "webview2_data" if engine_id == "webview2-embedded" else "browser_data"
        browser_data_dir = profile_dir / data_subdir_name
        browser_data_dir.mkdir(parents=True, exist_ok=True)
        (self.paths.downloads_dir / pid).mkdir(parents=True, exist_ok=True)

        locked_seed = int(seed) if seed is not None else self._generate_seed()
        now = utc_now_iso()

        resolved_app_id = (app_id or "").strip().lower()
        if resolved_app_id in ("web", "generic", "custom"):
            resolved_app_id = ""
        if engine_id == "webview2-embedded":
            if not resolved_app_id and apps:
                cand = str(apps[0]).strip().lower()
                if cand not in ("web", "generic", "custom"):
                    resolved_app_id = cand
            app_list = [resolved_app_id] if resolved_app_id else []
        else:
            if apps is not None:
                app_list = list(dict.fromkeys(str(a).strip().lower() for a in apps if str(a).strip()))
            elif resolved_app_id:
                app_list = [resolved_app_id]
            else:
                app_list = []

        tag_list = normalize_tags(tags)
        url_list = normalize_start_urls(start_urls)
        clean_home_url = normalize_home_url(home_url)
        clean_accept = normalize_accept_lang(lang, accept_lang)

        record: dict[str, Any] = {
            "id": pid,
            "name": name.strip() or pid,
            "email": email.strip(),
            "project": project.strip() or "默认空间",
            "role": role.strip() or "general",
            "app_id": resolved_app_id,
            "apps": app_list,
            "tags": tag_list,
            "engine_id": engine_id,
            "fingerprint_seed": locked_seed,
            "relay_id": relay_id.strip(),
            "custom_proxy": custom_proxy.strip(),
            "home_url": clean_home_url,
            "start_urls": url_list,
            "lang": lang,
            "accept_lang": clean_accept,
            "custom_timezone": custom_timezone.strip(),
            "browser_data_path": str(browser_data_dir),
            "notes": notes,
            "created_at": now,
            "updated_at": now,
            "last_launched_at": None,
        }

        meta = {
            "id": pid,
            "engine_id": engine_id,
            "app_id": resolved_app_id,
            "fingerprint_seed": locked_seed,
            "seed_locked": True,
            "created_at": now,
        }
        atomic_write_json(profile_dir / "meta.json", meta)
        self.db.upsert_profile(record)
        return self.db.get_profile(pid) or record

    def _edit_guard(self, profile_id: str):
        return self.run_guard.lock_for(profile_id) if self.run_guard is not None else nullcontext()

    def update_profile(
        self,
        profile_id: str,
        updates: dict[str, Any],
        *,
        running_allowed_fields: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Update profile metadata; refused while the profile is running or starting.

        `running_allowed_fields` is a closed whitelist of fields that may still change while
        the profile runs (the plugin facade passes `tags` / `notes`). Without a whitelist any
        update of a running profile is refused (UI / API / batch).

        While running, the update is first normalized into a candidate record (same rules as a
        normal update) and compared field by field with the stored record: a requested field
        whose normalized value equals the stored one is not a change. Only the changed
        whitelisted fields are written back; derived fields (apps, accept_lang, project, ...)
        are never recomputed, so a tags / notes write cannot touch launch configuration.
        """
        with self._edit_guard(profile_id):
            existing = self.db.get_profile(profile_id)
            if not existing:
                raise KeyError(f"Profile not found: {profile_id}")
            candidate = self._build_candidate(existing, updates or {})
            if self.run_guard is not None and self.run_guard.is_running(profile_id):
                if running_allowed_fields is None:
                    raise ProfileRunningError(profile_id)
                allowed = frozenset(running_allowed_fields)
                changed = self._changed_requested_fields(existing, candidate, updates or {})
                if not changed <= allowed:
                    raise ProfileRunningError(profile_id)
                if not changed:
                    return existing
                merged = dict(existing)
                for key in changed:
                    merged[key] = candidate[key]
                self.db.upsert_profile(merged)
                return self.db.get_profile(profile_id) or merged
            self.db.upsert_profile(candidate)
            return self.db.get_profile(profile_id) or candidate

    # fingerprint_seed and browser_data_path are immutable after creation
    _IMMUTABLE_FIELDS = frozenset({"id", "fingerprint_seed", "browser_data_path", "created_at"})

    def _changed_requested_fields(
        self, existing: dict[str, Any], candidate: dict[str, Any], updates: dict[str, Any]
    ) -> set[str]:
        """Requested keys whose normalized candidate value differs from the stored value."""
        return {
            k
            for k in updates
            if k in existing and k not in self._IMMUTABLE_FIELDS and candidate.get(k) != existing.get(k)
        }

    def _build_candidate(self, existing: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
        """The record an update would store (normalized, derived fields recomputed). No write."""
        forbidden = self._IMMUTABLE_FIELDS
        merged = dict(existing)
        for k, v in updates.items():
            if k in forbidden or k not in existing:
                continue
            merged[k] = v

        merged["name"] = str(merged.get("name", "")).strip() or existing["name"]
        merged["email"] = str(merged.get("email", "")).strip()
        merged["project"] = str(merged.get("project", "")).strip() or "默认空间"
        merged["relay_id"] = str(merged.get("relay_id", "") or "").strip()
        merged["custom_proxy"] = str(merged.get("custom_proxy", "") or "").strip()
        merged["custom_timezone"] = str(merged.get("custom_timezone", "") or "").strip()
        if "tags" in updates:
            merged["tags"] = normalize_tags(updates.get("tags"))
        if "home_url" in updates:
            merged["home_url"] = normalize_home_url(updates.get("home_url"))
        if "start_urls" in updates:
            merged["start_urls"] = normalize_start_urls(updates.get("start_urls"))
        if "notes" in updates:
            merged["notes"] = "" if updates.get("notes") is None else str(updates.get("notes"))

        engine_id = str(merged.get("engine_id", "fingerprint-chromium"))
        if engine_id == "webview2-embedded":
            chosen_app = str(merged.get("app_id", "") or "").strip().lower()
            if chosen_app in ("web", "generic", "custom"):
                chosen_app = ""
            elif not chosen_app and "app_id" not in updates:
                cur_apps = merged.get("apps") or []
                cand = str(cur_apps[0]).strip().lower() if cur_apps else ""
                if cand not in ("web", "generic", "custom"):
                    chosen_app = cand
            merged["app_id"] = chosen_app
            merged["apps"] = [chosen_app] if chosen_app else []
        else:
            if "app_id" in updates:
                merged["app_id"] = str(updates.get("app_id") or "").strip().lower()
            elif existing.get("engine_id") == "webview2-embedded":
                # Switching from single-app embedded to free multi-tab browser clears single-app lock
                merged["app_id"] = ""
            if "apps" in updates and isinstance(updates["apps"], list):
                merged["apps"] = list(dict.fromkeys(str(a).strip().lower() for a in updates["apps"] if str(a).strip()))
            elif not merged.get("app_id"):
                merged["apps"] = []

        merged["accept_lang"] = normalize_accept_lang(
            merged.get("lang", "en-US"),
            merged.get("accept_lang") if "accept_lang" in updates else None,
        )
        return merged

    def delete_profile(self, profile_id: str, delete_files: bool = False) -> bool:
        """Delete a profile record; refused (ProfileRunningError) while it runs or starts.

        Secret and data-dir cleanup run inside the profile lock too, so a profile re-created
        with the same id (create takes the same lock) never loses its fresh secrets / files.
        """
        with self._edit_guard(profile_id):
            existing = self.db.get_profile(profile_id)
            if not existing:
                return False
            if self.run_guard is not None and self.run_guard.is_running(profile_id):
                raise ProfileRunningError(profile_id)
            deleted = self.db.delete_profile(profile_id)
            if self.secrets:
                for key in self.secrets.list_keys():
                    if key.startswith(f"profile:{profile_id}:"):
                        self.secrets.delete(key)
            if delete_files:
                profile_dir = self.paths.profiles_dir / profile_id
                if profile_dir.exists() and profile_dir.is_dir():
                    shutil.rmtree(profile_dir, ignore_errors=True)
            return deleted

    def list_profiles(self, *, app_id: str | None = None, project: str | None = None) -> list[dict[str, Any]]:
        items = self.db.list_profiles()
        out = []
        for p in items:
            if app_id:
                p_app = (p.get("app_id") or "").lower()
                if p_app != app_id.lower() and app_id.lower() not in [a.lower() for a in p.get("apps", [])]:
                    continue
            if project and project != "ALL" and p.get("project") != project:
                continue
            out.append(p)
        return out

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        return self.db.get_profile(profile_id)

    def get_download_dir(self, profile_id: str) -> Path:
        dl = self.paths.downloads_dir / profile_id
        dl.mkdir(parents=True, exist_ok=True)
        return dl

    # ---------------- Storage & Safe Cache Pruning ----------------

    def calculate_storage(self, profile_id: str) -> ProfileStorageStats:
        existing = self.db.get_profile(profile_id)
        if not existing:
            raise KeyError(f"Profile not found: {profile_id}")
        bdata = Path(existing["browser_data_path"])
        total = _dir_size(bdata.parent if bdata.name in ("browser_data", "webview2_data") else bdata)
        reclaimable = 0
        for rel_parts in SAFE_PRUNE_REL_DIRS:
            reclaimable += _dir_size(bdata.joinpath(*rel_parts))
            # Also check sibling webview2_data/browser_data if user switched engine mode
            sibling = bdata.parent / ("webview2_data" if bdata.name == "browser_data" else "browser_data")
            if sibling.exists():
                reclaimable += _dir_size(sibling.joinpath(*rel_parts))
        return ProfileStorageStats(
            profile_id=profile_id,
            total_bytes=total,
            reclaimable_bytes=reclaimable,
        )

    def prune_profile_cache(self, profile_id: str) -> dict[str, Any]:
        """Safely prune only regenerable Chromium cache directories.

        Must be called when the target profile's browser window is closed.
        Cookies, Local Storage, IndexedDB, Sessions, and Preferences are untouched.
        """
        existing = self.db.get_profile(profile_id)
        if not existing:
            raise KeyError(f"Profile not found: {profile_id}")
        bdata = Path(existing["browser_data_path"])
        roots = [bdata]
        sibling = bdata.parent / ("webview2_data" if bdata.name == "browser_data" else "browser_data")
        if sibling.exists():
            roots.append(sibling)

        freed_bytes = 0
        pruned_dirs: list[str] = []

        for root_dir in roots:
            for rel_parts in SAFE_PRUNE_REL_DIRS:
                target = root_dir.joinpath(*rel_parts)
                if not target.exists():
                    continue
                size_before = _dir_size(target)
                shutil.rmtree(target, ignore_errors=True)
                size_after = _dir_size(target)
                freed_bytes += max(0, size_before - size_after)
                pruned_dirs.append("/".join(rel_parts))

        after_stats = self.calculate_storage(profile_id)
        return {
            "profile_id": profile_id,
            "freed_bytes": freed_bytes,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
            "pruned_dirs": pruned_dirs,
            "after": after_stats.to_dict(),
        }

    # ---------------- Per-Profile DPAPI Secrets ----------------

    def set_secret(self, profile_id: str, secret_name: str, value: str) -> None:
        if not self.secrets:
            raise RuntimeError("SecretsVault is not configured.")
        self.secrets.set(f"profile:{profile_id}:{secret_name}", value)

    def get_secret(self, profile_id: str, secret_name: str) -> str | None:
        if not self.secrets:
            return None
        return self.secrets.get(f"profile:{profile_id}:{secret_name}")

    def has_secret(self, profile_id: str, secret_name: str) -> bool:
        return bool(self.get_secret(profile_id, secret_name))

    def save_pending_cookies(self, profile_id: str, cookies: list[dict[str, Any]]) -> int:
        if not self.secrets:
            raise RuntimeError("SecretsVault is not configured.")
        if not cookies:
            self.secrets.delete(f"profile:{profile_id}:pending_cookies")
            return 0
        self.secrets.set(
            f"profile:{profile_id}:pending_cookies",
            json.dumps(cookies, ensure_ascii=False),
        )
        return len(cookies)

    def get_pending_cookies(self, profile_id: str) -> list[dict[str, Any]]:
        raw = self.get_secret(profile_id, "pending_cookies")
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def pop_pending_cookies(self, profile_id: str) -> list[dict[str, Any]]:
        cookies = self.get_pending_cookies(profile_id)
        if cookies and self.secrets:
            self.secrets.delete(f"profile:{profile_id}:pending_cookies")
        return cookies

    def has_pending_cookies(self, profile_id: str) -> bool:
        return len(self.get_pending_cookies(profile_id)) > 0

    # ---------------- Legacy M0 Profile Adoption ----------------

    def adopt_legacy_m0_profiles(self, default_relay_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """Adopt existing profiles under legacy `profiles/` directory without moving cookies."""
        adopted: list[dict[str, Any]] = []
        legacy_root = self.paths.legacy_profiles_dir
        if not legacy_root.exists():
            return adopted

        relay_map = default_relay_map or {}
        for child in sorted(legacy_root.iterdir()):
            if not child.is_dir():
                continue
            meta_file = child / "prism_profile.json"
            bdata = child / "browser_data"
            if not meta_file.exists() or not bdata.exists():
                continue
            pid = f"legacy_{child.name}"
            if self.db.get_profile(pid):
                continue
            raw = json.loads(meta_file.read_text(encoding="utf-8"))
            seed = int(raw["fingerprint_seed"])
            relay_id = relay_map.get(child.name, "")

            now = utc_now_iso()
            record = {
                "id": pid,
                "name": f"已导入 · {child.name}",
                "email": "",
                "project": "默认空间",
                "role": "general",
                "app_id": "",
                "apps": [],
                "tags": ["M0导入"],
                "engine_id": raw.get("engine", "fingerprint-chromium"),
                "fingerprint_seed": seed,
                "relay_id": relay_id,
                "custom_proxy": "",
                "home_url": "",
                "start_urls": [],
                "lang": "en-US",
                "accept_lang": "en-US,en",
                "custom_timezone": "",
                "browser_data_path": str(bdata.resolve()),
                "notes": "从 M0 验证环境自动保留（含已有登录态）",
                "created_at": raw.get("created_at", now),
                "updated_at": now,
                "last_launched_at": None,
            }
            self.db.upsert_profile(record)
            adopted.append(self.db.get_profile(pid) or record)
        return adopted
