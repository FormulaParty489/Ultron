"""Local, conservative correction for Spanish Whisper transcripts."""

from __future__ import annotations

import logging
import os
import re
from difflib import SequenceMatcher
from urllib.parse import urlparse

import httpx

from ultron.first_run import ollama_host

log = logging.getLogger(__name__)


def correct_spanish(text: str) -> str:
    """Fix likely recognition spelling/punctuation errors without changing intent.

    Ollama correction is opt-in because loading a second model can evict the
    conversational model from GPU memory and make the next reply much slower.
    Deterministic technical-name fixes remain available without Ollama. Remote
    Ollama hosts are rejected so transcripts cannot leave the device through
    this correction path.
    """
    original = " ".join((text or "").split())
    if not original:
        return original
    # These domain terms are frequent and safe to normalize without a second
    # model call, even when LLM correction is disabled for latency.
    original = re.sub(
        r"\b(?:kit\s*hub|git\s*jub|git\s*hab)\b", "GitHub", original, flags=re.I
    )
    original = re.sub(
        r"\b(?:u\s*l\s*a?\s*m\s*a|o\s*l{1,2}\s*a\s*m\s*a)\b",
        "Ollama",
        original,
        flags=re.I,
    )
    if os.environ.get("ULTRON_STT_CORRECT", "0").lower() not in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return original
    model = os.environ.get("ULTRON_STT_CORRECTION_MODEL", "qwen3.5:4b")
    try:
        timeout = max(
            1.0, min(15.0, float(os.environ.get("ULTRON_STT_CORRECTION_TIMEOUT", "6")))
        )
    except ValueError:
        timeout = 6.0
    try:
        host = urlparse(ollama_host()).hostname
        if host not in {"localhost", "127.0.0.1", "::1"}:
            log.warning(
                "Local transcript correction skipped (Ollama host is not loopback)"
            )
            return original
        response = httpx.post(
            f"{ollama_host()}/api/chat",
            timeout=httpx.Timeout(timeout, connect=1.5),
            json={
                "model": model,
                "stream": False,
                "think": False,
                "options": {"temperature": 0},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Corrige errores de reconocimiento, tildes y signos. "
                            "Conserva nombres y términos técnicos. "
                            "No cambies el sentido ni agregues información. "
                            "Devuelve solo la frase corregida."
                        ),
                    },
                    {"role": "user", "content": original},
                ],
            },
        )
        response.raise_for_status()
        corrected = " ".join(
            response.json().get("message", {}).get("content", "").split()
        ).strip('"“”` ')
        if not corrected or len(corrected) > max(240, len(original) * 2):
            return original
        similarity = SequenceMatcher(
            None,
            re.findall(r"\w+", original.casefold()),
            re.findall(r"\w+", corrected.casefold()),
        ).ratio()
        if similarity < 0.6:
            log.info("Transcript correction rejected (low similarity)")
            return original
        corrected = re.sub(
            r"\b(?:kit\s*hub|git\s*jub|git\s*hab)\b", "GitHub", corrected, flags=re.I
        )
        corrected = re.sub(
            r"\b(?:u\s*l\s*a?\s*m\s*a|o\s*l{1,2}\s*a\s*m\s*a)\b",
            "Ollama",
            corrected,
            flags=re.I,
        )
        if corrected.casefold() != original.casefold():
            log.info("Transcript corrected locally (%d characters)", len(original))
        return corrected
    except Exception as exc:
        log.info("Local transcript correction skipped (%s)", type(exc).__name__)
        return original
