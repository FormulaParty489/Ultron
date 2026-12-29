"""Self-dev: local, reviewed changes to Ultron on explicit user approval.

You ask for a feature; a planner model reads the code and writes a short plan;
Ultron reads it to you and waits. Only your own "go" starts the coding. A coder
model then works in a private Git snapshot (never the running copy), following
AGENTS.md. Ultron runs its own checks (protected files, ruff, the
tests it touched), commits on that branch and tells you what happened. Phase 0
never pushes or merges.

Ollama runs locally on loopback. The model returns structured text edits; trusted
host code validates them and applies them inside a private Git snapshot.
Applying copies only reviewed files after conflict checks and creates a local
backup. One job at a time.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ultron.core.paths import get_config_dir
from ultron.core.utils import open_path

REPO = Path(__file__).resolve().parents[3]
HOME = get_config_dir() / "self-dev"
LOCAL_MODEL = os.environ.get("ULTRON_SELF_DEV_MODEL", "ultron-selfdev:4b")
LOCAL_OLLAMA = os.environ.get("ULTRON_DEV_OLLAMA", "http://127.0.0.1:11434")
OMNIROUTE = os.environ.get("ULTRON_DEV_GATEWAY", "http://127.0.0.1:20128")
PYTHON = os.environ.get("ULTRON_DEV_PYTHON") or str(
    REPO / ".venv" / "Scripts" / "python.exe"
)
EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                },
                "required": ["path", "old", "new"],
                "additionalProperties": False,
            },
        },
        "reason": {"type": "string"},
    },
    "required": ["edits", "reason"],
    "additionalProperties": False,
}
# The agent may never change its own rules, the checks, CI, licences or lockfiles.
PROTECTED = re.compile(
    r"^(AGENTS\.md|scripts/.*|\.github/.*|\.git/.*|\.venv/.*"
    r"|configs/.*|data/.*|frontend/(node_modules|dist)/.*"
    r"|src/ultron/security/.*|src/ultron/server/(self_dev|ultron_safety"
    r"|assistant_tools|ultron_brain|pc_control|browser_control"
    r"|desktop_control|approval_routes|auth_middleware|app_tracker)\.py"
    r"|src/ultron/core/(config|paths|credentials|_network)\.py"
    r"|src/ultron/(__main__|launcher|ultron_desktop)\.py"
    r"|(?:deploy|installer)/.*|LICENSE|NOTICE|uv\.lock|pyproject\.toml"
    r"|frontend/(package\.json|tsconfig[^/]*|vite\.config\.[^/]*)"
    r"|.*(package-lock\.json|pnpm-lock\.yaml|yarn\.lock)"
    r"|.*(?:^|/)(\.env(?:\..*)?|cloud-keys\.env|secrets?\.json|credentials?\.json)$)",
    re.I,
)
# Only the user's own words can approve: a model or a web page can't say "go" for them.
_GO = re.compile(
    r"\b(go|go ahead|yes|approve[d]?|proceed|do it|start coding|"
    r"adelante|hazlo|empieza|apruebo)\b",
    re.I,
)
_REMOTE_CONSENT = re.compile(
    r"^autorizo enviar codigo del proyecto a omniroute para esta sesion\.?$"
)
_TEST_CONSENT = "autorizo ejecutar las pruebas de este cambio"
_remote_authorized = False

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "self_dev",
            "description": (
                "Change Ultron's own code using local Ollama in an isolated "
                "copy. action=start with the "
                "feature the user wants in Ultron itself: plans it, reads it out. "
                "action=go only when the user just approved that plan. action=status "
                "for progress of coding or self test, action=stop to cancel, "
                "action=test "
                "to run my regression checks on myself, action=report opens the last "
                "self-test report, action=list says what the self test checks, "
                "action=syscheck scores the PC and Ultron's health. "
                "action=apply copies a finished, reviewed change after confirmation "
                "and saves a backup; action=rollback restores it after confirmation. "
                "action=diff opens the proposed diff; action=validate runs proposed "
                "code only after the user's explicit test authorization."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "start",
                            "go",
                            "status",
                            "stop",
                            "test",
                            "report",
                            "list",
                            "syscheck",
                            "apply",
                            "rollback",
                            "diff",
                            "validate",
                            "note",
                        ],
                    },
                    "request": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
]
NAMES = {"self_dev"}
SKILLS = Path.home() / ".claude" / "skills"  # optional local review guidance


def _rules(*skills: str) -> str:
    """AGENTS.md plus the named skills, when this machine has them."""
    agent_rules = Path(_job.get("repo", REPO)) / "AGENTS.md"
    parts = (
        [agent_rules.read_text(encoding="utf-8")]
        if agent_rules.is_file()
        else [
            "No AGENTS.md exists in this checkout. Follow the user's request and "
            "keep edits in the isolated self-dev worktree. Do not alter credentials, "
            "startup/recovery, dependency locks, installer or self-dev guard files. "
            "Do not install software or publish/push changes. Review the diff and "
            "run the relevant existing tests before reporting completion."
        ]
    )
    for name in skills:
        f = SKILLS / name / "SKILL.md"
        if f.exists():
            parts.append(f.read_text(encoding="utf-8"))
    return "\n\n".join(parts)


_job: dict[str, Any] = {}
_lock = threading.Lock()
_worker: threading.Thread | None = None
_SAVED = HOME / "job.json"  # a job waiting on the user survives "restart yourself"


def _safe_relative(name: str) -> Path | None:
    """Reject absolute, traversal, drive/ADS, and empty Git paths."""
    rel = Path(name)
    if (
        not name
        or rel.is_absolute()
        or rel.drive
        or ":" in name
        or ".." in rel.parts
        or any(part in ("", ".") for part in rel.parts)
    ):
        return None
    return rel


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve(strict=False).is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _file_hashes(root: Path) -> dict[str, str]:
    """Record all files in a directory and reject links before copying it."""
    if not root.exists():
        return {}
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        raise RuntimeError(f"La carpeta de archivos no es segura: {root}")
    hashes: dict[str, str] = {}
    for path in root.rglob("*"):
        if path.is_symlink() or path.is_junction() or not _inside(path, root):
            raise RuntimeError(f"La carpeta contiene un enlace inseguro: {path}")
        if path.is_file():
            hashes[path.relative_to(root).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return hashes


def _frontend_build_root(job_id: str) -> Path:
    digest = hashlib.sha256(str(HOME / job_id).encode()).hexdigest()[:12]
    local = Path(os.environ.get("LOCALAPPDATA", str(HOME.parent)))
    return local / "OpenUltronBuilds" / digest


def _preflight() -> str | None:
    from urllib.parse import urlparse

    if not Path(PYTHON).is_file():
        return "Falta el Python de validación; configura ULTRON_DEV_PYTHON."
    check = subprocess.run(
        [PYTHON, "-c", "import pytest, ruff"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if check.returncode:
        return "El Python de validación necesita pytest y ruff instalados."
    host = urlparse(LOCAL_OLLAMA).hostname
    if host not in ("127.0.0.1", "localhost", "::1"):
        return "La autoedición solo acepta Ollama en esta PC; no usaré un host remoto."
    try:
        import httpx

        with httpx.Client(timeout=10, trust_env=False) as client:
            response = client.post(
                f"{LOCAL_OLLAMA.rstrip('/')}/api/show", json={"model": LOCAL_MODEL}
            )
            response.raise_for_status()
            model = response.json()
    except Exception:
        return "No puedo consultar Ollama local."
    context = re.search(r"(?m)^\s*num_ctx\s+(\d+)\s*$", model.get("parameters", ""))
    if not context or int(context[1]) < 65_536:
        return (
            f"El modelo {LOCAL_MODEL} necesita num_ctx >= 65536 "
            "para edición de código; "
            "no iniciaré un trabajo con contexto insuficiente."
        )
    return None


def _save() -> None:
    keep = {
        k: str(v) if isinstance(v, Path) else v for k, v in _job.items() if k != "proc"
    }
    HOME.mkdir(parents=True, exist_ok=True)
    _SAVED.write_text(json.dumps(keep), encoding="utf-8")


def _load() -> None:
    try:
        saved = json.loads(_SAVED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if saved.get("state") in (
        "awaiting_go",
        "awaiting_validation",
        "validating",
        "done",
        "failed",
        "applied",
    ):
        if saved["state"] == "validating":
            saved["state"] = "awaiting_validation"
        repo = Path(saved.get("repo", saved["dir"]))
        if not _inside(repo, HOME / "jobs"):
            return
        if saved.get("state") == "applied":
            backup = Path(saved.get("backup", ""))
            hashes = saved.get("applied_hashes", {})
            if not _inside(backup, HOME / "applied-backups") or not isinstance(
                hashes, dict
            ):
                return
            if any(
                _safe_relative(name) is None
                or not re.fullmatch(r"[0-9a-f]{64}", value or "")
                for name, value in hashes.items()
            ):
                return
        _job.update(
            saved,
            dir=Path(saved["dir"]),
            repo=repo,
            gitdir=Path(saved["gitdir"]) if saved.get("gitdir") else None,
        )


def _say(text: str) -> None:
    from ultron.server import assistant_tools

    _save()  # every milestone is spoken, so every milestone is saved
    assistant_tools.push_event("selfdev", text)


def _cancelled() -> bool:
    return bool(_job.get("cancelled"))


def _git(*args: str, cwd: Path | None = None) -> str:
    repo = cwd or Path(_job.get("repo", REPO))
    env = os.environ.copy()
    gitdir = _job.get("gitdir")
    if gitdir and repo == Path(_job.get("repo", REPO)):
        env["GIT_DIR"] = str(gitdir)
        env["GIT_WORK_TREE"] = str(repo)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
    argv = ["git", "-c", f"core.hooksPath={HOME / 'empty-hooks'}", *args]
    out = subprocess.run(
        argv, cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8"
    )
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[:300])
    return out.stdout


def _kill(proc: subprocess.Popen) -> None:
    """End the agent and everything it started (a test run it left behind, say)."""
    if proc.poll() is None:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True
        )


def _project_context(request: str, *, max_chars: int = 30_000) -> str:
    """Select local source files for Ollama without leaving the job copy."""
    root = Path(_job["dir"])
    paths = _git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    terms = {
        term
        for term in re.findall(r"[a-z0-9_áéíóúñ]{3,}", request.casefold())
        if term
        not in {
            "the",
            "and",
            "for",
            "with",
            "you",
            "your",
            "que",
            "para",
            "con",
            "una",
            "uno",
            "como",
            "this",
            "that",
        }
    }
    aliases = {
        "interfaz": ("frontend", "hud_window", "ultron_desktop"),
        "pantalla": ("frontend", "hud_window", "vision"),
        "voz": ("speech", "voice", "audio", "stt", "tts"),
        "micrófono": ("speech", "voice", "audio", "stt"),
        "mic": ("speech", "voice", "audio", "stt"),
        "memoria": ("memory", "assistant_tools"),
        "plugin": ("plugins", "skills", "manager", "importer"),
        "skill": ("skills", "manager", "importer"),
        "autoedición": ("self_dev", "test_self_dev"),
    }
    expanded = set(terms)
    for term in terms:
        expanded.update(aliases.get(term, ()))
    ranked: list[tuple[int, str, str]] = []
    for name in paths:
        rel = _safe_relative(name)
        if (
            rel is None
            or PROTECTED.match(rel.as_posix())
            and rel.name in (".env", "cloud-keys.env")
        ):
            continue
        path = root / rel
        if path.is_symlink() or not _inside(path, root) or not path.is_file():
            continue
        if path.suffix.casefold() not in {
            ".py",
            ".tsx",
            ".ts",
            ".js",
            ".jsx",
            ".css",
            ".html",
            ".md",
            ".toml",
        }:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if len(content) > 120_000:
            content = content[:120_000]
        lower_name, lower_content = name.casefold(), content.casefold()
        # A filename or symbol explicitly named by the user is stronger evidence
        # than frequent generic words such as "path" or "test" in source text.
        score = 100 * sum(term in lower_name for term in expanded)
        score += sum(min(lower_content.count(term), 3) for term in terms)
        if name == "AGENTS.md":
            score += 50
        if name == "pyproject.toml":
            score += 4
        if score:
            ranked.append((score, name, content))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    selected = ranked[:5]
    manifest = "\n".join(paths[:800])[:6_000]
    bundle = ["Project files available:", manifest, "\nRelevant source files:"]
    used = sum(len(part) for part in bundle)
    for _, name, content in selected:
        if len(content) > 11_000:
            lower = content.casefold()
            ordered = sorted(terms, key=lambda term: ("_" not in term, -len(term)))
            anchor = 0
            for term in ordered:
                declaration = re.search(
                    rf"(?m)^\s*(?:async\s+)?(?:def|class|function)\s+"
                    rf"{re.escape(term)}\b",
                    lower,
                )
                if declaration:
                    anchor = declaration.start()
                    break
            else:
                for term in ordered:
                    position = lower.find(term)
                    if position >= 0:
                        anchor = position
                        break
            start = max(0, anchor - 2_000)
            end = min(len(content), start + 11_000)
            start = content.find("\n", start) + 1 if start else 0
            content = f"[excerpt from character {start}]\n{content[start:end]}"
        part = f"\n--- {name} ---\n{content}"
        if used + len(part) > max_chars:
            continue
        bundle.append(part)
        used += len(part)
    return "\n".join(bundle)


def _local_llm(
    prompt: str,
    *,
    timeout: int,
    rules: str,
    max_tokens: int = 4096,
    format_schema: dict[str, Any] | None = None,
) -> str:
    """Call Ollama directly on loopback; the model returns text, never runs tools."""
    import httpx

    if urlparse(LOCAL_OLLAMA).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError("La autoedición rechaza endpoints Ollama fuera de esta PC.")
    context = _project_context(str(_job.get("request", "")))
    system = (
        f"{rules}\n\nYou are a local coding assistant. Use only the supplied project "
        "context. Do not invent files or APIs. Reply in Spanish except for code and "
        "required protocol markers. Never ask to send project data to a cloud service."
    )
    body = {
        "model": LOCAL_MODEL,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"{prompt}\n\n{context}"},
        ],
        "options": {"num_ctx": 65_536, "num_predict": max_tokens, "temperature": 0.1},
    }
    if format_schema is not None:
        body["format"] = format_schema
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.post(f"{LOCAL_OLLAMA.rstrip('/')}/api/chat", json=body)
            response.raise_for_status()
            result = response.json()
    except Exception as exc:
        raise RuntimeError(f"Ollama local no pudo completar la tarea: {exc}") from exc
    content = result.get("message", {}).get("content", "").strip()
    if not content:
        raise RuntimeError("Ollama local devolvió una respuesta vacía.")
    return content


def _extract_diff(reply: str) -> str:
    """Extract one unified git diff from a local model response."""
    no_patch = re.match(r"(?is)^\s*NO_PATCH\b[:\s-]*(.{0,240})", reply)
    if no_patch:
        reason = no_patch.group(1).strip()
        detail = f": {reason}" if reason else "."
        raise RuntimeError(f"El modelo local no propuso cambios{detail}")

    def add_git_header(match: re.Match[str]) -> str:
        old_name, new_name = match.groups()
        old_name = old_name.removeprefix("a/")
        new_name = new_name.removeprefix("b/")
        old_path = "/dev/null" if old_name == "/dev/null" else f"a/{old_name}"
        new_path = "/dev/null" if new_name == "/dev/null" else f"b/{new_name}"
        file_name = new_name if old_name == "/dev/null" else old_name
        return f"diff --git a/{file_name} b/{file_name}\n--- {old_path}\n+++ {new_path}"

    if not re.search(r"(?m)^diff --git a/", reply):
        reply = re.sub(
            r"(?m)^--- (?:a/)?(.+)\r?\n\+\+\+ (?:b/)?(.+)$",
            add_git_header,
            reply,
        )
    match = re.search(r"(?m)^diff --git a/", reply)
    if not match:
        raise RuntimeError("El modelo local no devolvió un diff unificado válido.")
    diff = "\n".join(
        line
        for line in reply[match.start() :].splitlines()
        if not line.lstrip().startswith("```")
    ).strip()
    return diff + "\n"


def _apply_local_diff(reply: str, wt: Path) -> list[str]:
    """Validate and apply a model diff to the isolated snapshot only."""
    diff = _extract_diff(reply)
    if re.search(r"(?m)^deleted file mode |^\+\+\+ /dev/null$", diff):
        raise RuntimeError("La autoedición no acepta eliminar archivos en esta fase.")
    names: list[str] = []
    for old, new in re.findall(r"(?m)^diff --git a/(.+?) b/(.+?)$", diff):
        for raw in (old, new):
            if raw == "/dev/null":
                continue
            rel = _safe_relative(raw)
            if rel is None or PROTECTED.match(rel.as_posix()):
                raise RuntimeError(
                    f"El diff incluye una ruta protegida o insegura: {raw}"
                )
            path = wt / rel
            if not _inside(path, wt) or path.is_symlink():
                raise RuntimeError(f"El diff intenta salir de la copia aislada: {raw}")
            if rel.as_posix() not in names:
                names.append(rel.as_posix())
    if not names:
        raise RuntimeError("El diff no contiene archivos modificables.")
    env = os.environ.copy()
    if _job.get("gitdir"):
        env["GIT_DIR"] = str(_job["gitdir"])
        env["GIT_WORK_TREE"] = str(wt)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
    for args in (
        ("apply", "--recount", "--check", "--whitespace=error"),
        ("apply", "--recount", "--whitespace=error"),
    ):
        result = subprocess.run(
            ["git", "-c", f"core.hooksPath={HOME / 'empty-hooks'}", *args],
            cwd=wt,
            env=env,
            input=diff,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if result.returncode:
            raise RuntimeError(
                f"El diff local fue rechazado: {result.stderr.strip()[:500]}"
            )
    return names


def _apply_local_edits(reply: str, wt: Path) -> list[str]:
    """Apply exact model replacements only after validating every target."""
    try:
        payload = json.loads(reply)
    except ValueError as exc:
        raise RuntimeError("Ollama no devolvió ediciones JSON válidas.") from exc
    edits = payload.get("edits") if isinstance(payload, dict) else None
    if not isinstance(edits, list) or not 1 <= len(edits) <= 4:
        raise RuntimeError("Ollama debe proponer entre una y cuatro ediciones.")
    prepared: dict[Path, tuple[str | None, str]] = {}
    for edit in edits:
        if not isinstance(edit, dict) or not all(
            isinstance(edit.get(key), str) for key in ("path", "old", "new")
        ):
            raise RuntimeError(
                "Una edición carece de ruta, texto original o reemplazo."
            )
        rel = _safe_relative(edit["path"])
        if rel is None or PROTECTED.match(rel.as_posix()):
            raise RuntimeError(f"La edición toca una ruta protegida: {edit['path']}")
        if rel.suffix.casefold() not in {
            ".py",
            ".tsx",
            ".ts",
            ".js",
            ".jsx",
            ".css",
            ".html",
            ".md",
        }:
            raise RuntimeError(f"Tipo de archivo no permitido: {edit['path']}")
        path = wt / rel
        if not _inside(path, wt) or path.is_symlink() or path in prepared:
            raise RuntimeError(f"Ruta repetida o fuera de la copia: {edit['path']}")
        if path.exists() and not path.is_file():
            raise RuntimeError(f"La ruta no es un archivo: {edit['path']}")
        original = path.read_text(encoding="utf-8") if path.is_file() else None
        old, new = edit["old"], edit["new"]
        if original is None:
            if old:
                raise RuntimeError(f"El archivo nuevo no tiene texto original: {rel}")
            result = new
        else:
            if not old or original.count(old) != 1:
                raise RuntimeError(
                    f"El texto original no aparece exactamente una vez: {rel}"
                )
            result = original.replace(old, new, 1)
        if result == original or len(result) > 200_000:
            raise RuntimeError(f"La edición es vacía o demasiado grande: {rel}")
        prepared[path] = (original, result)
    written: list[Path] = []
    try:
        for path, (original, result) in prepared.items():
            current = path.read_text(encoding="utf-8") if path.is_file() else None
            if current != original:
                raise RuntimeError(f"El archivo cambió mientras se preparaba: {path}")
            path.parent.mkdir(parents=True, exist_ok=True)
            written.append(path)
            path.write_text(result, encoding="utf-8")
    except Exception:
        for path in reversed(written):
            original = prepared[path][0]
            if original is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(original, encoding="utf-8")
        raise
    return [path.relative_to(wt).as_posix() for path in prepared]


def _snapshot_repo(dest: Path) -> tuple[str, dict[str, str]]:
    """Copy current source state, including uncommitted work, into a private repo."""
    dest.mkdir(parents=True, exist_ok=False)
    listing = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPO,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8", "surrogateescape")
    hashes: dict[str, str] = {}
    for raw in listing.split("\0"):
        if not raw:
            continue
        rel = _safe_relative(raw)
        if rel is None:
            raise RuntimeError(f"refusing unsafe source path: {raw}")
        source = REPO / rel
        if source.is_symlink() or not _inside(source, REPO):
            raise RuntimeError(f"refusing symlink or escaped source path: {raw}")
        if not source.is_file():  # a deleted tracked file remains deleted in the copy
            continue
        target = dest / rel
        if not _inside(target, dest):
            raise RuntimeError(f"refusing escaped snapshot path: {raw}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        hashes[rel.as_posix()] = hashlib.sha256(source.read_bytes()).hexdigest()
    gitdir = dest.parent / "git-metadata"
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(
        [
            "git",
            "-c",
            f"core.hooksPath={HOME / 'empty-hooks'}",
            "init",
            "-q",
            f"--separate-git-dir={gitdir}",
            str(dest),
        ],
        env=env,
        check=True,
    )
    for key, value in (
        ("user.name", "Ultron Self-Dev"),
        ("user.email", "ultron-self-dev@localhost"),
    ):
        subprocess.run(
            [
                "git",
                "--git-dir",
                str(gitdir),
                "--work-tree",
                str(dest),
                "config",
                key,
                value,
            ],
            env=env,
            check=True,
        )
    for args in (("add", "-A"), ("commit", "-qm", "Isolated source snapshot")):
        subprocess.run(
            [
                "git",
                "-c",
                f"core.hooksPath={HOME / 'empty-hooks'}",
                "--git-dir",
                str(gitdir),
                "--work-tree",
                str(dest),
                *args,
            ],
            env=env,
            check=True,
        )
    baseline = subprocess.run(
        [
            "git",
            "--git-dir",
            str(gitdir),
            "--work-tree",
            str(dest),
            "rev-parse",
            "HEAD",
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return baseline, hashes


def _validation_env(wt: Path) -> dict[str, str]:
    test_home = HOME / "test-home" / str(_job.get("id", "current"))
    appdata = test_home / "AppData" / "Roaming"
    localappdata = test_home / "AppData" / "Local"
    short_id = hashlib.sha256(str(_job.get("id", "current")).encode()).hexdigest()[:8]
    temp = Path(os.environ["TEMP"]) / "UltronSelfDev" / short_id
    for directory in (appdata, localappdata, temp):
        directory.mkdir(parents=True, exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR"}
    }
    env.update(
        PYTHONPATH=str(wt / "src"),
        OPENJARVIS_HOME=str(test_home),
        PYTHONDONTWRITEBYTECODE="1",
        USERPROFILE=str(test_home),
        HOME=str(test_home),
        APPDATA=str(appdata),
        LOCALAPPDATA=str(localappdata),
        TEMP=str(temp),
        TMP=str(temp),
    )
    return env


def _checks(wt: Path, *, run_tests: bool = False) -> tuple[bool, list[str]]:
    """Ultron's own gate: it never takes the agent's word that the change is fine."""
    changed = [
        line[3:].strip().strip('"')
        for line in _git("status", "--porcelain", "-uall", cwd=wt).splitlines()
    ]
    notes, ok = [f"Changed: {', '.join(changed) or 'nothing'}."], bool(changed)
    bad = [f for f in changed if PROTECTED.match(f)]
    if bad:
        return False, notes + [f"Refused: it touched protected files {bad}."]
    py = [f for f in changed if f.endswith(".py") and (wt / f).exists()]
    py_exe = PYTHON
    if py:
        for cmd in (["check"], ["format", "--check"]):
            r = subprocess.run(
                [py_exe, "-m", "ruff", *cmd, *(str(wt / f) for f in py)],
                cwd=HOME,
                capture_output=True,
                text=True,
            )
            ok &= r.returncode == 0
            notes.append(f"ruff {cmd[0]}: {'pass' if not r.returncode else 'FAIL'}")
        r = subprocess.run(
            [py_exe, "-m", "py_compile", *(str(wt / f) for f in py)],
            cwd=HOME,
            capture_output=True,
            text=True,
        )
        ok &= r.returncode == 0
        notes.append(f"Python syntax: {'pass' if not r.returncode else 'FAIL'}")
    tests = [f for f in py if f.startswith("tests/")]
    if run_tests and tests:
        r = subprocess.run(
            [py_exe, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
            cwd=wt,
            capture_output=True,
            text=True,
            env=_validation_env(wt),
        )
        ok &= r.returncode == 0
        tail = (r.stdout.strip().splitlines() or ["?"])[-1]
        notes.append(f"tests: {tail}")
    elif tests:
        notes.append("Pruebas generadas pendientes de autorización explícita.")
    elif any(f.startswith("src/") and f.endswith(".py") for f in changed):
        ok = False
        notes.append("Falta una prueba Python para el cambio de código.")
    if any(f.startswith("frontend/") for f in changed):
        if not run_tests:
            notes.append("Compilación de interfaz pendiente de autorización.")
        else:
            modules = Path(
                os.environ.get(
                    "ULTRON_DEV_NODE_MODULES", str(REPO / "frontend" / "node_modules")
                )
            )
            build_root = _frontend_build_root(str(_job.get("id", "current")))
            if not modules.is_dir() or build_root.exists():
                ok = False
                notes.append("No hay una copia limpia de dependencias de interfaz.")
            else:
                build_frontend = build_root / "frontend"
                shutil.copytree(wt / "frontend", build_frontend)
                shutil.copytree(modules, build_frontend / "node_modules")
                r = subprocess.run(
                    ["npm.cmd", "run", "build"],
                    cwd=build_frontend,
                    capture_output=True,
                    text=True,
                    env=_validation_env(wt),
                    timeout=300,
                )
                built_static = build_root / "src" / "ultron" / "server" / "static"
                built = r.returncode == 0 and built_static.is_dir()
                ok &= built
                if built:
                    _job["frontend_build_dir"] = str(built_static)
                    _job["frontend_build_hashes"] = _file_hashes(built_static)
                notes.append(f"Frontend build: {'pass' if built else 'FAIL'}")
    return ok, notes


def _plan() -> None:
    plan = _local_llm(
        "Plan this Ultron change from the supplied context; do not edit: "
        f"{_job['request']}\n\nReply with at most 6 "
        "short plain-English steps naming the files, then one line with the main risk. "
        "No code blocks: this is read aloud.",
        timeout=600,
        rules=_rules("karpathy-guidelines", "ponytail"),
    )
    if _cancelled():
        return
    _job["plan"] = plan
    _job["state"] = "awaiting_go"
    plan = _job["plan"][:900]
    plan = plan[: plan.rfind(".") + 1] or plan  # end on a whole sentence
    _say(f"Here's my plan. {plan} Say go to build it, or stop.")


def _review(wt: Path) -> str:
    """A second model reviews the diff: bugs, security, over-engineering."""
    _git("add", "-N", ".", cwd=wt)  # new files show up in the diff
    diff = _git("diff", cwd=wt)
    if len(diff) > 30_000:
        raise RuntimeError("El diff excede la revisión completa de 30.000 caracteres.")
    return _local_llm(
        f"Review this change to Ultron. The request was: {_job['request']}\n\n"
        "Check it for bugs, security problems (AGENTS.md) and over-engineering "
        "(ponytail-review) using the supplied source context and diff only. "
        "Do not claim inability to read or run commands. Reply with "
        "APPROVE on the first line if it is ready, otherwise CHANGES on the first "
        f"line, then at most 5 numbered fixes.\n\n{diff}",
        timeout=900,
        rules=_rules("karpathy-guidelines", "ponytail", "ponytail-review"),
    )


def _build() -> None:
    wt = _job["dir"]
    task = f"Implement this change: {_job['request']}\n\nAgreed plan:\n{_job['plan']}"
    for round_ in range(2):  # code, review, one round of fixes, review again
        if _cancelled():
            return
        _job["state"] = "coding"
        edit_prompt = (
            f"{task}\n\nReturn JSON matching this schema: "
            f"{json.dumps(EDIT_SCHEMA)}. Provide one to four minimal edits. "
            "For each edit, path is relative to the repository root. If the file "
            "already exists, old must be a literal, unique substring of its "
            "supplied content; new replaces exactly that substring. For a new "
            "file, old is empty and new is the complete contents. Prefer editing "
            "existing files. Add or update one relevant test for code changes. "
            "Do not use tools, run commands, install packages, or write files. "
            "If the request is already fulfilled, return an empty edits array "
            "and explain why in reason. The host applies validated edits only "
            "inside this isolated copy and then runs checks."
        )
        edit_reply = ""
        changed_paths: list[str] | None = None
        for attempt in range(2):
            edit_reply = _local_llm(
                edit_prompt,
                timeout=1500,
                max_tokens=4_000,
                rules=_rules("karpathy-guidelines", "ponytail"),
                format_schema=EDIT_SCHEMA,
            )
            if _cancelled():
                return
            try:
                changed_paths = _apply_local_edits(edit_reply, wt)
                break
            except RuntimeError as exc:
                if attempt:
                    raise
                edit_prompt = (
                    f"Your previous JSON edit was rejected: {exc}. Return corrected "
                    "JSON only, with an old value copied exactly from the current "
                    f"source context. Task and plan:\n{task}\n\nPrevious response:\n"
                    f"{edit_reply[:1_500]}"
                )
        if changed_paths is None:
            raise RuntimeError("El modelo local no produjo una edición aplicable.")
        changed = ", ".join(changed_paths)
        _job["agent"] = f"Local Ollama proposed changes to: {changed}"
        _job["state"] = "reviewing"
        review = _review(wt)
        if _cancelled():
            return
        _job["review"] = review
        if _job["review"].lstrip().upper().startswith("APPROVE") or round_:
            break
        task = (
            "A reviewer asked for these fixes to your change (already in the working "
            f"tree) for: {_job['request']}\n\n{_job['review']}"
        )
    approved = _job["review"].lstrip().upper().startswith("APPROVE")
    if _cancelled():
        return
    _job["state"] = "checking"
    ok, notes = _checks(wt)
    if _cancelled():
        return
    notes.append("Reviewer approved." if approved else "Reviewer still wants changes.")
    _job["checks"] = notes
    if _cancelled():
        return
    if ok and approved:
        review_dir = HOME / "reviews"
        review_dir.mkdir(parents=True, exist_ok=True)
        diff_path = review_dir / f"{_job['id']}.diff"
        diff_path.write_text(_git("diff", cwd=wt), encoding="utf-8")
        _job["diff_path"] = str(diff_path)
    _job["state"] = "awaiting_validation" if ok and approved else "failed"
    _say(
        f"{'Cambio preparado' if ok and approved else 'Cambio no listo'}. "
        f"{' '.join(notes)} Revisa el diff de la tarea y autoriza las pruebas "
        "solo si confías en el código propuesto."
    )


def _validate_job() -> None:
    if _cancelled():
        return
    wt = Path(_job["dir"])
    expected = Path(_job["diff_path"]).read_text(encoding="utf-8")
    _git("add", "-N", ".", cwd=wt)
    if _git("diff", cwd=wt) != expected:
        raise RuntimeError("El diff cambió después de la revisión; no ejecuté pruebas.")
    ok, notes = _checks(wt, run_tests=True)
    if _cancelled():
        return
    _job["checks"] = notes
    if not ok:
        _job["state"] = "failed"
        _say(f"Las comprobaciones fallaron: {' '.join(notes)}")
        return
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", f"Self-dev: {_job['request'][:60]}", cwd=wt)
    if _cancelled():
        return
    _job["state"] = "done"
    _say(f"Cambio validado y listo en la rama {_job['branch']}. {' '.join(notes)}")


def _run(step) -> None:
    try:
        step()
    except Exception as exc:
        if not _cancelled():
            _job["state"] = "failed"
            _job["error"] = str(exc)
            _say(f"Self-dev stopped: {exc}")
    finally:
        if _cancelled():
            _job["state"] = "stopped"
            _save()


def start(request: str) -> str:
    global _worker
    if problem := _preflight():
        return problem
    with _lock:
        if _worker is not None and _worker.is_alive():
            return "La tarea anterior todavía termina; espera antes de iniciar otra."
        if _job.get("state") in (
            "planning",
            "awaiting_go",
            "coding",
            "reviewing",
            "checking",
            "awaiting_validation",
            "validating",
        ):
            return "I'm already working on one change. Ask for its status, or stop it."
        jid = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
        slug = re.sub(r"[^a-z0-9]+", "-", request.lower())[:30].strip("-") or "change"
        wt = HOME / "jobs" / jid / "repo"
        branch = f"ultron-self/{slug}-{jid}"
        wt.parent.mkdir(parents=True, exist_ok=True)
        created = not wt.exists()
        if not created:
            return "La carpeta de la tarea ya existe; no toqué ese trabajo previo."
        try:
            static_hashes = _file_hashes(REPO / "src" / "ultron" / "server" / "static")
            baseline, base_files = _snapshot_repo(wt)
            gitdir = wt.parent / "git-metadata"
            env = {
                **os.environ,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
            }
            subprocess.run(
                [
                    "git",
                    "-c",
                    f"core.hooksPath={HOME / 'empty-hooks'}",
                    "--git-dir",
                    str(gitdir),
                    "--work-tree",
                    str(wt),
                    "checkout",
                    "-qb",
                    branch,
                ],
                cwd=wt,
                env=env,
                check=True,
                capture_output=True,
            )
        except Exception as exc:
            if created:
                shutil.rmtree(wt.parent, ignore_errors=True)
            return f"No pude crear una copia Git aislada; no inicié cambios: {exc}"
        _job.clear()
        _job.update(
            id=jid,
            request=request,
            dir=wt,
            repo=wt,
            gitdir=gitdir,
            baseline=baseline,
            base_files=base_files,
            static_hashes=static_hashes,
            branch=branch,
            state="planning",
            at=time.time(),
        )
        _worker = threading.Thread(
            target=_run, args=(_plan,), daemon=True, name="self-dev-plan"
        )
        _worker.start()
    return (
        "Estoy preparando el plan con el modelo local en una copia aislada; "
        "ningún código se envía a OmniRoute."
    )


def authorize_remote(said: str) -> str:
    """Grant session-only consent for the configured remote coding gateway."""
    global _remote_authorized
    normalized = unicodedata.normalize("NFKD", said or "")
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    normalized = " ".join(normalized.casefold().strip().split())
    if not _REMOTE_CONSENT.fullmatch(normalized):
        return "No autoricé el envío. Repite mi frase exacta si estás de acuerdo."
    _remote_authorized = True
    return (
        "Autorización activa mientras Ultrón siga abierto. El agente puede enviar a "
        "OmniRoute los archivos del proyecto que necesite leer."
    )


def revoke_remote() -> str:
    """Revoke session-only consent; future self-dev starts remain blocked."""
    global _remote_authorized
    _remote_authorized = False
    if _job.get("state") in (
        "planning",
        "awaiting_go",
        "coding",
        "reviewing",
        "checking",
    ):
        stop()
    return "Autorización de envío remoto revocada."


def go(said: str) -> str:
    global _worker
    with _lock:
        if _job.get("state") != "awaiting_go":
            return "No hay ningún plan esperando tu aprobación."
        if not _GO.search(said or ""):
            return "Necesito que digas «go» para empezar a cambiar mi código."
        if _worker is not None and _worker.is_alive():
            return "El plan todavía termina; intenta «go» en un momento."
        _job["state"] = "coding"
        _save()
        _worker = threading.Thread(
            target=_run, args=(_build,), daemon=True, name="self-dev-build"
        )
        _worker.start()
    return "Lo estoy construyendo en una copia separada; te aviso cuando termine."


def show_diff() -> str:
    path = Path(_job.get("diff_path", ""))
    if not _inside(path, HOME / "reviews") or not path.is_file():
        return "No hay un diff revisable para esta tarea."
    open_path(path)
    return f"Abrí el diff de la tarea: {path}"


def validate(said: str) -> str:
    global _worker
    normalized = unicodedata.normalize("NFKD", said or "")
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    normalized = " ".join(normalized.casefold().strip().split())
    with _lock:
        if _job.get("state") != "awaiting_validation":
            return "No hay ningún cambio esperando validación."
        if normalized != _TEST_CONSENT:
            return (
                "Revisa primero el diff. Las pruebas ejecutan código propuesto con "
                "acceso a tu PC. Si lo apruebas, di: autorizo ejecutar las pruebas "
                "de este cambio."
            )
        if _worker is not None and _worker.is_alive():
            return "La preparación todavía termina; intenta de nuevo en un momento."
        _job["state"] = "validating"
        _save()
        _worker = threading.Thread(
            target=_run, args=(_validate_job,), daemon=True, name="self-dev-validate"
        )
        _worker.start()
    return "Ejecutaré las pruebas autorizadas en la copia; te diré el resultado."


def note(text: str) -> str:
    """Add the user's extra wish to the change before it is coded."""
    if _job.get("state") not in ("planning", "awaiting_go"):
        return "There's no change waiting to be coded."
    _job["request"] += f" Also: {text[:300]}"
    return "Noted; I'll follow that when I code it."


def apply(said: str) -> str:
    """Copy reviewed files from the isolated job after conflict and backup checks."""
    if _job.get("state") != "done":
        return "There's no finished change to apply."
    if os.environ.get("ULTRON_SELF_DEV_OFFLINE_APPLY") != "1":
        return (
            "El cambio está listo. Cierra Ultrón y usa el actualizador externo "
            "para aplicarlo sin modificar el programa en ejecución."
        )
    if not re.search(
        r"\b(?:apply\s+(?:it|the change|this)|merge\s+(?:it|the change|this)|"
        r"aplica\s+(?:el cambio|los cambios|esto))\b",
        said or "",
        re.I,
    ):
        return "I need you to say apply it yourself before I change my running code."
    baseline = _job.get("baseline")
    if not baseline:
        return "No encuentro la instantánea de origen; no apliqué los cambios."
    if _git("status", "--porcelain", "-uall").strip():
        return "La copia cambió después de validarse; no apliqué nada."
    names = _git("diff", "--name-status", f"{baseline}..HEAD").splitlines()
    changed: list[str] = []
    for line in names:
        parts = line.split("\t")
        if len(parts) != 2 or parts[0] not in ("A", "M"):
            return (
                "El cambio incluye eliminaciones o rutas complejas; "
                "no lo apliqué automáticamente."
            )
        rel = _safe_relative(parts[1])
        if rel is None or PROTECTED.match(rel.as_posix()):
            return (
                f"El cambio toca una ruta protegida o insegura ({parts[1]}); "
                "no lo apliqué."
            )
        source = Path(_job["dir"]) / rel
        target = REPO / rel
        if (
            source.is_symlink()
            or not _inside(source, Path(_job["dir"]))
            or not _inside(target, REPO)
        ):
            return f"El cambio sale de la copia o del proyecto ({rel}); no lo apliqué."
        committed = _git("rev-parse", f"HEAD:{rel.as_posix()}").strip()
        current = _git("hash-object", str(source)).strip()
        if committed != current:
            return f"La copia de {rel} ya no coincide con el commit validado."
        changed.append(rel.as_posix())
    if not changed:
        return "El cambio terminado no contiene archivos para aplicar."
    base_files = _job.get("base_files", {})
    for name in changed:
        live = REPO / name
        expected = base_files.get(name)
        actual = (
            hashlib.sha256(live.read_bytes()).hexdigest() if live.is_file() else None
        )
        if actual != expected:
            return (
                f"El archivo {name} cambió desde que empezó el trabajo; "
                "detecté un conflicto y no apliqué nada."
            )
    backup = HOME / "applied-backups" / str(_job["id"])
    if not _inside(backup, HOME) or backup.exists():
        return "La carpeta de respaldo no es nueva y segura; no apliqué cambios."
    frontend_change = any(name.startswith("frontend/") for name in changed)
    active_static = REPO / "src" / "ultron" / "server" / "static"
    built_static: Path | None = None
    if frontend_change:
        built_static = Path(_job.get("frontend_build_dir", ""))
        expected_build = _job.get("frontend_build_hashes")
        if (
            not _inside(built_static, _frontend_build_root(str(_job["id"])))
            or not isinstance(expected_build, dict)
            or not built_static.is_dir()
            or _file_hashes(built_static) != expected_build
        ):
            return (
                "La compilación revisada de interfaz cambió o falta; no apliqué nada."
            )
        if (
            not _inside(active_static, REPO)
            or active_static.is_symlink()
            or active_static.is_junction()
            or _file_hashes(active_static) != _job.get("static_hashes")
        ):
            return "La interfaz activa cambió desde la instantánea; no apliqué nada."
    # Validate every source before the first active file is changed.
    if any(not (Path(_job["dir"]) / name).is_file() for name in changed):
        return "Un archivo revisado ya no está disponible en la copia; no apliqué nada."
    applied_hashes: dict[str, str] = {}
    static_backup = backup / "__frontend_static_backup__"
    try:
        if frontend_change and active_static.is_dir():
            shutil.copytree(active_static, static_backup)
        for name in changed:
            source = Path(_job["dir"]) / name
            target = REPO / name
            if target.is_file():
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, saved)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            applied_hashes[name] = hashlib.sha256(target.read_bytes()).hexdigest()
        if frontend_change and built_static is not None:
            if active_static.exists():
                shutil.rmtree(active_static)
            shutil.copytree(built_static, active_static)
    except Exception as exc:
        restore_errors = []
        if frontend_change:
            try:
                if active_static.exists():
                    shutil.rmtree(active_static)
                if static_backup.is_dir():
                    shutil.copytree(static_backup, active_static)
            except OSError as restore_exc:
                restore_errors.append(f"interfaz: {restore_exc}")
        for name in reversed(changed):
            live = REPO / name
            saved = backup / name
            try:
                if saved.is_file():
                    shutil.copy2(saved, live)
                elif _job.get("base_files", {}).get(name) is None:
                    live.unlink(missing_ok=True)
            except OSError as restore_exc:
                restore_errors.append(f"{name}: {restore_exc}")
        suffix = (
            f" No se pudo restaurar: {'; '.join(restore_errors)}."
            if restore_errors
            else ""
        )
        restoration = (
            "restauré los archivos"
            if not restore_errors
            else "intenté restaurar los archivos"
        )
        return f"La aplicación falló; {restoration}: {exc}.{suffix}"
    _job["backup"] = str(backup)
    _job["applied_hashes"] = applied_hashes
    if frontend_change:
        _job["applied_static_hashes"] = _file_hashes(active_static)
        _job["static_existed"] = static_backup.is_dir()
    _job["state"] = "applied"
    _save()
    return f"Apliqué {len(changed)} archivos revisados. Respaldo: {backup}."


def rollback(said: str) -> str:
    """Restore backed-up source files if nobody changed them after apply."""
    if os.environ.get("ULTRON_SELF_DEV_OFFLINE_APPLY") != "1":
        return "Cierra Ultrón y usa el actualizador externo para revertir el cambio."
    if _job.get("state") != "applied" or not re.search(
        r"\b(?:rollback|revert|restore|revertir(?:\s+(?:el cambio|los cambios|esto))?)"
        r"\b",
        said or "",
        re.I,
    ):
        return "No hay una aplicación lista para revertir; di revertir para confirmar."
    backup = Path(_job.get("backup", ""))
    if not _inside(backup, HOME / "applied-backups"):
        return "La ruta del respaldo no es segura; no revertí nada."
    names = list(_job.get("applied_hashes", {}))
    for name in names:
        rel = _safe_relative(name)
        if rel is None or PROTECTED.match(name) or not _inside(REPO / rel, REPO):
            return f"No revertí la ruta insegura {name}; el respaldo sigue en {backup}."
    for name, expected in _job.get("applied_hashes", {}).items():
        live = REPO / _safe_relative(name)
        actual = (
            hashlib.sha256(live.read_bytes()).hexdigest() if live.is_file() else None
        )
        if actual != expected:
            return (
                f"No revertí {name}: cambió después de aplicar; "
                f"el respaldo sigue en {backup}."
            )
    static_expected = _job.get("applied_static_hashes")
    active_static = REPO / "src" / "ultron" / "server" / "static"
    static_backup = backup / "__frontend_static_backup__"
    if static_expected is not None:
        if (
            not isinstance(static_expected, dict)
            or not _inside(active_static, REPO)
            or _file_hashes(active_static) != static_expected
            or (_job.get("static_existed") and not static_backup.is_dir())
        ):
            return "La interfaz activa cambió; no revertí los archivos."
    for name in names:
        saved = backup / _safe_relative(name)
        live = REPO / _safe_relative(name)
        if saved.is_file():
            shutil.copy2(saved, live)
        else:
            live.unlink(missing_ok=True)
    if static_expected is not None:
        if active_static.exists():
            shutil.rmtree(active_static)
        if _job.get("static_existed"):
            shutil.copytree(static_backup, active_static)
    _job["state"] = "rolled_back"
    _save()
    return "Revertí los archivos aplicados usando el respaldo local."


def stop() -> str:
    with _lock:
        if not _job or _job.get("state") in ("done", "failed", "stopped"):
            return "Nothing is running."
        _job["state"] = "stopped"
        _job["cancelled"] = True
        _save()
        if p := _job.get("proc"):
            _kill(p)
    return f"Stopped. The work so far stays on branch {_job['branch']}."


REPORT = HOME / "last-self-test.txt"
_test: dict[str, Any] = {}  # the running or last self-test


def _last_total() -> int:
    """Checks in the last run: the yardstick for a real percentage."""
    try:
        return int(re.search(r"(\d+) checks", REPORT.read_text("utf-8"))[1])
    except (OSError, TypeError):
        return 0


def selftest() -> str:
    """Run the quick regression check on the running code; progress and a report."""
    if _test.get("state") == "running":
        return test_line()
    _test.clear()
    _test.update(
        state="running", at=time.time(), done=0, failed=[], section="start", checks=[]
    )
    _test["total"] = _last_total()

    def work() -> None:
        lines: list[str] = []
        try:
            proc = subprocess.Popen(
                [str(REPO / ".venv" / "Scripts" / "python.exe"), "-u"]
                + ["scripts/regress.py", "--quick"],
                cwd=REPO,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for line in proc.stdout or []:
                lines.append(line.rstrip())
                item = line.strip()
                if item.startswith(("PASS", "FAIL")):
                    _test["done"] += 1
                    _test["checks"].append(
                        {
                            "name": item[4:].strip().split("  ")[0],
                            "ok": item.startswith("PASS"),
                            "section": _test["section"],
                        }
                    )
                    if item.startswith("FAIL"):
                        _test["failed"].append(item[4:].strip())
                elif item and not line.startswith(" "):
                    _test["section"] = item  # "Sanity", "Live (running Ultron)"
            ok = proc.wait() == 0
        except Exception as exc:
            ok = False
            _test["failed"].append(f"could not run: {exc}")
        took = time.time() - _test["at"]
        _test.update(state="passed" if ok else "failed", took=took, end=time.time())
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(
            f"Self test {time.ctime()}: {_test['done']} checks, "
            f"{len(_test['failed'])} failed, {took:.0f} s\n\n" + "\n".join(lines),
            encoding="utf-8",
        )
        _say(test_line())

    threading.Thread(target=work, daemon=True, name="self-test").start()
    total = _test["total"]
    return (
        f"Running my regression checks now, about {total} of them; "
        "ask me for the progress any time."
        if total
        else "Running my regression checks now; ask me for the progress any time."
    )


def test_line() -> str:
    """The self-test in one spoken sentence: progress while running, then the report."""
    if not _test:
        return ""
    t, done, bad = _test, _test["done"], _test["failed"]
    if t["state"] == "running":
        pct = f", about {min(99, 100 * done // t['total'])}%" if t["total"] else ""
        return (
            f"My self test is running: {done} checks done{pct}, now on "
            f"{t['section']}, {time.time() - t['at']:.0f} seconds in."
        )
    if t["state"] == "passed":
        return (
            f"Self test passed: all {done} checks good in {t['took']:.0f} seconds "
            "(lint, format, types, imports, and the live server). "
            "Say show the report to see every check."
        )
    return (
        f"Self test failed: {len(bad)} of {done} checks failed: "
        f"{'; '.join(bad[:3])}. Say show the report to see every check."
    )


def checklist() -> str:
    """What the self test checks, from the last run (or the script's groups)."""
    groups: dict[str, list[str]] = {}
    section = ""
    try:
        for line in REPORT.read_text("utf-8").splitlines()[2:]:
            item = line.strip()
            if item.startswith(("PASS", "FAIL")):
                name = re.sub(r"\s+@ \w+.*|^GET ", "", item[4:].strip().split("  ")[0])
                groups.setdefault(section, []).append(name)
            elif item and not line.startswith(" ") and item != "ALL GOOD":
                section = re.sub(r"\s*\(.*\)", "", item)
    except OSError:
        pass
    if not groups:
        return (
            "My self test checks GitHub CI, then lint, formatting, TypeScript types "
            "and imports, then the live server: health, the HUD, its endpoints, the "
            "security guards, the brain and the voice. Say run it to start."
        )
    total = sum(len(v) for v in groups.values())
    parts = [f"{k}: {', '.join(v)}" for k, v in groups.items()]
    return (
        f"I run {total} checks in {len(groups)} groups. "
        + ". ".join(parts)
        + ". Say run the self test to start."
    )


_health: dict[str, Any] = {}  # the last system check


def syscheck() -> str:
    """Score the PC and Ultron itself (0-100 each) and say the weakest spot."""
    import psutil

    from ultron.server import ultron_brain

    st = ultron_brain.machine_stats(sample=0.5)
    items = [
        ("CPU headroom", 100 - st["cpu"], f"{st['cpu']:.0f}% busy"),
        (
            "Memory free",
            100 - 100 * st["ram_used"] / st["ram_total"],
            f"{st['ram_used']} of {st['ram_total']} GB used",
        ),
    ]
    if gpu := st.get("gpu"):
        items.append(("GPU headroom", 100 - gpu["util"], f"{gpu['util']:.0f}% busy"))
        items.append(
            (
                "GPU mem free",
                100 - 100 * gpu["vram_used"] / gpu["vram_total"],
                f"{gpu['vram_used']} of {gpu['vram_total']} GB used",
            )
        )
    disk = psutil.disk_usage(Path.home().anchor)
    items.append(("Disk free", 100 - disk.percent, f"{disk.free / 2**30:.0f} GB free"))
    if (bat := psutil.sensors_battery()) is not None:
        items.append(("Battery", bat.percent, "charging" if bat.power_plugged else ""))
    try:  # the cloud brain's gateway answers
        import httpx

        if httpx.get(f"{OMNIROUTE}/v1/models", timeout=3).status_code >= 500:
            raise RuntimeError  # any answer (even 401: needs a key) means it's up
        items.append(("Brain link", 100, "OmniRoute up"))
    except Exception:
        items.append(("Brain link", 0, "OmniRoute down: local fallback"))
    if ms := st["reply_ms"]:
        items.append(
            (
                "Brain speed",
                max(0, min(100, 100 - (ms - 1500) / 100)),
                f"{ms / 1000:.1f} s",
            )
        )
    if _test.get("done") and _test["state"] != "running":
        ok = sum(c["ok"] for c in _test.get("checks", [])) or (
            _test["done"] - len(_test["failed"])
        )
        items.append(("Self test", 100 * ok / _test["done"], _test["state"]))
    scored = [
        {"name": n, "score": round(max(0, min(100, v))), "detail": d}
        for n, v, d in items
    ]
    overall = round(sum(i["score"] for i in scored) / len(scored))
    _health.clear()
    _health.update(score=overall, items=scored, at=time.time())
    weak = min(scored, key=lambda i: i["score"])
    return (
        f"System check: {overall}% healthy across {len(scored)} checks. "
        + (
            f"Weakest is {weak['name'].lower()} at {weak['score']}%, {weak['detail']}."
            if weak["score"] < 60
            else "Everything looks good."
        )
        + " The details are on the System panel."
    )


def activity() -> str:
    """What Ultron is doing in the background right now, for its own prompt."""
    parts = []
    if _job.get("state"):
        parts.append(
            f"Self-dev job '{_job.get('request', '')[:80]}' is {_job['state']}"
            + (f" ({_job['error']})" if _job.get("error") else "")
            + "."
        )
    if _test and (_test["state"] == "running" or time.time() - _test["end"] < 3600):
        parts.append(test_line())
    return " ".join(parts)


def waiting() -> bool:
    return _job.get("state") == "awaiting_go"


def board() -> dict[str, Any]:
    """Self test and system check, for the HUD."""
    test = {k: v for k, v in _test.items() if k != "failed"} if _test else None
    return {"test": test, "health": _health or None}


def status() -> dict[str, Any]:
    keys = (
        "id",
        "request",
        "state",
        "branch",
        "plan",
        "review",
        "checks",
        "diff_path",
        "error",
    )
    return {k: _job[k] for k in keys if k in _job}


def run(name: str, args: dict[str, Any], said: str) -> str:
    action = args.get("action")
    if action == "remote_authorize":
        return authorize_remote(said)
    if action == "remote_revoke":
        return revoke_remote()
    if action == "start":
        return start(str(args.get("request") or said)[:500])
    if action == "go":
        return go(said)
    if action == "diff":
        return show_diff()
    if action == "validate":
        return validate(said)
    if action == "apply":
        return apply(said)
    if action == "rollback":
        return rollback(said)
    if action == "note":
        return note(str(args.get("request") or said))
    if action == "stop":
        return stop()
    if action == "test":
        return selftest()
    if action == "list":
        return checklist()
    if action == "syscheck":
        return syscheck()
    if action == "report" and REPORT.exists():
        open_path(REPORT)  # our own report file, in the default text viewer
        return test_line() or "Opened my last self-test report."
    return activity() or "Nothing is running right now."


_load()
