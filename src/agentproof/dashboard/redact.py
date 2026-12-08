"""Secret scrubbing for any free text the dashboard displays (Task 8.6).

Grader reasons and failure rationales are free text; before display they pass
through ``scrub`` which masks common credential shapes. Structured fields
(hashes, ids, enums, counts) are shown as recorded.
"""

from __future__ import annotations

import re

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "assigned_secret",
        re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\s*[:=]\s*[^\s,;]+"),
    ),
)


def scrub(text: str) -> str:
    for name, pattern in SECRET_PATTERNS:
        text = pattern.sub(f"[redacted:{name}]", text)
    return text


def find_secrets(text: str) -> list[str]:
    return [name for name, pattern in SECRET_PATTERNS if pattern.search(text)]
