"""Persistent enable/disable state and audit log for installed skills."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ultron.core.paths import get_config_dir

_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?!-))*[a-z0-9]$|^[a-z0-9]$")


class SkillStateStore:
    """Store local activation choices without executing plugin code."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root or get_config_dir() / "skills")
        self._path = self.root / ".plugin-state.json"
        self._audit_path = self.root / "plugin-audit.jsonl"

    def is_enabled(self, name: str) -> bool:
        return name not in self._read_disabled()

    def disabled_names(self) -> set[str]:
        return self._read_disabled()

    def set_enabled(self, name: str, enabled: bool) -> None:
        if not _NAME.fullmatch(name):
            raise ValueError("Invalid skill name")
        disabled = self._read_disabled()
        if enabled:
            disabled.discard(name)
        else:
            disabled.add(name)
        self.root.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".plugin-state-", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"disabled": sorted(disabled)}, handle, indent=2)
                handle.write("\n")
            os.replace(temporary, self._path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self._audit_path.open("a", encoding="utf-8") as handle:
            json.dump(
                {
                    "action": "enable" if enabled else "disable",
                    "name": name,
                    "at": datetime.now(timezone.utc).isoformat(),
                },
                handle,
                sort_keys=True,
            )
            handle.write("\n")

    def _read_disabled(self) -> set[str]:
        try:
            data: dict[str, Any] = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return set()
        names = data.get("disabled", [])
        if not isinstance(names, list):
            return set()
        return {name for name in names if isinstance(name, str) and _NAME.fullmatch(name)}


__all__ = ["SkillStateStore"]
