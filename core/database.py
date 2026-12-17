"""SQLite WAL state persistence for PrismDock (data/prismdock.db).

Replaces noisy unbounded JSONL files with structured, indexed local tables:
- profiles        : Identity-first multi-app isolated browser profiles
- quota_snapshots : Structured per-(profile, app) quota history (30-day retention)
- relay_nodes     : Clash Verge chained exit proxy health & geo metadata
- plugin_state    : Enable/disable state and settings per installed plugin
- app_settings    : User UI preferences (theme mode, max_concurrent, etc.)
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 3

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS relay_nodes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider TEXT DEFAULT '',
    url TEXT NOT NULL,
    is_main INTEGER NOT NULL DEFAULT 0,
    healthy INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,
    exit_ip TEXT,
    country_code TEXT,
    region TEXT,
    timezone TEXT,
    org TEXT,
    last_checked_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT DEFAULT '',
    project TEXT DEFAULT '默认空间',
    role TEXT DEFAULT 'general',
    app_id TEXT NOT NULL DEFAULT '',
    apps_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    engine_id TEXT NOT NULL DEFAULT 'fingerprint-chromium',
    fingerprint_seed INTEGER NOT NULL,
    relay_id TEXT DEFAULT '',
    custom_proxy TEXT NOT NULL DEFAULT '',
    home_url TEXT NOT NULL DEFAULT '',
    start_urls_json TEXT NOT NULL DEFAULT '[]',
    lang TEXT NOT NULL DEFAULT 'en-US',
    accept_lang TEXT NOT NULL DEFAULT 'en-US,en',
    custom_timezone TEXT DEFAULT '',
    browser_data_path TEXT NOT NULL,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_launched_at TEXT
);

CREATE TABLE IF NOT EXISTS quota_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL,
    app_id TEXT NOT NULL,
    plan_name TEXT DEFAULT '',
    remaining_pct REAL,
    daily_used INTEGER,
    daily_limit INTEGER,
    daily_resets_at TEXT,
    pool_used INTEGER,
    pool_limit INTEGER,
    pool_resets_at TEXT,
    quota_status TEXT DEFAULT '',
    extra_json TEXT NOT NULL DEFAULT '{}',
    captured_at TEXT NOT NULL,
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_quota_profile_app_time
    ON quota_snapshots(profile_id, app_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS plugin_state (
    plugin_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PrismDatabase:
    """Thread-safe lightweight SQLite WAL storage gateway."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_schema(conn)
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )

    def _migrate_schema(self, conn: sqlite3.Connection) -> None:
        """Safely migrate existing v1 databases in place without losing rows."""
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)").fetchall()}
        migrations = [
            ("app_id", "TEXT NOT NULL DEFAULT ''"),
            ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("custom_proxy", "TEXT NOT NULL DEFAULT ''"),
            ("home_url", "TEXT NOT NULL DEFAULT ''"),
            ("start_urls_json", "TEXT NOT NULL DEFAULT '[]'"),
        ]
        for col_name, col_def in migrations:
            if col_name not in cols:
                conn.execute(f"ALTER TABLE profiles ADD COLUMN {col_name} {col_def}")

        # Backfill single app_id only when legacy embedded profiles had apps_json populated
        rows = conn.execute(
            "SELECT id, engine_id, app_id, apps_json FROM profiles"
        ).fetchall()
        for row in rows:
            if row["engine_id"] == "webview2-embedded" and not (row["app_id"] or "").strip():
                try:
                    apps = json.loads(row["apps_json"] or "[]")
                except Exception:
                    apps = []
                if apps:
                    chosen = str(apps[0]).strip().lower()
                    if chosen:
                        conn.execute(
                            "UPDATE profiles SET app_id = ?, apps_json = ? WHERE id = ?",
                            (chosen, json.dumps([chosen], ensure_ascii=False), row["id"]),
                        )

    # ---------------- App Settings ----------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            return json.loads(row["value_json"])

    def set_setting(self, key: str, value: Any) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), utc_now_iso()),
            )

    def get_all_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
            return {r["key"]: json.loads(r["value_json"]) for r in rows}

    # ---------------- Relay Nodes ----------------

    def upsert_relay_node(self, node: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO relay_nodes (
                    id, name, provider, url, is_main, healthy, latency_ms,
                    exit_ip, country_code, region, timezone, org, last_checked_at, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    provider=excluded.provider,
                    url=excluded.url,
                    is_main=excluded.is_main,
                    healthy=excluded.healthy,
                    latency_ms=excluded.latency_ms,
                    exit_ip=excluded.exit_ip,
                    country_code=excluded.country_code,
                    region=excluded.region,
                    timezone=excluded.timezone,
                    org=excluded.org,
                    last_checked_at=excluded.last_checked_at,
                    last_error=excluded.last_error
                """,
                (
                    node["id"],
                    node["name"],
                    node.get("provider", ""),
                    node["url"],
                    1 if node.get("is_main") else 0,
                    1 if node.get("healthy") else 0,
                    node.get("latency_ms"),
                    node.get("exit_ip"),
                    node.get("country_code"),
                    node.get("region"),
                    node.get("timezone"),
                    node.get("org"),
                    node.get("last_checked_at"),
                    node.get("last_error"),
                ),
            )

    def list_relay_nodes(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM relay_nodes ORDER BY is_main DESC, id ASC"
            ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                item["is_main"] = bool(item["is_main"])
                item["healthy"] = bool(item["healthy"])
                result.append(item)
            return result

    def get_relay_node(self, relay_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM relay_nodes WHERE id = ?", (relay_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["is_main"] = bool(item["is_main"])
            item["healthy"] = bool(item["healthy"])
            return item

    def delete_relay_node(self, relay_id: str) -> bool:
        with self.connect() as conn:
            conn.execute("UPDATE profiles SET relay_id = '' WHERE relay_id = ?", (relay_id,))
            cur = conn.execute("DELETE FROM relay_nodes WHERE id = ?", (relay_id,))
            return cur.rowcount > 0

    # ---------------- Profiles ----------------

    def upsert_profile(self, profile: dict[str, Any]) -> None:
        now = utc_now_iso()
        engine_id = str(profile.get("engine_id", "fingerprint-chromium"))
        app_id = str(profile.get("app_id", "") or "").strip().lower()
        apps = list(profile.get("apps", []))
        if engine_id == "webview2-embedded":
            if not app_id and apps:
                app_id = str(apps[0]).strip().lower()
            apps = [app_id] if app_id else []
        tags = list(profile.get("tags", []))
        start_urls = list(profile.get("start_urls", []))
        home_url = str(profile.get("home_url", "") or "").strip()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO profiles (
                    id, name, email, project, role, app_id, apps_json, tags_json, engine_id,
                    fingerprint_seed, relay_id, custom_proxy, home_url, start_urls_json,
                    lang, accept_lang, custom_timezone,
                    browser_data_path, notes, created_at, updated_at, last_launched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    email=excluded.email,
                    project=excluded.project,
                    role=excluded.role,
                    app_id=excluded.app_id,
                    apps_json=excluded.apps_json,
                    tags_json=excluded.tags_json,
                    engine_id=excluded.engine_id,
                    relay_id=excluded.relay_id,
                    custom_proxy=excluded.custom_proxy,
                    home_url=excluded.home_url,
                    start_urls_json=excluded.start_urls_json,
                    lang=excluded.lang,
                    accept_lang=excluded.accept_lang,
                    custom_timezone=excluded.custom_timezone,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at,
                    last_launched_at=COALESCE(excluded.last_launched_at, profiles.last_launched_at)
                """,
                (
                    profile["id"],
                    profile["name"],
                    profile.get("email", ""),
                    profile.get("project", "默认空间"),
                    profile.get("role", "general"),
                    app_id,
                    json.dumps(apps, ensure_ascii=False),
                    json.dumps(tags, ensure_ascii=False),
                    engine_id,
                    int(profile["fingerprint_seed"]),
                    profile.get("relay_id", ""),
                    str(profile.get("custom_proxy", "") or "").strip(),
                    home_url,
                    json.dumps(start_urls, ensure_ascii=False),
                    profile.get("lang", "en-US"),
                    profile.get("accept_lang", "en-US,en"),
                    profile.get("custom_timezone", ""),
                    str(profile["browser_data_path"]),
                    profile.get("notes", ""),
                    profile.get("created_at", now),
                    now,
                    profile.get("last_launched_at"),
                ),
            )

    def _hydrate_profile(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["app_id"] = str(item.get("app_id") or "").strip().lower()
        apps = json.loads(item.pop("apps_json", "[]") or "[]")
        if item.get("engine_id") == "webview2-embedded":
            if not item["app_id"] and apps:
                item["app_id"] = str(apps[0]).strip().lower()
            apps = [item["app_id"]] if item["app_id"] else []
        item["apps"] = apps
        item["tags"] = json.loads(item.pop("tags_json", "[]") or "[]")
        item["custom_proxy"] = str(item.get("custom_proxy") or "").strip()
        item["home_url"] = str(item.get("home_url") or "").strip()
        item["start_urls"] = json.loads(item.pop("start_urls_json", "[]") or "[]")
        return item

    def list_profiles(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY created_at ASC").fetchall()
            return [self._hydrate_profile(r) for r in rows]

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            return self._hydrate_profile(row) if row else None

    def touch_profile_launched(self, profile_id: str) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE profiles SET last_launched_at = ?, updated_at = ? WHERE id = ?",
                (now, now, profile_id),
            )

    def delete_profile(self, profile_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            return cur.rowcount > 0

    # ---------------- Quota Snapshots ----------------

    def record_quota_snapshot(self, snapshot: dict[str, Any], retain_days: int = 30) -> int:
        captured_at = snapshot.get("captured_at") or utc_now_iso()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retain_days)).isoformat()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO quota_snapshots (
                    profile_id, app_id, plan_name, remaining_pct,
                    daily_used, daily_limit, daily_resets_at,
                    pool_used, pool_limit, pool_resets_at,
                    quota_status, extra_json, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot["profile_id"],
                    snapshot["app_id"],
                    snapshot.get("plan_name", ""),
                    snapshot.get("remaining_pct"),
                    snapshot.get("daily_used"),
                    snapshot.get("daily_limit"),
                    snapshot.get("daily_resets_at"),
                    snapshot.get("pool_used"),
                    snapshot.get("pool_limit"),
                    snapshot.get("pool_resets_at"),
                    snapshot.get("quota_status", ""),
                    json.dumps(snapshot.get("extra", {}), ensure_ascii=False),
                    captured_at,
                ),
            )
            conn.execute("DELETE FROM quota_snapshots WHERE captured_at < ?", (cutoff,))
            return int(cur.lastrowid)

    def get_latest_quotas(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT q.*
            FROM quota_snapshots q
            INNER JOIN (
                SELECT profile_id, app_id, MAX(id) AS max_id
                FROM quota_snapshots
                {where}
                GROUP BY profile_id, app_id
            ) latest ON q.id = latest.max_id
            ORDER BY q.profile_id ASC, q.app_id ASC
        """
        params: tuple[Any, ...] = ()
        where = ""
        if profile_id:
            where = "WHERE profile_id = ?"
            params = (profile_id,)
        with self.connect() as conn:
            rows = conn.execute(query.format(where=where), params).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                item["extra"] = json.loads(item.pop("extra_json", "{}"))
                out.append(item)
            return out

    # ---------------- Plugin State ----------------

    def get_plugin_state(self, plugin_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
            if not row:
                return None
            return {
                "plugin_id": row["plugin_id"],
                "enabled": bool(row["enabled"]),
                "config": json.loads(row["config_json"]),
                "updated_at": row["updated_at"],
            }

    def set_plugin_state(self, plugin_id: str, enabled: bool, config: dict[str, Any] | None = None) -> None:
        existing = self.get_plugin_state(plugin_id)
        cfg = config if config is not None else (existing["config"] if existing else {})
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO plugin_state (plugin_id, enabled, config_json, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (plugin_id, 1 if enabled else 0, json.dumps(cfg, ensure_ascii=False), utc_now_iso()),
            )

    def list_plugin_states(self) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM plugin_state").fetchall()
            return {
                r["plugin_id"]: {
                    "plugin_id": r["plugin_id"],
                    "enabled": bool(r["enabled"]),
                    "config": json.loads(r["config_json"]),
                    "updated_at": r["updated_at"],
                }
                for r in rows
            }

    def clear_tables_for_replace_restore(self, *, keep_settings: set[str] | None = None) -> None:
        """Clear profiles, relays, quotas, and plugin states prior to full replace-mode restore."""
        keep = set(keep_settings or set())
        with self.connect() as conn:
            conn.execute("DELETE FROM profiles")
            conn.execute("DELETE FROM relay_nodes")
            conn.execute("DELETE FROM quota_snapshots")
            conn.execute("DELETE FROM plugin_state")
            if keep:
                placeholders = ",".join("?" for _ in keep)
                conn.execute(f"DELETE FROM app_settings WHERE key NOT IN ({placeholders})", tuple(keep))
            else:
                conn.execute("DELETE FROM app_settings")
