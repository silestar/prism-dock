"""PrismDock M0 — fingerprint-chromium + Patchright 最小实测与抓包验证脚本.

用于验证 M0 阶段的全部关键风险点：
1. 固化 32-bit `--fingerprint=<seed>` 种子 + 独立 `user-data-dir` 持久化；
2. Patchright 驱动下零 `navigator.webdriver` 暴露，以及不同种子产生真实差异的 Canvas/WebGL/硬件特征；
3. 自动通过代理识别出口 IP 地区并对齐 `--timezone` / `--lang` / `--accept-lang` + WebRTC 防漏；
4. 被动监听目标站点的 JSON 网络响应（脱敏记录至 `runtime/m0_network_audit.jsonl`），
   帮助调试插件响应解析器的真实 HTTP 接口路径与字段结构；
5. 监听浏览器原生下载事件并落盘至 `runtime/downloads/`，验证隔离下载行为。

用法示例：
    # 1. 自动冒烟自检（对比两个不同种子的真实硬件指纹差异，跑完自动关闭）
    .venv\\Scripts\\python.exe scripts\\m0_verify_browser.py --compare-seeds

    # 2. 启动人工实测窗口（打开目标网站，手动登录并观察隔离特征）
    .venv\\Scripts\\python.exe scripts\\m0_verify_browser.py --profile m0-test --auto-proxy --url https://example.com

    # 3. 指定某条代理端口启动
    .venv\\Scripts\\python.exe scripts\\m0_verify_browser.py --profile m0-proxy1 --proxy http://127.0.0.1:20001 --url https://example.com
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from patchright.sync_api import sync_playwright

from m0_relay_check import ProxyTarget, detect_common_clash_port, probe_proxy

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_META_FILE = REPO_ROOT / "engines" / "engine.local.json"
PROFILES_DIR = REPO_ROOT / "profiles"
RUNTIME_DIR = REPO_ROOT / "runtime"
NETWORK_AUDIT_FILE = RUNTIME_DIR / "m0_network_audit.jsonl"
DOWNLOADS_DIR = RUNTIME_DIR / "downloads"

WATCHED_DOMAINS: tuple[str, ...] = ()
IGNORED_TELEMETRY_DOMAINS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "sentry.io",
    "datadoghq.com",
    "segment.io",
    "amplitude.com",
    "mixpanel.com",
    "clarity.ms",
    "facebook.net",
)
QUOTA_HINT_RE = re.compile(
    r"(quota|usage|limit|credit|balance|billing|plan|subscription|setting|account|profile|me|user|token|wallet|entitlement|graphql|auth|login|signin|session)",
    re.IGNORECASE,
)
SENSITIVE_KEY_RE = re.compile(
    r"(token|secret|password|passwd|cookie|auth|jwt|session|key|email|phone)",
    re.IGNORECASE,
)

AUDIT_JS = """
() => {
  const glInfo = (() => {
    try {
      const c = document.createElement('canvas');
      const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
      if (!gl) return { vendor: null, renderer: null };
      const dbg = gl.getExtension('WEBGL_debug_renderer_info');
      return {
        vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
        renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      };
    } catch (e) {
      return { error: String(e) };
    }
  })();

  const canvasHash = (() => {
    try {
      const c = document.createElement('canvas');
      c.width = 240;
      c.height = 60;
      const ctx = c.getContext('2d');
      ctx.textBaseline = 'top';
      ctx.font = '14px Arial';
      ctx.fillStyle = '#f60';
      ctx.fillRect(10, 10, 100, 30);
      ctx.fillStyle = '#069';
      ctx.fillText('PrismDock-FP-Audit-2026', 14, 16);
      const data = c.toDataURL();
      let h = 2166136261;
      for (let i = 0; i < data.length; i++) {
        h ^= data.charCodeAt(i);
        h = Math.imul(h, 16777619);
      }
      return '0x' + (h >>> 0).toString(16).padStart(8, '0');
    } catch (e) {
      return 'err:' + String(e);
    }
  })();

  return {
    webdriver: navigator.webdriver,
    userAgent: navigator.userAgent,
    platform: navigator.platform,
    languages: navigator.languages,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    hardwareConcurrency: navigator.hardwareConcurrency,
    deviceMemory: navigator.deviceMemory ?? null,
    screen: `${screen.width}x${screen.height} (avail ${screen.availWidth}x${screen.availHeight}, dpr=${window.devicePixelRatio})`,
    webgl: glInfo,
    canvasHash,
  };
}
"""

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load_executable(explicit_path: Path | None) -> Path:
    if explicit_path:
        if not explicit_path.exists():
            raise FileNotFoundError(f"指定的浏览器可执行文件不存在: {explicit_path}")
        return explicit_path
    if ENGINE_META_FILE.exists():
        meta = json.loads(ENGINE_META_FILE.read_text(encoding="utf-8"))
        exe = Path(meta["executable_path"])
        if exe.exists():
            return exe
    raise FileNotFoundError(
        "未找到 fingerprint-chromium 引擎。请先运行:\n"
        "  .venv\\Scripts\\python.exe scripts\\download_engine.py"
    )


def load_or_create_profile_meta(profile_name: str, explicit_seed: int | None) -> tuple[Path, dict[str, Any]]:
    profile_dir = PROFILES_DIR / profile_name
    profile_dir.mkdir(parents=True, exist_ok=True)
    meta_file = profile_dir / "prism_profile.json"
    if meta_file.exists():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if explicit_seed is not None and meta.get("fingerprint_seed") != explicit_seed:
            meta["fingerprint_seed"] = explicit_seed
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return profile_dir, meta

    seed = explicit_seed if explicit_seed is not None else random.randint(100_000_000, 2_147_483_647)
    meta = {
        "profile_name": profile_name,
        "engine": "fingerprint-chromium",
        "fingerprint_seed": seed,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return profile_dir, meta


def redact_json(obj: Any, depth: int = 0) -> Any:
    """Recursively sanitize JSON payloads so secrets/tokens/emails are never written to audit logs."""
    if depth > 6:
        return "<max-depth>"
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(obj.items()):
            if idx >= 40:
                out["..."] = f"({len(obj) - 40} more keys)"
                break
            key_str = str(k)
            if SENSITIVE_KEY_RE.search(key_str) and not isinstance(v, (int, float, bool, dict, list)):
                out[key_str] = "<redacted>"
            else:
                out[key_str] = redact_json(v, depth + 1)
        return out
    if isinstance(obj, list):
        trimmed = [redact_json(item, depth + 1) for item in obj[:8]]
        if len(obj) > 8:
            trimmed.append(f"... ({len(obj) - 8} more items)")
        return trimmed
    if isinstance(obj, str):
        if "@" in obj and "." in obj and len(obj) < 120:
            return "<redacted-email>"
        if len(obj) > 160:
            return obj[:120] + f"... (len={len(obj)})"
        return obj
    return obj


def build_launch_args(
    seed: int,
    tz: str | None,
    lang: str,
    accept_lang: str,
    headless_mode: bool = False,
) -> list[str]:
    args = [
        f"--fingerprint={seed}",
        "--fingerprint-platform=windows",
        f"--lang={lang}",
        f"--accept-lang={accept_lang}",
        "--disable-non-proxied-udp",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disk-cache-size=33554432",
        "--media-cache-size=16777216",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if tz:
        args.append(f"--timezone={tz}")
    if headless_mode:
        args.append("--headless=new")
    return args


def run_fingerprint_audit(
    executable: Path,
    profile_name: str,
    seed: int,
    proxy_url: str | None,
    tz: str | None,
    lang: str,
    accept_lang: str,
) -> dict[str, Any]:
    profile_dir, _ = load_or_create_profile_meta(profile_name, seed)
    user_data_dir = profile_dir / "browser_data"
    user_data_dir.mkdir(parents=True, exist_ok=True)
    args = build_launch_args(seed=seed, tz=tz, lang=lang, accept_lang=accept_lang)

    with sync_playwright() as p:
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(user_data_dir),
            "executable_path": str(executable),
            "headless": False,
            "no_viewport": True,
            "args": args,
        }
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}
        context = p.chromium.launch_persistent_context(**launch_kwargs)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("about:blank")
            result = page.evaluate(AUDIT_JS)
            result["seed"] = seed
            return result
        finally:
            context.close()


def compare_two_seeds(executable: Path, proxy_url: str | None) -> int:
    print("=" * 86)
    print("PrismDock M0 · 双种子指纹隔离与 Patchright 无痕自检")
    print("=" * 86)

    fp_a = run_fingerprint_audit(
        executable=executable,
        profile_name="m0-smoke-seed-a",
        seed=104857601,
        proxy_url=proxy_url,
        tz="America/Los_Angeles",
        lang="en-US",
        accept_lang="en-US,en",
    )
    fp_b = run_fingerprint_audit(
        executable=executable,
        profile_name="m0-smoke-seed-b",
        seed=209715209,
        proxy_url=proxy_url,
        tz="Asia/Tokyo",
        lang="ja-JP",
        accept_lang="ja-JP,ja,en-US,en",
    )

    for label, fp in (("Seed A (104857601)", fp_a), ("Seed B (209715209)", fp_b)):
        print(f"\n[{label}]")
        print(f"  navigator.webdriver : {fp['webdriver']}")
        print(f"  platform            : {fp['platform']}")
        print(f"  timezone            : {fp['timezone']}")
        print(f"  languages           : {fp['languages']}")
        print(f"  CPU / RAM           : {fp['hardwareConcurrency']} cores / {fp['deviceMemory']} GB")
        print(f"  screen              : {fp['screen']}")
        print(f"  WebGL               : {fp['webgl']}")
        print(f"  Canvas Hash         : {fp['canvasHash']}")
        print(f"  User-Agent          : {fp['userAgent']}")

    print("\n" + "-" * 86)
    checks = [
        ("Patchright 隐藏 navigator.webdriver", not fp_a["webdriver"] and not fp_b["webdriver"]),
        ("WebGL 显卡指纹随种子隔离", fp_a["webgl"] != fp_b["webgl"]),
        ("Canvas 指纹随种子隔离", fp_a["canvasHash"] != fp_b["canvasHash"]),
        ("时区按启动参数独立对齐", fp_a["timezone"] == "America/Los_Angeles" and fp_b["timezone"] == "Asia/Tokyo"),
        (
            "navigator.languages 格式纯净且隔离",
            fp_a["languages"] == ["en-US", "en"] and fp_b["languages"] == ["ja-JP", "ja", "en-US", "en"],
        ),
    ]
    all_ok = True
    for name, passed in checks:
        mark = "✅ PASS" if passed else "❌ FAIL"
        print(f"  {mark} · {name}")
        if not passed:
            all_ok = False
    print("-" * 86)
    return 0 if all_ok else 1


def run_interactive_session(
    executable: Path,
    profile_name: str,
    explicit_seed: int | None,
    proxy_url: str | None,
    tz: str | None,
    lang: str | None,
    accept_lang: str | None,
    start_url: str,
) -> int:
    profile_dir, meta = load_or_create_profile_meta(profile_name, explicit_seed)
    seed = int(meta["fingerprint_seed"])
    user_data_dir = profile_dir / "browser_data"
    user_data_dir.mkdir(parents=True, exist_ok=True)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

    resolved_tz = tz
    resolved_lang = lang or "en-US"
    resolved_accept_lang = accept_lang or (f"{resolved_lang},en" if not resolved_lang.startswith("en") else "en-US,en")

    if proxy_url:
        print(f"[Pre-flight] 正在测活代理 {proxy_url} 并识别出口地区与时区...")
        probe = probe_proxy(ProxyTarget(id="m0", name="M0-Proxy", url=proxy_url), timeout=8.0)
        if not probe.healthy:
            print(f"❌ 代理不可用，已阻断启动！原因: {probe.error}", file=sys.stderr)
            return 2
        print(
            f"✅ 代理通畅 | 出口 IP: {probe.exit_ip} | 地区: {probe.region} | "
            f"延迟: {probe.latency_ms}ms | 时区: {probe.timezone}"
        )
        if not resolved_tz and probe.timezone:
            resolved_tz = probe.timezone
        # Default UI language stays en-US (unless user explicitly passes --lang)
        # so non-English proxy exits (e.g. Tokyo) don't force unreadable UI languages.

    args = build_launch_args(
        seed=seed,
        tz=resolved_tz,
        lang=resolved_lang,
        accept_lang=resolved_accept_lang,
    )

    print("=" * 86)
    print(f"PrismDock M0 实测会话启动")
    print(f"  Profile     : {profile_name} (seed={seed})")
    print(f"  Engine      : {executable}")
    print(f"  Proxy       : {proxy_url or '直连/系统代理'}")
    print(f"  Env Align   : timezone={resolved_tz or 'host-default'} | lang={resolved_lang}")
    print(f"  Start URL   : {start_url}")
    print(f"  Network Log : {NETWORK_AUDIT_FILE}")
    print(f"  Downloads   : {DOWNLOADS_DIR}")
    print("=" * 86)
    print("提示：")
    print("  1. 在打开的窗口中登录账号并访问「设置/额度」页面，终端会实时提示捕获到的疑似额度 JSON 接口。")
    print("  2. 若触发文件下载（如 report.md），会自动保存到 runtime/downloads/ 并在终端打印。")
    print("  3. 验证完成后直接关闭浏览器窗口即可安全退出并落盘全部会话 Cookie。")
    print("=" * 86)

    with sync_playwright() as p:
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(user_data_dir),
            "executable_path": str(executable),
            "headless": False,
            "no_viewport": True,
            "accept_downloads": True,
            "args": args,
        }
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}

        context = p.chromium.launch_persistent_context(**launch_kwargs)

        def _parse_body_safely(resp: Any, ctype: str) -> Any:
            try:
                raw_text = resp.text()
            except Exception:
                return "<unreadable-body>"
            cleaned = raw_text.lstrip()
            # Some JSON APIs prefix payloads with anti-XSSI guard `for (;;);`
            if cleaned.startswith("for (;;);"):
                cleaned = cleaned[len("for (;;);") :].lstrip()
            if "json" in ctype or cleaned.startswith("{") or cleaned.startswith("["):
                try:
                    return redact_json(json.loads(cleaned))
                except Exception:
                    pass
            return cleaned[:300] + (f"... (len={len(cleaned)})" if len(cleaned) > 300 else "")

        def attach_page_listeners(page: Any) -> None:
            def on_response(resp: Any) -> None:
                try:
                    url = resp.url
                    host = (urlparse(url).hostname or "").lower()
                    if any(host == d or host.endswith("." + d) for d in IGNORED_TELEMETRY_DOMAINS):
                        return
                    in_watched = any(host == d or host.endswith("." + d) for d in WATCHED_DOMAINS)
                    is_hint = bool(QUOTA_HINT_RE.search(url))
                    is_error = resp.status >= 400
                    ctype = (resp.headers.get("content-type") or "").lower()
                    is_api_like = (
                        "json" in ctype
                        or "graphql" in url.lower()
                        or "/api/" in url.lower()
                        or "text/x-component" in ctype
                    )
                    if not is_error and not (in_watched and is_api_like) and not (is_hint and "json" in ctype):
                        return
                    # Skip static asset 404s unless on watched domain
                    if is_error and not in_watched and not is_hint:
                        return

                    payload = _parse_body_safely(resp, ctype)
                    record = {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "profile": profile_name,
                        "event": "http_error" if is_error else "response",
                        "status": resp.status,
                        "method": resp.request.method,
                        "url": url,
                        "content_type": ctype,
                        "quota_hint": is_hint,
                        "payload": payload,
                    }
                    with NETWORK_AUDIT_FILE.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

                    if is_error:
                        print(f"[HTTP错误] {resp.status} {resp.request.method} {url}", flush=True)
                    elif is_hint:
                        keys = list(payload.keys())[:10] if isinstance(payload, dict) else type(payload).__name__
                        print(f"[API 命中] {resp.request.method} {url} ({resp.status}) keys={keys}", flush=True)
                except Exception:
                    pass

            def on_request_failed(req: Any) -> None:
                try:
                    url = req.url
                    host = (urlparse(url).hostname or "").lower()
                    if any(host == d or host.endswith("." + d) for d in IGNORED_TELEMETRY_DOMAINS):
                        return
                    if not any(host == d or host.endswith("." + d) for d in WATCHED_DOMAINS):
                        return
                    failure = req.failure
                    record = {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "profile": profile_name,
                        "event": "request_failed",
                        "method": req.method,
                        "url": url,
                        "failure": str(failure),
                    }
                    with NETWORK_AUDIT_FILE.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    print(f"[请求失败] {req.method} {url} → {failure}", flush=True)
                except Exception:
                    pass

            def on_console(msg: Any) -> None:
                try:
                    if msg.type != "error":
                        return
                    text = msg.text[:260]
                    record = {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "profile": profile_name,
                        "event": "console_error",
                        "text": text,
                    }
                    with NETWORK_AUDIT_FILE.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    print(f"[Console错] {text}", flush=True)
                except Exception:
                    pass

            def on_download(download: Any) -> None:
                try:
                    suggested = download.suggested_filename
                    target = DOWNLOADS_DIR / f"{int(time.time())}_{suggested}"
                    download.save_as(str(target))
                    print(f"[下载捕获] 检测到原生文件下载: {suggested} → {target}", flush=True)
                except Exception as exc:  # noqa: BLE001
                    print(f"[下载捕获失败] {exc}", flush=True)

            page.on("response", on_response)
            page.on("requestfailed", on_request_failed)
            page.on("console", on_console)
            page.on("download", on_download)

        for existing_page in context.pages:
            attach_page_listeners(existing_page)
        context.on("page", attach_page_listeners)

        page = context.pages[0] if context.pages else context.new_page()
        audit = page.evaluate(AUDIT_JS)
        print(
            f"[环境自检] webdriver={audit['webdriver']} | tz={audit['timezone']} | "
            f"lang={audit['languages']} | canvas={audit['canvasHash']} | webgl={audit['webgl']}",
            flush=True,
        )

        page.goto(start_url, wait_until="domcontentloaded", timeout=60000)

        try:
            # IMPORTANT: In sync_playwright, use wait_for_timeout() instead of time.sleep()
            # so the greenlet event loop keeps pumping response/download/console callbacks.
            while True:
                pages = context.pages
                if not pages:
                    break
                try:
                    pages[0].wait_for_timeout(500)
                except Exception:
                    if not context.pages:
                        break
                    time.sleep(0.2)
        except KeyboardInterrupt:
            print("\n收到 Ctrl+C，正在安全关闭浏览器并保存会话...")
        finally:
            try:
                context.close()
            except Exception:
                pass

    print("✅ 会话已结束，持久化档案与脱敏日志均已落盘。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="PrismDock M0 浏览器引擎与目标站点实测工具")
    parser.add_argument("--executable", type=Path, default=None, help="手动指定 fingerprint-chromium 的 chrome.exe 路径")
    parser.add_argument("--profile", type=str, default="m0-verify", help="本地测试档案名（存于 profiles/<name>/）")
    parser.add_argument("--seed", type=int, default=None, help="显式指定 32-bit 整数指纹种子（默认自动生成并永久固化）")
    parser.add_argument("--proxy", type=str, default=None, help="代理地址，例如 http://127.0.0.1:20001")
    parser.add_argument("--auto-proxy", action="store_true", help="未指定 --proxy 时自动探测本机 Clash 默认端口")
    parser.add_argument("--timezone", type=str, default=None, help="手动覆盖 IANA 时区（默认按代理出口 IP 自动对齐）")
    parser.add_argument("--lang", type=str, default=None, help="手动覆盖语言，例如 en-US")
    parser.add_argument("--accept-lang", type=str, default=None, help="手动覆盖 Accept-Language")
    parser.add_argument("--url", type=str, default="https://example.com", help="启动后自动打开的目标网址")
    parser.add_argument("--compare-seeds", action="store_true", help="自动运行双种子指纹对比冒烟测试并退出")
    args = parser.parse_args()

    executable = load_executable(args.executable)
    proxy_url = args.proxy or (detect_common_clash_port() if args.auto_proxy else None)

    if args.compare_seeds:
        return compare_two_seeds(executable=executable, proxy_url=proxy_url)

    return run_interactive_session(
        executable=executable,
        profile_name=args.profile,
        explicit_seed=args.seed,
        proxy_url=proxy_url,
        tz=args.timezone,
        lang=args.lang,
        accept_lang=args.accept_lang,
        start_url=args.url,
    )


if __name__ == "__main__":
    raise SystemExit(main())
