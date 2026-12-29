"""Ollama fallback stays compatible with Ultron's tool loop."""

from __future__ import annotations

import contextlib
import json

import httpx

from ultron.server import ultron_brain as brain

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "open_file",
            "description": "Open a file the user selected.",
            "parameters": {
                "type": "object",
                "properties": {"number": {"type": "integer"}},
            },
        },
    }
]


def _exhaust(gen):
    chunks = []
    while True:
        try:
            chunks.append(next(gen))
        except StopIteration as stop:
            return chunks, stop.value


def test_local_payload_keeps_tool_history_and_names_tool_results() -> None:
    messages = [
        {"role": "user", "content": "Open file 2"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "open_file", "arguments": '{"number": 2}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "Opened."},
    ]

    payload = brain._local_payload(messages, stream=True, tools=TOOLS)

    assert payload["tools"] == TOOLS
    assert payload["messages"][1]["tool_calls"] == [
        {"function": {"name": "open_file", "arguments": {"number": 2}}}
    ]
    assert payload["messages"][2] == {
        "role": "tool",
        "content": "Opened.",
        "tool_name": "open_file",
    }


def test_local_normalizes_non_streamed_tool_calls(monkeypatch) -> None:
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "open_file",
                                "arguments": {"number": 2},
                            }
                        }
                    ],
                }
            }

    monkeypatch.setattr(brain.httpx, "post", lambda *a, **k: Response())

    result = brain._local([{"role": "user", "content": "Open file 2"}], tools=TOOLS)

    assert result["tool_calls"] == [
        {
            "id": "ollama_0",
            "type": "function",
            "function": {"name": "open_file", "arguments": '{"number": 2}'},
        }
    ]


def test_local_stream_fallback_passes_tools_and_returns_tool_calls(monkeypatch) -> None:
    sent = []
    tool = {"function": {"name": "open_file", "arguments": {"number": 2}}}

    class LocalResponse:
        def raise_for_status(self):
            return None

        def iter_lines(self):
            yield json.dumps(
                {"message": {"content": "", "tool_calls": [tool]}, "done": True}
            )

    @contextlib.contextmanager
    def fake_stream(method, url, *, json, timeout, headers=None):
        sent.append((url, json))
        if url == f"{brain.LOCAL_URL}/api/chat":
            yield LocalResponse()
            return
        raise httpx.ConnectError("mocked OmniRoute outage")

    monkeypatch.setattr(
        brain,
        "_endpoint",
        lambda model: (f"{brain.OMNIROUTE}/v1/chat/completions", {}, model),
    )
    monkeypatch.setattr(brain, "_OMNIROUTE_DOWN_UNTIL", 0.0)
    monkeypatch.setattr(brain, "_tools", lambda own_browser=True: TOOLS)
    monkeypatch.setattr(brain.httpx, "stream", fake_stream)

    chunks, result = _exhaust(
        brain._chat_stream([{"role": "user", "content": "Open file 2"}])
    )

    assert sent[0][0] == f"{brain.OMNIROUTE}/v1/chat/completions"
    assert sent[1][0] == f"{brain.LOCAL_URL}/api/chat"
    assert sent[1][1]["tools"] == TOOLS
    assert chunks == []
    assert result["tool_calls"] == [
        {
            "id": "ollama_0",
            "type": "function",
            "function": {"name": "open_file", "arguments": '{"number": 2}'},
        }
    ]
