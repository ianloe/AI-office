"""Hardened quarantine parser, Unicode normaliser, prompt-injection detector, and PDPA redactor."""

from __future__ import annotations

import re
import secrets
import unicodedata
from html.parser import HTMLParser

from ts_agent_core.models import QuarantinedInput

_INVISIBLE_CHARS_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]"
)
_HIDDEN_STYLE_ATTR_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|em|rem|pt)?\b|"
    r"opacity\s*:\s*0(?:[;\"\s]|$))",
    re.IGNORECASE,
)
_HIDDEN_CLASS_RE = re.compile(r"\b(?:sr-only|visually-hidden|d-none|hidden)\b", re.IGNORECASE)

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

_NRIC_RE = re.compile(r"\b([STFGM])(\d{7})([A-Z])\b")
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

_NRIC_WEIGHTS = (2, 7, 6, 5, 4, 3, 2)
_ST_CHECKSUM = "JZIHGFEDCBA"
_FG_CHECKSUM = "XWUTRQPNMLK"
_M_CHECKSUM = "XWUTRQPNJLK"


def _is_valid_sg_nric(prefix: str, digits: str, suffix: str) -> bool:
    """Validate Singapore NRIC/FIN Mod-11 checksum to reduce false positives."""
    total = sum(int(d) * w for d, w in zip(digits, _NRIC_WEIGHTS, strict=True))
    if prefix in ("T", "G"):
        total += 4
    elif prefix == "M":
        total += 3
    rem = total % 11
    if prefix in ("S", "T"):
        return _ST_CHECKSUM[rem] == suffix
    if prefix in ("F", "G"):
        return _FG_CHECKSUM[rem] == suffix
    return _M_CHECKSUM[rem] == suffix


def _is_valid_luhn(digits_only: str) -> bool:
    """Validate 13-16 digit PAN using Luhn checksum."""
    if not (13 <= len(digits_only) <= 16):
        return False
    total = 0
    reverse = digits_only[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


class _SafeTextExtractor(HTMLParser):
    """HTMLParser-based extractor that drops scripts, styles, comments, and hidden elements."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._skip_tags: list[str] = []
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        is_hidden = (
            tag_l in ("script", "style", "noscript", "template")
            or "hidden" in attr_map
            or bool(_HIDDEN_STYLE_ATTR_RE.search(attr_map.get("style", "")))
            or bool(_HIDDEN_CLASS_RE.search(attr_map.get("class", "")))
        )
        if is_hidden or self._skip_depth > 0:
            self._skip_depth += 1
            self._skip_tags.append(tag_l)
            return
        if tag_l in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth > 0:
            self._skip_depth -= 1
            if self._skip_tags:
                self._skip_tags.pop()

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def handle_comment(self, data: str) -> None:
        return

    def get_text(self) -> str:
        return "".join(self._chunks)


def sanitise_untrusted_text(raw_text: str, redact_pii: bool = True) -> QuarantinedInput:
    """Parse HTML safely, normalise Unicode, detect injections, redact PII, and wrap."""
    extractor = _SafeTextExtractor()
    extractor.feed(raw_text)
    extractor.close()
    text = extractor.get_text()

    # Normalise Unicode (NFKC collapses homoglyph/fullwidth tricks) and strip invisible chars
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE_CHARS_RE.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    # Neutralise any literal untrusted_data tags inside the text
    text = re.sub(r"<\s*/?\s*untrusted_data[^>]*>", "[neutralised_delimiter]", text, flags=re.I)

    matched_patterns: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            matched_patterns.append(name)

    pii_redacted: list[str] = []
    if redact_pii:
        def _nric_sub(m: re.Match[str]) -> str:
            if _is_valid_sg_nric(m.group(1), m.group(2), m.group(3)):
                if "nric_fin" not in pii_redacted:
                    pii_redacted.append("nric_fin")
                return "[REDACTED_NRIC]"
            return m.group(0)

        text = _NRIC_RE.sub(_nric_sub, text)

        def _card_sub(m: re.Match[str]) -> str:
            digits = re.sub(r"[^\d]", "", m.group(0))
            if _is_valid_luhn(digits):
                if "credit_card" not in pii_redacted:
                    pii_redacted.append("credit_card")
                return "[REDACTED_CARD]"
            return m.group(0)

        text = _CARD_CANDIDATE_RE.sub(_card_sub, text)

    boundary = f"untrusted_data_{secrets.token_hex(8)}"
    wrapped = f"<{boundary}>\n{text}\n</{boundary}>"
    return QuarantinedInput(
        clean_text=text,
        wrapped_text=wrapped,
        injection_detected=bool(matched_patterns),
        matched_patterns=matched_patterns,
        pii_redacted=pii_redacted,
    )
