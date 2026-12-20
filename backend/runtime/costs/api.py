"""Financial data is a signed-in account/workspace resource, never an inference-token API."""

from typing import Annotated

from fastapi import Query, Response

from . import calls, controls, reconcile, totals


def install(api, session, account_session, engine):
    def routes(dependency, scope, resource):
        base = f"/api/{scope}/costs"

        def owner(user):
            return user["owner"] if scope == "workspace" else None

        @api.get(
            base, operation_id=f"get{resource}Costs", response_model=totals.CostReport
        )
        async def report(
            response: Response,
            filters: Annotated[totals.CostFilters, Query()],
            user=dependency,
        ):
            response.headers["Cache-Control"] = "no-store"
            return await totals.report(engine, user["identity"], owner(user), filters)

        @api.get(
            base + "/calls",
            operation_id=f"get{resource}Charges",
            response_model=calls.CostCalls,
        )
        async def listing(
            response: Response,
            filters: Annotated[totals.CallFilters, Query()],
            user=dependency,
        ):
            response.headers["Cache-Control"] = "no-store"
            return await calls.list_calls(
                engine, user["identity"], owner(user), filters
            )

        @api.get(
            base + "/export",
            operation_id=f"export{resource}Costs",
            response_class=Response,
            responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
        )
        async def export(
            filters: Annotated[totals.CostFilters, Query()], user=dependency
        ):
            return await calls.list_calls(
                engine, user["identity"], owner(user), filters, download=True
            )

        @api.get(
            base + "/budgets",
            operation_id=f"get{resource}Budgets",
            response_model=controls.CostControls,
        )
        async def budgets(
            response: Response, include_models: bool = False, user=dependency
        ):
            response.headers["Cache-Control"] = "no-store"
            return await controls.get(
                engine, user["identity"], owner(user), include_models=include_models
            )

        @api.post(
            base + "/budgets",
            operation_id=f"create{resource}Budget",
            response_model=controls.BudgetStatus,
            status_code=201,
        )
        async def create(body: controls.BudgetPolicy, user=dependency):
            return await controls.save(engine, user["identity"], owner(user), body)

        @api.put(
            base + "/budgets/{key}",
            operation_id=f"update{resource}Budget",
            response_model=controls.BudgetStatus,
        )
        async def update(key: totals.Id, body: controls.BudgetEdit, user=dependency):
            return await controls.save(engine, user["identity"], owner(user), body, key)

        @api.delete(
            base + "/budgets/{key}",
            operation_id=f"delete{resource}Budget",
            status_code=204,
        )
        async def remove(key: totals.Id, revision: int, user=dependency):
            await controls.save(
                engine, user["identity"], owner(user), key=key, revision=revision
            )

    routes(account_session, "account", "Account")
    routes(session, "workspace", "Workspace")
    root = "/api/workspace/costs"

    @api.post(
        root + "/corrections",
        operation_id="correctCharges",
        response_model=reconcile.Proposal,
    )
    async def correct(body: reconcile.Correction, user=session):
        return await reconcile.correct(engine, user["identity"], user["owner"], body)

    @api.get(
        root + "/calls/{key}/adjustments",
        operation_id="getChargeHistory",
        response_model=list[reconcile.Adjustment],
    )
    async def history(key: totals.Id, response: Response, user=session):
        response.headers["Cache-Control"] = "no-store"
        return await reconcile.history(engine, user["identity"], user["owner"], key)

    @api.get(
        root + "/statements",
        operation_id="getCostStatements",
        response_model=list[reconcile.Comparison],
    )
    async def statements(response: Response, user=session):
        response.headers["Cache-Control"] = "no-store"
        return await reconcile.statements(engine, user["identity"], user["owner"])

    @api.post(
        root + "/statements",
        operation_id="addCostStatement",
        response_model=reconcile.Comparison,
        status_code=201,
    )
    async def add_statement(body: reconcile.Statement, user=session):
        return await reconcile.statements(engine, user["identity"], user["owner"], body)

    @api.delete(
        root + "/statements/{key}", operation_id="deleteCostStatement", status_code=204
    )
    async def delete_statement(key: totals.Id, user=session):
        await reconcile.statements(engine, user["identity"], user["owner"], key=key)
