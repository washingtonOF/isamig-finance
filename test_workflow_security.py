"""Workflow hardening must not regress.

The repository is public, so workflow logs and artifacts are readable
by anyone with a GitHub account, and several workflows hold production
Cora/Firebase secrets. These checks pin the invariants from
docs/security-github-actions-cora-2026-12-31.md.
"""
import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent / ".github" / "workflows"

# Every workflow that writes finance/resident collections serializes
# through one concurrency group. registration-process keeps its own
# queue on purpose: it writes registration collections only.
FINANCE_WRITERS = [
    "cora-balance.yml",
    "cora-history.yml",
    "resident-projection-pilot.yml",
    "resident-statement-mirror.yml",
    "pix-404-settlement.yml",
    "statement-backfill-historical.yml",
    "statement-backfill.yml",
    "statement-schema.yml",
    "populate-resident-cpf.yml",
    "populate-resident-phone.yml",
]


def _workflows():
    return {p.name: p.read_text(encoding="utf-8") for p in WORKFLOWS.glob("*.yml")}


def test_all_workflows_least_privilege_permissions():
    for name, text in _workflows().items():
        assert re.search(r"^permissions:", text, re.M), name
        assert "contents: read" in text, name
        assert not re.search(r":\s*write\b", text), name


def test_actions_pinned_to_full_sha():
    for name, text in _workflows().items():
        for uses in re.findall(r"uses:\s*(\S+)", text):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), (name, uses)


def test_no_pull_request_target_or_artifact_upload():
    for name, text in _workflows().items():
        assert "pull_request_target" not in text, name
        # Public repo: artifacts are downloadable by any GitHub account.
        assert "upload-artifact" not in text, name


def test_checkout_never_persists_credentials():
    for name, text in _workflows().items():
        checkouts = text.count("actions/checkout@")
        assert text.count("persist-credentials: false") >= checkouts, name


def test_secrets_only_in_step_env():
    # Job-level env would expose secrets to checkout and pip/npm install
    # steps. Secrets belong in the env of the single step that uses them.
    for name, text in _workflows().items():
        assert not re.search(r"^    env:", text, re.M), name


def test_finance_writers_share_one_queue():
    workflows = _workflows()
    for name in FINANCE_WRITERS:
        assert "group: vinas-finance-writers" in workflows[name], name
        assert "cancel-in-progress: false" in workflows[name], name


def test_every_job_has_timeout():
    for name, text in _workflows().items():
        assert "timeout-minutes:" in text, name


def test_balance_gate_marks_only_the_captured_request():
    # The gate captures request_stamp so a click during the sync is not
    # clobbered; the workflow must pass it to --mark-done, otherwise the
    # script falls back to the legacy unconditional mark.
    text = _workflows()["cora-balance.yml"]
    assert "--mark-done" in text
    assert "--request-stamp" in text
    assert "steps.gate.outputs.request_stamp" in text


def test_no_expression_interpolation_inside_run():
    # Interpolating ${{ }} into a shell command is the classic Actions
    # injection path; values belong in env: instead.
    for name, text in _workflows().items():
        for line in text.splitlines():
            if "run:" in line:
                assert "${{" not in line, (name, line.strip())
