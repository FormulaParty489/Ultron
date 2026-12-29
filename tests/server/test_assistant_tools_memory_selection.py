"""Tests for query-aware selection of assistant memory context."""

from ultron.server.assistant_tools import memory_facts_for_query


def test_matching_facts_rank_before_unrelated_recent_facts() -> None:
    facts = [
        "User likes action movies",
        "User's preferred editor is Visual Studio Code",
        "User is building a Python code assistant",
    ]

    assert memory_facts_for_query("Help debug my Python assistant", facts) == [
        "User is building a Python code assistant"
    ]


def test_accented_spanish_terms_match_without_accents() -> None:
    facts = ["La ciudad favorita es México", "El usuario usa Python"]

    assert memory_facts_for_query("Que sabes de Mexico?", facts) == [
        "La ciudad favorita es México"
    ]


def test_equal_scores_keep_recent_order_and_limit_is_respected() -> None:
    facts = ["Python project alpha", "Python project beta", "Python project gamma"]

    assert memory_facts_for_query("Python project", facts, limit=2) == facts[:2]


def test_empty_or_unmatched_query_does_not_inject_unrelated_memories() -> None:
    facts = ["User likes action movies", "User uses Python"]

    assert memory_facts_for_query("the and", facts) == []
    assert memory_facts_for_query("weather in Paris", facts) == []


def test_non_positive_limit_returns_no_memories() -> None:
    assert memory_facts_for_query("Python", ["User uses Python"], limit=0) == []
    assert memory_facts_for_query("Python", ["User uses Python"], limit=-1) == []
