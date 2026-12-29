from unittest.mock import Mock

from ultron.speech import correction


def _response(text):
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"message": {"content": text}}
    return response


def test_uses_local_small_model_and_preserves_the_request(monkeypatch):
    post = Mock(
        return_value=_response("Dime cuál es la mejor forma de abrir el proyecto.")
    )
    monkeypatch.setattr(correction.httpx, "post", post)
    monkeypatch.delenv("ULTRON_STT_CORRECTION_MODEL", raising=False)
    monkeypatch.delenv("ULTRON_STT_CORRECTION_TIMEOUT", raising=False)
    monkeypatch.setenv("ULTRON_STT_CORRECT", "1")

    result = correction.correct_spanish(
        "dime cual es la mejor forma de abrir el proyeto"
    )

    assert result == "Dime cuál es la mejor forma de abrir el proyecto."
    assert post.call_args.kwargs["json"]["model"] == "qwen3.5:4b"
    assert post.call_args.kwargs["json"]["options"] == {"temperature": 0}
    assert post.call_args.kwargs["timeout"].read == 6


def test_accepts_configured_model_timeout_and_hotword_correction(monkeypatch):
    post = Mock(return_value=_response("Busca GitHub y revisa el README en español."))
    monkeypatch.setattr(correction.httpx, "post", post)
    monkeypatch.setenv("ULTRON_STT_CORRECTION_MODEL", "qwen3.5:2b")
    monkeypatch.setenv("ULTRON_STT_CORRECTION_TIMEOUT", "3")
    monkeypatch.setenv("ULTRON_STT_CORRECT", "1")

    result = correction.correct_spanish("busca kit hub y revisa el README en español")

    assert result == "Busca GitHub y revisa el README en español."
    assert post.call_args.kwargs["json"]["model"] == "qwen3.5:2b"
    assert post.call_args.kwargs["timeout"].read == 3


def test_returns_original_when_ollama_is_unavailable(monkeypatch):
    monkeypatch.setenv("ULTRON_STT_CORRECT", "1")
    monkeypatch.setattr(
        correction.httpx, "post", Mock(side_effect=RuntimeError("offline"))
    )
    text = "Por favor cambia el idioma del micrófono."

    assert correction.correct_spanish(text) == text


def test_never_sends_transcripts_to_a_nonlocal_ollama_host(monkeypatch):
    monkeypatch.setenv("ULTRON_STT_CORRECT", "1")
    post = Mock()
    monkeypatch.setattr(correction, "ollama_host", lambda: "http://192.0.2.20:11434")
    monkeypatch.setattr(correction.httpx, "post", post)
    text = "Por favor abre el proyecto."

    assert correction.correct_spanish(text) == text
    post.assert_not_called()


def test_rejects_a_rewrite_that_changes_the_transcript_too_much(monkeypatch):
    monkeypatch.setenv("ULTRON_STT_CORRECT", "1")
    monkeypatch.setattr(
        correction.httpx,
        "post",
        Mock(return_value=_response("Elimina todos los archivos del proyecto.")),
    )
    text = "abre la ventana de configuracion de audio"

    assert correction.correct_spanish(text) == text


def test_llm_correction_is_off_by_default_but_keeps_safe_name_fixes(monkeypatch):
    monkeypatch.delenv("ULTRON_STT_CORRECT", raising=False)
    post = Mock()
    monkeypatch.setattr(correction.httpx, "post", post)

    assert correction.correct_spanish("abre kit hub y revisa ula ma") == (
        "abre GitHub y revisa Ollama"
    )
    post.assert_not_called()
