"""App-scoped SKILL.md skill engine for PrismDock.

Loads built-in skills from `skills/<scope>/*.md` and user custom skills from
`data/skills/<scope>/*.md`, supporting standard YAML frontmatter:

    ---
    name: global-context-handoff
    trigger: /handoff
    targetApp: global
    version: 1.0
    description: 浓缩当前上下文，便于切号接力
    ---
    # Markdown body ...
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.database import PrismDatabase
from core.paths import PrismPaths, atomic_write_text

_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", re.DOTALL)
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


@dataclass
class SkillRecord:
    id: str
    name: str
    trigger: str
    target_app: str
    version: str
    description: str
    body: str
    raw_markdown: str
    source: str  # "builtin" | "user"
    file_path: str
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "trigger": self.trigger,
            "target_app": self.target_app,
            "version": self.version,
            "description": self.description,
            "body": self.body,
            "raw_markdown": self.raw_markdown,
            "source": self.source,
            "file_path": self.file_path,
            "enabled": self.enabled,
        }


def parse_skill_markdown(raw_text: str, fallback_name: str, fallback_scope: str) -> tuple[dict[str, str], str]:
    """Parse lightweight YAML frontmatter + Markdown body without external YAML deps."""
    meta: dict[str, str] = {}
    body = raw_text.strip()
    match = _FRONTMATTER_RE.match(raw_text.lstrip("\ufeff"))
    if match:
        fm_block, body_part = match.group(1), match.group(2)
        body = body_part.strip()
        for line in fm_block.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, val = stripped.split(":", 1)
            val = val.strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            meta[key.strip()] = val

    name = meta.get("name") or fallback_name
    trigger = meta.get("trigger") or f"/{fallback_name}"
    if not trigger.startswith("/"):
        trigger = "/" + trigger
    target_app = (meta.get("targetApp") or meta.get("target_app") or fallback_scope or "global").lower()
    version = meta.get("version") or "1.0"
    description = meta.get("description") or (body.splitlines()[0].lstrip("# ").strip() if body else name)

    return {
        "name": name,
        "trigger": trigger,
        "target_app": target_app,
        "version": version,
        "description": description,
    }, body


class SkillEngine:
    """Manages built-in and user custom SKILL.md packs with per-app scoping."""

    def __init__(self, paths: PrismPaths, db: PrismDatabase) -> None:
        self.paths = paths
        self.db = db
        self.paths.user_skills_dir.mkdir(parents=True, exist_ok=True)

    def _disabled_set(self) -> set[str]:
        val = self.db.get_setting("disabled_skills", [])
        return set(val) if isinstance(val, list) else set()

    def _save_disabled_set(self, disabled: set[str]) -> None:
        self.db.set_setting("disabled_skills", sorted(disabled))

    def _scan_dir(self, base_dir: Path, source: str, disabled: set[str]) -> list[SkillRecord]:
        records: list[SkillRecord] = []
        if not base_dir.exists():
            return records
        for md_file in sorted(base_dir.rglob("*.md")):
            try:
                raw = md_file.read_text(encoding="utf-8")
            except OSError:
                continue
            rel = md_file.relative_to(base_dir)
            inferred_scope = rel.parts[0] if len(rel.parts) > 1 else "global"
            meta, body = parse_skill_markdown(raw, md_file.stem, inferred_scope)
            skill_id = f"{source}:{meta['target_app']}:{md_file.stem}"
            records.append(
                SkillRecord(
                    id=skill_id,
                    name=meta["name"],
                    trigger=meta["trigger"],
                    target_app=meta["target_app"],
                    version=meta["version"],
                    description=meta["description"],
                    body=body,
                    raw_markdown=raw,
                    source=source,
                    file_path=str(md_file),
                    enabled=(skill_id not in disabled),
                )
            )
        return records

    def list_skills(
        self,
        *,
        scope: str | None = None,
        for_apps: list[str] | None = None,
        query: str | None = None,
        enabled_only: bool = False,
    ) -> list[dict[str, Any]]:
        disabled = self._disabled_set()
        all_skills = self._scan_dir(self.paths.builtin_skills_dir, "builtin", disabled)
        all_skills.extend(self._scan_dir(self.paths.user_skills_dir, "user", disabled))

        q = (query or "").strip().lower().lstrip("/")
        allowed_apps = (set(a.lower() for a in for_apps) | {"global"}) if for_apps is not None else None

        out = []
        for sk in all_skills:
            if enabled_only and not sk.enabled:
                continue
            if scope and scope != "ALL" and sk.target_app != scope.lower():
                continue
            if allowed_apps is not None and sk.target_app not in allowed_apps:
                continue
            if q:
                hay = f"{sk.trigger} {sk.name} {sk.description}".lower()
                if q not in hay:
                    continue
            out.append(sk.to_dict())
        return out

    def set_enabled(self, skill_id: str, enabled: bool) -> bool:
        disabled = self._disabled_set()
        if enabled:
            disabled.discard(skill_id)
        else:
            disabled.add(skill_id)
        self._save_disabled_set(disabled)
        return enabled

    def save_user_skill(
        self,
        *,
        trigger: str,
        name: str,
        target_app: str = "global",
        description: str = "",
        body: str = "",
        version: str = "1.0",
    ) -> dict[str, Any]:
        clean_trigger = trigger.strip() or "/custom-skill"
        if not clean_trigger.startswith("/"):
            clean_trigger = "/" + clean_trigger
        slug = _SLUG_RE.sub("-", clean_trigger.lstrip("/")).strip("-").lower() or "custom-skill"
        scope = _SLUG_RE.sub("-", target_app.strip().lower()).strip("-") or "global"
        desc = description.strip() or name.strip() or slug

        md = (
            "---\n"
            f"name: {name.strip() or slug}\n"
            f"trigger: {clean_trigger}\n"
            f"targetApp: {scope}\n"
            f"version: {version}\n"
            f"description: {desc}\n"
            "---\n\n"
            f"{body.strip()}\n"
        )
        dest = self.paths.user_skills_dir / scope / f"{slug}.md"
        atomic_write_text(dest, md)

        matches = [s for s in self.list_skills(scope=scope) if Path(s["file_path"]) == dest]
        return matches[0]

    def delete_user_skill(self, skill_id: str) -> bool:
        if not skill_id.startswith("user:"):
            raise PermissionError("Built-in skills cannot be deleted; disable them instead.")
        for sk in self.list_skills():
            if sk["id"] == skill_id:
                Path(sk["file_path"]).unlink(missing_ok=True)
                disabled = self._disabled_set()
                disabled.discard(skill_id)
                self._save_disabled_set(disabled)
                return True
        return False
