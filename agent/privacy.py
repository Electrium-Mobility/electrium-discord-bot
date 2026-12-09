"""Strip obvious personal data and secrets before a question is sent or stored."""

from __future__ import annotations

import re

# Order matters: secrets first, so their digits aren't caught by the number rules.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[MNO][A-Za-z\d_-]{23,}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,}\b"), "[token]"),  # Discord bot token
    (re.compile(r"\b(?:sk|ol_api|ghp|gho|xox[bp])[-_][A-Za-z\d_-]{16,}\b"), "[key]"),          # API keys
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"(?<![\w/])\d{8}(?![\w/])"), "[number]"),  # 8-digit student numbers
]

_PHONE_CANDIDATE = re.compile(r"(?<![\w/:])\+?\(?\d[\d ().-]{8,}\d(?![\w/:])")
_DATE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}")


def _phone(match: re.Match[str]) -> str:
    """10-15 digits, and not a date like 2026-10-30 18 (people ask about dates)."""
    text = match.group(0)
    digits = sum(c.isdigit() for c in text)
    if 10 <= digits <= 15 and not _DATE.search(text):
        return "[phone]"
    return text

PRIVACY_NOTE = (
    "-# Questions are sent to an AI service and kept for {days} days to improve the "
    "assistant. Please don't share personal info like your student number or phone."
)


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS[:3]:  # tokens, keys, emails
        text = pattern.sub(replacement, text)
    text = _PHONE_CANDIDATE.sub(_phone, text)
    for pattern, replacement in _PATTERNS[3:]:  # student numbers
        text = pattern.sub(replacement, text)
    return text
