"""Optional store catalog fields (P-11 #1): icon_url, description_md, changelog_history, cookie_domains.

Everything in a registry.json is untrusted input. This module only normalizes and bounds it:

- `icon_url`: https on port 443 only, no userinfo / backslash / control characters, and its
  origin (scheme + IDNA-normalized host + port) must equal the registry (catalog) URL's
  origin. A host that is an IP literal must be a public address; the downloader also rejects
  host names that resolve to loopback / private / link-local / reserved addresses and pins
  the connection to the checked address (no DNS rebinding), never follows redirects and has
  no direct-connect fallback when a proxy channel is configured. The host backend downloads
  it, checks type (png / webp / svg by magic bytes) and size (<= 64 KB), caches it (success
  and failure both expire), and the UI only ever loads the local `/catalog-icon/<token>` URL
  (SVG served with the same CSP sandbox as P-6 plugin icons). Opening a store detail never
  connects to a third party.
- `description_md`: plain string, truncated to 8000 characters (the UI escapes everything and
  renders a small Markdown subset itself, see ui/markdown_lite.js).
- `changelog_history`: list of `{version, date, notes}`, at most 10 kept, notes plain text
  <= 2000 characters; entries with missing / wrongly typed fields are dropped.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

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
URL_MAX_CHARS = 2048
ICON_PORT = 443

# Icon cache bounds (P-11 review): failures are retried after a short while, successes are
# refreshed after a week, and neither the in-memory tables nor the disk cache grow unbounded.
ICON_FAILURE_TTL_SECONDS = 10 * 60
ICON_SUCCESS_TTL_SECONDS = 7 * 24 * 3600
ICON_MAX_SOURCES = 512
ICON_MAX_DISK_FILES = 256


def _bad_url_chars(url: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in url)


def normalize_host(host: str) -> str | None:
    """Lower-case, trailing-dot-free, IDNA (punycode) form of a host; None when invalid."""
    h = str(host or "").strip().lower()
    if not h:
        return None
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if ":" in h:  # IPv6 literal
        try:
            return str(ipaddress.IPv6Address(h))
        except ValueError:
            return None
    h = h.rstrip(".")
    if not h:
        return None
    try:
        ascii_host = h.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    if not all(re.fullmatch(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?", label) for label in ascii_host.split(".")):
        return None
    return ascii_host


def parse_https_url(raw: Any) -> tuple[str, str, int] | None:
    """Strictly parse an https URL -> (url, normalized host, port), or None.

    Rejects non-strings, overlong values, whitespace / control characters / backslashes,
    userinfo (`user@host`), non-https schemes, bad ports and hosts that do not normalize.
    The check and the downloader both use this one parser, so they cannot disagree on
    which host a URL names.
    """
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url or len(url) > URL_MAX_CHARS or _bad_url_chars(url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not parts.netloc:
        return None
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        return None
    host = normalize_host(parts.hostname or "")
    if host is None:
        return None
    return url, host, (port if port is not None else 443)


def _origin(url: str) -> tuple[str, str, int] | None:
    parsed = parse_https_url(url)
    if parsed is None:
        return None
    return "https", parsed[1], parsed[2]


def is_public_ip(value: str) -> bool:
    """True only for globally routable unicast addresses."""
    try:
        ip = ipaddress.ip_address(str(value).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not ip.is_multicast and not ip.is_reserved and not ip.is_loopback


def host_is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def sanitize_icon_url(raw: Any, allowed_origin_urls: list[str]) -> str:
    """Return the remote icon URL if it passes the icon rules (see module doc), else "".

    `allowed_origin_urls` is the catalog URL (the registry.json or a plugin's own update
    manifest URL); the plugin's download_url is deliberately not an allowed origin.
    """
    parsed = parse_https_url(raw)
    if parsed is None:
        return ""
    url, host, port = parsed
    if port != ICON_PORT:
        return ""
    if host_is_ip_literal(host) and not is_public_ip(host):
        return ""
    for allowed in allowed_origin_urls:
        if allowed and _origin(allowed) == ("https", host, port):
            return url
    return ""


def sanitize_homepage(raw: Any) -> str:
    parsed = parse_https_url(raw)
    if parsed is None or len(parsed[0]) > 512:
        return ""
    return parsed[0]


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
    body = _strip_svg_prolog(text)
    if body is not None and body[:4].lower() == "<svg":
        tail = text.rstrip()
        if "</svg>" in tail[-512:].lower() or tail.endswith("/>"):
            return "svg"
    return None


def _strip_svg_prolog(text: str) -> str | None:
    """Skip an XML declaration, comments and a simple DOCTYPE before the root element.

    A DOCTYPE with an internal subset (`[...]`, entity definitions) is refused.
    """
    rest = text.lstrip("\ufeff \t\r\n")
    for _ in range(32):
        low = rest[:16].lower()
        if low.startswith("<?xml"):
            end = rest.find("?>")
        elif low.startswith("<!--"):
            end = rest.find("-->")
            end = end + 1 if end >= 0 else end  # step past the 3-char terminator below
        elif low.startswith("<!doctype"):
            end = rest.find(">")
            if end < 0 or "[" in rest[:end]:
                return None
            rest = rest[end + 1 :].lstrip(" \t\r\n")
            continue
        else:
            return rest
        if end < 0:
            return None
        rest = rest[end + 2 :].lstrip(" \t\r\n")
    return None


def icon_token(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


class CatalogIconCache:
    """Host-side cache of store icons. Fetches lazily on first request, never from the UI.

    Bounded: at most ICON_MAX_SOURCES registered URLs / remembered failures (oldest dropped),
    at most ICON_MAX_DISK_FILES icons on disk (oldest pruned). A failure is remembered for
    ICON_FAILURE_TTL_SECONDS, a cached icon is refetched after ICON_SUCCESS_TTL_SECONDS (the
    stale copy is still served if the refetch fails).
    """

    def __init__(
        self,
        cache_dir: Path,
        fetcher: Callable[[str], bytes],
        *,
        clock: Callable[[], float] = time.time,
        failure_ttl: float = ICON_FAILURE_TTL_SECONDS,
        success_ttl: float = ICON_SUCCESS_TTL_SECONDS,
        max_sources: int = ICON_MAX_SOURCES,
        max_disk_files: int = ICON_MAX_DISK_FILES,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.fetcher = fetcher
        self.clock = clock
        self.failure_ttl = failure_ttl
        self.success_ttl = success_ttl
        self.max_sources = max(1, int(max_sources))
        self.max_disk_files = max(1, int(max_disk_files))
        self._lock = threading.Lock()
        self._sources: OrderedDict[str, str] = OrderedDict()
        self._failed: OrderedDict[str, float] = OrderedDict()  # token -> retry-after timestamp
        self._inflight: dict[str, threading.Lock] = {}

    def register(self, remote_url: str) -> str:
        """Remember a validated remote icon URL; return the local URL the UI may load."""
        token = icon_token(remote_url)
        with self._lock:
            self._sources[token] = remote_url
            self._sources.move_to_end(token)
            while len(self._sources) > self.max_sources:
                old, _ = self._sources.popitem(last=False)
                self._failed.pop(old, None)
        return f"{CATALOG_ICON_ROUTE}{token}"

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"sources": len(self._sources), "failed": len(self._failed), "inflight": len(self._inflight)}

    def _cached_file(self, token: str) -> Path | None:
        for ext in ICON_CONTENT_TYPES:
            f = self.cache_dir / f"{token}.{ext}"
            if f.is_file():
                return f
        return None

    def _read_cached(self, token: str) -> tuple[tuple[bytes, str] | None, bool]:
        """(icon or None, is_fresh)."""
        cached = self._cached_file(token)
        if cached is None:
            return None, False
        try:
            data = cached.read_bytes()
            age = self.clock() - cached.stat().st_mtime
        except OSError:
            return None, False
        kind = detect_icon_type(data)
        if not kind:
            cached.unlink(missing_ok=True)
            return None, False
        return (data, ICON_CONTENT_TYPES[kind]), age < self.success_ttl

    def _prune_disk(self) -> None:
        try:
            files = [f for f in self.cache_dir.iterdir() if f.is_file()]
        except OSError:
            return
        if len(files) <= self.max_disk_files:
            return
        files.sort(key=lambda f: f.stat().st_mtime)
        for f in files[: len(files) - self.max_disk_files]:
            f.unlink(missing_ok=True)

    def get(self, token: str) -> tuple[bytes, str] | None:
        """Return (bytes, content_type) for a registered token, or None (UI falls back to emoji)."""
        if not CATALOG_ICON_TOKEN_RE.match(str(token or "")):
            return None
        now = self.clock()
        with self._lock:
            src = self._sources.get(token)
            if src is None:
                return None
            retry_after = self._failed.get(token)
            if retry_after is not None:
                if now < retry_after:
                    return None
                self._failed.pop(token, None)
            gate = self._inflight.setdefault(token, threading.Lock())
        try:
            with gate:
                stale, fresh = self._read_cached(token)
                if stale is not None and fresh:
                    return stale
                try:
                    data = self.fetcher(src)
                except Exception:  # noqa: BLE001 - network / size / redirect failures all fall back
                    data = b""
                kind = detect_icon_type(data or b"")
                if not kind:
                    if stale is not None:
                        return stale  # keep serving the old icon until a refetch succeeds
                    with self._lock:
                        self._failed[token] = self.clock() + self.failure_ttl
                        self._failed.move_to_end(token)
                        while len(self._failed) > self.max_sources:
                            self._failed.popitem(last=False)
                    return None
                try:
                    self.cache_dir.mkdir(parents=True, exist_ok=True)
                    for ext in ICON_CONTENT_TYPES:
                        if ext != kind:
                            (self.cache_dir / f"{token}.{ext}").unlink(missing_ok=True)
                    tmp = self.cache_dir / f"{token}.{kind}.tmp"
                    tmp.write_bytes(data)
                    tmp.replace(self.cache_dir / f"{token}.{kind}")
                    self._prune_disk()
                except OSError:
                    pass
                return data, ICON_CONTENT_TYPES[kind]
        finally:
            with self._lock:
                if self._inflight.get(token) is gate and not gate.locked():
                    self._inflight.pop(token, None)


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
    homepage_url = sanitize_homepage(entry.get("homepage"))
    return {
        "icon_url": icon_url,
        "ui_icon": sanitize_ui_icon(entry.get("ui_icon")),
        "description_md": desc,
        "description_md_truncated": truncated,
        "changelog_history": sanitize_changelog_history(entry.get("changelog_history")),
        "cookie_domains": sanitize_cookie_domains(entry.get("cookie_domains")),
        "author": author.strip()[:80] if isinstance(author, str) else "",
        "homepage": homepage_url,
    }
