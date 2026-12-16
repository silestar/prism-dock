"""Build PrismDock standalone Windows executable and v1.0.0+ dual release packages.

Usage:
    # Build standalone dist/PrismDock/PrismDock.exe + self-test
    .venv\\Scripts\\python.exe scripts/build_exe.py

    # Build full release artifacts into release/:
    #   1. release/PrismDock-<ver>-win64-portable.zip   (green portable archive)
    #   2. release/PrismDock-<ver>-win64-setup.exe      (Inno Setup Windows installer)
    #   3. release/SHA256SUMS.txt                       (verified by built-in online updater)
    .venv\\Scripts\\python.exe scripts/build_exe.py --release
"""

from __future__ import annotations

import argparse
import hashlib
import math
import os
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core import __version__

ASSETS_DIR = REPO_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "prismdock.ico"
SPEC_PATH = REPO_ROOT / "PrismDock.spec"
ISS_PATH = REPO_ROOT / "installer" / "PrismDock.iss"
DIST_DIR = REPO_ROOT / "dist" / "PrismDock"
DIST_EXE = DIST_DIR / "PrismDock.exe"
RELEASE_DIR = REPO_ROOT / "release"

EXCLUDED_PORTABLE_TOP_DIRS = {"data", "engines", "profiles", "logs", "tmp"}


def _encode_png_rgba(width: int, height: int, rgba_bytes: bytes) -> bytes:
    """Encode raw RGBA pixels into a standard PNG byte stream using stdlib zlib."""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    raw_rows = bytearray()
    stride = width * 4
    for y in range(height):
        raw_rows.append(0)
        raw_rows.extend(rgba_bytes[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw_rows), level=9))
        + chunk(b"IEND", b"")
    )


def _render_prism_icon_png(size: int) -> bytes:
    """Render an anti-aliased PrismDock blue-purple gradient badge with white diamond."""
    buf = bytearray(size * size * 4)
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    radius = size * 0.45
    diamond_r = size * 0.27

    for y in range(size):
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist = math.hypot(dx, dy)
            alpha_circle = max(0.0, min(1.0, radius + 0.7 - dist))
            if alpha_circle <= 0.0:
                continue

            t = max(0.0, min(1.0, (x + y) / (2.0 * max(1, size - 1))))
            r = 75.0 + (124.0 - 75.0) * t
            g = 123.0 + (92.0 - 123.0) * t
            b = 255.0

            man = abs(dx) + abs(dy)
            alpha_diamond = max(0.0, min(1.0, diamond_r + 0.65 - man))
            if alpha_diamond > 0.0:
                r = r * (1.0 - alpha_diamond) + 255.0 * alpha_diamond
                g = g * (1.0 - alpha_diamond) + 255.0 * alpha_diamond
                b = b * (1.0 - alpha_diamond) + 255.0 * alpha_diamond

            idx = (y * size + x) * 4
            buf[idx] = int(round(r))
            buf[idx + 1] = int(round(g))
            buf[idx + 2] = int(round(b))
            buf[idx + 3] = int(round(alpha_circle * 255.0))

    return _encode_png_rgba(size, size, bytes(buf))


def generate_prism_ico(target_path: Path = ICON_PATH) -> Path:
    """Create a multi-resolution Windows ICO (16, 32, 48, 256) with embedded PNG frames."""
    sizes = (16, 32, 48, 256)
    frames = [(sz, _render_prism_icon_png(sz)) for sz in sizes]

    header = struct.pack("<HHH", 0, 1, len(frames))
    entries = bytearray()
    data_blob = bytearray()
    offset = 6 + 16 * len(frames)

    for sz, png_data in frames:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_data), offset))
        data_blob.extend(png_data)
        offset += len(png_data)

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(header + bytes(entries) + bytes(data_blob))
    return target_path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def find_iscc() -> Path | None:
    """Locate Inno Setup 6 command-line compiler (ISCC.exe)."""
    in_path = shutil.which("ISCC") or shutil.which("iscc")
    if in_path:
        return Path(in_path)

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def build_portable_zip(version: str, dist_dir: Path = DIST_DIR) -> Path:
    """Create clean green portable ZIP archive at `release/PrismDock-<ver>-win64-portable.zip`."""
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = RELEASE_DIR / f"PrismDock-{version}-win64-portable.zip"
    if zip_path.exists():
        zip_path.unlink()

    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for item in sorted(dist_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(dist_dir)
            top = rel.parts[0].lower() if rel.parts else ""
            if top in EXCLUDED_PORTABLE_TOP_DIRS:
                continue
            low_name = item.name.lower()
            if ".local." in low_name or low_name.endswith((".db", ".db-wal", ".db-shm", ".dpapi")):
                continue
            arcname = (Path("PrismDock") / rel).as_posix()
            zf.write(item, arcname)
            file_count += 1

    mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"[release] Built portable ZIP: {zip_path} ({mb:.2f} MB, {file_count} files)")
    return zip_path


def build_inno_setup(version: str, dist_dir: Path = DIST_DIR) -> Path:
    """Build Windows Setup Wizard EXE via Inno Setup 6 (`installer/PrismDock.iss`)."""
    if not ISS_PATH.is_file():
        raise FileNotFoundError(f"Inno Setup script not found: {ISS_PATH}")
    iscc = find_iscc()
    if iscc is None:
        raise FileNotFoundError(
            "Inno Setup 6 (ISCC.exe) not found. Install via: winget install JRSoftware.InnoSetup"
        )
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(iscc),
        f"/DAppVersion={version}",
        f"/DAppDistDir={dist_dir.resolve()}",
        str(ISS_PATH),
    ]
    print(f"[release] Running Inno Setup: {' '.join(cmd)}")
    res = subprocess.run(cmd, cwd=str(REPO_ROOT), check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ISCC failed with exit code {res.returncode}")

    setup_exe = RELEASE_DIR / f"PrismDock-{version}-win64-setup.exe"
    if not setup_exe.is_file():
        raise FileNotFoundError(f"Expected installer not produced: {setup_exe}")
    mb = setup_exe.stat().st_size / (1024 * 1024)
    print(f"[release] Built Windows Setup EXE: {setup_exe} ({mb:.2f} MB)")
    return setup_exe


def write_checksums(artifacts: list[Path]) -> Path:
    """Write standard `release/SHA256SUMS.txt` verified by `core/updater.py`."""
    lines = [f"{sha256_file(p)}  {p.name}" for p in artifacts if p.is_file()]
    sums_path = RELEASE_DIR / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[release] Wrote checksums: {sums_path}")
    for line in lines:
        print(f"          {line}")
    return sums_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build PrismDock Windows binary & release packages")
    parser.add_argument("--icon-only", action="store_true", help="Only generate assets/prismdock.ico")
    parser.add_argument("--skip-selftest", action="store_true", help="Skip frozen --selftest check")
    parser.add_argument("--skip-pyinstaller", action="store_true", help="Reuse existing dist/PrismDock for packaging")
    parser.add_argument(
        "--release",
        action="store_true",
        help="Also package Portable ZIP + Inno Setup Windows Installer EXE + SHA256SUMS.txt into release/",
    )
    parser.add_argument("--version", type=str, default=__version__, help=f"Release version (default: {__version__})")
    parser.add_argument(
        "--distpath",
        type=str,
        default="",
        help="Optional PyInstaller output root (avoids touching an active dist/PrismDock/data directory)",
    )
    args = parser.parse_args(argv)

    version = str(args.version).strip().lstrip("vV")
    dist_root = Path(args.distpath).resolve() if args.distpath else (
        (REPO_ROOT / "build" / "release_dist").resolve() if (args.release and (DIST_DIR / "data").exists()) else (REPO_ROOT / "dist").resolve()
    )
    target_dist_dir = dist_root / "PrismDock"
    target_dist_exe = target_dist_dir / "PrismDock.exe"

    ico = generate_prism_ico(ICON_PATH)
    print(f"[build] PrismDock v{version} | Icon: {ico} ({ico.stat().st_size:,} bytes)")
    if args.icon_only:
        return 0

    if not args.skip_pyinstaller:
        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(dist_root),
            str(SPEC_PATH),
        ]
        print(f"[build] Running: {' '.join(cmd)}")
        res = subprocess.run(cmd, cwd=str(REPO_ROOT), check=False)
        if res.returncode != 0:
            print(f"[build] PyInstaller failed with exit code {res.returncode}", file=sys.stderr)
            return res.returncode

    if not target_dist_exe.exists():
        print(f"[build] Expected executable not found: {target_dist_exe}", file=sys.stderr)
        return 1

    # Write a concise portable usage note beside PrismDock.exe
    guide = target_dist_exe.parent / "USAGE.txt"
    guide.write_text(
        f"PrismDock v{version} (Windows Standalone)\n"
        "==========================================\n"
        "1. Double-click PrismDock.exe to launch (single-instance protected).\n"
        "2. All local data (SQLite DB, DPAPI encrypted secrets, isolated profiles)\n"
        "   is stored beside PrismDock.exe under ./data/.\n"
        "3. Built-in Online Updater checks GitHub Releases (silestar/prism-dock)\n"
        "   and upgrades automatically without touching ./data/, ./config/, or ./engines/.\n"
        "4. To enable the independent fingerprint-chromium engine alongside embedded\n"
        "   WebView2 mode, place your engines/ folder beside PrismDock.exe.\n"
        "5. To add custom app plugins, place plugin folders under ./plugins/.\n",
        encoding="utf-8",
    )

    total_bytes = sum(f.stat().st_size for f in target_dist_exe.parent.rglob("*") if f.is_file())
    print(f"[build] Built {target_dist_exe} (package total: {total_bytes / (1024 * 1024):.1f} MB)")

    if not args.skip_selftest:
        print("[build] Running frozen self-test (--selftest)...")
        st = subprocess.run(
            [str(target_dist_exe), "--selftest"],
            cwd=str(target_dist_exe.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        if st.returncode != 0 or "PRISMDOCK_SELFTEST_OK" not in (st.stdout or ""):
            print(f"[build] Self-test FAILED (rc={st.returncode}):", file=sys.stderr)
            print(st.stdout, file=sys.stderr)
            print(st.stderr, file=sys.stderr)
            return 1
        print("[build] Frozen PrismDock.exe self-test PASSED (PRISMDOCK_SELFTEST_OK)!")

    if args.release:
        zip_path = build_portable_zip(version, dist_dir=target_dist_dir)
        setup_path = build_inno_setup(version, dist_dir=target_dist_dir)
        write_checksums([zip_path, setup_path])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
