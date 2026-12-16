"""Canonical path layout and atomic file I/O helpers for PrismDock."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PrismPaths:
    """Resolved workspace and local runtime data paths.

    Everything under `data_dir`, `engines_dir`, and `legacy_profiles_dir` is
    gitignored by default so credentials, profiles, and binaries never enter Git.
    """

    repo_root: Path
    app_root: Path
    data_dir: Path
    db_path: Path
    secrets_path: Path
    profiles_dir: Path
    workspace_dir: Path
    downloads_dir: Path
    bridge_dir: Path
    user_skills_dir: Path
    builtin_skills_dir: Path
    plugins_dir: Path
    user_plugins_dir: Path
    data_plugins_dir: Path
    engines_dir: Path
    engine_meta_path: Path
    config_dir: Path
    relay_local_config: Path
    relay_example_config: Path
    legacy_profiles_dir: Path

    @classmethod
    def from_root(
        cls,
        repo_root: Path | None = None,
        data_dir: Path | None = None,
        app_root: Path | None = None,
    ) -> "PrismPaths":
        bundle = (repo_root or Path(__file__).resolve().parent.parent).resolve()
        writable = (app_root or bundle).resolve()
        data = (data_dir or (writable / "data")).resolve()
        workspace = data / "workspace"
        return cls(
            repo_root=bundle,
            app_root=writable,
            data_dir=data,
            db_path=data / "prismdock.db",
            secrets_path=data / "secrets.dpapi",
            profiles_dir=data / "profiles",
            workspace_dir=workspace,
            downloads_dir=workspace / "downloads",
            bridge_dir=workspace / "bridge",
            user_skills_dir=data / "skills",
            builtin_skills_dir=bundle / "skills",
            plugins_dir=bundle / "plugins",
            user_plugins_dir=writable / "plugins",
            data_plugins_dir=data / "plugins",
            engines_dir=writable / "engines",
            engine_meta_path=writable / "engines" / "engine.local.json",
            config_dir=writable / "config",
            relay_local_config=writable / "config" / "relay.local.json",
            relay_example_config=bundle / "config" / "relay.example.json",
            legacy_profiles_dir=writable / "profiles",
        )

    def ensure_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.profiles_dir,
            self.workspace_dir,
            self.downloads_dir,
            self.bridge_dir,
            self.user_skills_dir,
            self.data_plugins_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Atomically write bytes via a same-directory temporary file + os.replace()."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: Path, data: Any) -> None:
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, rendered)
