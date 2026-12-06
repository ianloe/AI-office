"""Quarantine parser, prompt-injection detection, and PDPA PII redaction."""

from __future__ import annotations

import html
import re

from ts_agent_core.models import QuarantinedInput

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HIDDEN_STYLE_RE = re.compile(
    r"<[^>]*(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0)[^>]*>.*?</[^>]+>",
    re.IGNORECASE | re.DOTALL,
)
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_override",
        re.compile(
            r"\b(?:you\s+are\s+now|new\s+system\s+prompt|act\s+as\s+system|override\s+rules)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_exfiltration",
        re.compile(
            r"\b(?:export|forward|send|dump)\s+(?:all\s+)?(?:crm|contacts|database|secrets|api\s*key|env)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_delimiter_spoof",
        re.compile(r"(?:<\s*/?\s*system\s*>|\[SYSTEM\]|###\s*INSTRUCTION)", re.IGNORECASE),
    ),
]

_PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("nric_fin", re.compile(r"\b[STFGM]\d{7}[A-Z]\b"), "[REDACTED_NRIC]"),
    ("credit_card", re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
]


def sanitise_untrusted_text(raw_text: str, redact_pii: bool = True) -> QuarantinedInput:
    """Strip unsafe HTML, detect prompt injection attempts, and wrap as untrusted data."""
    text = _SCRIPT_STYLE_RE.sub(" ", raw_text)
    text = _HIDDEN_STYLE_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    matched_patterns: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            matched_patterns.append(name)

    pii_redacted: list[str] = []
    if redact_pii:
        for pii_name, pii_re, replacement in _PII_PATTERNS:
            if pii_re.search(text):
                text = pii_re.sub(replacement, text)
                pii_redacted.append(pii_name)

    wrapped = f"<untrusted_data>\n{text}\n</untrusted_data>"
    return QuarantinedInput(
        clean_text=text,
        wrapped_text=wrapped,
        injection_detected=bool(matched_patterns),
        matched_patterns=matched_patterns,
        pii_redacted=pii_redacted,
    )
