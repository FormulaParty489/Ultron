import pytest

from tests.clock_fakes import own_clock
from ultron.server import self_dev


@pytest.fixture(autouse=True)
def isolated_self_dev_test_state(monkeypatch):
    monkeypatch.setattr(self_dev, "_worker", None)
    monkeypatch.setenv("ULTRON_SELF_DEV_OFFLINE_APPLY", "1")


def test_protected_files_are_refused():
    for f in (
        "AGENTS.md",
        "scripts/regress.py",
        ".github/workflows/ci.yml",
        "src/ultron/server/self_dev.py",
        "src/ultron/core/config.py",
        "src/ultron/core/paths.py",
        "src/ultron/launcher.py",
        "src/ultron/ultron_desktop.py",
        "deploy/windows/install.ps1",
        "src/ultron/cloud-keys.env",
        "data/secrets.json",
        "uv.lock",
        "frontend/package-lock.json",
    ):
        assert self_dev.PROTECTED.match(f), f
    for f in ("src/ultron/ultron_voice.py", "tests/test_x.py", "frontend/src/App.tsx"):
        assert not self_dev.PROTECTED.match(f), f


def test_missing_repo_instructions_use_safe_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(self_dev, "REPO", tmp_path)
    monkeypatch.setattr(self_dev, "SKILLS", tmp_path / "skills")

    rules = self_dev._rules("not-installed")

    assert "No AGENTS.md" in rules
    assert "isolated self-dev worktree" in rules
    assert "Do not install software" in rules


def test_only_the_users_own_go_starts_coding(monkeypatch):
    started = []
    monkeypatch.setattr(
        self_dev.threading,
        "Thread",
        lambda **kw: type(
            "T", (), {"start": lambda self: started.append(kw["args"])}
        )(),
    )
    self_dev._remote_authorized = True
    self_dev._job.clear()
    assert "no hay ningún plan" in self_dev.go("go").lower()
    self_dev._job.update(state="awaiting_go", branch="b")
    assert "digas" in self_dev.go("hmm, not sure").lower()
    assert self_dev._job["state"] == "awaiting_go" and not started
    assert "construyendo" in self_dev.go("yes, go ahead").lower()
    assert self_dev._job["state"] == "coding" and started
    self_dev._job.clear()


def test_local_self_dev_snapshots_dirty_source_without_remote_consent(
    tmp_path, monkeypatch
):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "src").mkdir()
    tracked = repo / "src" / "feature.py"
    tracked.write_text("before = True\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@localhost"], cwd=repo, check=True
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    tracked.write_text("after = True\n", encoding="utf-8")
    (repo / "notes.txt").write_text("untracked user work", encoding="utf-8")

    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "HOME", tmp_path / "self-dev")
    monkeypatch.setattr(self_dev, "_SAVED", tmp_path / "self-dev" / "job.json")
    started = []
    from types import SimpleNamespace

    monkeypatch.setattr(
        self_dev,
        "threading",
        SimpleNamespace(
            Thread=lambda **kw: SimpleNamespace(start=lambda: started.append(kw))
        ),
    )
    self_dev._job.clear()
    answer = self_dev.start("add a feature")

    copied = self_dev._job["repo"]
    assert "local" in answer.lower()
    assert tracked.read_text(encoding="utf-8") == "after = True\n"
    assert (copied / "src" / "feature.py").read_text(
        encoding="utf-8"
    ) == "after = True\n"
    assert (copied / "notes.txt").read_text(encoding="utf-8") == "untracked user work"
    assert self_dev._job["state"] == "planning" and started
    assert self_dev._git("status", "--porcelain").strip() == ""
    assert (self_dev._job["repo"] / ".git").is_file()
    assert self_dev._job["gitdir"].is_dir()
    self_dev._job.clear()


def test_local_self_dev_preflight_stops_before_creating_a_job(tmp_path, monkeypatch):
    monkeypatch.setattr(self_dev, "HOME", tmp_path / "self-dev")
    monkeypatch.setattr(
        self_dev, "_preflight", lambda: "No está instalado el modelo local."
    )
    self_dev._job.clear()

    answer = self_dev.start("change the interface")

    assert "modelo local" in answer.lower()
    assert self_dev._job == {}
    assert not (tmp_path / "self-dev" / "jobs").exists()


def test_local_ollama_diff_is_applied_only_inside_snapshot(tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "snapshot"
    repo.mkdir()
    (repo / "note.txt").write_text("before\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    diff = """diff --git a/note.txt b/note.txt
index 3367afd..8d5f3b2 100644
--- a/note.txt
+++ b/note.txt
@@ -1 +1 @@
-before
+after
"""

    changed = self_dev._apply_local_diff(diff, repo)

    assert changed == ["note.txt"]
    assert (repo / "note.txt").read_text(encoding="utf-8") == "after\n"


def test_local_ollama_diff_rejects_protected_or_escaping_paths(tmp_path):
    repo = tmp_path / "snapshot"
    repo.mkdir()
    for path in ("../outside.txt", "src/ultron/server/self_dev.py"):
        diff = (
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            "@@ -1 +1 @@\n-a\n+b\n"
        )
        with pytest.raises(RuntimeError, match="ruta protegida o insegura"):
            self_dev._apply_local_diff(diff, repo)


def _route(text):
    from ultron.server import ultron_brain

    for pat, act in ultron_brain._INSTANT:
        if (m := pat.fullmatch(text)) and (out := act(m)) is not None:
            return out
    return None


def test_voice_phrases_reach_self_dev_and_restart():
    from ultron.server import ultron_brain

    assert _route(
        "Autorizo enviar código del proyecto a OmniRoute para esta sesión."
    ) == ("self_dev", {"action": "remote_authorize"})
    assert _route("revoca autorización de envío remoto") == (
        "self_dev",
        {"action": "remote_revoke"},
    )
    ask = "I want this feature inside of you: tell me my battery percentage"
    assert _route(ask) == ("self_dev", {"action": "start", "request": ask})
    assert _route("add a dark mode to yourself")[1]["action"] == "start"
    assert _route("stop coding") == ("self_dev", {"action": "stop"})
    assert _route("what's the weather like") is None
    self_dev._job.clear()
    assert _route("go") is None  # no plan waiting: "go" is left to the model
    self_dev._job.update(state="awaiting_go")
    assert _route("go") == ("self_dev", {"action": "go"})
    assert _route("adelante") == ("self_dev", {"action": "go"})
    assert _route("hazlo") == ("self_dev", {"action": "go"})
    assert _route("yes, build it") == ("self_dev", {"action": "go"})
    # answers to other questions never start coding while a plan waits
    assert _route("Yes, do it.") is None and _route("go ahead") is None
    self_dev._job.clear()
    before = ultron_brain._RESTART["at"]
    assert "Restarting" in _route("restart yourself")
    assert ultron_brain._RESTART["at"] > before


def test_test_yourself_runs_the_regression_check():
    for said in (
        "Can you run a full test suite? Regression testing upon yourself.",
        "Can you create one regression test and run it to yourself on on you?",
        "test yourself",
    ):
        assert _route(said) == ("self_dev", {"action": "test"}), said


def test_progress_is_real_and_ultron_knows_it(monkeypatch):
    from ultron.server import ultron_brain

    self_dev._job.clear()
    self_dev._test.clear()
    assert _route("what's the progress?") is None  # nothing running: not ours
    assert ultron_brain._self_awareness() == ""
    self_dev._test.update(
        state="running", at=0, done=6, failed=[], section="Sanity", total=12
    )
    own_clock(monkeypatch, self_dev, time=lambda: 30)
    assert "6 checks done, about 50%, now on Sanity" in self_dev.test_line()
    assert _route("what's the progress?") == ("self_dev", {"action": "status"})
    assert _route("show me the report") == ("self_dev", {"action": "report"})
    assert "about 50%" in ultron_brain._self_awareness()
    self_dev._test.update(state="failed", took=40, end=30, failed=["tsc  2 errors"])
    assert "1 of 6 checks failed: tsc" in self_dev.test_line()
    self_dev._test.clear()


def test_asking_about_tests_lists_them_and_system_check_routes():
    for said in (
        "I'd like you to run a regression test, but first I would like to know "
        "what regression test you would be running upon you.",
        "Give me a list of the regression tests you run on yourself",
    ):
        assert _route(said) == ("self_dev", {"action": "list"}), said
    for said in ("System check please", "check my PC's health", "run a system scan"):
        assert _route(said) == ("self_dev", {"action": "syscheck"}), said
    assert _route("check the system volume") is None
    assert "\\" not in self_dev.checklist()


def test_system_check_scores_and_never_reads_paths(monkeypatch):
    from ultron.server import ultron_brain

    monkeypatch.setattr(
        ultron_brain,
        "machine_stats",
        lambda sample=None: {
            "cpu": 20,
            "ram_used": 12.0,
            "ram_total": 16.0,
            "reply_ms": 900,
            "gpu": {"util": 10, "vram_used": 1.0, "vram_total": 4.0},
        },
    )
    said = self_dev.syscheck()
    assert "% healthy" in said and "\\" not in said
    names = {i["name"]: i["score"] for i in self_dev._health["items"]}
    assert names["CPU headroom"] == 80 and names["Memory free"] == 25
    assert names["Brain speed"] == 100
    self_dev._test.update(state="passed", done=20, failed=[], took=30, end=0)
    assert "\\" not in self_dev.test_line()
    self_dev._test.clear()
    self_dev._health.clear()


def test_feature_requests_for_ultron_reach_self_dev():
    for said in (
        "Ultron, can you add a restart button in the desktop app as well as "
        "browser for you?",
        "add a dark mode to the HUD",
        "change your UI so the clock is bigger",
        "Ultrón, quiero cambiar tu interfaz para mostrar un botón nuevo",
        "Ultrón, modifica tu código para añadir un saludo",
    ):
        out = _route(said)
        assert out and out[1]["action"] == "start", said
    for said in ("open the settings app", "add milk to my shopping list"):
        out = _route(said)
        assert not out or out[0] != "self_dev", said
    assert _route("muestra el diff") == ("self_dev", {"action": "diff"})
    assert _route("autorizo ejecutar las pruebas de este cambio") == (
        "self_dev",
        {"action": "validate"},
    )


def test_apply_needs_a_finished_job_and_the_users_word(tmp_path, monkeypatch):
    import hashlib

    repo = tmp_path / "active"
    job_repo = tmp_path / "job" / "repo"
    repo.mkdir()
    job_repo.mkdir(parents=True)
    active = repo / "feature.txt"
    isolated = job_repo / "feature.txt"
    active.write_text("before\n", encoding="utf-8")
    isolated.write_text("after\n", encoding="utf-8")
    digest = hashlib.sha256(active.read_bytes()).hexdigest()
    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "HOME", tmp_path / "self-dev")
    monkeypatch.setattr(
        self_dev,
        "_git",
        lambda *a, **k: (
            "M\tfeature.txt"
            if a[:2] == ("diff", "--name-status")
            else "same"
            if a[0] in ("rev-parse", "hash-object")
            else ""
        ),
    )
    self_dev._job.clear()
    assert "no finished change" in self_dev.apply("apply it")
    self_dev._job.update(
        state="done",
        branch="ultron-self/x",
        request="r",
        id="apply-test",
        dir=job_repo,
        baseline="snapshot",
        base_files={"feature.txt": digest},
    )
    assert "say apply it yourself" in self_dev.apply("sounds good")
    assert "archivos revisados" in self_dev.apply("apply it").lower()
    assert active.read_text(encoding="utf-8") == "after\n"
    assert self_dev._job["state"] == "applied"
    assert "revert" in self_dev.rollback("revert").lower()
    assert active.read_text(encoding="utf-8") == "before\n"
    assert _route("apply it") == ("self_dev", {"action": "apply"})
    self_dev._job.clear()


def test_running_ultron_cannot_apply_a_finished_job(monkeypatch):
    monkeypatch.delenv("ULTRON_SELF_DEV_OFFLINE_APPLY")
    self_dev._job.clear()
    self_dev._job.update(state="done")

    assert "actualizador externo" in self_dev.apply("apply it")
    self_dev._job.clear()


def test_apply_refuses_modified_snapshot_after_validation(tmp_path, monkeypatch):
    job_repo = tmp_path / "job" / "repo"
    job_repo.mkdir(parents=True)
    monkeypatch.setattr(self_dev, "REPO", tmp_path / "active")
    monkeypatch.setattr(self_dev, "_git", lambda *a, **k: " M feature.py")
    self_dev._job.clear()
    self_dev._job.update(state="done", baseline="base", dir=job_repo)

    assert "cambió después de validarse" in self_dev.apply("apply it")
    self_dev._job.clear()


def test_frontend_apply_and_rollback_restore_source_and_built_assets(
    tmp_path, monkeypatch
):
    import hashlib

    repo = tmp_path / "active"
    home = tmp_path / "self-dev"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(self_dev, "HOME", home)
    job_repo = home / "jobs" / "ui" / "repo"
    built = self_dev._frontend_build_root("ui") / "src" / "ultron" / "server" / "static"
    live_source = repo / "frontend" / "src" / "App.tsx"
    job_source = job_repo / "frontend" / "src" / "App.tsx"
    live_static = repo / "src" / "ultron" / "server" / "static"
    for directory in (live_source.parent, job_source.parent, live_static, built):
        directory.mkdir(parents=True, exist_ok=True)
    live_source.write_text("before\n", encoding="utf-8")
    job_source.write_text("after\n", encoding="utf-8")
    (live_static / "index.html").write_text("old build\n", encoding="utf-8")
    (built / "index.html").write_text("new build\n", encoding="utf-8")
    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "_SAVED", home / "job.json")
    monkeypatch.setattr(
        self_dev,
        "_git",
        lambda *a, **k: (
            "M\tfrontend/src/App.tsx"
            if a[:2] == ("diff", "--name-status")
            else "same"
            if a[0] in ("rev-parse", "hash-object")
            else ""
        ),
    )
    self_dev._job.clear()
    self_dev._job.update(
        state="done",
        id="ui",
        dir=job_repo,
        baseline="base",
        base_files={
            "frontend/src/App.tsx": hashlib.sha256(live_source.read_bytes()).hexdigest()
        },
        static_hashes=self_dev._file_hashes(live_static),
        frontend_build_dir=str(built),
        frontend_build_hashes=self_dev._file_hashes(built),
    )

    assert "Apliqué" in self_dev.apply("apply it")
    assert live_source.read_text(encoding="utf-8") == "after\n"
    assert (live_static / "index.html").read_text(encoding="utf-8") == "new build\n"
    assert "Revertí" in self_dev.rollback("revertir el cambio")
    assert live_source.read_text(encoding="utf-8") == "before\n"
    assert (live_static / "index.html").read_text(encoding="utf-8") == "old build\n"
    self_dev._job.clear()


def test_apply_refuses_a_file_changed_after_snapshot(tmp_path, monkeypatch):
    import hashlib

    repo = tmp_path / "active"
    job_repo = tmp_path / "job" / "repo"
    repo.mkdir()
    job_repo.mkdir(parents=True)
    active = repo / "feature.txt"
    (job_repo / "feature.txt").write_text("agent edit\n", encoding="utf-8")
    active.write_text("changed by user after snapshot\n", encoding="utf-8")
    expected = hashlib.sha256(b"original snapshot\n").hexdigest()
    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "HOME", tmp_path / "self-dev")
    monkeypatch.setattr(
        self_dev,
        "_git",
        lambda *a, **k: (
            "M\tfeature.txt"
            if a[:2] == ("diff", "--name-status")
            else "same"
            if a[0] in ("rev-parse", "hash-object")
            else ""
        ),
    )
    self_dev._job.clear()
    self_dev._job.update(
        state="done",
        id="conflict",
        dir=job_repo,
        baseline="base",
        base_files={"feature.txt": expected},
    )

    answer = self_dev.apply("apply it")

    assert "conflicto" in answer.lower()
    assert active.read_text(encoding="utf-8") == "changed by user after snapshot\n"
    self_dev._job.clear()


def test_project_context_prioritizes_requested_source_and_test(tmp_path, monkeypatch):
    source = tmp_path / "src" / "ultron" / "server" / "self_dev.py"
    test = tmp_path / "tests" / "test_self_dev.py"
    source.parent.mkdir(parents=True)
    test.parent.mkdir(parents=True)
    source.write_text("def _safe_relative(name):\n    return name\n", encoding="utf-8")
    test.write_text("def test_safe_relative():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(
        self_dev,
        "_git",
        lambda *args, **kwargs: "src/ultron/server/self_dev.py\ntests/test_self_dev.py",
    )
    self_dev._job.clear()
    self_dev._job.update(
        dir=tmp_path,
        repo=tmp_path,
        request=(
            "Fix _safe_relative in src/ultron/server/self_dev.py and its "
            "tests/test_self_dev.py"
        ),
    )

    context = self_dev._project_context(self_dev._job["request"])

    assert "--- src/ultron/server/self_dev.py ---" in context
    assert "--- tests/test_self_dev.py ---" in context
    self_dev._job.clear()


def test_project_context_skips_oversized_file_and_keeps_later_match(
    tmp_path, monkeypatch
):
    large = tmp_path / "src" / "ultron" / "server" / "self_dev.py"
    test = tmp_path / "tests" / "test_self_dev.py"
    large.parent.mkdir(parents=True)
    test.parent.mkdir(parents=True)
    large.write_text("x" * 20_000, encoding="utf-8")
    test.write_text("def test_context():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(
        self_dev,
        "_git",
        lambda *args, **kwargs: "src/ultron/server/self_dev.py\ntests/test_self_dev.py",
    )
    self_dev._job.clear()
    self_dev._job.update(
        dir=tmp_path,
        repo=tmp_path,
        request="test_self_dev.py self_dev.py",
    )

    context = self_dev._project_context(self_dev._job["request"], max_chars=8_000)

    assert "--- src/ultron/server/self_dev.py ---" not in context
    assert "--- tests/test_self_dev.py ---" in context
    self_dev._job.clear()


def test_project_context_includes_named_function_from_large_file(tmp_path, monkeypatch):
    source = tmp_path / "src" / "large.py"
    source.parent.mkdir()
    source.write_text(
        "x = 1\n" * 4_000 + "def target():\n    return 1\n", encoding="utf-8"
    )
    monkeypatch.setattr(self_dev, "_git", lambda *args, **kwargs: "src/large.py")
    self_dev._job.clear()
    self_dev._job.update(
        dir=tmp_path, repo=tmp_path, request="Fix target in src/large.py"
    )

    context = self_dev._project_context(self_dev._job["request"])

    assert "def target():" in context
    assert len(context) < 12_000
    self_dev._job.clear()


def test_extract_diff_accepts_standard_unified_headers_without_git_preamble():
    diff = self_dev._extract_diff(
        "```diff\n"
        "--- tests/test_example.py\n"
        "+++ b/tests/test_example.py\n"
        "@@ -1 +1,2 @@\n"
        " existing\n"
        "+assert True\n"
        "```\n"
    )

    assert diff.startswith(
        "diff --git a/tests/test_example.py b/tests/test_example.py\n"
    )


def test_extract_diff_reports_explicit_no_patch_response():
    with pytest.raises(RuntimeError, match="no propuso cambios: ya está cubierto"):
        self_dev._extract_diff("NO_PATCH: ya está cubierto por una prueba existente.")


def test_apply_local_diff_accepts_fenced_patch_with_wrong_hunk_counts(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sample.txt").write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(self_dev, "HOME", tmp_path / "self-dev")
    self_dev._job.clear()

    changed = self_dev._apply_local_diff(
        "```diff\n--- sample.txt\n+++ b/sample.txt\n@@ -1,7 +1,9 @@\n-old\n+new\n```\n",
        repo,
    )

    assert changed == ["sample.txt"]
    assert (repo / "sample.txt").read_text(encoding="utf-8") == "new\n"


def test_local_edits_replaces_exact_source_text(tmp_path):
    import json

    target = tmp_path / "src" / "feature.py"
    target.parent.mkdir()
    target.write_text("def answer():\n    return 1\n", encoding="utf-8")
    reply = json.dumps(
        {
            "edits": [{"path": "src/feature.py", "old": "return 1", "new": "return 2"}],
            "reason": "Fix the answer",
        }
    )

    assert self_dev._apply_local_edits(reply, tmp_path) == ["src/feature.py"]
    assert target.read_text(encoding="utf-8") == "def answer():\n    return 2\n"


def test_local_edits_validate_all_targets_before_writing(tmp_path):
    import json

    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("old\n", encoding="utf-8")
    second.write_text("other\n", encoding="utf-8")
    reply = json.dumps(
        {
            "edits": [
                {"path": "first.py", "old": "old", "new": "new"},
                {"path": "second.py", "old": "missing", "new": "new"},
            ],
            "reason": "Test",
        }
    )

    with pytest.raises(RuntimeError, match="no aparece exactamente una vez"):
        self_dev._apply_local_edits(reply, tmp_path)
    assert first.read_text(encoding="utf-8") == "old\n"


def test_static_checks_do_not_execute_model_tests(tmp_path, monkeypatch):
    from types import SimpleNamespace

    test_file = tmp_path / "tests" / "test_model.py"
    test_file.parent.mkdir()
    test_file.write_text("def test_generated():\n    assert True\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(self_dev, "HOME", tmp_path)
    monkeypatch.setattr(self_dev, "PYTHON", "python")
    monkeypatch.setattr(self_dev, "_git", lambda *a, **k: " M tests/test_model.py")
    monkeypatch.setattr(
        self_dev.subprocess,
        "run",
        lambda argv, **kwargs: (
            calls.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr="")
        ),
    )

    ok, _ = self_dev._checks(tmp_path)

    assert ok
    assert not any("pytest" == command for argv in calls for command in argv)


def test_reviewer_refuses_truncated_diff(tmp_path, monkeypatch):
    monkeypatch.setattr(
        self_dev, "_git", lambda *a, **k: "x" * 30_001 if a[0] == "diff" else ""
    )
    self_dev._job.clear()
    self_dev._job.update(request="change")

    with pytest.raises(RuntimeError, match="revisión completa"):
        self_dev._review(tmp_path)
    self_dev._job.clear()


def test_cancelled_plan_cannot_resume_after_ollama_returns(tmp_path, monkeypatch):
    def finish_late(*args, **kwargs):
        self_dev._job.update(state="stopped", cancelled=True)
        return "A plan that arrived after cancellation"

    monkeypatch.setattr(self_dev, "_local_llm", finish_late)
    self_dev._job.clear()
    self_dev._job.update(state="planning", request="change", repo=tmp_path)

    self_dev._plan()

    assert self_dev._job["state"] == "stopped"
    assert "plan" not in self_dev._job
    self_dev._job.clear()


def test_new_job_waits_for_cancelled_worker_to_exit(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(self_dev, "_preflight", lambda: None)
    monkeypatch.setattr(self_dev, "_worker", SimpleNamespace(is_alive=lambda: True))
    self_dev._job.clear()

    assert "todavía termina" in self_dev.start("a new change")


@pytest.mark.parametrize("path", ["../escape.py", "src/ultron/server/self_dev.py"])
def test_local_edits_rejects_unsafe_paths(tmp_path, path):
    import json

    reply = json.dumps(
        {
            "edits": [{"path": path, "old": "", "new": "print('unsafe')\n"}],
            "reason": "Test",
        }
    )

    with pytest.raises(RuntimeError, match="ruta protegida"):
        self_dev._apply_local_edits(reply, tmp_path)


def test_apply_refuses_a_resolved_path_outside_project(tmp_path, monkeypatch):
    repo = tmp_path / "active"
    job_repo = tmp_path / "job" / "repo"
    repo.mkdir()
    job_repo.mkdir(parents=True)
    active = repo / "feature.txt"
    active.write_text("original\n", encoding="utf-8")
    (job_repo / "feature.txt").write_text("agent edit\n", encoding="utf-8")
    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "HOME", tmp_path / "self-dev")
    monkeypatch.setattr(
        self_dev,
        "_git",
        lambda *a, **k: (
            "M\tfeature.txt"
            if a[:2] == ("diff", "--name-status")
            else "same"
            if a[0] in ("rev-parse", "hash-object")
            else ""
        ),
    )
    monkeypatch.setattr(self_dev, "_inside", lambda path, root: False)
    self_dev._job.clear()
    self_dev._job.update(
        state="done",
        id="escape",
        dir=job_repo,
        baseline="base",
        base_files={"feature.txt": "irrelevant"},
    )

    answer = self_dev.apply("apply it")

    assert "sale de la copia" in answer.lower()
    assert active.read_text(encoding="utf-8") == "original\n"
    self_dev._job.clear()


def test_rollback_rejects_persisted_path_traversal(tmp_path, monkeypatch):
    repo = tmp_path / "active"
    repo.mkdir()
    home = tmp_path / "self-dev"
    backup = home / "applied-backups" / "job"
    backup.mkdir(parents=True)
    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "HOME", home)
    self_dev._job.clear()
    self_dev._job.update(
        state="applied", backup=str(backup), applied_hashes={"../outside.txt": "0" * 64}
    )

    answer = self_dev.rollback("revertir el cambio")

    assert "ruta insegura" in answer.lower()
    assert (
        self_dev.run("self_dev", {"action": "rollback"}, "revertir el cambio") == answer
    )
    self_dev._job.clear()


def test_applied_change_and_rollback_survive_restart(tmp_path, monkeypatch):
    import hashlib

    repo = tmp_path / "active"
    home = tmp_path / "self-dev"
    job_repo = home / "jobs" / "job" / "repo"
    backup = home / "applied-backups" / "job"
    (repo / "src").mkdir(parents=True)
    job_repo.mkdir(parents=True)
    (backup / "src").mkdir(parents=True)
    live = repo / "src" / "feature.py"
    live.write_text("new version\n", encoding="utf-8")
    (backup / "src" / "feature.py").write_text("old version\n", encoding="utf-8")
    digest = hashlib.sha256(live.read_bytes()).hexdigest()
    monkeypatch.setattr(self_dev, "REPO", repo)
    monkeypatch.setattr(self_dev, "HOME", home)
    monkeypatch.setattr(self_dev, "_SAVED", home / "job.json")
    self_dev._job.clear()
    self_dev._job.update(
        state="applied",
        id="job",
        dir=job_repo,
        repo=job_repo,
        backup=str(backup),
        applied_hashes={"src/feature.py": digest},
    )

    self_dev._save()
    self_dev._job.clear()
    self_dev._load()

    assert self_dev._job["state"] == "applied"
    assert "revert" in self_dev.rollback("revertir el cambio").lower()
    assert live.read_text(encoding="utf-8") == "old version\n"
    self_dev._job.update(
        state="applied", backup=str(backup), applied_hashes={"../outside.txt": "0" * 64}
    )

    answer = self_dev.rollback("revertir el cambio")

    assert "ruta insegura" in answer.lower()
    assert (
        self_dev.run("self_dev", {"action": "rollback"}, "revertir el cambio") == answer
    )
    self_dev._job.clear()


def test_server_drops_ultrons_own_voice_from_either_app():
    from ultron.server import assistant_tools, ultron_brain

    assistant_tools._SAID.clear()
    assistant_tools.remember_said(
        "I'm sorry, I can't add buttons or change the Ultron app or browser UI."
    )
    assert assistant_tools.is_own_echo("I can't add buttons or change the Ultron app")
    assert not assistant_tools.is_own_echo("yes add it")  # short: the user
    assert not assistant_tools.is_own_echo("open chrome and search the weather")
    assert not assistant_tools.is_own_echo(  # the user reusing its words
        "can you add buttons to the Ultron app please"
    )
    heard = [{"role": "user", "content": "can't add buttons or change the browser"}]
    assert list(ultron_brain.reply_events("echo-test", heard)) == []
    assistant_tools._SAID.clear()


def test_notes_join_the_waiting_change():
    self_dev._job.clear()
    assert "no change waiting" in self_dev.note("keep it minimal")
    self_dev._job.update(state="awaiting_go", request="add a restart button")
    self_dev.note("keep it minimal")
    assert self_dev._job["request"].endswith("Also: keep it minimal")
    out = _route(
        "Ultron, can you add a restart button in desktop app as well as browser?"
    )
    assert out and out[1]["action"] == "start"
    self_dev._job.clear()


def test_a_waiting_job_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(self_dev, "HOME", tmp_path)
    monkeypatch.setattr(self_dev, "_SAVED", tmp_path / "job.json")
    repo = tmp_path / "jobs" / "job" / "repo"
    repo.mkdir(parents=True)
    self_dev._job.clear()
    self_dev._job.update(
        state="awaiting_go",
        dir=repo,
        repo=repo,
        gitdir=repo.parent / "git-metadata",
        branch="b",
        request="r",
    )
    self_dev._save()
    self_dev._job.clear()
    self_dev._load()
    assert self_dev.waiting() and self_dev._job["dir"] == repo
    assert self_dev._job["gitdir"] == repo.parent / "git-metadata"
    self_dev._job.update(state="coding")  # a job that was mid-run is not restored
    self_dev._save()
    self_dev._job.clear()
    self_dev._load()
    assert not self_dev._job
