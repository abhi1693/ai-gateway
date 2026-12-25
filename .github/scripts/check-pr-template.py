"""Check that a pull request body follows the repository template."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

HEADINGS = (
    "Why",
    "What changed",
    "Verification",
    "Impact and rollout",
    "Review checklist",
)
IMPACTS = (
    "API or generated client",
    "Database or migrations",
    "Configuration, secrets, or deployment",
    "Compatibility and rollback",
)
CHECKLIST = (
    "Tests cover the changed behavior, or I explained why they are unnecessary.",
    "I regenerated the OpenAPI contract and frontend client if I changed API models.",
    "I updated documentation and configuration examples where needed.",
    "The diff contains no credentials, generated pricing snapshots, or build artifacts.",
)


def valid_verification_rows(verification: str) -> bool:
    rows = [
        line.strip()
        for line in verification.splitlines()
        if line.strip().startswith("|")
    ]
    if len(rows) < 3 or rows[:2] != ["| Check or scenario | Result |", "| --- | --- |"]:
        return False
    for row in rows[2:]:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if len(cells) != 2 or not all(cells):
            return False
    return True


def check_body(body: str) -> list[str]:
    clean = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    headings = list(re.finditer(r"(?m)^## ([^\n]+)$", clean))
    found = tuple(match.group(1).strip() for match in headings)
    if found != HEADINGS:
        return [f"Use the template headings in order: {', '.join(HEADINGS)}"]

    sections = {
        name: clean[
            match.end() : (
                headings[index + 1].start() if index + 1 < len(headings) else None
            )
        ].strip()
        for index, (name, match) in enumerate(zip(HEADINGS, headings, strict=True))
    }
    errors: list[str] = []
    for name in ("Why", "What changed"):
        if not sections[name]:
            errors.append(f"Fill in '{name}'.")

    if not valid_verification_rows(sections["Verification"]):
        errors.append(
            "Keep the verification table and fill every check and result row."
        )

    impact_lines = sections["Impact and rollout"].splitlines()
    found_impacts = []
    for line in impact_lines:
        line = line.strip()
        if line.startswith("- **"):
            label, separator, value = line[4:].partition(":**")
            if separator:
                found_impacts.append((label, value.strip()))
    if tuple(label for label, _ in found_impacts) != IMPACTS:
        errors.append("Keep all four impact bullets in template order.")
    elif any(not value for _, value in found_impacts):
        errors.append("Fill in each impact bullet; use 'None' when it does not apply.")

    checklist_lines = [
        line.strip()
        for line in sections["Review checklist"].splitlines()
        if line.strip().startswith("- [")
    ]
    expected = [f"- [x] {item}" for item in CHECKLIST]
    if [line.lower() for line in checklist_lines] != [
        line.lower() for line in expected
    ]:
        errors.append("Keep and complete all four template checklist items.")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--body-file", type=Path)
    source.add_argument("--event", type=Path)
    args = parser.parse_args()
    if args.event:
        pull_request = json.loads(args.event.read_text())["pull_request"]
        if pull_request.get("draft"):
            print("Draft pull request: format check deferred until ready for review.")
            return 0
        body = pull_request.get("body") or ""
    else:
        body = args.body_file.read_text()
    errors = check_body(body)
    for error in errors:
        print(f"::error::{error}")
    if errors:
        print("Fill .github/PULL_REQUEST_TEMPLATE.md without changing its structure.")
        return 1
    print("Pull request body follows the template.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
