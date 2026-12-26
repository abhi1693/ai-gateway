"""Credential policy must still hold at the transaction that reserves usage."""

import pytest
from config.settings import Settings
from identity.token_policy import Policy
from pydantic import ValidationError
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from storage.job_store import Claim
from test_rate_window import meter_for, read_window
from test_routing import config, seed


@pytest.mark.parametrize("models", [[], [""], ["m" * 257], ["a\nb"]])
def test_no_empty_or_unprintable_models(models):
    with pytest.raises(ValidationError, match="Invalid model selection"):
        Policy(models=models)


def test_alias_requires_access_to_a_published_target_and_auxiliary_models():
    cfg = config(
        targets=[{"connection": "a", "model": "chat"}],
        evaluator={
            "connection": "b",
            "model": "judge",
            "criteria": "Check the answer.",
        },
    )
    for restriction in (
        {"connections": ["provider/a"]},
        {"connections": ["provider/b"]},
        {"models": ["judge"]},
        {"models": ["chat"]},
    ):
        restricted = Policy(aliases=["test"], **restriction)
        with pytest.raises(ValueError, match="connections and models"):
            restricted.validate_access(cfg, "app")
    Policy(aliases=["test"], models=["chat", "judge"]).validate_access(cfg, "app")
    cfg.aliases["test"].published = False
    restricted = Policy(aliases=["test"])
    with pytest.raises(ValueError, match="connections and models"):
        restricted.validate_access(cfg, "app")


def test_subscription_grants_cannot_expand_project_pin():
    cfg = Settings(
        accounts={"personal": {}, "shared": {}},
        projects={"app": {"providers": ["codex"], "pin": "personal"}},
    )
    policy = Policy(connections=["codex/personal"])
    policy.validate_access(cfg, "app")
    assert policy.narrow(cfg.projects["app"], cfg.accounts).pin == {"personal"}
    restricted = Policy(connections=["codex/shared"])
    with pytest.raises(ValueError, match="available to this project"):
        restricted.validate_access(cfg, "app")


async def test_paused_grant_blocks_previously_authenticated_work(storage):
    await seed(storage, Policy(paused=True))
    meter = await meter_for(storage)
    assert await meter.recheck() == "invalid_api_key"
    assert await meter.begin() == "invalid_api_key"
    assert await read_window(storage) is None


async def test_lost_execution_claim_does_not_consume_capacity(storage):
    await seed(storage, Policy(rpm=1))
    meter = await meter_for(storage)
    meter.claim = Claim("missing", "expired")
    assert await meter.recheck() == "execution_expired"
    assert await meter.begin() == "execution_expired"
    assert not await read_window(storage)
    fresh = await meter_for(storage)
    assert await fresh.begin() is None
    with pytest.raises(RuntimeError, match="fresh meter"):
        await fresh.admit_count()
    assert await read_window(storage) == [fresh.started]


async def test_connection_counters_without_a_generation_record(storage):
    await seed(storage, Policy())
    meter = await meter_for(storage)
    meter.connection = "a"
    assert await meter.begin() is None
    meter.dispatch()
    meter.stats["total_tokens"] = 12
    await meter.finish()
    async with AsyncSession(storage) as session:
        usage = await session.get(db.ConnectionUsage, ("local", "a"))
        assert usage.activity["day"]["requests"] == 1
        assert usage.activity["day"]["tokens"] == 12
        assert await session.get(db.ConnectionUsage, ("local", "b")) is None
