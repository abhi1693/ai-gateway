import httpx
import pytest
from inference.service import Router
from storage import job_store
from test_alias_execution import AUTH, Policy, provider, seed
from test_embedding_providers import configure
from test_native_api import output
from test_routing import update_alias

PATH = "/v1/messages/batches"
KEY = {"x-api-key": "air_test"}


def item(name, model="a/m"):
    return {
        "custom_id": name,
        "params": {
            "model": model,
            "max_tokens": 64,
            "system": "Be brief",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "hello"}]}
            ],
        },
    }


async def test_sdk(storage):
    import anthropic
    import httpx2

    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": "m"} for n in ("a", "b")],
    )
    calls = []
    router = Router(storage, transport=httpx.MockTransport(provider(calls, "ok")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test"
    ) as c:

        async def send(req):
            res = await c.request(
                req.method, str(req.url), headers=dict(req.headers), content=req.content
            )
            assert res.is_success, res.text
            return httpx2.Response(
                res.status_code, headers=dict(res.headers), content=res.content
            )

        sdk = anthropic.AsyncAnthropic(
            api_key="air_test",
            base_url="http://test",
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(send)),
            max_retries=0,
        )
        api = sdk.messages.batches
        batch = await api.create(
            requests=[
                item("one"),
                item("two", "b/m"),
                item("alias", "test"),
                item("bad", "a/missing"),
            ]
        )
        assert batch.request_counts.processing == 4
        assert (await api.list()).data[0].id == batch.id
        assert (await c.get("/v1/batches", headers=AUTH)).json()["data"] == []
        url = PATH + "/" + batch.id
        assert (await c.delete(url, headers=KEY)).status_code == 409
        assert (await c.get(url + "/results", headers=KEY)).status_code == 409
        for _ in range(4):
            await router.jobs.execute(await job_store.claim(storage))
        ended = await api.retrieve(batch.id)
        assert ended.processing_status == "ended"
        assert ended.request_counts.succeeded == 3
        assert ended.request_counts.errored == 1
        rows = [r async for r in await api.results(batch.id)]
        assert [r.custom_id for r in rows] == ["one", "two", "alias", "bad"]
        assert rows[0].result.message.content[0].text == "ok"
        assert rows[0].result.message.usage.output_tokens == 3
        assert rows[-1].result.type == "errored"
        assert (await api.delete(batch.id)).message_batch_id == batch.id
        assert (await c.get(url, headers=KEY)).status_code == 404


async def test_cancel(storage):
    await seed(storage, Policy())
    router = Router(storage)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=KEY
    ) as c:
        payload = {"requests": [item("one")]}
        for bad in (
            [item("x"), item("x")],
            [item("ok"), item("bad id")],
            [item("ok"), {"custom_id": "x", "params": {}}],
        ):
            assert (await c.post(PATH, json={"requests": bad})).status_code == 400
        assert not await job_store.claim(storage)

        async def create():
            return await c.post(PATH, json=payload, headers={"Idempotency-Key": "test"})

        first = await create()
        url = first.headers["location"]
        assert (await create()).json()["id"] == first.json()["id"]
        second = await c.post(PATH, json=payload)
        page = (await c.get(PATH + "?limit=1")).json()
        assert page["has_more"]
        assert page["last_id"] == second.json()["id"]
        assert (await c.get(PATH + "?after_id=" + page["last_id"])).json()[
            "first_id"
        ] == first.json()["id"]
        assert (await c.post(url + "/cancel")).json()["request_counts"]["canceled"] == 1
        assert (await c.get(url + "/results")).json()["result"]["type"] == "canceled"
        assert (await c.delete(url)).status_code == 200
        assert (await create()).status_code == 409


@pytest.mark.parametrize(
    "service",
    [
        "openai",
        "openrouter",
        "xai",
        "groq",
        "mistral",
        "deepseek",
        "fireworks",
        "together",
        "vllm",
        "lmstudio",
        "ollama",
        "custom",
        "anthropic",
        "gemini",
    ],
)
async def test_provider(storage, service):
    await configure(storage, service)

    def send(req):
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json=output(True))
        return provider([], "Hi")(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        made = await c.post(PATH, json={"requests": [item("first")]})
        assert made.status_code == 200, made.text
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        status = (await c.get(made.headers["location"])).json()
        res = await c.get(status["results_url"])
        assert res.json()["result"]["message"]["content"][0]["text"] == "Hi"


async def test_token_isolation(storage):
    from storage import database as db

    await seed(storage, Policy())
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.ApiToken(
                owner="local",
                project="app",
                issued_to="owner",
                digest=db.digest("air_other"),
                label="other",
            )
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=Router(storage)), base_url="http://test"
    ) as c:
        url = (
            await c.post(PATH, json={"requests": [item("one")]}, headers=KEY)
        ).headers["location"]
        other = {"x-api-key": "air_other"}
        assert (await c.get(PATH, headers=other)).json()["data"] == []
        for method, suffix in [
            ("GET", ""),
            ("DELETE", ""),
            ("POST", "/cancel"),
            ("GET", "/results"),
        ]:
            assert (
                await c.request(method, url + suffix, headers=other)
            ).status_code == 404
        assert (await c.get(url, headers={**KEY, **AUTH})).status_code == 401
        assert (await c.get(url, headers=KEY)).json()["request_counts"][
            "processing"
        ] == 1
