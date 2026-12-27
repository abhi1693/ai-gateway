"""Signed-in inspection of live entries is read-only and isolated by workspace."""

from dataclasses import replace
from time import time

import pytest
from test_account import SCOPE, account, create
from test_cache_admin import CONNECTIONS, DRAFT
from test_playground import CHATS, SEND, respond, signed_in, submission
from test_response_cache import STATUS, enable_workspace

LOCAL = CONNECTIONS + "/local"
ENTRIES = LOCAL + "/entries"


def answer_url(reply):
    return ENTRIES + "/" + reply.headers["x-ai-trace-id"]


@pytest.mark.parametrize("direct", [False, True], ids=["listing", "answer"])
def test_cached_playground_answers_are_private_between_managers(storage, direct):
    from identity.browser_sessions import COOKIE
    from test_account_members import join, shared, workspaces
    from test_playground import configure_playground

    with signed_in(storage) as (owner, _), signed_in(storage, "bob") as (admin, _):
        org = shared(owner)
        join(owner, admin, org, "admin")
        owner.headers[SCOPE] = workspaces(owner, org)[0]["id"]
        token = configure_playground(owner)
        enable_workspace(owner)
        # Use the same router and its in-memory cache with two genuine sessions.
        other = {
            "Cookie": f"{COOKIE}={admin.cookies[COOKIE]}",
            "X-CSRF-Token": admin.headers["X-CSRF-Token"],
        }
        mine = owner.post(SEND, json=submission(token, "First chat"))
        theirs = owner.post(SEND, json=submission(token, "Second chat"), headers=other)
        assert mine.headers[STATUS] == theirs.headers[STATUS] == "MISS"
        if direct:
            assert owner.get(answer_url(mine)).status_code == 200
            assert owner.get(answer_url(theirs), headers=other).status_code == 200
            assert owner.get(answer_url(theirs)).status_code == 404
            assert owner.get(answer_url(mine), headers=other).status_code == 404
        else:
            page = owner.get(ENTRIES + "?limit=1").json()
            assert page["total"] == 1
            assert page["items"][0]["chat_id"] == mine.headers["x-playground-chat"]
            assert owner.get(ENTRIES + "?offset=1").json()["items"] == []
            search = {"search": mine.headers["x-ai-trace-id"]}
            assert owner.get(ENTRIES, params=search, headers=other).json()["total"] == 0


@pytest.mark.parametrize("stream", [True, False])
async def test_cache_entries_inspect_playground(storage, stream):
    calls = []

    def provider(request):
        if request.method == "POST":
            calls.append(1)
        return respond(request)

    with signed_in(storage, handler=provider) as (client, token):
        enable_workspace(client)
        now = time()
        first = client.post(SEND, json=submission(token, stream=stream))
        assert first.headers[STATUS] == "MISS"
        chat = first.headers["x-playground-chat"]
        again = submission(
            token, chat_id=chat, head=first.headers["x-playground-turn"], stream=stream
        )
        hit = client.post(SEND, json=again)
        assert hit.headers[STATUS] == "HIT"
        listing = client.get(ENTRIES)
        assert listing.status_code == 200, listing.text
        assert listing.headers["cache-control"] == "no-store"
        page = listing.json()
        assert page["total"] == 1
        (item,) = page["items"]
        assert now <= item["created"] <= time()
        assert item["expires"] == pytest.approx(item["created"] + 300, abs=0.01)
        store = client.app.routes[-1].app.cache.stores["memory"]
        (entry,) = store.entries.values()
        assert item == {
            "trace_id": first.headers["x-ai-trace-id"],
            "requested": "first/m",
            "connection": "first",
            "model": "m",
            "streaming": stream,
            "chat_id": chat,
            "turn": 1,
            "created": item["created"],
            "expires": item["expires"],
            "hits": 1,
            "size_bytes": len(entry.record.payload),
        }
        for secret in ("private prompt", "reply", token["token_id"], *store.entries):
            assert secret not in listing.text
        answer = client.get(answer_url(first))
        assert answer.status_code == 200, answer.text
        assert answer.headers["cache-control"] == "no-store"
        assert answer.json() == {"answers": ["A reply 🦊"]}
        assert client.get(answer_url(hit)).status_code == 404
        assert client.get(ENTRIES).json() == page
        assert calls == [1]
        assert client.delete(CHATS + "/" + chat).is_success
        assert client.get(answer_url(first)).status_code == 404
        assert client.get(ENTRIES).json() == {"items": [], "total": 0}


async def test_cache_entries_paging_scope_and_expiry(storage):
    with signed_in(storage) as (client, token):
        enable_workspace(client)
        first = client.post(SEND, json=submission(token, "one"))
        second = client.post(SEND, json=submission(token, "two"))
        assert first.headers[STATUS] == second.headers[STATUS] == "MISS"
        store = client.app.routes[-1].app.cache.stores["memory"]
        before = list(store.entries)
        assert client.get(answer_url(first)).status_code == 200
        page = client.get(ENTRIES + "?limit=1&offset=0").json()
        assert page["total"] == 2
        assert [i["trace_id"] for i in page["items"]] == [
            second.headers["x-ai-trace-id"]
        ]
        tail = client.get(ENTRIES + "?limit=1&offset=1").json()
        assert tail["items"][0]["trace_id"] == first.headers["x-ai-trace-id"]
        assert list(store.entries) == before
        assert client.get(ENTRIES + "?limit=101").status_code == 422
        assert client.get(ENTRIES + "?offset=-1").status_code == 422
        assert client.get(ENTRIES + "?search=FIRST").json()["total"] == 2
        assert client.get(ENTRIES + "?search=reply").json()["total"] == 0
        added = client.post(CONNECTIONS, json={**DRAFT, "revision": 2})
        assert added.is_success, added.text
        other = CONNECTIONS + "/" + added.json()["id"]
        assert client.get(other + "/entries").json()["total"] == 0
        assert client.get(answer_url(first).replace(LOCAL, other)).status_code == 404
        workspace = account(client)["workspaces"][0]["id"]
        client.headers[SCOPE] = create(client)["id"]
        assert client.get(ENTRIES).json()["total"] == 0
        assert client.get(answer_url(first)).status_code == 404
        client.headers[SCOPE] = workspace
        assert client.get(answer_url(first)).status_code == 200
        entry = store.entries[before[0]]
        entry.record = replace(entry.record, payload=b"untrusted answer")
        bad = client.get(answer_url(first))
        assert bad.status_code == 404
        assert "untrusted" not in bad.text
        store.clock = lambda: entry.expires + 301
        assert client.get(ENTRIES).json() == {"items": [], "total": 0}
        assert client.get(answer_url(second)).status_code == 404
        client.cookies.clear()
        for url in (ENTRIES, answer_url(first)):
            assert client.get(url).status_code == 401


async def test_cache_entries_response_replacement_and_clear_during_view(
    storage, monkeypatch
):
    from caching import inspection

    with signed_in(storage) as (client, _):
        token = client.post(
            "/api/workspace/tokens",
            json={"name": "Inspector", "policy": {"models": ["m"]}},
        ).json()["token"]
        enable_workspace(client)
        auth = {"Authorization": "Bearer " + token}
        data = submission({})["request"]
        first = client.post("/v1/chat/completions", json=data, headers=auth)
        assert first.headers[STATUS] == "MISS"
        original = client.get(answer_url(first))
        assert original.json() == {"answers": ["A reply 🦊"]}
        refreshed = client.post(
            "/v1/chat/completions",
            json=data,
            headers={**auth, "X-AI-Cache": "refresh"},
        )
        assert refreshed.headers[STATUS] == "REFRESH"
        assert client.get(answer_url(first)).status_code == 404
        (row,) = client.get(ENTRIES).json()["items"]
        assert row["trace_id"] == refreshed.headers["x-ai-trace-id"]
        assert row["chat_id"] is row["turn"] is None
        assert row["hits"] == 0
        store = client.app.routes[-1].app.cache.stores["memory"]
        compute = inspection.compute

        async def remove_on_decode(fn, key, record, *args):
            result = await compute(fn, key, record, *args)
            assert await store.delete(key, record.generation)
            return result

        monkeypatch.setattr(inspection, "compute", remove_on_decode)
        expired = client.get(answer_url(refreshed))
        assert expired.status_code == 404
        assert "A reply" not in expired.text
        assert client.get(ENTRIES).json()["total"] == 0


async def test_cache_entries_owner_session_required_even_with_token(
    storage, monkeypatch
):
    import test_playground
    from test_workspace import IdP

    idp = IdP()
    monkeypatch.setattr(test_playground, "IdP", lambda: idp)
    with signed_in(storage) as (client, _):
        token = client.post(
            "/api/workspace/tokens",
            json={"name": "Viewer", "policy": {"models": ["m"]}},
        ).json()["token"]
        enable_workspace(client)
        auth = {"Authorization": "Bearer " + token}
        first = client.post(
            "/v1/chat/completions", json=submission({})["request"], headers=auth
        )
        assert first.headers[STATUS] == "MISS"
        assert client.get(answer_url(first)).status_code == 200
        owner = client.headers[SCOPE]
        client.cookies.clear()
        client.headers.pop("X-CSRF-Token")
        for url in (ENTRIES, answer_url(first)):
            assert client.get(url, headers=auth).status_code == 401
        assert idp.login(client, "other", register=True).status_code == 303
        assert client.get(ENTRIES).json()["total"] == 0
        assert client.get(answer_url(first)).status_code == 404
        client.headers[SCOPE] = owner
        for url in (ENTRIES, answer_url(first)):
            denied = client.get(url)
            assert denied.status_code == 404
            assert "reply" not in denied.text
            assert "first/m" not in denied.text
