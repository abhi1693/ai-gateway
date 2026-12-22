"""Financial data is a signed-in account/workspace resource, never an inference-token API."""

from typing import Annotated

from fastapi import Depends, Query, Response

from . import calls, controls, reconcile, totals


def install(api, session, account_session, engine):
    _routes(api, engine, "account", account_session)
    _routes(api, engine, "workspace", session)


def _routes(api, engine, scope, session):
    base = f"/api/{scope}/costs"
    resource = scope.title()

    async def context(response: Response, user=session):
        response.headers["Cache-Control"] = "no-store"
        owner = user["owner"] if scope == "workspace" else None
        return engine, user["identity"], owner

    access = Depends(context)
    _reports(api, base, resource, access)
    _budgets(api, base, resource, access)
    if scope == "workspace":
        _reconciliation(api, base, access)


def _reports(api, base, resource, access):
    @api.get(base, operation_id=f"get{resource}Costs", response_model=totals.CostReport)
    async def report(
        filters: Annotated[totals.CostFilters, Query()],
        context=access,
    ):
        return await totals.report(*context, filters)

    @api.get(
        base + "/calls",
        operation_id=f"get{resource}Charges",
        response_model=calls.CostCalls,
    )
    async def listing(
        filters: Annotated[totals.CallFilters, Query()],
        context=access,
    ):
        return await calls.list_calls(*context, filters)

    @api.get(
        base + "/export",
        operation_id=f"export{resource}Costs",
        response_class=Response,
        responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
    )
    async def export(filters: Annotated[totals.CostFilters, Query()], context=access):
        return await calls.list_calls(*context, filters, download=True)


def _budgets(api, base, resource, access):
    @api.get(
        base + "/budgets",
        operation_id=f"get{resource}Budgets",
        response_model=controls.CostControls,
    )
    async def budgets(include_models: bool = False, context=access):
        return await controls.get(*context, include_models=include_models)

    @api.post(
        base + "/budgets",
        operation_id=f"create{resource}Budget",
        response_model=controls.BudgetStatus,
        status_code=201,
    )
    async def create(body: controls.BudgetPolicy, context=access):
        return await controls.save(*context, body)

    @api.put(
        base + "/budgets/{key}",
        operation_id=f"update{resource}Budget",
        response_model=controls.BudgetStatus,
    )
    async def update(key: totals.Id, body: controls.BudgetEdit, context=access):
        return await controls.save(*context, body, key)

    @api.delete(
        base + "/budgets/{key}",
        operation_id=f"delete{resource}Budget",
        status_code=204,
    )
    async def remove(key: totals.Id, revision: int, context=access):
        await controls.save(*context, key=key, revision=revision)


def _reconciliation(api, root, access):
    @api.post(
        root + "/corrections",
        operation_id="correctCharges",
        response_model=reconcile.Proposal,
    )
    async def correct(body: reconcile.Correction, context=access):
        return await reconcile.correct(*context, body)

    @api.get(
        root + "/calls/{key}/adjustments",
        operation_id="getChargeHistory",
        response_model=list[reconcile.Adjustment],
    )
    async def history(key: totals.Id, context=access):
        return await reconcile.history(*context, key)

    @api.get(
        root + "/statements",
        operation_id="getCostStatements",
        response_model=list[reconcile.Comparison],
    )
    async def statements(context=access):
        return await reconcile.statements(*context)

    @api.post(
        root + "/statements",
        operation_id="addCostStatement",
        response_model=reconcile.Comparison,
        status_code=201,
    )
    async def add_statement(body: reconcile.Statement, context=access):
        return await reconcile.statements(*context, body)

    @api.delete(
        root + "/statements/{key}", operation_id="deleteCostStatement", status_code=204
    )
    async def delete_statement(key: totals.Id, context=access):
        await reconcile.statements(*context, key=key)
