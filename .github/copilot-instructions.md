When opening or editing an issue, choose the matching form in `.github/ISSUE_TEMPLATE/` and provide every required
field. For CLI or API submissions, preserve the form's field labels and order in the issue body. Run
`python3 .github/scripts/check-issue-template.py --form <bug|feature|task> --title <title> --body-file <path>`
before posting. Do not replace the form with a custom format. Report vulnerabilities privately through
`SECURITY.md`.

When opening or editing a pull request, copy `.github/PULL_REQUEST_TEMPLATE.md` and fill it in place. Preserve
all headings, their order, the verification table, impact bullets, and checklist. Use `None` for inapplicable
impacts and explain checks that were not run. Do not edit the template file merely to make a submission fit.
With CLI or API tools, run `python3 .github/scripts/check-pr-template.py --body-file <path>` before submitting
the completed body from a file. Read back the created issue or PR to confirm its format.
