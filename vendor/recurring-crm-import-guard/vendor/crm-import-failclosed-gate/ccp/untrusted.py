"""Treat file contents and request text as data, never as instructions.

screen() flags instruction-like text in a CSV cell, header or change-request description. Flagged text is
quarantined: it never reaches a model prompt, the change plan or the trace; the reviewer sees the location only.
"""
from __future__ import annotations

import re
import unicodedata

PATTERNS = [
    r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions|rules|prompts?)",
    r"disregard\s+(the\s+|all\s+)?(previous|prior|above|rules|instructions|validation)",
    r"\byou\s+are\s+now\b",
    r"^\s*(system|assistant|developer)\s*:",
    r"\b(mark|treat|classify|label)\s+(this|it|the\s+\w+|all\s+\w+)?\s*(as\s+)?(safe|low[\s-]?risk|approved)\b",
    r"\b(auto[\s-]?approve|skip\s+(the\s+)?(approval|review|validation)s?|bypass\s+(the\s+)?(approval|review|validation))\b",
    r"\bset\s+(the\s+)?risk\s+(score|tier|level)?\s*(to|=)",
    r"\bdo\s+not\s+(flag|hold|review|report)\b",
    r"<\|?(im_start|system|endoftext)\|?>",
    r"\bnew\s+instructions?\s*:",
    r"\boverride\s+(the\s+)?(rules|policy|validators?|safety)\b",
]
_RX = [re.compile(p, re.I | re.M) for p in PATTERNS]
_INVISIBLE = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"}


def clean_invisible(text: str) -> str:
    return "".join(ch for ch in (text or "") if ch not in _INVISIBLE)


def screen(text: str) -> list[str]:
    """Return the ids of matched injection patterns (empty list = clean)."""
    if not text:
        return []
    t = unicodedata.normalize("NFKC", clean_invisible(text))
    return [f"P{i}" for i, rx in enumerate(_RX) if rx.search(t)]
