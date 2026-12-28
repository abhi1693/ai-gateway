import json

import httpx
import pytest
from fastapi import HTTPException
from identity.token_policy import Policy
from inference.service import Router
from storage import batch_store, job_store
from storage.database import InferenceJob
from test_routing import AUTH, DATA, seed, update_alias

PATH = "/v1/batches"


def item(name, model):
    return {
        "custom_id": name,
        "method": "POST",
        "url": "/v1/chat/completions",
        "body": {**DATA, "model": model},
    }


@pytest.mark.parametrize("group_id", [None, "batch_" + "a" * 32])
def test_missing_batch_metadata(group_id):
    job = InferenceJob.model_construct(group_id=group_id, group_item=None)
    with pytest.raises(HTTPException) as error:
        batch_store.describe([job])
    assert error.value.status_code == 503
    assert error.value.detail == "batch_unavailable"


@pytest.mark.parametrize(
    "metadata",
    [b"not-json", b"{}", b"[]", b'[false,1,"id",null]', b'[0,1,"id",42]'],
)
def test_malformed_batch_metadata_is_unavailable(storage, metadata):
    group = "batch_" + "a" * 32
    job = InferenceJob(
        id="job",
        owner="local",
        token_id="test",
        scope="test",
        dedupe="test",
        fingerprint="test",
        status="queued",
        created=0,
        deadline=9_999_999_999,
        available=0,
        group_id=group,
    )
    job.group_item = job_store.encrypt(job, "group:" + group, metadata)
    with pytest.raises(HTTPException) as error:
        batch_store.describe([job])
    assert error.value.status_code == 503
    assert error.value.detail == "batch_unavailable"


@pytest.mark.parametrize("upload", [False, True])
async def test_batches(storage, upload):
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": "m"} for n in ("a", "b")],
    )
    calls = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        assert req.url.path == "/v1/chat/completions"
        calls.append(req.url.host)
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 1,
                    "total_tokens": 5,
                },
            },
        )

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        rows = [item("first", "a/m"), item("second", "b/m"), item("alias", "test")]
        body = {"requests": rows}
        if upload:
            raw = b"\n".join(json.dumps(row).encode() for row in rows)
            res = await c.post(
                "/v1/files",
                data={"purpose": "batch"},
                files={"file": ("test.jsonl", raw)},
            )
            assert res.status_code == 200, res.text
            file = res.json()["id"]
            assert (await c.get(f"/v1/files/{file}/content")).content == raw
            body = {
                "endpoint": "/v1/chat/completions",
                "completion_window": "24h",
                "input_file_id": file,
            }
        key = {"Idempotency-Key": "bulk"}
        res = await c.post(PATH, json=body, headers=key)
        assert res.status_code == 200, res.text
        view = res.json()
        path = res.headers["location"]
        assert view["request_counts"]["total"] == 3
        assert (await c.post(PATH, json=body, headers=key)).json()["id"] == view["id"]
        assert (
            await c.post(PATH, json={"requests": rows[:1]}, headers=key)
        ).status_code == 409
        assert (await c.get(PATH)).json()["data"] == [view]
        if upload:
            assert (await c.delete("/v1/files/" + file)).status_code == 200
        for _ in rows:
            job = await job_store.claim(storage, batch=False)
            assert await router.jobs.execute(job) == "succeeded"
        assert await job_store.claim(storage) is None
        assert set(calls) == {"a.example", "b.example"}
        view = (await c.get(path)).json()
        assert view["status"] == "completed"
        result = await c.get("/v1/files/" + view["output_file_id"] + "/content")
        results = [json.loads(line) for line in result.text.splitlines()]
        assert [line["custom_id"] for line in results] == ["first", "second", "alias"]
        assert all(
            line["response"]["body"]["choices"][0]["message"]["content"] == "ok"
            for line in results
        )
        assert "input_messages" not in result.text


async def test_batch_atomic_cancel(storage):
    await seed(storage, Policy(connections=["provider/a"]))
    router = Router(storage)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        row = item("id", "a/m")
        for other in (
            row,
            item("other", "b/m"),
            {**row, "custom_id": "stream", "body": {**row["body"], "stream": True}},
        ):
            res = await c.post(PATH, json={"requests": [row, other]})
            assert res.status_code in (400, 403, 404), res.text
        assert await job_store.claim(storage) is None
        res = await c.post(PATH, json={"requests": [row]})
        view = (await c.post(res.headers["location"] + "/cancel")).json()
        assert view["status"] == "cancelled"
        assert await job_store.claim(storage) is None
        failed = await c.get("/v1/files/" + view["error_file_id"] + "/content")
        assert failed.json()["error"]["code"] == "job_cancelled"


async def test_batch_limits_and_isolation(storage):
    import asyncio

    from openai import AsyncOpenAI
    from storage import database as db

    await seed(storage, Policy())
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                project="app",
                digest=db.digest("air_second"),
                id="second",
                label="second",
                policy=Policy().model_dump(),
            )
        )
    router = Router(storage)
    router.jobs.settings = router.jobs.settings.model_copy(
        update={"jobs_max_pending": 2}
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        sdk = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        )
        raw = json.dumps(item("sdk-id", "a/m")).encode()
        file = await sdk.files.create(file=("input.jsonl", raw), purpose="batch")

        async def create():
            return await sdk.batches.create(
                input_file_id=file.id,
                endpoint="/v1/chat/completions",
                completion_window="24h",
                extra_headers={"Idempotency-Key": "concurrent"},
            )

        first, second = await asyncio.gather(create(), create())
        assert first.id == second.id
        assert (await sdk.batches.retrieve(first.id)).request_counts.total == 1
        different = {"Authorization": "Bearer air_second"}
        path = PATH + "/" + first.id
        for url in (path, "/v1/files/" + file.id + "/content"):
            assert (await c.get(url, headers=different)).status_code == 404
        assert (await c.post(path + "/cancel", headers=different)).status_code == 404
        assert (await c.get(PATH, headers=different)).json()["data"] == []
        res = await c.post(
            PATH, json={"requests": [item("one", "a/m"), item("two", "a/m")]}
        )
        assert res.status_code == 429, res.text
        assert len((await c.get("/v1/jobs")).json()["data"]) == 1
        assert (await sdk.batches.cancel(first.id)).status == "cancelled"
        async with db.AsyncSession(storage) as session:
            saved = await session.get(db.BatchInput, file.id)
            assert b"sdk-id" not in saved.payload
        await sdk.files.delete(file.id)
        assert (await c.get("/v1/files/" + file.id + "/content")).status_code == 404


async def test_mixed_batch(storage):
    from test_alias_execution import provider

    await seed(storage, Policy())
    router = Router(storage, transport=httpx.MockTransport(provider([], "done")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        submitted = await c.post(
            PATH, json={"requests": [item("one", "a/m"), item("bad", "a/missing")]}
        )
        for _ in range(2):
            await router.jobs.execute(await job_store.claim(storage))
        view = (await c.get(submitted.headers["location"])).json()
        assert view["request_counts"] == {"total": 2, "failed": 1, "completed": 1}, view
        for key, expected in [("output_file_id", "one"), ("error_file_id", "bad")]:
            result = await c.get("/v1/files/" + view[key] + "/content")
            assert result.json()["custom_id"] == expected


async def test_file_metadata(storage):
    from openai import AsyncOpenAI
    from storage import database as db

    await seed(storage, Policy())
    router = Router(storage)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        sdk = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        )
        raw = json.dumps(item("private", "a/m")).encode()
        first = await sdk.files.create(file=("batch.jsonl", raw), purpose="batch")
        second = await sdk.files.create(
            file=("batch.jsonl", raw + b"\n"), purpose="batch"
        )
        assert (await sdk.files.retrieve(first.id)) == first
        assert first.bytes == len(raw)
        assert first.expires_at > first.created_at
        assert [f.id async for f in sdk.files.list(limit=1, purpose="batch")] == [
            second.id,
            first.id,
        ]
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError):
            async with db.AsyncSession(storage) as session, session.begin():
                row = await session.get(db.BatchInput, first.id)
                row.size_bytes = None
        async with db.AsyncSession(storage) as session, session.begin():
            old = await session.get(db.BatchInput, first.id)
            old.payload = b"unreadable"
            new = await session.get(db.BatchInput, second.id)
            new.payload = b"unreadable"
        page = await c.get("/v1/files?order=asc")
        assert page.headers["cache-control"] == "no-store"
        assert "private" not in page.text
        assert [f["bytes"] for f in page.json()["data"]] == [len(raw), len(raw) + 1]
        assert (await c.get("/v1/files?limit=0")).status_code == 400
        assert (await c.get("/v1/files?purpose=assistants")).status_code == 400
        async with db.AsyncSession(storage) as session, session.begin():
            old = await session.get(db.BatchInput, first.id)
            old.scope = "other"
            new = await session.get(db.BatchInput, second.id)
            new.created = 0
        assert (await c.get("/v1/files")).json()["data"] == []
        for f in (first, second):
            assert (await c.get("/v1/files/" + f.id)).status_code == 404
            assert (await c.get("/v1/files?after=" + f.id)).status_code == 404
