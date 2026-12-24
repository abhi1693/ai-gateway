# Accessibility

AI Gateway's web interface should be usable by people with different input, vision, and reading needs. This page
describes our priorities, what contributors should check, and how to report a barrier. We have not completed a
formal accessibility evaluation or verified conformance to an accessibility standard.

## Priorities

We prioritize completing core tasks with a keyboard, finding controls by their names, following focus as dialogs
open and close, and understanding errors and status changes. We also aim for readable text and layouts that work
when the browser is zoomed. We will improve these areas as issues are reported and tested.

## Contributor expectations

For a user-facing change, try the affected task with a keyboard and check focus, labels, error messages, and text
at increased zoom. Describe what you tested in the PR verification table. A screenshot or short recording can help,
but is optional. Add focused tests for changed behavior where practical.

The existing browser suite uses headless Chrome and checks some keyboard interactions and accessible attributes.
It does not replace a full screen-reader or cross-browser evaluation. CI does not run a dedicated accessibility
scanner today.

## Reporting accessibility issues

Open an [accessibility bug report](https://github.com/abhi1693/ai-gateway/issues/new?template=bug_report.yml), or
use the email listed on the [maintainer's profile](https://github.com/abhi1693) if the issue form is a barrier.
Describe the task and page URL, what you expected, and what happened. Include your browser, operating system,
input method, or assistive technology if relevant and comfortable to share. Screenshots and recordings are optional.
You do not need to disclose a disability. A maintainer will add the `accessibility` label during triage.

### Severity

Reporters do not need to assign a severity. Maintainers consider whether the barrier blocks a core task, whether
an alternative route is available, and how many users or workflows it affects. For example, an inaccessible sign-in
control with no workaround is more urgent than a confusing label on an optional setting.

### How we respond

We will review the report, ask for any details needed to reproduce it, and share a workaround if one is known.
Progress and fixes will be tracked in the issue. We cannot promise a fixed response or resolution time; the
maintainer will update the issue when there is a meaningful change and may ask the reporter to verify a fix.

## Ownership and maintenance

The [repository maintainer](https://github.com/abhi1693) is responsible for triaging accessibility reports,
prioritizing fixes, and keeping this statement current. This page should be reviewed when the tested environments
or reporting process changes. If maintenance transfers, update the contact and ownership information here.

## Supported environments

The automated browser suite exercises the web interface in headless Chrome on Linux, including some keyboard
paths. We have not systematically evaluated Firefox, Safari, mobile browsers, screen readers, voice control, or
other assistive technology combinations. The HTTP API is separate from the web interface and can be used by
clients chosen by the user.

## Known limitations

Current automated tests cover selected keyboard and accessible-attribute behavior, but they do not establish that
every screen or workflow is accessible. Screen-reader and cross-browser use have not been evaluated. Reported
barriers will be tracked under the
[accessibility label](https://github.com/abhi1693/ai-gateway/issues?q=label%3Aaccessibility); each issue should
record an available workaround or equivalent route when one exists.

## Feedback and improvements

For an active barrier, use the reporting route above. For broader improvements to this statement or our testing
practice, open a [feature request](https://github.com/abhi1693/ai-gateway/issues/new?template=feature_request.yml)
or propose a PR.
