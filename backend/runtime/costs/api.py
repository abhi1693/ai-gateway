"""Financial data is a signed-in account/workspace resource, never an inference-token API."""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Response, params
from sqlalchemy.ext.asyncio import AsyncEngine

from . import calls, controls, reconcile, totals

type Context = tuple[AsyncEngine, str, str | None]
type WorkspaceContext = tuple[AsyncEngine, str, str]


def install(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    engine: AsyncEngine,
) -> None:
    _routes(api, engine, "account", account_session)
    _routes(api, engine, "workspace", session)


def _routes(
    api: FastAPI, engine: AsyncEngine, scope: str, session: params.Depends
) -> None:
    base = f"/api/{scope}/costs"
    resource = scope.title()

    async def context(
        response: Response, user: Annotated[dict[str, Any], session]
    ) -> Context:
        response.headers["Cache-Control"] = "no-store"
        owner = user["owner"] if scope == "workspace" else None
        return engine, user["identity"], owner

    access = Depends(context)
    _reports(api, base, resource, access)
    _budgets(api, base, resource, access)
    if scope == "workspace":
        _reconciliation(api, base, access)


def _reports(api: FastAPI, base: str, resource: str, access: params.Depends) -> None:
    @api.get(base, operation_id=f"get{resource}Costs", response_model=totals.CostReport)
    async def report(
        filters: Annotated[totals.CostFilters, Query()],
        context: Annotated[Context, access],
    ) -> totals.CostReport:
        return await totals.report(*context, filters)

    @api.get(
        base + "/calls",
        operation_id=f"get{resource}Charges",
        response_model=calls.CostCalls,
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


def _budgets(api: FastAPI, base: str, resource: str, access: params.Depends) -> None:
    @api.get(
        base + "/budgets",
        operation_id=f"get{resource}Budgets",
        response_model=controls.CostControls,
    )
    async def budgets(
        context: Annotated[Context, access], include_models: bool = False
    ) -> controls.CostControls:
        return await controls.get(*context, include_models=include_models)

    @api.post(
        base + "/budgets",
        operation_id=f"create{resource}Budget",
        response_model=controls.BudgetStatus,
        status_code=201,
    )
    async def create(
        body: controls.BudgetPolicy, context: Annotated[Context, access]
    ) -> controls.BudgetStatus:
        return await controls.save(*context, body)

    @api.put(
        base + "/budgets/{key}",
        operation_id=f"update{resource}Budget",
        response_model=controls.BudgetStatus,
    )
    async def update(
        key: totals.Id, body: controls.BudgetEdit, context: Annotated[Context, access]
    ) -> controls.BudgetStatus:
        return await controls.save(*context, body, key)

    @api.delete(
        base + "/budgets/{key}",
        operation_id=f"delete{resource}Budget",
        status_code=204,
    )
    async def remove(
        key: totals.Id, revision: int, context: Annotated[Context, access]
    ) -> None:
        await controls.save(*context, key=key, revision=revision)


def _reconciliation(api: FastAPI, root: str, access: params.Depends) -> None:
    @api.post(
        root + "/corrections",
        operation_id="correctCharges",
        response_model=reconcile.Proposal,
    )
    async def correct(
        body: reconcile.Correction, context: Annotated[WorkspaceContext, access]
    ) -> reconcile.Proposal:
        return await reconcile.correct(*context, body)

    @api.get(
        root + "/calls/{key}/adjustments",
        operation_id="getChargeHistory",
        response_model=list[reconcile.Adjustment],
    )
    async def history(
        key: totals.Id, context: Annotated[WorkspaceContext, access]
    ) -> list[reconcile.Adjustment]:
        return await reconcile.history(*context, key)

    @api.get(
        root + "/statements",
        operation_id="getCostStatements",
        response_model=list[reconcile.Comparison],
    )
    async def statements(
        context: Annotated[WorkspaceContext, access],
    ) -> list[reconcile.Comparison]:
        return await reconcile.statements(*context)

    @api.post(
        root + "/statements",
        operation_id="addCostStatement",
        response_model=reconcile.Comparison,
        status_code=201,
    )
    async def add_statement(
        body: reconcile.Statement, context: Annotated[WorkspaceContext, access]
    ) -> reconcile.Comparison:
        return await reconcile.statements(*context, body)

    @api.delete(
        root + "/statements/{key}", operation_id="deleteCostStatement", status_code=204
    )
    async def delete_statement(
        key: totals.Id, context: Annotated[WorkspaceContext, access]
    ) -> None:
        await reconcile.statements(*context, key=key)
