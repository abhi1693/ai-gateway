# P2 · Providers and Connections review

> Historical design reference. See [Account and workspaces](../../../README.md#account-and-workspaces) for current navigation.

Option 1 was selected on 18 December 2026. Preserve the sign-in identity, sage sidebar, lime active link, paired remaining quota bars and separate provider coverage and token activity lists. Standard desktop connection rows have a 48 px minimum. Narrow screens use a menu drawer, stacked limits and a single list with wrapped names.

This review uses synthetic data. Navigation changes the displayed screen in memory. Application URLs, authentication, credentials and live usage are untouched.

| Review path | Check |
| --- | --- |
| Providers → personal | Five-hour and weekly remaining quota, local reset times, UTC traffic and recent token activity |
| Usage → research or east | Elapsed reset or unavailable quota without an invented percentage |
| OpenAI → Connections | Two independent accounts and their shared pool |
| Connections → west → View models area | Failed catalog message |
| Connections → Add connection | Search by service and inspect available authentication choices |
| Workspace → Preview first visit | Empty dashboard and empty Connections |
| Workspace → Shared controls | Button, field, select, identity, status and error treatments |

The preview footer and Workspace menu expose review controls only. Secondary destinations are illustrative. Editing, authentication and sign-out do not change data. Review the layout and mobile navigation before integrating the shared components into Next.js.
