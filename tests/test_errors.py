"""Error parsing, redaction, and how results are rendered."""

from __future__ import annotations

import json

import pytest

from qlik_admin_mcp.errors import (
    AuthRequiredError,
    ConfigError,
    QlikApiError,
    TransportError,
    format_error,
    format_success,
    redact,
    register_secret,
)


def test_error_envelope_is_parsed():
    exc = QlikApiError.from_response(
        status=403,
        headers={"Qlik-Request-Id": "req-abc123"},
        text=json.dumps(
            {"errors": [{"code": "SPACES-9", "title": "Forbidden", "detail": "no access"}]}
        ),
        method="GET",
        path="/api/v1/spaces",
    )
    assert (exc.status, exc.code, exc.title, exc.detail) == (
        403,
        "SPACES-9",
        "Forbidden",
        "no access",
    )
    assert exc.request_id == "req-abc123"


def test_multiple_errors_are_counted():
    exc = QlikApiError.from_response(
        status=400,
        headers={},
        text=json.dumps({"errors": [{"detail": "first"}, {"detail": "second"}]}),
        method="POST",
        path="/x",
    )
    assert "+1 more" in exc.detail


def test_request_id_falls_back_to_x_request_id():
    exc = QlikApiError.from_response(
        status=500, headers={"x-request-id": "xyz"}, text="", method="GET", path="/x"
    )
    assert exc.request_id == "xyz"


def test_oauth_error_shape():
    exc = QlikApiError.from_response(
        status=400,
        headers={},
        text=json.dumps({"error": "invalid_request", "error_description": "bad body"}),
        method="POST",
        path="/x",
    )
    assert exc.code == "invalid_request"
    assert exc.detail == "bad body"


def test_non_json_body_is_truncated():
    exc = QlikApiError.from_response(
        status=500, headers={}, text="x" * 5000, method="GET", path="/x"
    )
    assert len(exc.detail) == 2000


def test_format_error_has_status_summary_and_next_step():
    exc = QlikApiError.from_response(
        status=404,
        headers={},
        text=json.dumps({"errors": [{"title": "Not found", "detail": "no such app"}]}),
        method="GET",
        path="/api/v1/apps/x",
    )
    lines = format_error(exc).splitlines()
    assert lines[0] == "Error 404 on GET /api/v1/apps/x"
    assert lines[1] == "Not found: no such app"
    assert lines[2].startswith("Next: ")
    assert "cannot see this resource" in lines[2]


@pytest.mark.parametrize(
    "status,needle",
    [
        (400, "https://qlik.dev/apis/rest/"),
        (401, "qlikcloud_login"),
        (403, "cannot elevate"),
        (404, "cannot see this resource"),
        (409, "conflicting state"),
        (429, "Rate limited"),
        (503, "server error"),
    ],
)
def test_next_step_per_status(status, needle):
    exc = QlikApiError.from_response(
        status=status, headers={}, text="", method="GET", path="/x"
    )
    assert needle in format_error(exc)


def test_no_traceback_in_any_formatted_error():
    for exc in (
        QlikApiError.from_response(status=500, headers={}, text="", method="GET", path="/x"),
        TransportError("dns failure"),
        ConfigError("missing things"),
        AuthRequiredError(),
        ValueError("bad path"),
        PermissionError("Blocked: credential endpoint"),
    ):
        assert "Traceback" not in format_error(exc)


def test_regression_body_starting_with_error_is_a_success():
    """Success is decided by HTTP status alone.

    The old implementation branched on raw.startswith("Error"), so a payload like
    this was reported as a failure and the real content thrown away.
    """
    body = "Error log contents: nothing wrong here"
    assert format_success(200, body, None) == body


def test_success_rendering():
    assert format_success(204, "", None) == "(no content)"
    assert format_success(200, "   ", None) == "(no content)"
    assert format_success(200, '{"a": 1}', {"a": 1}) == '{\n  "a": 1\n}'
    assert format_success(200, "plain text", None) == "plain text"


def test_large_non_json_body_is_truncated_with_a_marker():
    rendered = format_success(200, "y" * 150_000, None)
    assert rendered.endswith("chars total]")
    assert len(rendered) < 150_000


def test_unicode_is_not_escaped():
    body = '{"name":"Región"}'
    assert format_success(200, body, {"name": "Región"}) == '{\n  "name": "Región"\n}'


def test_redaction_masks_registered_secrets():
    register_secret("supersecret-token-value")
    assert "supersecret-token-value" not in redact("Authorization: bearer supersecret-token-value")


def test_redaction_masks_json_and_query_shapes():
    assert "abcdefghij" not in redact('{"access_token": "abcdefghij"}')
    assert "abcdefghij" not in redact('{"refresh_token":"abcdefghij"}')
    assert "hunter2xx" not in redact("password=hunter2xx&next=1")


def test_redaction_strips_auth_endpoint_query_strings():
    line = "GET https://t.eu.qlikcloud.com/oauth/authorize?code=SECRETCODE&state=abc"
    masked = redact(line)
    assert "SECRETCODE" not in masked
    assert "state=abc" not in masked


def test_redaction_ignores_short_values():
    """A short registered value would mangle unrelated text."""
    register_secret("abc")
    assert redact("abc is fine") == "abc is fine"


def test_qlik_error_str_is_redacted():
    register_secret("leaky-token-abcdefgh")
    exc = TransportError("failed with token leaky-token-abcdefgh")
    assert "leaky-token-abcdefgh" not in str(exc)
