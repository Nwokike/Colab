"""Credentials must never survive into a user-visible log line."""

from __future__ import annotations

import logging

from core.log_redaction import RedactingFormatter, redact


def test_colab_runtime_proxy_token_in_a_url_is_masked():
    text = (
        "Creating PTY terminal via POST "
        "https://8080-m.example.dev/api/terminals"
        "?colab-runtime-proxy-token=SECRET-PROXY-TOKEN"
    )
    masked = redact(text)
    assert "SECRET-PROXY-TOKEN" not in masked
    assert "colab-runtime-proxy-token=[redacted]" in masked


def test_headers_and_oauth_fields_are_masked():
    for text, secret in (
        ("X-Colab-Runtime-Proxy-Token: SECRET-HEADER", "SECRET-HEADER"),
        ("Authorization: Bearer SECRET-BEARER-123", "SECRET-BEARER-123"),
        ('{"refresh_token": "SECRET-REFRESH"}', "SECRET-REFRESH"),
        ("client_secret=SECRET-CLIENT", "SECRET-CLIENT"),
        ("code_verifier=SECRET-VERIFIER", "SECRET-VERIFIER"),
        ("access_token=SECRET-ACCESS", "SECRET-ACCESS"),
        ("Cookie: session=SECRET-COOKIE", "SECRET-COOKIE"),
    ):
        masked = redact(text)
        assert secret not in masked, masked
        assert "[redacted]" in masked, masked


def test_quoted_dict_reprs_do_not_leak_headers():
    """A logged headers dict prints quoted keys: {'Authorization': '…'}."""
    for text, secret in (
        ("{'x-colab-runtime-proxy-token': 'SECRET-DICT-TOKEN'}", "SECRET-DICT-TOKEN"),
        ('{"X-Colab-Runtime-Proxy-Token": "SECRET-DICT-TOKEN2"}', "SECRET-DICT-TOKEN2"),
        ("{'Authorization': 'Bearer SECRET-DICT-BEARER'}", "SECRET-DICT-BEARER"),
        ("{'Cookie': 'session=SECRET-DICT-COOKIE'}", "SECRET-DICT-COOKIE"),
    ):
        masked = redact(text)
        assert secret not in masked, masked
        assert "[redacted]" in masked, masked


def test_oauth_url_parameters_are_masked():
    text = "https://accounts.google.com/o/oauth2/auth?code=SECRET-CODE&state=SECRET-STATE"
    masked = redact(text)
    assert "SECRET-CODE" not in masked
    assert "SECRET-STATE" not in masked
    assert "code=[redacted]" in masked
    assert "state=[redacted]" in masked


def test_package_names_that_contain_token_are_not_redacted():
    text = "tiktoken==0.7.0 and tokenizers==0.21.0"
    assert redact(text) == text


def test_redacting_formatter_masks_the_rendered_record():
    record = logging.LogRecord(
        "colab",
        logging.INFO,
        __file__,
        1,
        "request %s",
        ("https://x/api/terminals?colab-runtime-proxy-token=SECRET",),
        None,
    )
    rendered = RedactingFormatter("%(message)s").format(record)
    assert "SECRET" not in rendered
    assert "colab-runtime-proxy-token=[redacted]" in rendered
