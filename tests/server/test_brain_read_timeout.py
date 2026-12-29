"""Bound the wait for a silent OmniRoute stream and keep it configurable."""

from __future__ import annotations

import contextlib

from ultron.server import ultron_brain as brain


def _exhaust(gen):
    chunks = []
    while True:
        try:
            chunks.append(next(gen))
        except StopIteration as stop:
            return chunks, stop.value


def test_read_timeout_defaults_to_twelve_seconds_and_is_bounded(monkeypatch):
    monkeypatch.delenv("ULTRON_BRAIN_READ_TIMEOUT", raising=False)
    assert brain._brain_read_timeout() == 12.0

    monkeypatch.setenv("ULTRON_BRAIN_READ_TIMEOUT", "8.5")
    assert brain._brain_read_timeout() == 8.5

    monkeypatch.setenv("ULTRON_BRAIN_READ_TIMEOUT", "bad")
    assert brain._brain_read_timeout() == 12.0

    monkeypatch.setenv("ULTRON_BRAIN_READ_TIMEOUT", "1")
    assert brain._brain_read_timeout() == 5.0

    monkeypatch.setenv("ULTRON_BRAIN_READ_TIMEOUT", "90")
    assert brain._brain_read_timeout() == 60.0


def test_chat_stream_passes_configured_timeout_to_omniroute(monkeypatch):
    seen = []

    class Response:
        def raise_for_status(self):
            return None

        def iter_lines(self):
            yield "data: [DONE]"

    @contextlib.contextmanager
    def fake_stream(method, url, *, json, timeout, headers=None):
        seen.append((url, timeout.read))
        yield Response()

    monkeypatch.setenv("ULTRON_BRAIN_READ_TIMEOUT", "9")
    monkeypatch.setattr(
        brain,
        "_endpoint",
        lambda model: (f"{brain.OMNIROUTE}/v1/chat/completions", {}, model),
    )
    monkeypatch.setattr(brain, "_tools", lambda own_browser=True: [])
    monkeypatch.setattr(brain, "_say_route", lambda *args: None)
    monkeypatch.setattr(brain.httpx, "stream", fake_stream)

    chunks, result = _exhaust(brain._chat_stream([{"role": "user", "content": "Hola"}]))

    assert chunks == []
    assert result["content"] == ""
    assert seen == [(f"{brain.OMNIROUTE}/v1/chat/completions", 9.0)]
