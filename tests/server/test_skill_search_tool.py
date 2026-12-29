from types import SimpleNamespace
from unittest.mock import patch

from ultron.server import assistant_tools, ultron_brain


def test_skill_search_is_exposed_to_the_chat_and_prompt():
    assert any(
        tool["function"]["name"] == "skill_search"
        for tool in assistant_tools.TOOLS
    )
    assert "call skill_search" in ultron_brain._GUARD_OUTRO


def test_skill_search_reads_only_configured_sources():
    source = SimpleNamespace(source="hermes", url="")
    resolver = SimpleNamespace(
        sync=lambda: None,
        list_skills=lambda: [
            SimpleNamespace(
                source="hermes",
                name="codex",
                category="coding",
                description="Delegate coding tasks.",
            )
        ],
    )
    with (
        patch(
            "ultron.core.config.load_config",
            return_value=SimpleNamespace(skills=SimpleNamespace(sources=[source])),
        ),
        patch("ultron.cli.skill_cmd._get_resolver", return_value=resolver) as get,
    ):
        result = assistant_tools.run("skill_search", {"query": "coding"}, "help me code")

    get.assert_called_once_with("hermes", url="")
    assert "hermes:codex" in result


def test_skill_search_fails_closed_without_approved_sources():
    with patch(
        "ultron.core.config.load_config",
        return_value=SimpleNamespace(skills=SimpleNamespace(sources=[])),
    ):
        assert "No hay fuentes" in assistant_tools.run(
            "skill_search", {"query": "computer control"}, ""
        )


def test_skill_search_matches_spanish_multiword_capabilities():
    source = SimpleNamespace(source="hermes", url="")
    resolver = SimpleNamespace(
        sync=lambda: None,
        list_skills=lambda: [
            SimpleNamespace(
                source="hermes",
                name="computer-use",
                category="desktop",
                description="Drive desktop apps using screenshots and UI controls.",
            )
        ],
    )
    with (
        patch(
            "ultron.core.config.load_config",
            return_value=SimpleNamespace(skills=SimpleNamespace(sources=[source])),
        ),
        patch("ultron.cli.skill_cmd._get_resolver", return_value=resolver),
    ):
        result = assistant_tools.run(
            "skill_search", {"query": "control de ventanas"}, "Necesito controlar ventanas"
        )

    assert "hermes:computer-use" in result


def test_skill_search_matches_spanish_multiword_capabilities():
    source = SimpleNamespace(source="hermes", url="")
    resolver = SimpleNamespace(
        sync=lambda: None,
        list_skills=lambda: [
            SimpleNamespace(
                source="hermes",
                name="computer-use",
                category="desktop",
                description="Drive desktop apps using screenshots and UI controls.",
            )
        ],
    )
    with (
        patch(
            "ultron.core.config.load_config",
            return_value=SimpleNamespace(skills=SimpleNamespace(sources=[source])),
        ),
        patch("ultron.cli.skill_cmd._get_resolver", return_value=resolver),
    ):
        result = assistant_tools.run(
            "skill_search", {"query": "control de ventanas"}, "Necesito controlar ventanas"
        )

    assert "hermes:computer-use" in result
