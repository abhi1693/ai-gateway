import hashlib
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException, Request
from inference.service import Router
from jobs import batch_uploads
from sqlmodel import select
from storage import database as db
from test_batches import AUTH, Policy, item, seed

PATH = "/v1/uploads"
RAW = b"\n".join(json.dumps(item(name, name + "/m")).encode() for name in ("a", "b"))
META = {
    "bytes": len(RAW),
    "filename": "data.jsonl",
    "purpose": "batch",
    "mime_type": "application/jsonl",
}


async def test_multipart(storage):
    await seed(storage, Policy())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=Router(storage)),
        base_url="http://test",
        headers=AUTH,
    ) as c:
        made = await c.post(PATH, json=META)
        assert made.status_code == 200, made.text
        path = PATH + "/" + made.json()["id"]
        invalid_part = await c.post(path + "/parts", files={"data": (None, "text")})
        assert invalid_part.status_code == 400
        assert invalid_part.json()["error"]["code"] == "invalid_upload"
        ids = []
        for raw in [RAW[12:], RAW[:12]]:
            res = await c.post(path + "/parts", files={"data": ("part", raw)})
            assert res.status_code == 200, res.text
            ids.insert(0, res.json()["id"])
        for bad in [
            {},
            {"part_ids": None},
            {"part_ids": ids[0]},
            {"part_ids": [ids[0], {}]},
            {"part_ids": ids[:1]},
            {"part_ids": ids, "md5": "bad"},
            {"part_ids": [ids[0]] * 2},
        ]:
            assert (await c.post(path + "/complete", json=bad)).status_code == 400
        body = {
            "part_ids": ids,
            "md5": hashlib.md5(RAW, usedforsecurity=False).hexdigest(),
        }
        done = await c.post(path + "/complete", json=body)
        assert done.status_code == 200, done.text
        file = done.json()["file"]["id"]
        assert (await c.get("/v1/files/" + file + "/content")).content == RAW
        assert (await c.post(path + "/complete", json=body)).status_code == 404
        batch = await c.post("/v1/batches", json={"input_file_id": file})
        assert batch.json()["request_counts"]["total"] == 2, batch.text
    async with db.AsyncSession(storage) as session:
        assert not (await session.exec(select(db.StoredResponse))).all()


async def test_cancel(storage):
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
        transport=httpx.ASGITransport(app=Router(storage)),
        base_url="http://test",
        headers=AUTH,
    ) as c:
        assert (await c.post(PATH, json={**META, "bytes": 0})).status_code == 400
        path = PATH + "/" + (await c.post(PATH, json=META)).json()["id"]
        other = {"Authorization": "Bearer air_other"}
        assert (await c.post(path + "/cancel", headers=other)).status_code == 404
        assert (
            await c.post(path + "/parts", files={"data": RAW}, headers=other)
        ).status_code == 404
        assert (await c.post(path + "/parts", files={"data": RAW})).status_code == 200
        assert (await c.post(path + "/parts", files={"data": RAW})).status_code == 400
        assert (await c.post(path + "/cancel")).json()["status"] == "cancelled"
        assert (await c.post(path + "/parts", files={"data": RAW})).status_code == 404
    async with db.AsyncSession(storage) as session:
        assert not (await session.exec(select(db.StoredResponse))).all()


async def test_upload_sdk_and_expiry(storage):
    from openai import AsyncOpenAI

    await seed(storage, Policy())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=Router(storage)), base_url="http://test"
    ) as c:
        sdk = AsyncOpenAI(
            api_key=AUTH["Authorization"].split()[1],
            base_url="http://test/v1",
            http_client=c,
            max_retries=0,
        )
        pending = await sdk.uploads.create(**META)
        assert pending.expires_at - pending.created_at == 3600
        part = await sdk.uploads.parts.create(pending.id, data=RAW)
        done = await sdk.uploads.complete(pending.id, part_ids=[part.id])
        assert done.status == "completed"
        assert done.file.bytes == len(RAW)
        expired = await sdk.uploads.create(**META)
        async with db.AsyncSession(storage) as session, session.begin():
            row = await session.get(db.StoredResponse, expired.id)
            row.expires = 0
        assert (
            await c.post(PATH + "/" + expired.id + "/cancel", headers=AUTH)
        ).status_code == 404


async def test_metadata_limit_does_not_apply_to_parts(storage):
    await seed(storage, Policy())
    data = b"x" * (batch_uploads.LIMIT + 1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=Router(storage)),
        base_url="http://test",
        headers=AUTH,
    ) as client:
        oversized = await client.post(PATH, json={**META, "filename": data.decode()})
        assert oversized.status_code == 413
        created = await client.post(PATH, json={**META, "bytes": len(data)})
        assert created.status_code == 200
        path = PATH + "/" + created.json()["id"]
        part = await client.post(path + "/parts", files={"data": ("part", data)})
        assert part.status_code == 200
        for action in ("/complete", "/cancel"):
            rejected = await client.post(
                path + action, json={"part_ids": [data.decode()]}
            )
            assert rejected.status_code == 413
        assert (await client.post(path + "/cancel")).status_code == 200


@pytest.mark.parametrize("raw", [b"{", b'{"bytes":1,"bytes":2}', b"[]"])
def test_invalid_upload_metadata(raw):
    request = Request(
        {"type": "http", "headers": [(b"content-type", b"application/json")]}
    )
    with pytest.raises(HTTPException) as error:
        batch_uploads.parse_metadata(request, raw)
    assert (error.value.status_code, error.value.detail) == (400, "invalid_upload")


@pytest.mark.parametrize("timeout", [False, True])
async def test_upload_metadata_read_failure(timeout):
    receive = AsyncMock(
        side_effect=(
            TimeoutError
            if timeout
            else [
                {
                    "type": "http.request",
                    "body": b"x" * batch_uploads.LIMIT,
                    "more_body": True,
                },
                {"type": "http.request", "body": b"y"},
            ]
        )
    )
    with pytest.raises(HTTPException) as error:
        await batch_uploads.read_metadata(Request({"type": "http"}, receive))
    expected = (400, "invalid_upload") if timeout else (413, "request_too_large")
    assert error.value.status_code == expected[0]
    assert error.value.detail == expected[1]
