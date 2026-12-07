"""Mask credentials before log text reaches a user-visible sink.

The Activity Terminal can be copied and exported, and the desktop build also
mirrors app logs to stderr. A runtime-proxy token in a logged URL is therefore
a real credential leak, not just noise: Colab's ``colab-runtime-proxy-token``
query parameter appears in the terminal client's POST URL, and the OAuth token
JSON carries ``refresh_token`` / ``client_secret``.

``redact`` is deliberately conservative: it keeps the field name and masks the
value, so a log line still says *what* happened without carrying the secret.
"""

from __future__ import annotations

import logging
import re

# Order matters: the specific Colab headers/tokens run before the generic
# bearer rule, and the generic key/value rule runs last.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Colab runtime proxy token, as a query parameter, header, or dict key
    # (a repr prints ``{'x-colab-runtime-proxy-token': '…'}``).
    (
        re.compile(
            r"(?i)([\"']?(?:x-)?colab-runtime-proxy-token[\"']?\s*[=:]\s*[\"']?)"
            r"[^\"'&\s,;}]+"
        ),
        r"\1[redacted]",
    ),
    (
        re.compile(
            r"(?i)([\"']?x-goog-colab-token[\"']?\s*[=:]\s*[\"']?)"
            r"[^\s,;\"'}]+"
        ),
        r"\1[redacted]",
    ),
    # Authorization / cookie headers, including quoted dict keys.
    (
        re.compile(
            r"(?i)([\"']?(?:proxy-)?authorization[\"']?\s*[=:]\s*[\"']?"
            r"(?:bearer|basic)?\s*)[^\s,;\"'}]+"
        ),
        r"\1[redacted]",
    ),
    (
        re.compile(
            r"(?i)([\"']?(?:set-)?cookie[\"']?\s*[=:]\s*[\"']?)[^\r\n\"'}]+"
        ),
        r"\1[redacted]",
    ),
    # OAuth query parameters in an authorization URL. Restricting this to
    # `?`/`&` keeps ordinary Python `code=...` and `state=...` out of it.
    (
        re.compile(
            r"(?i)([?&](?:code_challenge|code_verifier|code|state)=)"
            r"[^&\s\"']+"
        ),
        r"\1[redacted]",
    ),
    # OAuth fields in JSON, dict reprs, or urlencoded bodies. The lookbehind
    # stops `tiktoken==0.7.0` (and similar package names) being treated as a
    # `token=` field.
    (
        re.compile(
            r"(?i)((?<![\w.-])[\"']?(?:access_token|refresh_token|id_token|"
            r"client_secret|code_verifier|token)[\"']?\s*[=:]\s*[\"']?)"
            r"[^\"'&\s,;}]+"
        ),
        r"\1[redacted]",
    ),
    # Free-text bearer/basic credentials anywhere else.
    (
        re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [redacted]",
    ),
)


def redact(text: str) -> str:
    """Return ``text`` with known credential values replaced by ``[redacted]``."""
    if not text:
        return text
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFormatter(logging.Formatter):
    """A formatter that redacts credentials from its final output."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))
