"""Zero-console Windows double-click launcher for PrismDock.

Double-click this file directly in Windows Explorer (or pin a shortcut to it)
to launch PrismDock with zero black terminal window. Automatically delegates
to `.venv\\Scripts\\pythonw.exe` if invoked by the global Python interpreter.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
VENV_PYTHONW = REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
DESKTOP_ENTRY = REPO_ROOT / "desktop" / "app.py"


def main() -> int:
    current_exe = Path(sys.executable).resolve()
    if VENV_PYTHONW.exists() and current_exe != VENV_PYTHONW.resolve():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [str(VENV_PYTHONW), str(DESKTOP_ENTRY), *sys.argv[1:]],
            cwd=str(REPO_ROOT),
            creationflags=flags,
        )
        return 0

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from desktop.app import main as desktop_main

    return desktop_main()


if __name__ == "__main__":
    raise SystemExit(main())
