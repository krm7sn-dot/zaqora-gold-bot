"""Offline regression tests for the independent Gemini Reviewer workflow."""

import contextlib
import io
import json
import textwrap
import urllib.request
from pathlib import Path

import pytest

WORKFLOW_PATH = (
    Path(__file__).resolve().parents[1]
    / ".github"
    / "workflows"
    / "gemini-code-review.yml"
)

REPOSITORY = "owner/project"
HEAD_SHA = "a" * 40
PR_NUMBER = 47


def _python_step_script(step_name):
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    marker = f"      - name: {step_name}\n"
    step_start = workflow.index(marker)

    next_step = workflow.find("\n      - name:", step_start + len(marker))
    step_end = next_step if next_step != -1 else len(workflow)
    step_text = workflow[step_start:step_end]

    heredoc_marker = "          python - <<'PY'\n"
    code_start = step_text.index(heredoc_marker) + len(heredoc_marker)
    code_end = step_text.index("\n          PY", code_start)

    return textwrap.dedent(step_text[code_start:code_end])


class _FakeResponse:
    def __init__(self, value):
        self.body = json.dumps(value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            return self.body
        return self.body[:size]


def _jobs_response(gitleaks_conclusion="success", job_conclusion="success"):
    return {
        "total_count": 1,
        "jobs": [
            {
                "name": "secret-scan",
                "conclusion": job_conclusion,
                "steps": [
                    {
                        "name": "Gitleaks",
                        "conclusion": gitleaks_conclusion,
                    }
                ],
            }
        ],
    }


def _event(pull_requests):
    return {
        "repository": {"full_name": REPOSITORY},
        "workflow_run": {
            "name": "Tests",
            "event": "pull_request",
            "conclusion": "success",
            "id": 9001,
            "head_sha": HEAD_SHA,
            "pull_requests": pull_requests,
        },
    }


def _pr_candidate(number=PR_NUMBER, head_sha=HEAD_SHA):
    return {
        "number": number,
        "head": {
            "sha": head_sha,
            "repo": {"full_name": "contributor/project"},
        },
        "base": {
            "repo": {"full_name": REPOSITORY},
        },
    }


def _run_gate(monkeypatch, tmp_path, event, response_for_url):
    event_path = tmp_path / "workflow-event.json"
    output_path = tmp_path / "github-output.txt"
    summary_path = tmp_path / "step-summary.md"

    event_path.write_text(json.dumps(event), encoding="utf-8")
    output_path.write_text("", encoding="utf-8")
    summary_path.write_text("", encoding="utf-8")

    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_path))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.setenv("GH_TOKEN", "offline-test-token")

    calls = []

    def fake_urlopen(request, timeout=20):
        url = request.full_url
        calls.append(url)
        return _FakeResponse(response_for_url(url))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    script = _python_step_script("Verify Tests run and Gitleaks gate")
    exit_code = None

    with contextlib.redirect_stdout(io.StringIO()):
        try:
            exec(compile(script, str(WORKFLOW_PATH), "exec"), {"__name__": "__main__"})
        except SystemExit as exc:
            exit_code = exc.code

    return {
        "calls": calls,
        "output": output_path.read_text(encoding="utf-8"),
        "summary": summary_path.read_text(encoding="utf-8"),
        "exit_code": exit_code,
    }


def _pr_snapshot(head_sha):
    return {
        "number": PR_NUMBER,
        "head": {
            "sha": head_sha,
            "repo": {"full_name": "contributor/project"},
        },
        "base": {
            "repo": {"full_name": REPOSITORY},
        },
    }


def _run_prepare(monkeypatch, tmp_path, final_sha, pre_ai_sha=None, payload_available=True):
    import tools.gemini_code_reviewer as reviewer_engine

    summary_path = tmp_path / "prepare-summary.md"
    summary_path.write_text("", encoding="utf-8")

    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.setenv("GH_TOKEN", "offline-test-token")
    monkeypatch.setenv("PR_NUMBER", str(PR_NUMBER))
    monkeypatch.setenv("EXPECTED_HEAD_SHA", HEAD_SHA)
    monkeypatch.setenv("GEMINI_REVIEWER_API_KEY", "offline-mock-key")

    file_page = [
        {
            "filename": "src/example.py",
            "status": "modified",
            "patch": "@@ -1 +1 @@\n-old_value\n+new_value\n",
        }
    ]

    snapshots = [
        _pr_snapshot(HEAD_SHA),
        _pr_snapshot(final_sha),
        _pr_snapshot(pre_ai_sha or final_sha),
    ]
    calls = []
    prepare_calls = []

    def fake_prepare(files, *, gitleaks_passed, **kwargs):
        prepare_calls.append(
            {
                "files": files,
                "gitleaks_passed": gitleaks_passed,
            }
        )
        if not payload_available:
            return None
        return {
            "status": "ready",
            "files": [{"path": "src/example.py", "patch": "sanitized"}],
            "omitted_file_count": 0,
        }

    monkeypatch.setattr(
        reviewer_engine,
        "prepare_review_payload",
        fake_prepare,
    )

    pull_url = (
        f"https://api.github.com/repos/{REPOSITORY}/pulls/{PR_NUMBER}"
    )

    def fake_urlopen(request, timeout=30):
        url = request.full_url
        calls.append(url)

        if url == pull_url:
            if not snapshots:
                raise AssertionError("Unexpected extra PR metadata request.")
            return _FakeResponse(snapshots.pop(0))

        if url == f"{pull_url}/files?per_page=100&page=1":
            return _FakeResponse(file_page)

        raise AssertionError(f"Unexpected API request in offline test: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    import tools.gemini_code_reviewer_api as reviewer_api
    gemini_calls = []
    monkeypatch.setattr(
        reviewer_api, "call_gemini_review",
        lambda **kwargs: (gemini_calls.append(kwargs) or {"mock": True}),
    )
    monkeypatch.setattr(reviewer_api, "render_review_summary", lambda report: "## MOCK REVIEW\n")
    monkeypatch.setattr(reviewer_api, "render_unavailable_summary", lambda reason: f"REVIEW_UNAVAILABLE: {reason}\n")

    script = _python_step_script("Fetch and sanitize PR changes")
    exit_code = None

    with contextlib.redirect_stdout(io.StringIO()):
        try:
            exec(compile(script, str(WORKFLOW_PATH), "exec"), {"__name__": "__main__"})
        except SystemExit as exc:
            exit_code = exc.code

    return {
        "calls": calls,
        "prepare_calls": prepare_calls,
        "gemini_calls": gemini_calls,
        "summary": summary_path.read_text(encoding="utf-8"),
        "exit_code": exit_code,
    }


def test_fork_pr_is_resolved_when_workflow_run_pull_requests_is_empty(
    monkeypatch,
    tmp_path,
):
    association_url_part = f"/commits/{HEAD_SHA}/pulls?"

    def response_for_url(url):
        if "/actions/runs/9001/jobs?" in url:
            return _jobs_response()
        if association_url_part in url:
            return [_pr_candidate()]
        raise AssertionError(f"Unexpected API request: {url}")

    result = _run_gate(
        monkeypatch,
        tmp_path,
        _event([]),
        response_for_url,
    )

    assert "passed=true" in result["output"]
    assert f"pr_number={PR_NUMBER}" in result["output"]
    assert f"expected_head_sha={HEAD_SHA}" in result["output"]
    assert any(association_url_part in url for url in result["calls"])


def test_multiple_matching_pr_candidates_fail_closed(monkeypatch, tmp_path):
    association_url_part = f"/commits/{HEAD_SHA}/pulls?"

    def response_for_url(url):
        if "/actions/runs/9001/jobs?" in url:
            return _jobs_response()
        if association_url_part in url:
            return [
                _pr_candidate(number=PR_NUMBER),
                _pr_candidate(number=PR_NUMBER + 1),
            ]
        raise AssertionError(f"Unexpected API request: {url}")

    result = _run_gate(
        monkeypatch,
        tmp_path,
        _event([]),
        response_for_url,
    )

    assert "passed=false" in result["output"]
    assert "passed=true" not in result["output"]
    assert "single trustworthy pull request" in result["summary"]
    assert not any("/files?" in url for url in result["calls"])


def test_changed_head_sha_after_file_pagination_blocks_payload(
    monkeypatch,
    tmp_path,
):
    result = _run_prepare(monkeypatch, tmp_path, final_sha="b" * 40)

    assert result["exit_code"] == 1
    assert "STALE_PR_HEAD" in result["summary"]
    assert "Payload preparation: NOT attempted" in result["summary"]
    assert result["prepare_calls"] == []
    assert result["gemini_calls"] == []
    assert len(result["calls"]) == 3
    assert "/files?per_page=100&page=1" in result["calls"][1]


def test_stable_head_sha_allows_payload_preparation(monkeypatch, tmp_path):
    result = _run_prepare(monkeypatch, tmp_path, final_sha=HEAD_SHA)

    assert result["exit_code"] is None
    assert len(result["prepare_calls"]) == 1
    assert result["prepare_calls"][0]["gitleaks_passed"] is True
    assert result["prepare_calls"][0]["files"][0]["path"] == "src/example.py"
    assert len(result["gemini_calls"]) == 1
    assert result["gemini_calls"][0]["gitleaks_passed"] is True
    assert result["gemini_calls"][0]["head_sha_verified"] is True
    assert "Post-pagination SHA verification: PASSED" in result["summary"]
    assert "Preparation status: READY" in result["summary"]
    assert len(result["calls"]) == 4
    assert result["calls"][0].endswith(f"/pulls/{PR_NUMBER}")
    assert "/files?per_page=100&page=1" in result["calls"][1]
    assert result["calls"][2].endswith(f"/pulls/{PR_NUMBER}")
    assert result["calls"][3].endswith(f"/pulls/{PR_NUMBER}")


def test_sanitization_failure_blocks_gemini(monkeypatch, tmp_path):
    result = _run_prepare(
        monkeypatch, tmp_path, final_sha=HEAD_SHA, payload_available=False
    )
    assert result["exit_code"] == 1
    assert "REVIEW_UNAVAILABLE" in result["summary"]
    assert result["gemini_calls"] == []


def test_sha_change_immediately_before_gemini_blocks_external_call(monkeypatch, tmp_path):
    result = _run_prepare(
        monkeypatch, tmp_path, final_sha=HEAD_SHA, pre_ai_sha="b" * 40
    )
    assert result["exit_code"] == 1
    assert "STALE_PR_HEAD" in result["summary"]
    assert result["gemini_calls"] == []


def test_failed_gitleaks_blocks_pr_lookup_and_diff_retrieval(
    monkeypatch,
    tmp_path,
):
    def response_for_url(url):
        if "/actions/runs/9001/jobs?" in url:
            return _jobs_response(gitleaks_conclusion="failure")
        raise AssertionError(f"PR lookup or diff retrieval must not occur: {url}")

    result = _run_gate(
        monkeypatch,
        tmp_path,
        _event([]),
        response_for_url,
    )

    assert "passed=false" in result["output"]
    assert len(result["calls"]) == 1
    assert "/actions/runs/9001/jobs?" in result["calls"][0]
    assert not any("/commits/" in url for url in result["calls"])
    assert not any("/files?" in url for url in result["calls"])

    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "if: steps.gitleaks-gate.outputs.passed == 'true'" in workflow


def test_live_review_environment_gate_contract():
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

    assert (
        "    environment:\n"
        "      name: gemini-reviewer-live-test\n"
    ) in workflow

    assert (
        "permissions:\n"
        "  actions: read\n"
        "  checks: read\n"
        "  contents: read\n"
        "  pull-requests: read\n"
    ) in workflow

    assert "pull_request_target" not in workflow
    assert "contents: write" not in workflow
    assert "pull-requests: write" not in workflow

    # Only one secret reference is permitted, scoped to the Gemini step.
    secret_binding = (
        "GEMINI_REVIEWER_API_KEY: "
        "${{ secrets.GEMINI_REVIEWER_API_KEY }}"
    )
    assert workflow.count(secret_binding) == 1
    assert workflow.count("secrets.") == 1

    gate_start = workflow.index(
        "      - name: Verify Tests run and Gitleaks gate"
    )
    fetch_start = workflow.index(
        "      - name: Fetch and sanitize PR changes"
    )
    assert gate_start < fetch_start

    gate_step = workflow[gate_start:fetch_start]
    fetch_step = workflow[fetch_start:]

    assert "GEMINI_REVIEWER_API_KEY" not in gate_step
    assert "call_gemini_review(" not in gate_step

    assert secret_binding in fetch_step
    assert "if: steps.gitleaks-gate.outputs.passed == 'true'" in fetch_step
    assert "prepare_review_payload(" in fetch_step
    assert "call_gemini_review(" in fetch_step

    # Keep the existing stale-head protections.
    assert "STALE_PR_HEAD" in fetch_step
    assert "verify_pr_snapshot(final_pr, expected_sha, repository)" in fetch_step
    assert (
        "verify_pr_snapshot(final_pr_before_ai, expected_sha, repository)"
        in fetch_step
    )


def test_live_review_secret_is_not_exposed_in_the_gate_step():
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

    gate_start = workflow.index(
        "      - name: Verify Tests run and Gitleaks gate"
    )
    fetch_start = workflow.index(
        "      - name: Fetch and sanitize PR changes"
    )

    gate_step = workflow[gate_start:fetch_start]

    assert "GEMINI_REVIEWER_API_KEY" not in gate_step
    assert "call_gemini_review(" not in gate_step
