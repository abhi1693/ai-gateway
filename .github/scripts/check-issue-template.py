"""Check an issue body against one of the repository issue forms."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

FORMS = {
    "bug": (
        ("Version or commit", True),
        ("Expected behavior", True),
        ("Actual behavior", True),
        ("Steps to reproduce", True),
        ("Relevant logs or screenshots", False),
    ),
    "feature": (
        ("Problem to solve", True),
        ("Proposed behavior", True),
        ("Alternatives considered", False),
    ),
    "task": (
        ("Goal", True),
        ("Scope", True),
        ("Acceptance criteria", True),
        ("Verification", True),
    ),
}


def check_issue(kind: str, title: str, body: str) -> list[str]:
    errors = []
    if not title.lower().startswith(f"{kind}: ") or not title.split(":", 1)[1].strip():
        errors.append(f"Start the title with '{kind}: ' and describe the issue.")

    clean = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    headings = list(re.finditer(r"(?m)^### ([^\n]+)$", clean))
    expected = FORMS[kind]
    if tuple(match.group(1) for match in headings) != tuple(
        label for label, _ in expected
    ):
        errors.append("Keep the issue form field labels and order.")
        return errors

    for index, ((label, required), match) in enumerate(
        zip(expected, headings, strict=True)
    ):
        end = headings[index + 1].start() if index + 1 < len(headings) else None
        value = clean[match.end() : end].strip()
        if required and (not value or value == "_No response_"):
            errors.append(f"Fill in '{label}'.")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--form", choices=FORMS, required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--body-file", type=Path, required=True)
    args = parser.parse_args()
    errors = check_issue(args.form, args.title, args.body_file.read_text())
    for error in errors:
        print(f"::error::{error}")
    if errors:
        return 1
    print("Issue body follows the selected form.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
