"""SkillImporter — install ResolvedSkill instances into ~/.openjarvis/skills/.

Steps performed by ``import_skill``:

1. Parse the source SKILL.md through SkillParser (strict + tolerant).
2. Reject symlinks in directories that would be copied into the install.
3. Translate tool references in the markdown body via ToolTranslator.
4. Decide on scripts (default-skip; opt-in via with_scripts=True).
5. Write to disk at <target_root>/<source>/<name>/:
   - translated SKILL.md
   - references/, assets/, templates/ (always copied)
   - scripts/ (only if approved)
   - .source metadata file
6. Return ImportResult with status, warnings, translated/missing tools.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import yaml

from ultron.core.paths import get_config_dir
from ultron.skills.parser import SkillParser
from ultron.skills.security import (
    TrustTier,
    classify_trust_tier,
    has_dangerous_capabilities,
)
from ultron.skills.sources.base import ResolvedSkill
from ultron.skills.tool_translator import ToolTranslator

# Subdirectories of a skill that are always copied (never gated by --with-scripts)
COPIED_SUBDIRS = ("references", "assets", "templates")


@dataclass(slots=True)
class ImportResult:
    """Result of importing a single skill."""

    success: bool = True
    skipped: bool = False
    target_path: Path | None = None
    translated_tools: List[str] = field(default_factory=list)
    untranslated_tools: List[str] = field(default_factory=list)
    scripts_imported: bool = False
    warnings: List[str] = field(default_factory=list)
    trust_tier: TrustTier = TrustTier.UNREVIEWED
    dangerous_capabilities: List[str] = field(default_factory=list)
    requires_confirmation: bool = False
    version: str = ""
    license: str = ""
    dependencies: List[str] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    source_digest: str = ""


class SkillImporter:
    """Install resolved skills into the user skills directory."""

    def __init__(
        self,
        parser: SkillParser,
        tool_translator: ToolTranslator,
        target_root: Path | None = None,
    ) -> None:
        self._parser = parser
        self._translator = tool_translator
        if target_root is None:
            target_root = get_config_dir() / "skills"
        self._target_root = Path(target_root)

    def review_skill(self, resolved: ResolvedSkill) -> ImportResult:
        """Validate a candidate and return its metadata without installing it."""
        result = ImportResult()
        if resolved.source not in {"hermes", "openclaw", "github"}:
            result.success = False
            result.warnings.append("Refusing to review: unapproved source type.")
            return result
        if not resolved.name or any(
            ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in resolved.name
        ):
            result.success = False
            result.warnings.append("Refusing to review: invalid skill identifier.")
            return result
        source_md = resolved.path / "SKILL.md"
        if not source_md.exists():
            source_md = resolved.path / "skill.md"
        try:
            if not source_md.is_file() or source_md.is_symlink():
                raise ValueError("missing or symlinked SKILL.md")
            frontmatter, body = self._read_skill_md(source_md)
            manifest = self._parser.parse_frontmatter(
                frontmatter, markdown_content=body
            )
            if manifest.name != resolved.name:
                raise ValueError("manifest name does not match source name")
        except Exception as exc:
            result.success = False
            result.warnings.append(f"Candidate rejected: {exc}")
            return result
        result.target_path = self._target_root / resolved.source / resolved.name
        result.version = manifest.version
        result.license = str(frontmatter.get("license", "")).strip()
        result.dependencies = list(manifest.depends)
        result.required_capabilities = list(manifest.required_capabilities)
        result.dangerous_capabilities = has_dangerous_capabilities(manifest)
        result.trust_tier = classify_trust_tier(
            has_signature=bool(manifest.signature)
        )
        result.requires_confirmation = bool(result.dangerous_capabilities)
        result.source_digest = self._digest_tree(resolved.path)
        if not result.license:
            result.warnings.append("No license is declared in the skill metadata.")
        if (resolved.path / "scripts").exists():
            result.warnings.append(
                "The source contains scripts; they will be skipped unless "
                "--with-scripts is passed."
            )
        return result

    def import_skill(
        self,
        resolved: ResolvedSkill,
        *,
        with_scripts: bool = False,
        force: bool = False,
        confirm_dangerous: bool = False,
    ) -> ImportResult:
        """Install *resolved* into ``<target_root>/<source>/<name>/``.

        Returns an :class:`ImportResult` with status, paths, translated
        tools, untranslated tools, and warnings.
        """
        result = ImportResult()
        target_dir = self._target_root / resolved.source / resolved.name
        result.target_path = target_dir

        # Source and name become path components below. Resolvers normally
        # supply these, but treat their values as untrusted at the boundary.
        if resolved.source not in {"hermes", "openclaw", "github"}:
            result.success = False
            result.warnings.append("Refusing to install: invalid source identifier.")
            return result
        if not resolved.name or any(
            ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in resolved.name
        ):
            result.success = False
            result.warnings.append("Refusing to install: invalid skill identifier.")
            return result

        # Skip if already installed and force is False
        if target_dir.exists() and not force:
            result.skipped = True
            result.warnings.append(
                f"Skill already installed at {target_dir} (use force=True to overwrite)"
            )
            return result

        # 1. Parse source SKILL.md
        source_md = resolved.path / "SKILL.md"
        if not source_md.exists():
            source_md = resolved.path / "skill.md"
            if not source_md.exists():
                result.success = False
                result.warnings.append(f"No SKILL.md found in {resolved.path}")
                return result

        try:
            if source_md.is_symlink():
                raise ValueError("SKILL.md must not be a symlink")
            frontmatter, body = self._read_skill_md(source_md)
            manifest = self._parser.parse_frontmatter(
                frontmatter, markdown_content=body
            )
        except Exception as exc:
            result.success = False
            result.warnings.append(f"Parse error: {exc}")
            return result

        if manifest.name != resolved.name:
            result.success = False
            result.warnings.append(
                "Refusing to install: the skill name in its metadata does not "
                "match the resolved source name."
            )
            return result

        # 1a. Classify trust and check for dangerous capabilities *before*
        # writing anything to disk. Everything the importer handles comes from
        # an external source (github/hermes/openclaw), so the BUNDLED and
        # WORKSPACE tiers never apply here, and no resolver verifies index
        # membership yet — a signature alone still classifies as UNREVIEWED.
        # Community skills get no special treatment just because they came
        # from a named source.
        result.trust_tier = classify_trust_tier(
            has_signature=bool(manifest.signature),
        )
        result.dangerous_capabilities = has_dangerous_capabilities(manifest)
        result.version = manifest.version
        result.license = str(frontmatter.get("license", "")).strip()
        result.dependencies = list(manifest.depends)
        result.required_capabilities = list(manifest.required_capabilities)
        result.source_digest = self._digest_tree(resolved.path)

        if result.dangerous_capabilities and result.trust_tier == TrustTier.UNREVIEWED:
            result.requires_confirmation = True
            if not confirm_dangerous:
                result.success = False
                result.warnings.append(
                    "Refusing to install: this unreviewed skill requests "
                    f"dangerous capabilities {result.dangerous_capabilities}. "
                    "Re-run with confirm_dangerous=True (or `--yes-dangerous` "
                    "on the CLI) only if you trust the source and have "
                    "reviewed what it does."
                )
                return result
            result.warnings.append(
                "Installed with dangerous capabilities "
                f"{result.dangerous_capabilities} — confirmed by caller. "
                "This skill can run shell commands, open network listeners, "
                "and/or write to the filesystem."
            )

        # 2. Validate copied resources and translate tool references
        copied_subdirs = list(COPIED_SUBDIRS)
        if with_scripts:
            copied_subdirs.append("scripts")
        symlinks = [
            link
            for subdir in copied_subdirs
            for link in self._find_symlinks(resolved.path / subdir)
        ]
        if symlinks:
            names = ", ".join(
                str(link.relative_to(resolved.path)) for link in symlinks[:3]
            )
            if len(symlinks) > 3:
                names += f", and {len(symlinks) - 3} more"
            result.success = False
            result.warnings.append(
                "Refusing to install: skill contains symlinked entries in "
                f"copied directories ({names}). Imported skills must not "
                "read files outside their source package."
            )
            return result

        translated_body, untranslated = self._translator.translate_markdown(body)
        result.untranslated_tools = untranslated
        # Compute the list of translations actually applied
        applied: List[str] = []
        for ext, internal in self._translator._table.items():
            if ext in body and ext not in translated_body:
                applied.append(f"{ext}->{internal}")
        result.translated_tools = applied

        # Stage the whole package beside its destination so installation is
        # atomic on the same volume. A failed forced update must not destroy
        # the working copy that was already installed.
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(
            tempfile.mkdtemp(prefix=f".{resolved.name}-", dir=target_dir.parent)
        )
        backup_dir: Path | None = None
        try:
            new_md = self._render_skill_md(frontmatter, translated_body)
            (stage_dir / "SKILL.md").write_text(new_md, encoding="utf-8")
            for subdir in COPIED_SUBDIRS:
                src_sub = resolved.path / subdir
                if src_sub.exists():
                    shutil.copytree(src_sub, stage_dir / subdir)
            scripts_src = resolved.path / "scripts"
            if scripts_src.exists() and with_scripts:
                shutil.copytree(scripts_src, stage_dir / "scripts")
                result.scripts_imported = True
            elif scripts_src.exists():
                result.warnings.append(
                    "Skipped scripts/ directory (use with_scripts=True to import)"
                )
            self._write_source_metadata(stage_dir, resolved, result)

            if target_dir.exists():
                backup_root = self._target_root / ".rollback" / resolved.source / resolved.name
                backup_root.mkdir(parents=True, exist_ok=True)
                backup_dir = backup_root / datetime.now(timezone.utc).strftime(
                    "%Y%m%dT%H%M%S%fZ"
                )
                os.replace(target_dir, backup_dir)
            try:
                os.replace(stage_dir, target_dir)
            except Exception:
                if backup_dir is not None and backup_dir.exists():
                    os.replace(backup_dir, target_dir)
                raise
        except Exception as exc:
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            result.success = False
            result.warnings.append(f"Install failed; previous version was preserved: {exc}")
            return result

        self._audit("install", resolved, result)

        return result

    def rollback_skill(self, source: str, name: str) -> bool:
        """Restore the most recent pre-update copy of an installed skill."""
        if source not in {"hermes", "openclaw", "github"}:
            return False
        if not name or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in name):
            return False
        target = self._target_root / source / name
        backup_root = self._target_root / ".rollback" / source / name
        if not target.is_dir() or not backup_root.is_dir():
            return False
        backups = sorted((p for p in backup_root.iterdir() if p.is_dir()), reverse=True)
        if not backups:
            return False
        backup = backups[0]
        displaced = backup_root / (
            f"rollback-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}"
        )
        os.replace(target, displaced)
        try:
            os.replace(backup, target)
        except Exception:
            os.replace(displaced, target)
            raise
        shutil.rmtree(displaced, ignore_errors=True)
        self._append_audit(
            {
                "action": "rollback",
                "source": source,
                "name": name,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return True

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _find_symlinks(root: Path) -> list[Path]:
        """Return symlinks below *root* without following them."""
        if not root.exists() and not root.is_symlink():
            return []
        if root.is_symlink():
            return [root]
        return [path for path in root.rglob("*") if path.is_symlink()]

    @staticmethod
    def _digest_tree(root: Path) -> str:
        digest = hashlib.sha256()
        for path in sorted(
            p for p in root.rglob("*") if p.is_file() and not p.is_symlink()
        ):
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    def _audit(self, action: str, resolved: ResolvedSkill, result: ImportResult) -> None:
        self._append_audit(
            {
                "action": action,
                "source": resolved.source,
                "name": resolved.name,
                "commit": resolved.commit,
                "version": result.version,
                "license": result.license,
                "dependencies": result.dependencies,
                "required_capabilities": result.required_capabilities,
                "dangerous_capabilities": result.dangerous_capabilities,
                "scripts_imported": result.scripts_imported,
                "sha256": result.source_digest,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )

    def _append_audit(self, record: dict) -> None:
        audit_path = self._target_root / "plugin-audit.jsonl"
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as audit:
            audit.write(json.dumps(record, sort_keys=True) + "\n")

    def _read_skill_md(self, path: Path) -> tuple[dict, str]:
        """Parse a SKILL.md file into (frontmatter dict, markdown body)."""
        raw = path.read_text(encoding="utf-8")
        if not raw.startswith("---"):
            return {}, raw
        rest = raw[3:].lstrip("\n")
        end = rest.find("\n---")
        if end == -1:
            return {}, raw
        fm_text = rest[:end]
        body = rest[end + 4 :].lstrip("\n")
        try:
            fm = yaml.safe_load(fm_text)
            if not isinstance(fm, dict):
                fm = {}
        except yaml.YAMLError:
            fm = {}
        return fm, body

    def _render_skill_md(self, frontmatter: dict, body: str) -> str:
        """Re-serialize a SKILL.md file from frontmatter dict + body."""
        fm_text = yaml.safe_dump(frontmatter, sort_keys=False, default_flow_style=False)
        return f"---\n{fm_text}---\n\n{body}"

    def _write_source_metadata(
        self,
        target_dir: Path,
        resolved: ResolvedSkill,
        result: ImportResult,
    ) -> None:
        """Write the .source TOML provenance file."""
        installed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        scripts_lower = "true" if result.scripts_imported else "false"
        content = (
            f"source = {json.dumps(f'{resolved.source}:{resolved.name}')}\n"
            f"commit = {json.dumps(resolved.commit)}\n"
            f"category = {json.dumps(resolved.category)}\n"
            f'installed_at = "{installed_at}"\n'
            f"translated_tools = {json.dumps(result.translated_tools)}\n"
            f"missing_tools = {json.dumps(result.untranslated_tools)}\n"
            f"scripts_imported = {scripts_lower}\n"
            f'trust_tier = "{result.trust_tier.value}"\n'
            f"dangerous_capabilities = {json.dumps(result.dangerous_capabilities)}\n"
            f"version = {json.dumps(result.version)}\n"
            f"license = {json.dumps(result.license)}\n"
            f"dependencies = {json.dumps(result.dependencies)}\n"
            f"required_capabilities = {json.dumps(result.required_capabilities)}\n"
            f"source_sha256 = {json.dumps(result.source_digest)}\n"
        )
        (target_dir / ".source").write_text(content, encoding="utf-8")


__all__ = ["ImportResult", "SkillImporter"]
