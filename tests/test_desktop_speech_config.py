import sys
from types import ModuleType, SimpleNamespace

from ultron import ultron_desktop


def test_desktop_stt_defaults_to_multilingual_spanish_model(monkeypatch):
    monkeypatch.delenv("ULTRON_DESKTOP_STT", raising=False)
    monkeypatch.delenv("ULTRON_STT_LANGUAGE", raising=False)

    assert ultron_desktop._stt_model() == "base"
    assert ultron_desktop._stt_language() == "es"


def test_settings_override_stt_environment_and_are_configurable(monkeypatch):
    monkeypatch.setenv("ULTRON_DESKTOP_STT", "small")
    monkeypatch.setenv("ULTRON_STT_LANGUAGE", "es-MX")

    assert ultron_desktop._stt_model({"stt_model": "base"}) == "base"
    assert ultron_desktop._stt_model() == "small"
    assert ultron_desktop._stt_language({"stt_language": "es"}) == "es"
    assert ultron_desktop._stt_language() == "es"


def test_auto_language_is_passed_as_detect_automatically(monkeypatch):
    monkeypatch.setenv("ULTRON_STT_LANGUAGE", "auto")

    assert ultron_desktop._stt_language() == ""


def test_load_settings_clamps_audio_values_and_ignores_bad_numbers(
    tmp_path, monkeypatch
):
    config = tmp_path / "desktop.json"
    config.write_text(
        '{"pause_s": 100, "follow_up_s": "bad", "wake_threshold": -2, '
        '"stt_model": " small ", "stt_language": "es-MX"}',
        encoding="utf-8",
    )
    monkeypatch.setattr(ultron_desktop, "SETTINGS", config)

    settings = ultron_desktop.load_settings()

    assert settings["pause_s"] == 10
    assert settings["follow_up_s"] == 8
    assert settings["wake_threshold"] == 0
    assert settings["stt_model"] == "small"
    assert settings["stt_language"] == "es-MX"


def test_wake_threshold_is_applied_and_bounded():
    assert ultron_desktop._wake_sensitivity({"wake_threshold": 0.5}) == 1.0
    assert ultron_desktop._wake_sensitivity({"wake_threshold": 1}) == 0.5
    assert ultron_desktop._wake_sensitivity({"wake_threshold": 0}) == 1.5
    assert ultron_desktop._wake_sensitivity({"wake_threshold": "invalid"}) == 1.0


def test_invalid_beam_size_falls_back_and_valid_values_are_clamped(monkeypatch):
    monkeypatch.setenv("ULTRON_STT_BEAM_SIZE", "bad")
    assert ultron_desktop._stt_beam_size() == 5
    monkeypatch.setenv("ULTRON_STT_BEAM_SIZE", "99")
    assert ultron_desktop._stt_beam_size() == 5
    monkeypatch.setenv("ULTRON_STT_BEAM_SIZE", "2")
    assert ultron_desktop._stt_beam_size() == 2


def test_low_confidence_detection_does_not_guess_intent():
    assert ultron_desktop._needs_repeat([SimpleNamespace(avg_logprob=-1.4)])
    assert not ultron_desktop._needs_repeat([SimpleNamespace(avg_logprob=-0.4)])
    assert not ultron_desktop._needs_repeat([SimpleNamespace(text="ok")])


def test_ears_loads_the_configured_model_instead_of_english_only(monkeypatch):
    loaded = []

    class WhisperModel:
        def __init__(self, model, **kwargs):
            loaded.append((model, kwargs))

    monkeypatch.setitem(sys.modules, "faster_whisper", ModuleType("faster_whisper"))
    monkeypatch.setattr(
        sys.modules["faster_whisper"], "WhisperModel", WhisperModel, raising=False
    )
    ears = ultron_desktop.Ears(SimpleNamespace(s={"stt_model": "small"}))

    ears._models()

    assert [model for model, _ in loaded] == ["tiny", "small"]
