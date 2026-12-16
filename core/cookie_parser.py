"""Multi-format Cookie parser with plugin-driven domain auto-filtering.

Supports:
1. JSON array (EditThisCookie / Cookie-Editor / Playwright / Chrome extension exports)
2. Netscape `cookies.txt` tab-separated format
3. Raw HTTP `Cookie: k1=v1; k2=v2` header string

Automatically keeps ONLY cookies matching the target app plugin's declared
`cookie_domains` (e.g. `["example.com"]` or derived from a custom website's
root domain) so pasting a full browser export strips unrelated domains cleanly.
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

_SECOND_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk",
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "co.jp", "ne.jp", "or.jp",
    "com.au", "net.au", "org.au",
    "com.hk", "com.tw", "com.sg", "com.br", "co.kr",
}


def extract_root_domain(url_or_host: str) -> str:
    """Extract the registrable/root domain from a URL or hostname for cookie filtering."""
    raw = str(url_or_host or "").strip()
    if not raw or raw.startswith("about:"):
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost":
        return host
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    last_two = ".".join(parts[-2:])
    if last_two in _SECOND_LEVEL_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last_two


@dataclass(frozen=True)
class ParsedCookie:
    name: str
    value: str
    domain: str
    path: str = "/"
    expires: float | None = None
    http_only: bool = False
    secure: bool = True
    same_site: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "path": self.path,
            "expires": self.expires,
            "http_only": self.http_only,
            "secure": self.secure,
            "same_site": self.same_site,
        }


def domain_matches_allowed(cookie_domain: str, allowed_domains: list[str]) -> bool:
    if not allowed_domains:
        return True
    dom = cookie_domain.strip().lower().lstrip(".")
    if not dom:
        return False
    for raw_allowed in allowed_domains:
        allowed = raw_allowed.strip().lower().lstrip(".")
        if not allowed:
            continue
        if dom == allowed or dom.endswith("." + allowed):
            return True
    return False


def _parse_json_cookies(text: str) -> list[ParsedCookie] | None:
    stripped = text.strip()
    if not (stripped.startswith("[") or stripped.startswith("{")):
        return None
    try:
        raw = json.loads(stripped)
    except Exception:
        return None
    if isinstance(raw, dict):
        if isinstance(raw.get("cookies"), list):
            raw = raw["cookies"]
        else:
            return None
    if not isinstance(raw, list):
        return None

    out: list[ParsedCookie] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        value = str(item.get("value", ""))
        domain = str(item.get("domain") or item.get("host") or "").strip()
        path = str(item.get("path") or "/")
        exp_raw = item.get("expirationDate", item.get("expires", item.get("expiry")))
        expires: float | None = None
        if isinstance(exp_raw, (int, float)) and exp_raw > 0:
            expires = float(exp_raw)
        out.append(
            ParsedCookie(
                name=name,
                value=value,
                domain=domain,
                path=path,
                expires=expires,
                http_only=bool(item.get("httpOnly", item.get("http_only", False))),
                secure=bool(item.get("secure", True)),
                same_site=str(item.get("sameSite", item.get("same_site", "")) or ""),
            )
        )
    return out


def _parse_netscape_cookies(text: str) -> list[ParsedCookie] | None:
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return None
    tab_lines = [ln for ln in lines if "\t" in ln]
    if not tab_lines:
        return None

    out: list[ParsedCookie] = []
    for ln in tab_lines:
        parts = ln.split("\t")
        if len(parts) < 7:
            continue
        domain, _include_sub, path, secure_str, exp_str, name, value = parts[:7]
        name = name.strip()
        if not name:
            continue
        try:
            exp_num = float(exp_str)
            expires = exp_num if exp_num > 0 else None
        except ValueError:
            expires = None
        out.append(
            ParsedCookie(
                name=name,
                value=value.strip(),
                domain=domain.strip(),
                path=path.strip() or "/",
                expires=expires,
                http_only=domain.strip().startswith("#HttpOnly_"),
                secure=secure_str.strip().upper() == "TRUE",
            )
        )
    return out or None


def _parse_header_cookies(text: str, default_domain: str) -> list[ParsedCookie]:
    cleaned = text.strip()
    if cleaned.lower().startswith("cookie:"):
        cleaned = cleaned[len("cookie:") :].strip()
    out: list[ParsedCookie] = []
    for part in cleaned.split(";"):
        seg = part.strip()
        if "=" not in seg:
            continue
        name, value = seg.split("=", 1)
        name = name.strip()
        if not name:
            continue
        out.append(
            ParsedCookie(
                name=name,
                value=value.strip(),
                domain=default_domain,
                path="/",
                secure=True,
            )
        )
    return out


def parse_and_filter_cookies(
    raw_text: str,
    allowed_domains: list[str],
    default_domain: str = "",
) -> dict[str, Any]:
    """Parse raw cookie input and filter strictly to `allowed_domains`.

    Returns format detected, matched cookies, and skipped count.
    """
    text = (raw_text or "").strip()
    if not text:
        return {
            "format": "empty",
            "matched": [],
            "total_parsed": 0,
            "matched_count": 0,
            "skipped_count": 0,
            "allowed_domains": list(allowed_domains),
        }

    primary_domain = default_domain or (f".{allowed_domains[0].lstrip('.')}" if allowed_domains else "")

    detected_format = "header"
    parsed = _parse_json_cookies(text)
    if parsed is not None:
        detected_format = "json"
    else:
        parsed = _parse_netscape_cookies(text)
        if parsed is not None:
            detected_format = "netscape"
        else:
            parsed = _parse_header_cookies(text, primary_domain)
            detected_format = "header"

    matched: list[dict[str, Any]] = []
    skipped = 0
    for c in parsed:
        dom = c.domain.replace("#HttpOnly_", "").strip() or primary_domain
        if domain_matches_allowed(dom, allowed_domains):
            matched.append(
                ParsedCookie(
                    name=c.name,
                    value=c.value,
                    domain=dom,
                    path=c.path,
                    expires=c.expires,
                    http_only=c.http_only,
                    secure=c.secure,
                    same_site=c.same_site,
                ).to_dict()
            )
        else:
            skipped += 1

    return {
        "format": detected_format,
        "matched": matched,
        "total_parsed": len(parsed),
        "matched_count": len(matched),
        "skipped_count": skipped,
        "allowed_domains": list(allowed_domains),
    }
