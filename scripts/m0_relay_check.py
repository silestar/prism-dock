"""PrismDock M0 — Clash Verge 链式多端口代理巡检与出口 IP 体检工具.

功能：
1. 快速检测本机 Clash 主端口及多路链式落地端口（如 20001/20002/20003）TCP 连通性；
2. 逐端口发起真实出口 IP、国家/城市、IANA 时区与 ASN 探测；
3. 自动检测多端口是否发生「出口 IP 撞车」（未真正分流）；
4. 输出每个落地 VPS 推荐搭配的 Chromium `--timezone` 与 `--lang` 启动参数。

用法示例：
    .venv\\Scripts\\python.exe scripts\\m0_relay_check.py
    .venv\\Scripts\\python.exe scripts\\m0_relay_check.py --ports 7897,20001,20002,20003
    .venv\\Scripts\\python.exe scripts\\m0_relay_check.py --config config/relay.local.json
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import socket
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOCAL_CONFIG = REPO_ROOT / "config" / "relay.local.json"
DEFAULT_EXAMPLE_CONFIG = REPO_ROOT / "config" / "relay.example.json"
RUNTIME_REPORT_PATH = REPO_ROOT / "runtime" / "m0_relay_report.json"

COUNTRY_LANG_MAP: dict[str, tuple[str, str]] = {
    "US": ("en-US", "en-US,en"),
    "GB": ("en-GB", "en-GB,en"),
    "CA": ("en-CA", "en-CA,en"),
    "AU": ("en-AU", "en-AU,en"),
    "SG": ("en-SG", "en-SG,en"),
    "JP": ("ja-JP", "ja-JP,ja,en-US,en"),
    "KR": ("ko-KR", "ko-KR,ko,en-US,en"),
    "DE": ("de-DE", "de-DE,de,en-US,en"),
    "FR": ("fr-FR", "fr-FR,fr,en-US,en"),
    "NL": ("nl-NL", "nl-NL,nl,en-US,en"),
    "HK": ("zh-HK", "zh-HK,zh,en-US,en"),
    "TW": ("zh-TW", "zh-TW,zh,en-US,en"),
}


@dataclass
class ProxyTarget:
    id: str
    name: str
    url: str
    is_main: bool = False


@dataclass
class RelayProbeResult:
    id: str
    name: str
    url: str
    is_main: bool
    tcp_open: bool
    healthy: bool
    latency_ms: int | None = None
    exit_ip: str | None = None
    country_code: str | None = None
    region: str | None = None
    timezone: str | None = None
    recommended_lang: str | None = None
    recommended_accept_lang: str | None = None
    org: str | None = None
    error: str | None = None


def check_tcp(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _extract_geo(provider: str, data: dict[str, Any]) -> dict[str, str | None]:
    if provider == "ipwho.is":
        if data.get("success") is False:
            raise ValueError(data.get("message") or "ipwho.is lookup failed")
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
            raise ValueError(str(data.get("reason") or "ipapi.co error"))
        return {
            "ip": data.get("ip"),
            "country_code": data.get("country_code"),
            "region": " / ".join(x for x in [data.get("country_code"), data.get("city")] if x),
            "timezone": data.get("timezone"),
            "org": data.get("org"),
        }
    return {
        "ip": data.get("ip"),
        "country_code": None,
        "region": None,
        "timezone": None,
        "org": None,
    }


def probe_proxy(target: ProxyTarget, timeout: float = 8.0) -> RelayProbeResult:
    parsed = urlparse(target.url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port
    if not port:
        return RelayProbeResult(
            id=target.id,
            name=target.name,
            url=target.url,
            is_main=target.is_main,
            tcp_open=False,
            healthy=False,
            error="代理 URL 缺少端口号",
        )

    if not check_tcp(host, port, timeout=1.5):
        return RelayProbeResult(
            id=target.id,
            name=target.name,
            url=target.url,
            is_main=target.is_main,
            tcp_open=False,
            healthy=False,
            error=f"本地端口 {host}:{port} 未监听",
        )

    providers = [
        ("ipwho.is", "https://ipwho.is/"),
        ("ipapi.co", "https://ipapi.co/json/"),
        ("ipify", "https://api.ipify.org?format=json"),
    ]
    last_error = "未知探测错误"

    try:
        with httpx.Client(
            proxy=target.url,
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": "PrismDock-RelayCheck/0.1"},
        ) as client:
            for provider_name, endpoint in providers:
                t0 = time.perf_counter()
                try:
                    resp = client.get(endpoint)
                    resp.raise_for_status()
                    geo = _extract_geo(provider_name, resp.json())
                    latency = int((time.perf_counter() - t0) * 1000)
                    cc = (geo.get("country_code") or "").upper()
                    lang, accept_lang = COUNTRY_LANG_MAP.get(cc, ("en-US", "en-US,en;q=0.9"))
                    return RelayProbeResult(
                        id=target.id,
                        name=target.name,
                        url=target.url,
                        is_main=target.is_main,
                        tcp_open=True,
                        healthy=bool(geo.get("ip")),
                        latency_ms=latency,
                        exit_ip=geo.get("ip"),
                        country_code=cc or None,
                        region=geo.get("region"),
                        timezone=geo.get("timezone"),
                        recommended_lang=lang,
                        recommended_accept_lang=accept_lang,
                        org=geo.get("org"),
                    )
                except Exception as exc:  # noqa: BLE001
                    last_error = f"{provider_name}: {exc}"
    except Exception as exc:  # noqa: BLE001
        last_error = str(exc)

    return RelayProbeResult(
        id=target.id,
        name=target.name,
        url=target.url,
        is_main=target.is_main,
        tcp_open=True,
        healthy=False,
        error=last_error,
    )


def load_targets(config_path: Path | None, ports_arg: str | None) -> list[ProxyTarget]:
    if ports_arg:
        targets: list[ProxyTarget] = []
        for idx, raw in enumerate(ports_arg.split(","), start=1):
            token = raw.strip()
            if not token:
                continue
            if "://" in token:
                url = token
                label = f"PORT-{idx}"
            else:
                port = int(token)
                url = f"http://127.0.0.1:{port}"
                label = "Clash-Main" if port in (7890, 7897) else f"VPS-:{port}"
            targets.append(
                ProxyTarget(
                    id=f"p{idx}",
                    name=label,
                    url=url,
                    is_main=(label == "Clash-Main"),
                )
            )
        return targets

    chosen = config_path
    if chosen is None:
        chosen = DEFAULT_LOCAL_CONFIG if DEFAULT_LOCAL_CONFIG.exists() else DEFAULT_EXAMPLE_CONFIG

    data = json.loads(chosen.read_text(encoding="utf-8"))
    targets = []
    main_cfg = data.get("main_proxy")
    if isinstance(main_cfg, dict) and main_cfg.get("url"):
        targets.append(
            ProxyTarget(
                id="main",
                name=main_cfg.get("name", "Clash-Main"),
                url=main_cfg["url"],
                is_main=True,
            )
        )
    for node in data.get("vps_nodes", []):
        if isinstance(node, dict) and node.get("url"):
            targets.append(
                ProxyTarget(
                    id=node.get("id", node.get("name", "vps")),
                    name=node.get("name", node.get("id", "VPS")),
                    url=node["url"],
                    is_main=False,
                )
            )
    return targets


def detect_common_clash_port() -> str | None:
    """Detect whether standard Clash Verge / Clash ports are listening locally."""
    for port in (7897, 7890, 7893, 10808, 10809):
        if check_tcp("127.0.0.1", port, timeout=0.4):
            return f"http://127.0.0.1:{port}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="PrismDock M0 Clash 链式多端口测活与出口 IP 校验")
    parser.add_argument("--config", type=Path, default=None, help="代理配置文件路径（默认优先 config/relay.local.json）")
    parser.add_argument("--ports", type=str, default=None, help="直接指定本地端口列表，例如 7897,20001,20002,20003")
    parser.add_argument("--timeout", type=float, default=8.0, help="单端口 HTTP 探测超时秒数")
    parser.add_argument("--save", action="store_true", help="将探测摘要保存到 runtime/m0_relay_report.json")
    args = parser.parse_args()

    targets = load_targets(args.config, args.ports)
    if not targets:
        print("未找到待检测的代理端口配置。", file=sys.stderr)
        return 1

    print("=" * 94)
    print("PrismDock M0 · Clash Verge 链式代理多出口体检")
    print("=" * 94)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        results = list(pool.map(lambda t: probe_proxy(t, timeout=args.timeout), targets))

    header = f"{'节点名称':<14} {'代理地址':<24} {'状态':<8} {'延迟':<8} {'出口 IP':<17} {'地区 / 时区'}"
    print(header)
    print("-" * 94)
    for r in results:
        status = "OK" if r.healthy else ("TCP通" if r.tcp_open else "未监听")
        latency = f"{r.latency_ms}ms" if r.latency_ms is not None else "-"
        ip_str = r.exit_ip or "-"
        detail = f"{r.region or '-'} | {r.timezone or '-'}" if r.healthy else (r.error or "探测失败")
        print(f"{r.name:<14} {r.url:<24} {status:<8} {latency:<8} {ip_str:<17} {detail}")

    print("-" * 94)

    vps_results = [r for r in results if not r.is_main]
    healthy_vps = [r for r in vps_results if r.healthy and r.exit_ip]
    unique_vps_ips = {r.exit_ip for r in healthy_vps}

    if vps_results:
        print(f"独立落地 VPS 端口就绪：{len(healthy_vps)} / {len(vps_results)}")
        if len(healthy_vps) >= 2 and len(unique_vps_ips) < len(healthy_vps):
            print("⚠ 警告：检测到多个 VPS 端口返回了相同的出口 IP，请检查 Clash listeners 的 proxy 字段绑定！")
        elif len(healthy_vps) == len(vps_results) and len(unique_vps_ips) == len(vps_results):
            print("✅ 所有链式落地 VPS 均已通畅，且出口 IP 互不重复！")
        elif len(healthy_vps) == 0:
            detected = detect_common_clash_port()
            print("ℹ 当前尚未检测到 20001~20003 链式分流端口监听。")
            if detected:
                print(f"  已自动发现本机正在运行的代理主端口：{detected}")
            print("  请参考 docs/clash-verge-script.example.js 或 docs/clash-verge-merge.example.yaml 配置全局扩展。")

    if args.save:
        RUNTIME_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        RUNTIME_REPORT_PATH.write_text(
            json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"探测结果已写入：{RUNTIME_REPORT_PATH}")

    return 0 if any(r.healthy for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
