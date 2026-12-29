"""Desktop startup loads local Whisper hotwords from its user config."""

import os

from ultron import ultron_desktop


def test_load_env_preserves_youtube_and_existing_hotwords(tmp_path, monkeypatch):
    config = tmp_path / "cloud-keys.env"
    hotwords = "Ultrón, GitHub, YouTube, Qwen, Ollama"
    config.write_text(f"ULTRON_STT_HOTWORDS={hotwords}\n", encoding="utf-8")
    monkeypatch.setattr(ultron_desktop, "KEYS", config)
    monkeypatch.delenv("ULTRON_STT_HOTWORDS", raising=False)

    ultron_desktop.load_env()

    assert os.environ["ULTRON_STT_HOTWORDS"] == hotwords
