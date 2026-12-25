"""Exercise PR submission validation with complete, realistic bodies."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / ".github/scripts/check-pr-template.py"
VALID_BODY = """## Why

Clarify the submission format.

## What changed

Validate every verification row.

## Verification

| Check or scenario | Result |
| --- | --- |
| Unit test | Passed |

## Impact and rollout

- **API or generated client:** None
- **Database or migrations:** None
- **Configuration, secrets, or deployment:** None
- **Compatibility and rollback:** None

## Review checklist

- [x] Tests cover the changed behavior, or I explained why they are unnecessary.
- [x] I regenerated the OpenAPI contract and frontend client if I changed API models.
- [x] I updated documentation and configuration examples where needed.
- [x] The diff contains no credentials, generated pricing snapshots, or build artifacts.
"""


def test_pr_template_rejects_malformed_verification_row(tmp_path):
    body = tmp_path / "pr.md"
    body.write_text(
        VALID_BODY.replace(
            "| Unit test | Passed |",
            "| Unit test | Passed | unexpected cell |\n| Build | Passed |",
        )
    )

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--body-file", str(body)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "verification" in result.stdout.lower()


def test_pr_template_accepts_complete_verification_table(tmp_path):
    body = tmp_path / "pr.md"
    body.write_text(VALID_BODY)

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--body-file", str(body)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
