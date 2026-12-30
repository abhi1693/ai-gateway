"""Financial data is a signed-in account/workspace resource, never an inference-token API."""

from typing import Annotated, Any

from api.errors import error_response
from fastapi import Depends, FastAPI, Query, Response, params
from sqlalchemy.ext.asyncio import AsyncEngine

from . import calls, controls, reconcile, totals, usage

type Context = tuple[AsyncEngine, str, str | None]
type WorkspaceContext = tuple[AsyncEngine, str, str]


def install(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    engine: AsyncEngine,
) -> None:
    @api.get("/api/workspace/usage", operation_id="getWorkspaceUsageReport")
    async def usage_report(
        filters: Annotated[usage.UsageFilters, Query()],
        user: Annotated[dict[str, Any], session],
        response: Response,
    ) -> usage.UsageReport:
        response.headers["Cache-Control"] = "no-store"
        return await usage.report(engine, user["identity"], user["owner"], filters)

    _routes(api, engine, "account", account_session)
    _routes(api, engine, "workspace", session)


def _routes(
    api: FastAPI, engine: AsyncEngine, scope: str, session: params.Depends
) -> None:
    base = f"/api/{scope}/costs"
    resource = scope.title()

    def context(
        response: Response, user: Annotated[dict[str, Any], session]
    ) -> Context:
        response.headers["Cache-Control"] = "no-store"
        owner = user["owner"] if scope == "workspace" else None
        return engine, user["identity"], owner

    access = Depends(context)
    _reports(api, base, resource, access)
    _budgets(api, base, resource, access, session)
    if scope == "workspace":
        _reconciliation(api, base, access, session)


def _reports(api: FastAPI, base: str, resource: str, access: params.Depends) -> None:
    @api.get(base, operation_id=f"get{resource}Costs")
    async def report(
        filters: Annotated[totals.CostFilters, Query()],
        context: Annotated[Context, access],
    ) -> totals.CostReport:
        return await totals.report(*context, filters)

    @api.get(
        base + "/calls",
        operation_id=f"get{resource}Charges",
    )
    async def listing(
        filters: Annotated[totals.CallFilters, Query()],
        context: Annotated[Context, access],
    ) -> calls.CostCalls:
        return await calls.list_calls(*context, filters)

    @api.get(
        base + "/export",
        operation_id=f"export{resource}Costs",
        response_class=Response,
        responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
    )
    async def export(
        filters: Annotated[totals.CostFilters, Query()],
        context: Annotated[Context, access],
    ) -> Response:
        return await calls.list_calls(*context, filters, download=True)


def _budgets(
    api: FastAPI,
    base: str,
    resource: str,
    access: params.Depends,
    session: params.Depends,
) -> None:
    @api.get(
        base + "/budgets",
        operation_id=f"get{resource}Budgets",
    )
    async def budgets(
        context: Annotated[Context, access], include_models: bool = False
    ) -> controls.CostControls:
        return await controls.get(*context, include_models=include_models)

    conflict: dict[int | str, dict[str, Any]] = {
        409: error_response("Budget already exists or has changed.")
    }

    @api.post(
        base + "/budgets",
        responses=conflict,
        operation_id=f"create{resource}Budget",
        status_code=201,
    )
    async def create(
        body: controls.BudgetPolicy,
        context: Annotated[Context, access],
        user: Annotated[dict[str, Any], session],
    ) -> controls.BudgetStatus:
        return await controls.save(*context, body, actor=user["member"])

    @api.put(
        base + "/budgets/{key}",
        operation_id=f"update{resource}Budget",
        responses=conflict,
    )
    async def update(
        key: totals.Id,
        body: controls.BudgetEdit,
        context: Annotated[Context, access],
        user: Annotated[dict[str, Any], session],
    ) -> controls.BudgetStatus:
        return await controls.save(*context, body, key, actor=user["member"])

    @api.delete(
        base + "/budgets/{key}",
        operation_id=f"delete{resource}Budget",
        responses=conflict,
        status_code=204,
    )
    async def remove(
        key: totals.Id,
        revision: int,
        context: Annotated[Context, access],
        user: Annotated[dict[str, Any], session],
    ) -> None:
        await controls.save(*context, key=key, revision=revision, actor=user["member"])


def _reconciliation(
    api: FastAPI, root: str, access: params.Depends, session: params.Depends
) -> None:
    @api.post(
        root + "/corrections",
        operation_id="correctCharges",
    )
    async def correct(
        body: reconcile.Correction,
        context: Annotated[WorkspaceContext, access],
        user: Annotated[dict[str, Any], session],
    ) -> reconcile.Proposal:
        return await reconcile.correct(*context, body, actor=user["member"])

    @api.get(
        root + "/calls/{key}/adjustments",
        operation_id="getChargeHistory",
    )
    async def history(
        key: totals.Id, context: Annotated[WorkspaceContext, access]
    ) -> list[reconcile.Adjustment]:
        return await reconcile.history(*context, key)

    @api.get(
        root + "/statements",
        operation_id="getCostStatements",
    )
    async def statements(
        context: Annotated[WorkspaceContext, access],
    ) -> list[reconcile.Comparison]:
        return await reconcile.statements(*context)

    @api.post(
        root + "/statements",
        operation_id="addCostStatement",
        status_code=201,
    )
    async def add_statement(
        body: reconcile.Statement,
        context: Annotated[WorkspaceContext, access],
        user: Annotated[dict[str, Any], session],
    ) -> reconcile.Comparison:
        return await reconcile.statements(*context, body, actor=user["member"])

    @api.delete(
        root + "/statements/{key}", operation_id="deleteCostStatement", status_code=204
    )
    async def delete_statement(
        key: totals.Id,
        context: Annotated[WorkspaceContext, access],
        user: Annotated[dict[str, Any], session],
    ) -> None:
        await reconcile.statements(*context, key=key, actor=user["member"])
