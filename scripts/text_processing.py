from __future__ import annotations

import html
import re
from typing import Any


EMPTY_MARKERS = {"", "n/a", "na", "none", "null"}
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
URL_PATTERN = re.compile(
    r"(?i)\b(?:https?://|www\.)[^\s<>\"']+"
    r"|\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s<>\"']+|[?#][^\s<>\"']*)"
)
PHONE_PATTERN = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[ .-]?)?(?:(?:\(\d{2,4}\)|\d{2,4})[ .-]?)?\d{3,4}[ .-]\d{4}(?!\w)"
    r"|(?<!\w)\+?\d{10,15}(?!\w)"
)


def normalize_text(*values: Any) -> tuple[str, int, int, int]:
    parts: list[str] = []
    email_count = 0
    url_count = 0
    phone_count = 0
    for value in values:
        if value is None:
            continue
        text = html.unescape(str(value)).strip()
        if text.casefold() in EMPTY_MARKERS:
            continue
        text, emails = EMAIL_PATTERN.subn(" ", text)
        email_count += emails
        text, urls = URL_PATTERN.subn(" ", text)
        url_count += urls
        while True:
            text, phones = PHONE_PATTERN.subn(" ", text)
            phone_count += phones
            if not phones:
                break
        parts.append(text)

    normalized = re.sub(r"\s+", " ", " ".join(parts)).strip()
    while True:
        normalized, phones = PHONE_PATTERN.subn(" ", normalized)
        phone_count += phones
        if not phones:
            break
        normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized, email_count, url_count, phone_count
