# Costs and budgets

Use **Account → Activity → Costs** to compare workspaces. In a workspace, **Overview → Costs** shows its own traffic. Both open on the current UTC month. Use **Budgets** in the sidebar to set spending limits.

## Read a cost report

1. Choose a time range and scope. Include both live and evaluation calls when checking a budget. A custom range can cover up to 400 days.
2. Group by workspace, provider, provider account, model, alias or API token. A provider groups accounts that use the same service. A provider account identifies a specific connection, even after a rename.
3. Open a group to inspect its calls. Use the trace to understand repeated attempts, classification and review. CSV exports use the active filters and contain up to 25,000 retained calls. Narrow the date range to export a larger report in parts.

One request can incur several charges. If a classifier costs $0.001, a failed first attempt costs $0.004 and the successful retry costs $0.010, the request costs $0.015. Grouping by role shows where it went. A charge can apply to several budgets without being counted several times in the report.

| Call status | How to interpret it |
| --- | --- |
| Reported | The provider supplied the charge or a workspace user confirmed it from provider records. |
| Estimated | The gateway matched measured usage to the rates recorded for this call. |
| Free | There is evidence of a zero charge. |
| Partial | Only some components have a price. The known subtotal counts toward spend. |
| Unknown | A complete price could not be established. A missing price does not imply a free call. |
| Pending | Settlement is still outstanding. Check the reserved amount. |
| Local or subscription | Usage is counted separately. The gateway has no per-call USD charge for this channel. |

Use the pricing coverage shown in **Costs** before treating a subtotal as a complete figure. Missing feedback also limits comparisons of cost per accepted result. Requests outside this gateway, taxes, credits, subscription fees and private agreements can make an invoice differ from the report.

## Set a budget

Choose **New budget**, select what it applies to, enter the USD amount and set **Reset every**. All limits appear in the same table.

| Where you create it | Available targets |
| --- | --- |
| Account | Entire account, one workspace, provider or model |
| Workspace | Entire workspace, provider, provider account, model, alias or API token |

A workspace budget is shared by every metered request in that workspace, including API traffic, jobs, Playground, evaluations and future tokens. The same workspace limit can be managed from either view. Account limits also apply. For a model, select a provider to restrict the catalog and the budget to that service. **All providers** matches the exact model ID across services. The picker includes published offerings and models discovered within scope. Search text only filters choices. To add a missing private model, refresh the provider catalog in **Models**.

- **Track only** measures spend and keeps serving requests after the limit is reached. The table changes color at 80%, 90% and 100% and shows the percentage used or over. No notifications are sent.
- **Enforce** checks every applicable budget before dispatch. A request must fit all of them. A direct target stays pinned. An alias can use another eligible target only under its existing routing and access rules. Token-count limits, provider quotas and alias ceilings continue to apply independently.

New limits and interval edits include recorded spending and reservations from the current interval. Changing an amount does not reset usage. Create a separate limit to change the target. Deleting a budget leaves recorded charges intact.

### Reset times

Intervals use fixed UTC boundaries. The editor previews the next reset. A limit created halfway through a window applies to the whole current window.

| Unit | Allowed count | Alignment |
| --- | --- | --- |
| Hour | 1–840 | Multiples from 5 January 1970 at 00:00 UTC |
| Day | 1–365 | Same origin, so seven days resets each Monday |
| Month | 1–12 | Calendar months from January 1970, so three months resets each calendar quarter |

### How enforcement works

Before dispatch the gateway reserves an estimated charge in PostgreSQL. Every retry and internal provider call is checked separately. Concurrent requests share the same balances. If a $1 limit has $0.70 spent and $0.20 reserved, the next request has $0.10 available. Preflight alone makes no reservation.

Choose **Input token counting** when creating or editing an enforced budget.

- **Estimated** uses a local estimate by default and adds no network call.
- **Accurate** asks the provider for an input count before each eligible paid call while funds remain.
- **Adaptive** asks only when the local estimate exceeds a positive remaining balance.

For Accurate and Adaptive, set **Safety margin (%)** to a whole number from 0 to 100. The default is 10%. The gateway rounds padded input up and reserves the full output allowance. With a 15% margin, 1,000 counted input tokens become 1,150 for the reservation. Matching budgets share one count and use the highest margin among those requesting it. The gateway rechecks balances after counting. Settlement uses reported usage.

Counting supports direct OpenAI and Anthropic API connections for eligible text requests, including selected alias targets. OpenAI Chat Completions prompts use the Responses input format for counting. Preflight and candidate ranking use local estimates. Unsupported requests, including batch jobs, keep the local estimate. The same fallback applies if counting fails or exceeds five seconds.

The charge belongs to the interval in which the call was admitted, even if it finishes after reset. Settlement releases unused funds. The gateway releases a hold for an initial HTTP 400, 422 or 429 rejection with a readable error and no evidence of usage, generation or external billing. It keeps the failed call in the ledger at zero cost. If a stream is interrupted or a charge is incomplete, an unresolved reservation can remain until there is evidence to settle it. The gateway records the actual charge even if it exceeds its estimate. Enforcement controls new admissions through this gateway and cannot cap a provider invoice.

| Response | Action |
| --- | --- |
| HTTP 400 · `cost_unbounded` | Read `error.cost_reason` and the message. A missing rate, unsupported output limit, automatic media size or variable search fee can prevent a safe reservation. Correct the setting or choose an eligible target. |
| HTTP 429 · `cost_budget_exhausted` | Check the table for spent, reserved and remaining amounts. Wait for in-flight calls to finish, reduce the request or review the limit. `error.reset_at` gives a Unix timestamp when available. A request larger than the entire limit also needs to change. |

## Synced prices

Open **Models → Workspace models**, choose a model and expand **Public rates** to see the selected price source, units and conditions. The update time records the last successful download. Prices can differ between a direct provider and a reseller. A public entry never grants access to a model.

- The gateway prefers reported charges, then workspace overrides, fresh provider rates and fixed reviewed pricing. Public tables fill gaps on trusted API connections. Subscriptions, local servers and custom endpoints never inherit these rates.
- Each lookup uses one public source. The worker accepts exact IDs and explicit aliases. It ignores wildcard and regular-expression matches. A failed refresh leaves the previous timestamp unchanged. Once that snapshot expires, another fresh source can take its place.
- Token rates use USD per million tokens. The gateway adds a fixed request fee once per call, even when token prices are zero. Input length selects the context tier for the whole request, including output. Dated changes and peak hours use UTC.
- For a synced table with no requested service tier, the reservation covers the highest applicable published tier. Settlement uses measured usage and the returned service tier when available. Private rates with unspecified conditions still require a bounded quote.
- A missing price or unsupported billing unit cannot establish a free call. If no reliable table matches, use a workspace override or provider evidence. Refreshing the feeds leaves past receipts unchanged.

### Portkey coverage

The worker reads a separate [Portkey pricing file](https://github.com/Portkey-AI/models#api) for each supported hosted provider. Portkey quotes cents per token or tool call. The gateway converts those amounts to USD per million tokens and USD per thousand searches. It uses the default region and synchronous service tiers. Batch discounts, custom formulas and off-peak discounts without a published schedule are excluded.

The gateway checks context boundaries separately for each service tier. A missing high-context price can prevent a quote. On Fireworks, short serverless IDs also match the corresponding `accounts/fireworks/models/` resource. On OpenRouter, only a listing explicitly marked `:free` can use a Portkey table with zero input and output prices.

OpenAI image token prices apply to reviewed image listings. Settlement requires the provider's text and image usage breakdown. Without a safe upper bound, strict budgets still reject the request.

## Check prices and correct past calls

The gateway uses an explicit provider charge when supplied, including OpenRouter credit cost and xAI usage in USD ticks. Separately billed provider usage can leave a partial charge. Otherwise it prices recorded quantities using the applicable rate snapshot. Price rules can depend on the date, request size, tier and media options. Stale or missing rates cannot establish a full price. A model with the same name on another service does not supply a fallback rate.

Set private rates on the workspace model. Updated prices apply to future calls. To change a past amount, open **Costs** in the owning workspace and review the retained call.

- **Enter provider charge** records a confirmed USD amount. Check any provider reference against that call.
- **Confirm no charge** records zero and releases an outstanding reservation. Use it only when you have confirmed the provider did not bill the call.
- **Apply private rates** recalculates eligible calls using their recorded quantities. This cannot replace a reported charge.

Preview the change and check the difference and released amount before confirming. If the underlying record changes, preview it again. The adjustment history retains the previous and updated amounts. A correction updates the original period. Comparing a provider statement for a matching scope and period leaves any difference unallocated. It does not change individual calls.

## Retention and scope

The reporting worker builds private hourly and daily summaries. A report uses raw calls for uncovered intervals and avoids counting a summarized interval twice. Individual calls are normally retained for 35 days, with daily summaries kept from the start of the month 13 months ago. Trace logs have their own [retention policy](monitoring.md). Long ranges may be incomplete, especially just after migration. Historical entries use only the evidence available in retained records.

Account reports and budgets cover the selected personal account or team. Workspace reports, private rates and adjustments are scoped to that workspace. Owners and admins can correct charges and compare statements. The Billing role can manage budgets and view costs. A member can view costs.

Deleting a workspace removes its individual calls. The account keeps hourly summaries for the 35-day detail window and daily summaries for the same period as its other workspaces. The summaries retain cost dimensions and totals, including unresolved charges and reservations. They exclude prompts, responses, credentials and individual request IDs. Creating or rebuilding a budget still counts deleted workspace spend in the applicable account, provider or model period.

In **Account → Activity → Costs**, group by workspace. A deleted workspace is marked **(deleted)**. Select its row for a provider breakdown. Provider call lists and CSV exports cover active workspaces only. Filters that require individual calls or part of a retained hour can leave the report incomplete. A direct export of a deleted workspace is unavailable. Cost exports exclude prompts, responses and credentials. The [API reference](api-v1.md) covers client-facing request errors.
