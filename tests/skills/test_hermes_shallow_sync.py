from ultron.skills.sources.hermes import HermesResolver


def test_hermes_first_sync_clones_only_latest_skill_catalog(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "ultron.skills.sources.hermes.subprocess.run",
        lambda args, **kwargs: calls.append(args),
    )

    HermesResolver(cache_root=tmp_path / "hermes").sync()

    assert calls[0][:6] == [
        "git", "clone", "--depth", "1", "--filter=blob:none", "--sparse"
    ]
    assert calls[1][-3:] == ["sparse-checkout", "set", "skills"]
