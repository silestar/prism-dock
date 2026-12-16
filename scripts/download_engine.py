"""PrismDock M0 — 自动获取 Windows x64 版 adryfish/fingerprint-chromium 引擎.

所有下载包与解压目录均落在已 gitignore 的 `engines/` 目录下，不会进入 Git 仓库。

用法示例：
    .venv\\Scripts\\python.exe scripts\\download_engine.py --list-only
    .venv\\Scripts\\python.exe scripts\\download_engine.py
    .venv\\Scripts\\python.exe scripts\\download_engine.py --proxy http://127.0.0.1:7897
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINES_DIR = REPO_ROOT / "engines"
DOWNLOADS_DIR = ENGINES_DIR / "downloads"
ENGINE_META_FILE = ENGINES_DIR / "engine.local.json"
GITHUB_API_RELEASES = "https://api.github.com/repos/adryfish/fingerprint-chromium/releases?per_page=10"
GITHUB_API_TAG = "https://api.github.com/repos/adryfish/fingerprint-chromium/releases/tags/{tag}"
# Upstream Issue #94: 150.0.7871.186 crashes renderer (SIGSEGV) on canvas pixel readback with canvas spoofing enabled.
KNOWN_BROKEN_TAGS: dict[str, str] = {
    "150.0.7871.186": "上游 Issue #94：开启 canvas 指纹伪装时读取像素触发渲染进程 SIGSEGV 崩溃",
}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def resolve_proxy(explicit_proxy: str | None) -> str | None:
    if explicit_proxy:
        return explicit_proxy
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        val = os.environ.get(env_key)
        if val:
            return val
    # Auto-detect common local Clash Verge ports
    from m0_relay_check import detect_common_clash_port

    return detect_common_clash_port()


def pick_windows_zip_asset(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the best Windows x64 portable .zip asset from GitHub release assets."""
    candidates: list[tuple[int, dict[str, Any]]] = []
    for asset in assets:
        name = str(asset.get("name", ""))
        lower = name.lower()
        if not lower.endswith(".zip"):
            continue
        if any(bad in lower for bad in ("linux", "mac", "darwin", "arm64", "aarch64", "x86.", "win32", "32bit")):
            continue
        score = 0
        if "win" in lower:
            score += 10
        if "64" in lower or "x64" in lower or "amd64" in lower:
            score += 10
        if "chromium" in lower or "chrome" in lower or "ungoogled" in lower:
            score += 5
        if "portable" in lower or "bin" in lower:
            score += 3
        if "installer" in lower or "setup" in lower:
            score -= 5
        if score > 0:
            candidates.append((score, asset))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def find_chrome_exe(extract_dir: Path) -> Path | None:
    direct = extract_dir / "chrome.exe"
    if direct.exists():
        return direct
    matches = sorted(extract_dir.rglob("chrome.exe"), key=lambda p: len(p.parts))
    return matches[0] if matches else None


def main() -> int:
    parser = argparse.ArgumentParser(description="下载并注册 Windows x64 版 fingerprint-chromium 引擎")
    parser.add_argument("--tag", type=str, default=None, help="指定 Release Tag（默认自动选最新稳定版，自动避开已知崩溃版）")
    parser.add_argument("--proxy", type=str, default=None, help="HTTP/SOCKS5 代理地址（默认自动探测本机 Clash）")
    parser.add_argument("--list-only", action="store_true", help="仅列出选定 Release 中的资产文件，不下载")
    parser.add_argument("--list-releases", action="store_true", help="列出最近 10 个 Release 版本并退出")
    parser.add_argument("--force", action="store_true", help="即使本地已存在该版本也重新下载解压")
    args = parser.parse_args()

    proxy = resolve_proxy(args.proxy)
    print(f"[Engine] 查询 adryfish/fingerprint-chromium Release（代理: {proxy or '直连'}）...")

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "PrismDock-EngineDownloader/0.1",
    }

    with httpx.Client(
        proxy=proxy,
        timeout=httpx.Timeout(30.0, read=120.0),
        follow_redirects=True,
        trust_env=False,
        headers=headers,
    ) as client:
        if args.tag:
            resp = client.get(GITHUB_API_TAG.format(tag=args.tag))
            resp.raise_for_status()
            release = resp.json()
        else:
            resp = client.get(GITHUB_API_RELEASES)
            resp.raise_for_status()
            releases = resp.json()
            if args.list_releases:
                print("[Engine] 最近可用 Release 列表：")
                for rel in releases:
                    t = str(rel.get("tag_name", ""))
                    note = f"  [跳过: {KNOWN_BROKEN_TAGS[t]}]" if t in KNOWN_BROKEN_TAGS else ""
                    print(f"  - {t:<20} {rel.get('published_at')}  assets={len(rel.get('assets') or [])}{note}")
                return 0
            release = None
            for rel in releases:
                t = str(rel.get("tag_name", ""))
                if t in KNOWN_BROKEN_TAGS:
                    print(f"[Engine] 自动跳过已知问题版本 {t}: {KNOWN_BROKEN_TAGS[t]}")
                    continue
                if pick_windows_zip_asset(rel.get("assets") or []):
                    release = rel
                    break
            if release is None:
                print("❌ 未在最近 Release 中找到可用的 Windows x64 稳定版本。", file=sys.stderr)
                return 1

        tag = str(release.get("tag_name", "unknown"))
        assets = release.get("assets") or []
        print(f"[Engine] 发现版本: {tag}（发布时间: {release.get('published_at')}）")
        print(f"[Engine] 资产列表（共 {len(assets)} 个）:")
        for a in assets:
            size_mb = (a.get("size") or 0) / (1024 * 1024)
            print(f"  - {a.get('name')} ({size_mb:.1f} MB)")

        chosen = pick_windows_zip_asset(assets)
        if not chosen:
            print("❌ 未在 Release 中自动匹配到 Windows x64 便携 ZIP 包，请手动检查上面列表。", file=sys.stderr)
            return 1

        asset_name = str(chosen["name"])
        asset_url = str(chosen["browser_download_url"])
        asset_size = int(chosen.get("size") or 0)
        print(f"[Engine] 选定资产: {asset_name} ({asset_size / (1024 * 1024):.1f} MB)")

        if args.list_only:
            return 0

        extract_dir = ENGINES_DIR / "fingerprint-chromium" / tag
        existing_exe = find_chrome_exe(extract_dir) if extract_dir.exists() else None
        if existing_exe and not args.force:
            print(f"✅ 本地已存在该版本内核: {existing_exe}")
        else:
            DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
            zip_path = DOWNLOADS_DIR / asset_name

            if not zip_path.exists() or zip_path.stat().st_size != asset_size or args.force:
                print(f"[Engine] 开始下载 → {zip_path}")
                tmp_path = zip_path.with_suffix(".zip.part")
                downloaded = 0
                last_pct = -1
                with client.stream("GET", asset_url) as stream:
                    stream.raise_for_status()
                    total = int(stream.headers.get("Content-Length") or asset_size or 0)
                    with tmp_path.open("wb") as fh:
                        for chunk in stream.iter_bytes(chunk_size=1024 * 256):
                            fh.write(chunk)
                            downloaded += len(chunk)
                            if total > 0:
                                pct = int(downloaded * 100 / total)
                                if pct >= last_pct + 5 or pct == 100:
                                    last_pct = pct
                                    print(
                                        f"  进度: {pct:3d}% ({downloaded / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)",
                                        flush=True,
                                    )
                tmp_path.replace(zip_path)
                print("[Engine] 下载完成，开始解压...")
            else:
                print(f"[Engine] 复用已下载压缩包: {zip_path}")

            extract_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            existing_exe = find_chrome_exe(extract_dir)
            if not existing_exe:
                print(f"❌ 解压完成但未在 {extract_dir} 找到 chrome.exe", file=sys.stderr)
                return 1

        meta = {
            "engine": "fingerprint-chromium",
            "version": tag,
            "asset": asset_name,
            "executable_path": str(existing_exe),
        }
        ENGINES_DIR.mkdir(parents=True, exist_ok=True)
        ENGINE_META_FILE.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"✅ 引擎就绪！可执行文件: {existing_exe}")
        print(f"✅ 本地元数据已记录至: {ENGINE_META_FILE}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
