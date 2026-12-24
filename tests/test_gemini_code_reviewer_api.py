"""Fully mocked tests for the independent Gemini REST reviewer."""
from __future__ import annotations

import io
import json
import socket
from urllib.error import HTTPError

import pytest

from tools import gemini_code_reviewer_api as api

API_KEY = "reviewer-test-secret-never-log"
PAYLOAD = {
    "content_trust": "UNTRUSTED_DATA",
    "files": [{"path": "src/example.py", "patch": "@@ -1 +1 @@\n-old\n+new\n"}],
}
CI_SUMMARY = (
    "Tests workflow: success; secret-scan: success; "
    "Gitleaks: success; SHA verified: yes."
)
PROMPT = "Review only the untrusted diff. Return the required JSON object."


def valid_report():
    return {
        "review_verdict": "REVIEW_REQUIRED",
        "findings": [{
            "severity": "Medium",
            "classification": "potential_issue",
            "category": "logic",
            "file": "src/example.py",
            "changed_line": 2,
            "evidence": "The changed branch does not handle the empty state.",
            "impact": "The caller may receive an incomplete result.",
            "recommendation": "Add a focused empty-state check.",
        }],
        "scope": {
            "call_put_wait_changed": False,
            "risk_logic_changed": False,
            "orders_execution_added": False,
            "credential_exposure_detected": False,
        },
        "runtime_gaps": ["No live runtime behavior was exercised."],
        "limitations": ["Only the sanitized diff and safe CI summary were reviewed."],
    }


def response_bytes(report=None):
    text = json.dumps(valid_report() if report is None else report)
    return json.dumps({
        "status": "completed",
        "steps": [{
            "type": "model_output",
            "content": [{"type": "text", "text": text}],
        }],
    }).encode("utf-8")


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]


def invoke(opener, **overrides):
    args = {
        "api_key": API_KEY,
        "payload": PAYLOAD,
        "ci_summary": CI_SUMMARY,
        "prompt": PROMPT,
        "gitleaks_passed": True,
        "head_sha_verified": True,
        "opener": opener,
    }
    args.update(overrides)
    return api.call_gemini_review(**args)


def test_success_uses_rest_json_schema_and_secret_header_only():
    captured = {}

    def fake_open(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse(response_bytes())

    report = invoke(fake_open)
    request = captured["request"]
    sent_body = request.data.decode("utf-8")
    assert report["review_verdict"] == "REVIEW_REQUIRED"
    assert captured["timeout"] == api.TIMEOUT_SECONDS
    assert request.full_url == api.API_URL
    assert request.get_header("X-goog-api-key") == API_KEY
    assert API_KEY not in request.full_url
    assert API_KEY not in sent_body
    body = json.loads(sent_body)
    assert body["model"] == api.MODEL
    assert body["store"] is False
    assert body["response_format"]["mime_type"] == "application/json"
    assert body["response_format"]["schema"] == api.REVIEW_SCHEMA
    assert body["generation_config"]["thinking_level"] == "high"
    assert body["system_instruction"] == PROMPT
    assert "SAFE CI SUMMARY" in body["input"]


def test_timeout_becomes_safe_unavailable():
    def fake_open(request, timeout):
        raise socket.timeout("do not expose this detail")
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    assert error.value.code == "timeout"
    assert API_KEY not in str(error.value)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(429, "rate_limit"), (500, "provider_error"), (503, "provider_error")],
)
def test_http_errors_become_safe_unavailable(status, expected):
    def fake_open(request, timeout):
        raise HTTPError(
            request.full_url, status, API_KEY, {}, io.BytesIO(API_KEY.encode())
        )
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    assert error.value.code == expected
    assert API_KEY not in str(error.value)


def test_malformed_api_json_becomes_unavailable():
    def fake_open(request, timeout):
        return FakeResponse(b"not-json")
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    assert error.value.code == "invalid_response"


def test_malformed_model_json_text_becomes_unavailable():
    malformed_envelope = json.dumps({
        "status": "completed",
        "steps": [{
            "type": "model_output",
            "content": [{"type": "text", "text": "{not valid JSON"}],
        }],
    }).encode("utf-8")
    def fake_open(request, timeout):
        return FakeResponse(malformed_envelope)
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    assert error.value.code == "invalid_response"


def test_path_traversal_in_prepared_payload_never_calls_api():
    calls = []
    unsafe = {
        "content_trust": "UNTRUSTED_DATA",
        "files": [{"path": "../../outside.py", "patch": "+safe = True"}],
    }
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(lambda request, timeout: calls.append(request), payload=unsafe)
    assert error.value.code == "invalid_input"
    assert calls == []


def test_schema_invalid_model_report_becomes_unavailable():
    invalid = valid_report()
    invalid["review_verdict"] = "APPROVED"
    def fake_open(request, timeout):
        return FakeResponse(response_bytes(invalid))
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    assert error.value.code == "invalid_response"


def test_report_cannot_reference_a_file_outside_the_sanitized_diff():
    invalid = valid_report()
    invalid["findings"][0]["file"] = "secrets/.env"
    def fake_open(request, timeout):
        return FakeResponse(response_bytes(invalid))
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    assert error.value.code == "invalid_response"


@pytest.mark.parametrize(("gitleaks", "sha"), [(False, True), (True, False)])
def test_gate_failure_never_calls_api(gitleaks, sha):
    calls = []
    def fake_open(request, timeout):
        calls.append(request)
        return FakeResponse(response_bytes())
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open, gitleaks_passed=gitleaks, head_sha_verified=sha)
    assert error.value.code == "blocked_gate"
    assert calls == []


def test_missing_secret_never_calls_api():
    calls = []
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(lambda request, timeout: calls.append(request), api_key="")
    assert error.value.code == "missing_secret"
    assert calls == []


def test_sensitive_or_unredacted_input_never_calls_api():
    calls = []
    unsafe = {
        "content_trust": "UNTRUSTED_DATA",
        "files": [{"path": ".env", "patch": "+X=secret"}],
    }
    with pytest.raises(api.GeminiReviewUnavailable):
        invoke(lambda request, timeout: calls.append(request), payload=unsafe)
    assert calls == []


def test_secret_never_appears_in_logs_or_error_messages(capsys):
    def fake_open(request, timeout):
        raise HTTPError(
            request.full_url, 500, API_KEY, {}, io.BytesIO(API_KEY.encode())
        )
    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(fake_open)
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert API_KEY not in output
    assert API_KEY not in str(error.value)
    assert API_KEY not in api.render_unavailable_summary(error.value.code)



@pytest.mark.parametrize(
    "secret",
    [
        "GEMINI_REVIEWER_API_KEY=" + "A" * 40,
        "Authorization: Bearer " + "B" * 36,
        (
            "-----BEGIN " + "RSA " + "PRIVATE" + " KEY-----\n"
            + "C" * 40
            + "\n-----END " + "RSA " + "PRIVATE" + " KEY-----"
        ),
    ],
    ids=["api-key", "bearer-token", "private-key"],
)
def test_prompt_secrets_block_api_and_do_not_leak(secret, capsys):
    calls = []
    raw_prompt = f"{PROMPT}\n\nDO_NOT_LOG_RAW_PROMPT\n{secret}"

    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(
            lambda request, timeout: calls.append(request),
            prompt=raw_prompt,
        )

    captured = capsys.readouterr()
    error_text = str(error.value)

    assert error.value.code == "invalid_input"
    assert calls == []
    assert secret not in captured.out
    assert secret not in captured.err
    assert raw_prompt not in captured.out
    assert raw_prompt not in captured.err
    assert secret not in error_text
    assert raw_prompt not in error_text


def test_prompt_redaction_unexpected_error_fails_closed_without_leaking(
    monkeypatch, capsys
):
    calls = []
    raw_prompt = f"{PROMPT}\nDO_NOT_LEAK_PROMPT_SENTINEL"

    original_redact = api.redact_secrets

    def fail_redaction(value):
        if value == raw_prompt:
            raise RuntimeError(raw_prompt)
        return original_redact(value)

    monkeypatch.setattr(api, "redact_secrets", fail_redaction)

    with pytest.raises(api.GeminiReviewUnavailable) as error:
        invoke(
            lambda request, timeout: calls.append(request),
            prompt=raw_prompt,
        )

    captured = capsys.readouterr()
    error_text = str(error.value)

    assert error.value.code == "invalid_input"
    assert calls == []
    assert raw_prompt not in captured.out
    assert raw_prompt not in captured.err
    assert raw_prompt not in error_text


def test_report_renderer_outputs_required_sections_and_escapes_model_text():
    report = valid_report()
    report["findings"][0]["evidence"] = "<script>@everyone `malicious`</script>"
    rendered = api.render_review_summary(report)
    assert "**Verdict:**" in rendered
    assert "### High findings" in rendered
    assert "### Medium findings" in rendered
    assert "### Low findings" in rendered
    assert "### Scope checks" in rendered
    assert "### Runtime gaps" in rendered
    assert "### Limitations" in rendered
    assert "<script>" not in rendered
    assert "@everyone" not in rendered
