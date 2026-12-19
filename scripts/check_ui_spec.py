"""UI spec guard (docs/UI_DESIGN_SPEC.md sections 2.1 and 2.2).

Fails when the frontend reintroduces:
  1. font sizes below --fs-xs (12px). Monospace keycaps may use 11px.
  2. emoji inside buttons, tabs and headings. Toasts and logs may still use them.

Usage:
    python scripts/check_ui_spec.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

UI_DIR = Path(__file__).resolve().parent.parent / "ui"

FONT_RE = re.compile(r"font-size:\s*([0-9.]+)px")
KEYCAP_SELECTOR_RE = re.compile(r"kbd")
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u23E9-\u23FA\u26A1\u2699\u2795\u2B06\u2B07]")
# Lines where emoji are allowed by the spec (feedback text, plugin-declared icons, comments)
EMOJI_ALLOWED_RE = re.compile(r"toast\(|drToast\(|appendLog\(|ui_icon|drawer_icon|^\s*(\*|//)")
EMOJI_UI_CONTEXT_RE = re.compile(r"<button|class=\"btn|<span|<strong|<label|<div|label:")


def check_fonts() -> list[str]:
    problems: list[str] = []
    for path in sorted(UI_DIR.glob("*")):
        if path.suffix not in {".css", ".js", ".html"}:
            continue
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".css":
            for rule in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
                selector, body = rule.group(1), rule.group(2)
                floor = 11 if KEYCAP_SELECTOR_RE.search(selector) else 12
                for m in FONT_RE.finditer(body):
                    if float(m.group(1)) < floor:
                        line = text.count("\n", 0, rule.start(2) + m.start()) + 1
                        problems.append(f"{path.name}:{line}: {m.group(0)} (min {floor}px)")
        else:
            for no, line in enumerate(text.splitlines(), 1):
                for m in FONT_RE.finditer(line):
                    if float(m.group(1)) < 12:
                        problems.append(f"{path.name}:{no}: {m.group(0)} (min 12px)")
    return problems


def check_emoji() -> list[str]:
    problems: list[str] = []
    for path in sorted(UI_DIR.glob("*")):
        if path.suffix not in {".js", ".html"}:
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not EMOJI_RE.search(line) or EMOJI_ALLOWED_RE.search(line):
                continue
            if EMOJI_UI_CONTEXT_RE.search(line):
                problems.append(f"{path.name}:{no}: emoji in UI control: {line.strip()[:100]}")
    return problems


def main() -> int:
    problems = check_fonts() + check_emoji()
    if problems:
        print("UI spec check failed:")
        for p in problems:
            print("  " + p)
        return 1
    print("UI spec check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
