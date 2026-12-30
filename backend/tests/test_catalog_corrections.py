"""Historical rates must be attributable to the original account and request."""

import json
from decimal import Decimal

import httpx
import pytest
from costs import reconcile
from costs.models import CostAdjustment, CostCall, CostPeriod
from fastapi import HTTPException
from identity.token_policy import Policy
from providers import registry
from sqlalchemy import text
from sqlmodel import select
from storage import database as db
from test_costs import budget
from test_monitoring import observed
from test_routing import CHAT, DATA, TRACE, seed

MODEL = "openai/gpt-oss-120b"


async def unpriced(storage, monkeypatch):
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        w = await s.get(db.Workspace, "local")
        w.config = {
            **w.config,
            "providers": {
                **w.config["providers"],
                "a": {
                    "provider_id": "groq",
                    "base_url": "https://api.groq.com/openai/v1",
                },
            },
        }
        db.configuration(w)
        # Exercise a fresh review even after the shipped rates age out.
        await (await s.connection()).execute(
            text(
                "UPDATE catalogoffering SET reviewed=current_date::text WHERE provider='groq'"
            )
        )
        s.add(budget(mode="track"))

    def send(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        assert json.loads(req.content)["model"] == MODEL
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 10,
                    "total_tokens": 110,
                },
            },
        )

    with monkeypatch.context() as missing:
        missing.delitem(registry._BY_ID, "groq")
        _, client = observed(storage, send)
        with client:
            res = client.post(CHAT, headers=TRACE, json={**DATA, "model": "a/" + MODEL})
            assert res.status_code == 200, res.text
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.state == "unknown" and row.provider == "custom"
        return row


async def test_catalog_preview_and_confirmation(storage, monkeypatch, caplog):
    row = await unpriced(storage, monkeypatch)
    assert "event=missing_model_rate" in caplog.text
    assert "unsupported_provider" in caplog.text
    correction = reconcile.Correction(
        reason="apply_catalog_rates",
        entries=[reconcile.Evidence(call_id=row.id, revision=1)],
    )
    with pytest.raises(HTTPException, match="Workspace not found"):
        await reconcile.correct(storage, "other", "local", correction)
    preview = await reconcile.correct(storage, "owner", "local", correction)
    assert not preview.applied and Decimal(preview.delta) == Decimal("0.0000401")
    async with db.AsyncSession(storage) as s:
        assert (await s.get(CostCall, row.id)).usd is None
    correction.confirm = preview.confirm
    assert (await reconcile.correct(storage, "owner", "local", correction)).applied
    async with db.AsyncSession(storage) as s:
        changed = await s.get(CostCall, row.id)
        assert changed.state == "estimated" and changed.details["catalog"]
        period = (await s.exec(select(CostPeriod))).one()
        assert period.spent == Decimal(preview.delta) and not period.unresolved
        audit = (await s.exec(select(CostAdjustment))).one()
        assert audit.previous["details"] == row.details
        assert audit.updated["details"]["lines"][0]["source"] == "Registry"
    with pytest.raises(HTTPException, match="Charge changed"):
        await reconcile.correct(storage, "owner", "local", correction)


@pytest.mark.parametrize(
    "change",
    [
        "endpoint",
        "account",
        "revision",
        "snapshot",
        "reported",
        "quantities",
        "stale",
        "mismatch",
    ],
)
async def test_catalog_refuses_unverified_rates(storage, monkeypatch, change):
    row = await unpriced(storage, monkeypatch)
    async with db.AsyncSession(storage) as s, s.begin():
        item = await s.get(CostCall, row.id)
        w = await s.get(db.Workspace, "local")
        if change == "endpoint":
            w.config = {
                **w.config,
                "providers": {
                    **w.config["providers"],
                    "a": {
                        "provider_id": "groq",
                        "base_url": "https://untrusted.example/v1",
                    },
                },
            }
        elif change == "account":
            item.connection_id = "another"
        elif change == "revision":
            w.revision += 1
        elif change == "snapshot":
            await (await s.connection()).execute(
                text("UPDATE catalogrevision SET published=published+86400")
            )
        elif change == "stale":
            await (await s.connection()).execute(
                text(
                    "UPDATE catalogoffering SET reviewed=(current_date-45)::text WHERE provider='groq'"
                )
            )
        elif change == "mismatch":
            item.details = {**item.details, "reported_model": "different"}
        elif change == "reported":
            item.state = "reported"
        else:
            item.details = {**item.details, "units": {}}
    correction = reconcile.Correction(
        reason="apply_catalog_rates",
        entries=[reconcile.Evidence(call_id=row.id, revision=1)],
    )
    with pytest.raises(HTTPException) as exc:
        await reconcile.correct(storage, "owner", "local", correction)
    assert exc.value.status_code == 409
