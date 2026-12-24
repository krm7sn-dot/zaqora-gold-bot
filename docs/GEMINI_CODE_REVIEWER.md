# Gemini Code Reviewer - Phase 1

## Scope

Phase 1 provides read-only, offline preparation of pull request changes.
It does not perform AI analysis and does not call Gemini or Google APIs.

The existing CI workflow remains responsible for tests, compileall, Ruff,
Bandit, and Gitleaks. This reviewer runs independently after the `Tests`
workflow completes.

## Gitleaks fail-closed gate

The reviewer accepts only a completed `Tests` workflow run that:

- Was triggered by `pull_request`.
- Has overall conclusion `success`.
- Contains exactly one `secret-scan` job with conclusion `success`.
- Contains exactly one `Gitleaks` step in that job with conclusion `success`.
- Identifies exactly one pull request and a valid head SHA.

If any required result is missing, duplicated, unsuccessful, or unavailable,
the workflow blocks diff retrieval.

## Pull request handling

The workflow checks out only the repository's trusted default branch.
It never checks out or executes code from the pull request.

After the Gitleaks gate passes, it uses the read-only GitHub API to:

1. Verify the pull request head SHA still matches the upstream run.
2. Retrieve changed-file patches.
3. Exclude sensitive paths, renamed sensitive paths, and files without patches.
4. Pass the remaining entries to the existing offline sanitization functions.

The prepared payload stays in memory. Raw patches are not printed, uploaded
as artifacts, or included in the workflow summary.

## Permissions and credentials

The workflow declares read-only permissions:

- `actions: read`
- `checks: read`
- `contents: read`
- `pull-requests: read`

It uses the automatically provided `GITHUB_TOKEN` through `github.token`.
No new repository secrets are required.

No write permission, Google API, Gemini API, or Gemini API key is used.

## Results

The workflow summary reports only counts and preparation status.

A successful preparation is not an AI review. Phase 1 does not produce
findings and must not be interpreted as approval to merge a pull request.

If preparation is incomplete or unavailable, the summary reports that
status without exposing diff contents.

## Safety boundaries

- No changes to production bot code, strategy, risk logic, or signal decisions.
- No changes to the existing `.github/workflows/tests.yml`.
- No pull request checkout or execution.
- No diff retrieval before successful workflow, job, and Gitleaks-step checks.
- No automatic comments, labels, approvals, or other write operations.
- No Gemini or Google API calls.

## Phase 2 - live advisory review (read-only)

After the existing Gitleaks gate, complete file pagination, post-pagination SHA check,
and an additional SHA check immediately before the outbound request, this workflow may
send only the sanitized in-memory diff and a fixed safe CI summary to Gemini.

- API client: `tools/gemini_code_reviewer_api.py`; it is separate from bot AI code.
- Model: `gemini-4-carbon` using the recommended Gemini Developer REST Interactions API.
- Interactions are sent with `store: false` so request/response records are not retained by the API.
- Credential: the independent Actions secret `GEMINI_REVIEWER_API_KEY` only.
- Request authentication uses the `x-goog-api-key` header; the key is never put in the URL,
  prompt, workflow summary, or log output.
- Structured output is requested through Interactions `response_format` with
  `mime_type: application/json` and the report JSON Schema, then validated locally
  against the complete report contract before Markdown rendering.
- The request contains only sanitized diff entries and a safe summary of workflow/job/step
  conclusions and file counts. No `.env`, credentials, raw logs, artifacts, bot API key,
  or raw patches are included.
- Timeout is bounded. HTTP 429, provider 5xx, malformed responses, schema failures, and
  missing secrets produce `REVIEW_UNAVAILABLE`; there are no automatic retries.
- Gitleaks failure, sanitization failure, or stale PR head prevents the API call.
- Output is limited to `GITHUB_STEP_SUMMARY`; no comments, labels, approvals, patches,
  file writes, execution, or GitHub write permissions are used.
- The report includes verdict, severity-grouped findings, finding classifications, scope
  checks, runtime gaps, and limitations. Invalid model output is never presented as a report.

The Gemini workflow is advisory only. It does not modify or gate the existing production
bot strategy, risk controls, signal decisions, or trading execution.

## Prompt secret guard

Before constructing the Gemini REST request, the reviewer validates its
system prompt using the existing `redact_secrets()` function.
If redaction raises an error or changes the prompt, the request is rejected
with `invalid_input`. No Gemini API request is made.
The raw prompt and detected secret values are never logged or included
in error messages.
