"""Universal proxy pool configuration, smart import, and exit-IP health inspection."""

from __future__ import annotations

import concurrent.futures
import json
import re
import socket
import time
import uuid
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urlparse

import httpx

from core.database import PrismDatabase, utc_now_iso
from core.paths import PrismPaths
from core.profile_guard import ProfileRunGuard, ProfileRunningError


class RelayInUseError(ProfileRunningError):
    """A relay node bound to a running (or starting) profile cannot be deleted or re-pointed."""

    code = "relay_in_use_running"

    def __init__(self, relay_id: str, running: list[dict[str, Any]]) -> None:
        names = "、".join(str(p.get("name") or p.get("id")) for p in running[:5])
        more = f" 等 {len(running)} 个" if len(running) > 5 else ""
        super().__init__(
            str(running[0].get("id") or "") if running else "",
            f"该代理节点正被运行中的身份使用（{names}{more}），请先停止这些身份再删除或修改节点地址。",
        )
        self.relay_id = relay_id
        self.running_ids = [str(p.get("id") or "") for p in running]

COMMON_LOCAL_PROXY_PORTS: tuple[tuple[int, str], ...] = (
    (7897, "本地代理 :7897"),
    (7890, "本地代理 :7890"),
    (7891, "本地代理 :7891"),
    (10808, "本地代理 :10808"),
    (10809, "本地代理 :10809"),
    (1080, "本地代理 :1080"),
    (1081, "本地代理 :1081"),
    (2080, "本地代理 :2080"),
    (2081, "本地代理 :2081"),
    (8080, "本地代理 :8080"),
    (8888, "本地代理 :8888"),
)


def normalize_proxy_url(raw: str) -> str:
    """Normalize shorthand proxy strings into standard scheme://host:port URLs.

    Supports:
    - http://127.0.0.1:7897 / socks5://user:pass@host:port
    - 127.0.0.1:7897 -> http://127.0.0.1:7897
    - host:port:user:pass -> http://user:pass@host:port
    """
    val = (raw or "").strip()
    if not val:
        return ""
    if "://" in val:
        parsed = urlparse(val)
        if parsed.scheme.lower() not in ("http", "https", "socks5", "socks5h", "socks4"):
            raise ValueError(f"不支持的代理协议：{parsed.scheme}")
        if not parsed.hostname or not parsed.port:
            raise ValueError(f"代理地址缺少主机或端口：{val}")
        return val

    parts = val.split(":")
    if len(parts) == 2 and parts[1].isdigit():
        return f"http://{parts[0].strip()}:{parts[1].strip()}"
    if len(parts) == 4 and parts[1].isdigit():
        host, port, user, pwd = (p.strip() for p in parts)
        return f"http://{user}:{pwd}@{host}:{port}"
    raise ValueError(f"无法识别的代理格式：{val}（示例：http://127.0.0.1:7897 或 127.0.0.1:7897）")


def parse_smart_proxy_text(raw_text: str) -> list[dict[str, str]]:
    """Intelligently parse bulk proxy definitions from multiple common formats.

    Recognizes:
    1. JSON array of {name, url} / {name, port}
    2. Clash-style YAML `listeners:` snippets (`name: ...` + `port: ...`)
    3. Port-range shorthands (`127.0.0.1:20001-20003` or `http://127.0.0.1:20001-20003`)
    4. Named lines (`US-Node-1 | http://127.0.0.1:20001`, `JP-Node-1=127.0.0.1:20002`, `NodeA http://...`)
    5. Plain URLs or `host:port` / `host:port:user:pass` lines
    """
    text = (raw_text or "").strip()
    if not text:
        return []

    items: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _add(name: str, url: str) -> None:
        if not url or url in seen_urls:
            return
        seen_urls.add(url)
        parsed = urlparse(url)
        default_name = f"代理 :{parsed.port}" if parsed.port else url
        items.append({"name": (name or "").strip() or default_name, "url": url})

    # 1. Try JSON array / object
    if text.startswith("[") or text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                candidates = data.get("vps_nodes") or data.get("proxies") or data.get("nodes") or []
                if isinstance(data.get("main_proxy"), dict):
                    candidates = [data["main_proxy"], *candidates]
            elif isinstance(data, list):
                candidates = data
            else:
                candidates = []
            for entry in candidates:
                if not isinstance(entry, dict):
                    continue
                if entry.get("url"):
                    _add(str(entry.get("name") or ""), normalize_proxy_url(str(entry["url"])))
                elif entry.get("port"):
                    host = str(entry.get("host") or "127.0.0.1")
                    scheme = str(entry.get("scheme") or "http")
                    _add(str(entry.get("name") or ""), f"{scheme}://{host}:{int(entry['port'])}")
            if items:
                return items
        except Exception:
            pass

    # 2. Try Clash-style YAML listeners block (lines containing `name:` and `port:`)
    if re.search(r"^\s*-?\s*name\s*:", text, re.MULTILINE) and re.search(r"^\s*port\s*:\s*\d+", text, re.MULTILINE):
        cur_name = ""
        for ln in text.splitlines():
            m_name = re.match(r"^\s*-?\s*name\s*:\s*(.+?)\s*$", ln)
            if m_name:
                cur_name = m_name.group(1).strip().strip("'\"")
                continue
            m_port = re.match(r"^\s*port\s*:\s*(\d+)\s*$", ln)
            if m_port:
                port_num = int(m_port.group(1))
                _add(cur_name or f"代理 :{port_num}", f"http://127.0.0.1:{port_num}")
                cur_name = ""
        if items:
            return items

    # 3. Line-by-line smart parsing (named lines, port ranges, URLs, host:port)
    range_re = re.compile(
        r"^(?:(?P<scheme>https?|socks5h?|socks4)://)?(?P<host>[A-Za-z0-9.\-]+):(?P<start>\d{2,5})-(?P<end>\d{2,5})$"
    )
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue

        custom_name = ""
        addr = line

        if "|" in line:
            left, right = line.split("|", 1)
            custom_name, addr = left.strip(), right.strip()
        elif "=" in line and "://" not in line.split("=", 1)[0]:
            left, right = line.split("=", 1)
            custom_name, addr = left.strip(), right.strip()
        elif " " in line or "\t" in line:
            tokens = line.split()
            if len(tokens) >= 2 and ("://" in tokens[-1] or ":" in tokens[-1]):
                custom_name = " ".join(tokens[:-1]).strip()
                addr = tokens[-1].strip()

        m_range = range_re.match(addr)
        if m_range:
            scheme = m_range.group("scheme") or "http"
            host = m_range.group("host")
            p_start = int(m_range.group("start"))
            p_end = int(m_range.group("end"))
            if 1 <= p_start <= p_end <= 65535 and (p_end - p_start) <= 64:
                for idx, port in enumerate(range(p_start, p_end + 1), start=1):
                    nm = f"{custom_name}-{idx}" if custom_name else f"代理 :{port}"
                    _add(nm, f"{scheme}://{host}:{port}")
                continue

        try:
            url = normalize_proxy_url(addr)
            _add(custom_name, url)
        except ValueError:
            continue

    return items


def check_tcp_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _extract_geo(provider: str, data: dict[str, Any]) -> dict[str, str | None]:
    if provider == "ipwho.is":
        if data.get("success") is False:
            raise ValueError(str(data.get("message") or "ipwho.is failed"))
        tz_info = data.get("timezone")
        tz_id = tz_info.get("id") if isinstance(tz_info, dict) else None
        conn = data.get("connection") if isinstance(data.get("connection"), dict) else {}
        return {
            "ip": data.get("ip"),
            "country_code": data.get("country_code"),
            "region": " / ".join(x for x in [data.get("country_code"), data.get("city")] if x),
            "timezone": tz_id,
            "org": conn.get("org") or conn.get("isp"),
        }
    if provider == "ipapi.co":
        if data.get("error"):
            raise ValueError(str(data.get("reason") or "ipapi.co failed"))
        return {
            "ip": data.get("ip"),
            "country_code": data.get("country_code"),
            "region": " / ".join(x for x in [data.get("country_code"), data.get("city")] if x),
            "timezone": data.get("timezone"),
            "org": data.get("org"),
        }
    return {"ip": data.get("ip"), "country_code": None, "region": None, "timezone": None, "org": None}


class RelayService:
    """Manages local Clash Verge relay endpoints and exit-IP health auditing."""

    def __init__(self, paths: PrismPaths, db: PrismDatabase) -> None:
        self.paths = paths
        self.db = db
        # Set by PrismRuntime (P-11 #3): nodes bound to running profiles are not deleted / re-pointed
        self.run_guard: ProfileRunGuard | None = None

    def _referrer_ids(self, relay_id: str) -> list[str]:
        return [str(p["id"]) for p in self.db.list_profiles() if str(p.get("relay_id") or "") == relay_id]

    @contextmanager
    def _guard_relay_change(self, relay_id: str, *, url_changes: bool = True) -> Iterator[None]:
        """Hold the locks of every profile bound to `relay_id`; refuse if any of them runs.

        Used for delete (the cascade clears relay_id on bound profiles) and for a node URL
        change. Locks are taken in sorted order (ProfileRunGuard.holding), checked and the
        write happens while they are held, so a launch cannot slip in between.
        """
        guard = self.run_guard
        if guard is None or not url_changes:
            yield
            return
        ids = self._referrer_ids(relay_id)
        with guard.holding(ids):
            running = [pid for pid in ids if guard.is_running(pid)]
            if running:
                profs = [self.db.get_profile(pid) or {"id": pid} for pid in running]
                raise RelayInUseError(relay_id, profs)
            yield

    def import_from_config(self, config_path: Path | None = None) -> list[dict[str, Any]]:
        chosen = config_path
        if chosen is None:
            chosen = (
                self.paths.relay_local_config
                if self.paths.relay_local_config.exists()
                else self.paths.relay_example_config
            )
        if not chosen.exists():
            return []

        raw = json.loads(chosen.read_text(encoding="utf-8"))
        imported: list[dict[str, Any]] = []

        main_cfg = raw.get("main_proxy")
        if isinstance(main_cfg, dict) and main_cfg.get("url"):
            existing = self.db.get_relay_node("main") or {}
            node = {
                **existing,
                "id": "main",
                "name": main_cfg.get("name", "Clash-Main"),
                "provider": main_cfg.get("provider", ""),
                "url": main_cfg["url"],
                "is_main": True,
            }
            if self._upsert_unless_running(node, existing):
                imported.append(node)

        for entry in raw.get("vps_nodes", []):
            if not isinstance(entry, dict) or not entry.get("url"):
                continue
            nid = str(entry.get("id") or entry.get("name"))
            existing = self.db.get_relay_node(nid) or {}
            node = {
                **existing,
                "id": nid,
                "name": entry.get("name", nid),
                "provider": entry.get("provider", ""),
                "url": entry["url"],
                "is_main": False,
            }
            if self._upsert_unless_running(node, existing):
                imported.append(node)

        return self.db.list_relay_nodes()

    def _upsert_unless_running(self, node: dict[str, Any], existing: dict[str, Any]) -> bool:
        """Config import: a node whose URL would change under a running profile is left as is."""
        url_changes = bool(existing) and str(existing.get("url") or "") != str(node.get("url") or "")
        try:
            with self._guard_relay_change(str(node["id"]), url_changes=url_changes):
                self.db.upsert_relay_node(node)
            return True
        except RelayInUseError:
            return False

    def list_nodes(self) -> list[dict[str, Any]]:
        return self.db.list_relay_nodes()

    def get_node(self, relay_id: str) -> dict[str, Any] | None:
        return self.db.get_relay_node(relay_id)

    def save_node(
        self,
        *,
        name: str,
        url: str,
        relay_id: str | None = None,
        provider: str = "",
        is_main: bool = False,
    ) -> dict[str, Any]:
        norm_url = normalize_proxy_url(url)
        nid = (relay_id or "").strip() or f"proxy_{uuid.uuid4().hex[:8]}"
        existing = self.db.get_relay_node(nid) or {}
        parsed = urlparse(norm_url)
        clean_name = (name or "").strip() or (f"代理 :{parsed.port}" if parsed.port else nid)
        node = {
            **existing,
            "id": nid,
            "name": clean_name,
            "provider": provider or existing.get("provider", ""),
            "url": norm_url,
            "is_main": bool(is_main),
        }
        url_changes = bool(existing) and str(existing.get("url") or "") != norm_url
        with self._guard_relay_change(nid, url_changes=url_changes):
            self.db.upsert_relay_node(node)
        return self.db.get_relay_node(nid) or node

    def delete_node(self, relay_id: str) -> bool:
        """Delete a node; refused (RelayInUseError) while a bound profile runs or starts."""
        with self._guard_relay_change(relay_id):
            return self.db.delete_relay_node(relay_id)

    def add_nodes_from_text(self, raw_text: str) -> dict[str, Any]:
        parsed = parse_smart_proxy_text(raw_text)
        existing_urls = {n["url"].strip().lower() for n in self.db.list_relay_nodes()}
        added: list[dict[str, Any]] = []
        skipped_duplicate = 0
        for item in parsed:
            if item["url"].strip().lower() in existing_urls:
                skipped_duplicate += 1
                continue
            saved = self.save_node(name=item["name"], url=item["url"])
            existing_urls.add(saved["url"].strip().lower())
            added.append(saved)
        return {
            "parsed_count": len(parsed),
            "added_count": len(added),
            "skipped_duplicate": skipped_duplicate,
            "added": added,
        }

    def scan_local_ports(
        self,
        *,
        range_start: int | None = None,
        range_end: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fast parallel scan for listening local proxy ports on 127.0.0.1."""
        port_map: dict[int, str] = {p: label for p, label in COMMON_LOCAL_PROXY_PORTS}
        if range_start and range_end and 1 <= range_start <= range_end <= 65535:
            for p in range(range_start, min(range_end, range_start + 64) + 1):
                port_map.setdefault(p, f"本地代理 :{p}")

        existing_urls = {n["url"].strip().lower() for n in self.db.list_relay_nodes()}

        def _check(port_item: tuple[int, str]) -> dict[str, Any] | None:
            port, label = port_item
            if not check_tcp_open("127.0.0.1", port, timeout=0.18):
                return None
            url = f"http://127.0.0.1:{port}"
            return {
                "port": port,
                "name": label,
                "url": url,
                "already_added": url.lower() in existing_urls,
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            found = [r for r in pool.map(_check, sorted(port_map.items())) if r is not None]
        return found

    def probe_proxy_url(self, proxy_url: str, timeout: float = 8.0) -> dict[str, Any]:
        """Probe any HTTP / SOCKS5 proxy URL directly (used by Edit Modal & preflight)."""
        cleaned = (proxy_url or "").strip()
        now = utc_now_iso()
        if not cleaned:
            return {
                "url": "",
                "healthy": False,
                "latency_ms": None,
                "exit_ip": None,
                "country_code": None,
                "region": None,
                "timezone": None,
                "org": None,
                "last_checked_at": now,
                "error": "代理地址不能为空",
            }

        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in ("http", "https", "socks5", "socks5h", "socks4"):
            return {
                "url": cleaned,
                "healthy": False,
                "latency_ms": None,
                "exit_ip": None,
                "country_code": None,
                "region": None,
                "timezone": None,
                "org": None,
                "last_checked_at": now,
                "error": "代理协议须为 http:// 或 socks5://",
            }

        host = parsed.hostname or "127.0.0.1"
        port = parsed.port
        if not port:
            return {
                "url": cleaned,
                "healthy": False,
                "latency_ms": None,
                "exit_ip": None,
                "country_code": None,
                "region": None,
                "timezone": None,
                "org": None,
                "last_checked_at": now,
                "error": "代理地址缺少端口号（例如 http://127.0.0.1:7897）",
            }

        if not check_tcp_open(host, port, timeout=1.5):
            return {
                "url": cleaned,
                "healthy": False,
                "latency_ms": None,
                "exit_ip": None,
                "country_code": None,
                "region": None,
                "timezone": None,
                "org": None,
                "last_checked_at": now,
                "error": f"代理端口 {host}:{port} 未监听或不可达",
            }

        providers = [
            ("ipwho.is", "https://ipwho.is/"),
            ("ipapi.co", "https://ipapi.co/json/"),
            ("ipify", "https://api.ipify.org?format=json"),
        ]
        last_error = "探测失败"

        try:
            with httpx.Client(
                proxy=cleaned,
                timeout=httpx.Timeout(timeout),
                follow_redirects=True,
                trust_env=False,
                headers={"User-Agent": "PrismDock-RelayService/0.2"},
            ) as client:
                for pname, endpoint in providers:
                    t0 = time.perf_counter()
                    try:
                        resp = client.get(endpoint)
                        resp.raise_for_status()
                        geo = _extract_geo(pname, resp.json())
                        latency = int((time.perf_counter() - t0) * 1000)
                        return {
                            "url": cleaned,
                            "healthy": bool(geo.get("ip")),
                            "latency_ms": latency,
                            "exit_ip": geo.get("ip"),
                            "country_code": (geo.get("country_code") or "").upper() or None,
                            "region": geo.get("region"),
                            "timezone": geo.get("timezone"),
                            "org": geo.get("org"),
                            "last_checked_at": now,
                            "error": None,
                        }
                    except Exception as exc:  # noqa: BLE001
                        last_error = f"{pname}: {exc}"
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)

        return {
            "url": cleaned,
            "healthy": False,
            "latency_ms": None,
            "exit_ip": None,
            "country_code": None,
            "region": None,
            "timezone": None,
            "org": None,
            "last_checked_at": now,
            "error": last_error,
        }

    def probe_node(self, relay_id: str, timeout: float = 8.0) -> dict[str, Any]:
        node = self.db.get_relay_node(relay_id)
        if not node:
            raise KeyError(f"Relay node not found: {relay_id}")

        res = self.probe_proxy_url(node["url"], timeout=timeout)
        updated = {
            **node,
            "healthy": res["healthy"],
            "latency_ms": res["latency_ms"],
            "exit_ip": res["exit_ip"] if res["healthy"] else node.get("exit_ip"),
            "country_code": res["country_code"] if res["healthy"] else node.get("country_code"),
            "region": res["region"] if res["healthy"] else node.get("region"),
            "timezone": res["timezone"] if res["healthy"] else node.get("timezone"),
            "org": res["org"] if res["healthy"] else node.get("org"),
            "last_checked_at": res["last_checked_at"],
            "last_error": res["error"],
        }
        self.db.upsert_relay_node(updated)
        return updated

    def probe_all(self, timeout: float = 8.0) -> dict[str, Any]:
        nodes = self.db.list_relay_nodes()
        if not nodes:
            return {"nodes": [], "summary": {"total_vps": 0, "healthy_vps": 0, "duplicate_ips": []}}

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(nodes))) as pool:
            results = list(pool.map(lambda n: self.probe_node(n["id"], timeout=timeout), nodes))

        return self.summarize_nodes(results)

    @staticmethod
    def summarize_nodes(nodes: list[dict[str, Any]]) -> dict[str, Any]:
        vps_nodes = [n for n in nodes if not n.get("is_main")]
        healthy_vps = [n for n in vps_nodes if n.get("healthy") and n.get("exit_ip")]
        healthy_all = [n for n in nodes if n.get("healthy")]

        ip_to_ids: dict[str, list[str]] = {}
        for n in healthy_vps:
            ip = str(n["exit_ip"])
            ip_to_ids.setdefault(ip, []).append(n["id"])

        duplicate_ips = [
            {"ip": ip, "node_ids": ids}
            for ip, ids in ip_to_ids.items()
            if len(ids) > 1
        ]
        return {
            "nodes": nodes,
            "summary": {
                "total_nodes": len(nodes),
                "healthy_nodes": len(healthy_all),
                "total_vps": len(vps_nodes),
                "healthy_vps": len(healthy_vps),
                "unique_exit_ips": len(ip_to_ids),
                "duplicate_ips": duplicate_ips,
            },
        }
