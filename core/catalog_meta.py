"""Optional store catalog fields (P-11 #1): icon_url, description_md, changelog_history, cookie_domains.

Everything in a registry.json is untrusted input. This module only normalizes and bounds it:

- `icon_url`: https only, and its origin must equal the registry (catalog) URL's origin or the
  plugin's download_url origin. The host backend downloads it through the update proxy
  channel, checks type (png / webp / svg by magic bytes) and size (<= 64 KB), caches it, and
  the UI only ever loads the local `/catalog-icon/<token>` URL (SVG served with the same CSP
  sandbox as P-6 plugin icons). Opening a store detail never connects to a third party.
- `description_md`: plain string, truncated to 8000 characters (the UI escapes everything and
  renders a small Markdown subset itself, see ui/markdown_lite.js).
- `changelog_history`: list of `{version, date, notes}`, at most 10 kept, notes plain text
  <= 2000 characters; entries with missing / wrongly typed fields are dropped.
"""

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from core.plugin_system import PLUGIN_ICON_MAX_BYTES

DESCRIPTION_MD_MAX_CHARS = 8000
CHANGELOG_HISTORY_MAX_ITEMS = 10
CHANGELOG_NOTES_MAX_CHARS = 2000
CHANGELOG_FIELD_MAX_CHARS = 40
COOKIE_DOMAINS_MAX = 32
UI_ICON_MAX_CHARS = 8
CATALOG_ICON_ROUTE = "/catalog-icon/"
CATALOG_ICON_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
ICON_CONTENT_TYPES = {"png": "image/png", "webp": "image/webp", "svg": "image/svg+xml"}
_DOMAIN_RE = re.compile(r"^\.?[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlparse(str(url or "").strip())
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    if not parsed.scheme or not host:
        return None
    scheme = parsed.scheme.lower()
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else -1
    return scheme, host, port


def sanitize_icon_url(raw: Any, allowed_origin_urls: list[str]) -> str:
    """Return the remote icon URL if it is https and same-origin with an allowed URL, else ""."""
    if not isinstance(raw, str):
        return ""
    url = raw.strip()
    if not url or len(url) > 2048 or any(ch.isspace() for ch in url):
        return ""
    origin = _origin(url)
    if origin is None or origin[0] != "https":
        return ""
    for allowed in allowed_origin_urls:
        if allowed and _origin(allowed) == origin:
            return url
    return ""


def sanitize_description_md(raw: Any) -> tuple[str, bool]:
    if not isinstance(raw, str):
        return "", False
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    if len(text) > DESCRIPTION_MD_MAX_CHARS:
        return text[:DESCRIPTION_MD_MAX_CHARS], True
    return text, False


def sanitize_changelog_history(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for entry in raw:
        if len(out) >= CHANGELOG_HISTORY_MAX_ITEMS:
            break
        if not isinstance(entry, dict):
            continue
        version, date, notes = entry.get("version"), entry.get("date"), entry.get("notes")
        if not isinstance(version, str) or not version.strip():
            continue
        if not isinstance(notes, str) or not notes.strip():
            continue
        if date is not None and not isinstance(date, str):
            continue
        out.append(
            {
                "version": version.strip()[:CHANGELOG_FIELD_MAX_CHARS],
                "date": (date or "").strip()[:CHANGELOG_FIELD_MAX_CHARS],
                "notes": notes.replace("\x00", "").strip()[:CHANGELOG_NOTES_MAX_CHARS],
            }
        )
    return out


def sanitize_cookie_domains(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        dom = item.strip().lower()
        if dom and _DOMAIN_RE.match(dom) and dom not in out:
            out.append(dom)
        if len(out) >= COOKIE_DOMAINS_MAX:
            break
    return out


def sanitize_ui_icon(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    val = raw.strip()
    if not val or len(val) > UI_ICON_MAX_CHARS or "<" in val or ">" in val:
        return ""
    return val


def detect_icon_type(data: bytes) -> str | None:
    """Return 'png' / 'webp' / 'svg' when `data` is a plausible icon within the size cap."""
    if not data or len(data) > PLUGIN_ICON_MAX_BYTES:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 24 and data[12:16] == b"IHDR":
        return "png"
    if len(data) > 16 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    head = text.lstrip("\ufeff \t\r\n")[:512].lower()
    if head.startswith("<svg") or (head.startswith("<?xml") and "<svg" in text[:2048].lower()):
        if "</svg>" in text[-512:].lower() or text.rstrip().endswith("/>"):
            return "svg"
    return None


def icon_token(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


class CatalogIconCache:
    """Host-side cache of store icons. Fetches lazily on first request, never from the UI."""

    def __init__(self, cache_dir: Path, fetcher: Callable[[str], bytes]) -> None:
        self.cache_dir = Path(cache_dir)
        self.fetcher = fetcher
        self._lock = threading.Lock()
        self._sources: dict[str, str] = {}
        self._failed: set[str] = set()
        self._inflight: dict[str, threading.Lock] = {}

    def register(self, remote_url: str) -> str:
        """Remember a validated remote icon URL; return the local URL the UI may load."""
        token = icon_token(remote_url)
        with self._lock:
            self._sources[token] = remote_url
        return f"{CATALOG_ICON_ROUTE}{token}"

    def _cached_file(self, token: str) -> Path | None:
        for ext in ICON_CONTENT_TYPES:
            f = self.cache_dir / f"{token}.{ext}"
            if f.is_file():
                return f
        return None

    def get(self, token: str) -> tuple[bytes, str] | None:
        """Return (bytes, content_type) for a registered token, or None (UI falls back to emoji)."""
        if not CATALOG_ICON_TOKEN_RE.match(str(token or "")):
            return None
        with self._lock:
            src = self._sources.get(token)
            if src is None or token in self._failed:
                return None
            gate = self._inflight.setdefault(token, threading.Lock())
        with gate:
            cached = self._cached_file(token)
            if cached is not None:
                data = cached.read_bytes()
                kind = detect_icon_type(data)
                if kind:
                    return data, ICON_CONTENT_TYPES[kind]
                cached.unlink(missing_ok=True)
            try:
                data = self.fetcher(src)
            except Exception:  # noqa: BLE001 - network / size / redirect failures all fall back
                data = b""
            kind = detect_icon_type(data or b"")
            if not kind:
                with self._lock:
                    self._failed.add(token)
                return None
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_dir / f"{token}.{kind}.tmp"
                tmp.write_bytes(data)
                tmp.replace(self.cache_dir / f"{token}.{kind}")
            except OSError:
                pass
            return data, ICON_CONTENT_TYPES[kind]


def build_catalog_extras(
    entry: dict[str, Any],
    *,
    origin_urls: list[str],
    icon_cache: CatalogIconCache | None,
) -> dict[str, Any]:
    """Optional catalog fields, normalized. Old catalogs without them get empty values."""
    remote_icon = sanitize_icon_url(entry.get("icon_url"), origin_urls)
    icon_url = icon_cache.register(remote_icon) if (remote_icon and icon_cache is not None) else ""
    desc, truncated = sanitize_description_md(entry.get("description_md"))
    author = entry.get("author")
    homepage = entry.get("homepage")
    homepage_url = homepage.strip() if isinstance(homepage, str) and homepage.strip().startswith("https://") else ""
    return {
        "icon_url": icon_url,
        "ui_icon": sanitize_ui_icon(entry.get("ui_icon")),
        "description_md": desc,
        "description_md_truncated": truncated,
        "changelog_history": sanitize_changelog_history(entry.get("changelog_history")),
        "cookie_domains": sanitize_cookie_domains(entry.get("cookie_domains")),
        "author": author.strip()[:80] if isinstance(author, str) else "",
        "homepage": homepage_url[:512],
    }
