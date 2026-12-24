"""Multi-image dispatch must preserve roles, bytes and authorization."""

import base64
import io
import json
import time

import httpx
import pytest
from config.settings import OPENAI_BASE, Alias, Settings
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import replay_checks, routing
from inference.evaluation import Trial
from inference.service import Router
from media import content_files
from PIL import Image
from protocols import codex_chat
from protocols.chat_protocol import image_output_blocks
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from storage import job_store
from test_completions import AUTH, CHAT, gateway
from test_openai_images import ASTRA, FLARE, TARGET, client, png, request


def fixture_image(color, fmt="PNG", size=(20, 12), *, animated=False):
    buffer = io.BytesIO()
    mode = "RGBA" if fmt == "PNG" else "RGB"
    image = Image.new(mode, size, color)
    options = {}
    if animated:
        options = {"save_all": True, "append_images": [Image.new(mode, size, "yellow")]}
    image.save(buffer, fmt, **options)
    return (
        "data:image/"
        + fmt.lower()
        + ";base64,"
        + base64.b64encode(buffer.getvalue()).decode()
    )


SOURCE = fixture_image("navy")
LOGO = fixture_image("teal", "WEBP", (12, 12))
STYLE = fixture_image("orange", "JPEG", (24, 32))
MASK = fixture_image((0, 0, 0, 0))
INSTRUCTION = (
    "Replace the badge with the logo in reference 1 using reference 2 for color."
)
SETTINGS = {"size": "1536x864", "quality": "low"}


def picture(url):
    return {"type": "image_url", "image_url": {"url": url}}


def edit(model=FLARE, *, action="edit", mask=MASK, settings=SETTINGS, parts=None):
    config = {**settings}
    if action:
        config["action"] = action
    if mask is not None:
        config["mask"] = mask
    if parts is None:
        parts = [
            {"type": "file", "file": {"filename": "poster.png", "file_data": SOURCE}},
            picture(LOGO),
            {
                "type": "file",
                "file": {"filename": "palette.jpeg", "file_data": STYLE.split(",")[1]},
            },
        ]
    content = [{"type": "text", "text": INSTRUCTION}, *parts]
    return request(
        model,
        messages=[{"role": "user", "content": content}],
        **({"image": config} if config else {}),
    )


def generated(encoded):
    return httpx.Response(
        200,
        json={
            "data": [{"b64_json": encoded}],
            "usage": {"input_tokens": 17, "output_tokens": 42},
        },
    )


def test_image_evaluation_requires_delivery_and_respects_text_assertions():
    case = Trial(revision=1, target="art", token_id="test", request=edit())
    message = {"images": [picture(SOURCE)], "content": None}
    response = {"choices": [{"finish_reason": "stop", "message": message}]}
    assert replay_checks.accepted(response, case, [])
    assert not replay_checks.accepted(
        response, case.model_copy(update={"contains": ["ready"]}), []
    )
    message["content"] = "Image ready."
    for bad in (
        [],
        [picture("https://example.com/a.png")],
        [picture("data:image/png;base64,???")],
    ):
        message["images"] = bad
        assert not replay_checks.accepted(response, case, [])
    del message["images"]
    assert not replay_checks.accepted(response, case, [])


def test_automatic_image_output_respects_alias_restrictions():
    alias = Alias(
        targets=[{"connection": "studio", "model": "m"}],
        image_references=False,
    )
    data = {"messages": [{"role": "user", "content": [picture(SOURCE), picture(LOGO)]}]}
    flags = {"image_generation": True, "image_editing": True, "image_references": True}
    assert image_output_blocks("studio", data, flags, decision=False, alias=None) == {}
    assert image_output_blocks("studio", data, flags, decision=False, alias=alias) == {
        "studio": "image_references_disabled"
    }


@pytest.mark.parametrize(
    "feature,urls",
    [
        ("image_generation", []),
        ("image_editing", [SOURCE]),
        ("image_references", [SOURCE, LOGO]),
    ],
)
def test_automatic_cannot_bypass_image_policy_or_break_vision(feature, urls):
    responses = [{"content": "Text description"}, {"images": [picture(LOGO)]}]

    def send(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "m",
                            "input_modalities": ["text", "image"],
                            "output_modalities": ["text", "image"],
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"choices": [{"message": responses.pop(0)}]})

    cfg = Settings(
        providers={"studio": {"base_url": "https://studio.example/v1"}},
        features={"studio": {"defaults": {feature: False}}},
        projects={"test": {"providers": ["studio"]}},
    )
    app = gateway(
        cfg,
        {AUTH["Authorization"]: "test"},
        transport=httpx.MockTransport(send),
        keys={"studio": "fixture-key"},
    )
    body = {
        "model": TARGET + "m",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe the scene"},
                    *map(picture, urls),
                ],
            }
        ],
    }
    with TestClient(app, headers=AUTH) as c:
        text = c.post(CHAT, json=body)
        assert text.status_code == 200
        assert "Text description" in text.text
        automatic = c.post(CHAT, json=body)
        assert automatic.status_code == 403
        assert LOGO not in automatic.text
        assert automatic.json()["error"]["code"] == feature + "_disabled"


@pytest.mark.parametrize("model", ["gpt-image-2", FLARE, ASTRA])
@pytest.mark.parametrize("generate", [False, True])
def test_exact_mapping(model, generate):
    output = png()
    urls = [LOGO, STYLE] if generate else [SOURCE, LOGO, STYLE]
    action = "generate" if generate else "edit"
    body = (
        edit(model, action=action, mask=None, parts=list(map(picture, urls)))
        if generate
        else edit(model)
    )
    calls = []

    def send(req):
        calls.append(req.url.path)
        assert req.method == "POST"
        data = json.loads(req.content)
        assert data["model"] == model
        assert data["store"] is False
        options = {"output_format": "png", **SETTINGS}
        if model == ASTRA:
            assert req.url.path == "/v1/responses"
            assert data["tool_choice"] == {"type": "image_generation"}
            assert data["max_tool_calls"] == 1
            tool = {"type": "image_generation", "action": action, **options}
            if not generate:
                tool["input_image_mask"] = {"image_url": MASK}
            assert data["tools"] == [tool]
            (message,) = data["input"]
            first, *others = message["content"]
            assert first["type"] == "input_text"
            assert message["role"] == "user"
            assert others == [{"type": "input_image", "image_url": url} for url in urls]
            prompt = first["text"]
            result = httpx.Response(
                200,
                json={
                    "status": "completed",
                    "output": [
                        {
                            "type": "image_generation_call",
                            "result": output,
                            "status": "completed",
                        }
                    ],
                },
            )
        else:
            assert req.url.path == "/v1/images/edits"
            prompt = data.pop("prompt")
            assert data == {
                "model": model,
                "n": 1,
                "store": False,
                **options,
                "images": [{"image_url": url} for url in urls],
                **({} if generate else {"mask": {"image_url": MASK}}),
            }
            result = generated(output)
        assert prompt.endswith(INSTRUCTION)
        assert (
            "visual references only" if generate else "Image 1 is the source"
        ) in prompt
        assert not any(url in prompt for url in (SOURCE, LOGO, STYLE, MASK))
        return result

    with client(send) as c:
        contract = c.options(CHAT, params={"model": TARGET + model}).json()
        (variant,) = [v for v in contract["variants"] if v["image_backend"]]
        assert all(
            variant[k] for k in ("image_editing", "image_references", "image_mask")
        )
        assert "image" in variant["input_modalities"]
        assert "image" in variant["parameters"]
        assert contract["files"]["image_inputs"]["mask_counts_as_file"]
        assert c.post(CHAT + "/validate", json=body).json()["valid"]
        assert not calls
        r = c.post(CHAT, json=body)
        assert r.status_code == 200, r.text[:200]
        data = r.json()
        assert data["choices"][0]["message"]["images"] == [
            picture("data:image/png;base64," + output)
        ]
        (message,) = data["input_messages"]
        assert message["content"] == INSTRUCTION
        assert [a["purpose"] for a in message["attachments"]] == (
            ["reference", "reference"]
            if generate
            else ["source", "reference", "reference", "mask"]
        )
        assert not any(
            url.split(",")[1] in r.text for url in (SOURCE, LOGO, STYLE, MASK)
        )
        assert len(calls) == 1


def test_implicit_edit_without_mask_and_no_prompt_echo():
    def send(req):
        data = json.loads(req.content)
        assert req.url.path == "/v1/images/edits"
        assert "mask" not in data
        assert "Image 1 is the source" in data["prompt"]
        assert data["images"] == [{"image_url": SOURCE}]
        return generated(png())

    with client(send) as c:
        body = edit(action=None, mask=None, settings={}, parts=[picture(SOURCE)])
        r = c.post(CHAT, json={**body, "include_input": False})
        assert r.status_code == 200
        assert "input_messages" not in r.json()


def no_send(_):
    pytest.fail("Invalid input must not reach the provider")


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (edit(parts=[]), "image_source_required"),
        (edit(action="generate"), "image_source_required"),
        (edit(mask="https://files.invalid/mask.png"), "invalid_image_mask"),
        (edit(mask=LOGO), "invalid_image_mask"),
        (edit(mask=SOURCE), "invalid_image_mask"),
        (edit(mask=fixture_image((0, 0, 0, 1))), "invalid_image_mask"),
        (
            edit(mask=fixture_image((0, 0, 0, 0), size=(12, 12))),
            "image_mask_size_mismatch",
        ),
        (edit(mask="data:image/png;base64,d3Jvbmc="), "invalid_image_mask"),
        (edit(parts=[picture(STYLE)]), "invalid_image_mask"),
        (edit(parts=[picture(SOURCE)] * 6), "image_input_limit"),
        (edit(mask=None, parts=[picture(SOURCE)] * 7), "image_input_limit"),
        (
            edit(mask=None, parts=[picture("https://files.invalid/secret")]),
            "invalid_attachment",
        ),
        (
            edit(mask=None, parts=[picture(LOGO.replace("image/webp", "image/png"))]),
            "invalid_image_input",
        ),
        (
            edit(mask=None, parts=[picture(fixture_image("teal", animated=True))]),
            "invalid_image_input",
        ),
        (
            edit(mask=None, parts=[picture(fixture_image("teal", "GIF"))]),
            "invalid_image_input",
        ),
        (
            edit(
                mask=None,
                parts=[
                    picture(SOURCE),
                    {
                        "type": "file",
                        "file": {"filename": "sample.txt", "file_data": "YmFk"},
                    },
                ],
            ),
            "invalid_image_input",
        ),
        (
            edit(mask=None, parts=[picture("data:image/png;base64,***")]),
            "invalid_attachment",
        ),
        (
            edit(mask=None, parts=[picture("data:image/png;base64,d3Jvbmc=")]),
            "invalid_image_input",
        ),
        (edit(action="replace"), "unsupported_image_options"),
        ({**edit(), "modalities": ["text"]}, "unsupported_image_options"),
        ({**edit(), "stream": True}, "file_stream_unsupported"),
        (
            request(FLARE, messages=[{"role": "user", "content": [picture(SOURCE)]}]),
            "image_instruction_required",
        ),
        ({**edit(), "messages": edit()["messages"] * 2}, "unsupported_image_request"),
    ],
)
def test_reject_unsafe_or_incompatible_images(payload, code):
    with client(no_send) as c:
        response = c.post(CHAT, json=payload)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == code
        assert "data:image/" not in response.text
        assert "files.invalid" not in response.text


def test_file_budget_includes_mask():
    # Use a valid file envelope. Reject at shape validation, before allocating a decoder.
    large = base64.b64encode(b"x" * content_files.BYTES_LIMIT).decode()
    payload = edit(parts=[picture("data:image/png;base64," + large)])
    with pytest.raises(content_files.FileProblem, match="image_input_limit"):
        content_files.validate(payload, len(json.dumps(payload)))
    with client(no_send) as c:
        ok = edit(parts=[picture(SOURCE)] * 5)
        assert c.post(CHAT + "/validate", json=ok).json()["valid"]
    estimate = routing.input_estimate(edit(parts=[picture(SOURCE)]))
    assert estimate == routing.input_estimate(edit(parts=[picture(SOURCE)], mask=large))
    assert estimate > 8192


def test_redact_image_provider_errors():
    with client(
        lambda _: httpx.Response(
            400,
            json={
                "error": {
                    "message": "private" + MASK,
                    "param": "mask.image_url",
                    "code": "invalid_value",
                }
            },
        )
    ) as c:
        response = c.post(CHAT, json=edit())
        assert response.status_code == 400
        assert "private" not in response.text
        assert "mask" in response.json()["error"]["message"]
        assert "base64" not in response.text


def test_chat_and_codex_receive_ordered_media_and_reject_unavailable_options():
    output = png()
    sent = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "with-input",
                            "input_modalities": ["text", "image"],
                            "output_modalities": ["text", "image"],
                        },
                        {
                            "id": "text-only",
                            "input_modalities": ["text"],
                            "output_modalities": ["image"],
                        },
                        {"id": "unknown-input", "output_modalities": ["image"]},
                    ]
                },
            )
        data = json.loads(req.content)
        sent.append(data)
        assert req.url.path == "/v1/chat/completions"
        assert "image" not in data
        content = data["messages"][0]["content"]
        if isinstance(content, str):
            assert content == "A flower"
        else:
            assert "source" in content[0]["text"]
            assert content[1]["text"] == INSTRUCTION
            assert content[2:] == [picture(SOURCE), picture(LOGO), picture(STYLE)]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "images": [picture("data:image/png;base64," + output)],
                        }
                    }
                ]
            },
        )

    cfg = Settings(
        providers={"studio": {"base_url": "https://studio.example/v1"}},
        projects={"test": {"providers": ["studio"]}},
    )
    app = gateway(
        cfg,
        {AUTH["Authorization"]: "test"},
        transport=httpx.MockTransport(send),
        keys={"studio": "fixture-key"},
    )
    with TestClient(app, headers=AUTH) as c:
        for model in ("text-only", "unknown-input"):
            assert (
                c.post(CHAT, json=edit(model, mask=None, settings={})).json()["error"][
                    "code"
                ]
                == "unsupported_image_editing"
            )
            assert (
                c.post(
                    CHAT, json=edit(model, action="generate", mask=None, settings={})
                ).json()["error"]["code"]
                == "unsupported_image_references"
            )
        assert (
            c.post(CHAT, json=edit("with-input", settings={})).json()["error"]["code"]
            == "unsupported_image_mask"
        )
        assert (
            c.post(CHAT, json=edit("with-input", mask=None)).json()["error"]["code"]
            == "unsupported_image_options"
        )
        assert not sent
        assert (
            c.post(CHAT, json=edit("with-input", mask=None, settings={})).status_code
            == 200
        )
        plain = request(
            "text-only",
            messages=[{"role": "user", "content": "A flower"}],
            image={"action": "generate", "preserve_unmasked": False},
        )
        assert c.post(CHAT, json=plain).status_code == 200
        assert len(sent) == 2
        generated = c.post(
            "/v1/images/generations",
            json={"model": "studio/text-only", "prompt": "A flower"},
        )
        assert generated.json()["data"] == [{"b64_json": output}]
        path = "/v1/images/edits"
        detail = c.get("/v1/models/studio/text-only?purpose=image").json()
        assert path not in detail["supported_endpoints"]
        edited = c.post(
            path,
            json={
                "model": "studio/with-input",
                "prompt": INSTRUCTION,
                "images": [{"image_url": url} for url in (SOURCE, LOGO, STYLE)],
            },
        )
        assert edited.json()["data"] == [{"b64_json": output}]
    body = edit("test", settings={}, mask=None, parts=[picture(SOURCE), picture(LOGO)])
    thread, turn = codex_chat.translate(body, "test")
    assert "Image 1 is the source" in thread["developerInstructions"]
    assert turn["input"][1:] == [
        {"type": "image", "url": url} for url in [SOURCE, LOGO]
    ]
    missing_mask = edit("test", parts=[picture(SOURCE)])
    with pytest.raises(ValueError):
        codex_chat.translate(missing_mask, "test")


async def test_codex_edit_turn_and_automatic_image_controls(ledger, tmp_path):
    from uuid import uuid4

    from inference.pool import Account, Limits, Pool
    from websockets.asyncio.server import serve

    returned = SOURCE.split(",")[1]
    # Retain the PNG signature, IHDR and IEND, but remove the image data.
    raw = base64.b64decode(returned)
    corrupt = base64.b64encode(raw[:33] + raw[-12:]).decode()
    results = iter((returned, corrupt, returned, returned, returned, returned))
    turns = []
    tid = str(uuid4())
    saved = tmp_path / "generated_images" / tid / "picture.png"

    async def fake(ws):
        async def reply(id_, payload):
            await ws.send(json.dumps({"id": id_, "result": payload}))

        await reply(json.loads(await ws.recv())["id"], {})
        await ws.recv()
        rpc = json.loads(await ws.recv())
        if rpc["method"] == "model/list":
            await reply(rpc["id"], {"data": [{"model": "artist"}]})
            return
        thread = rpc["params"]
        await reply(
            rpc["id"],
            {
                "activePermissionProfile": {"id": thread["permissions"]},
                "thread": {"id": tid},
            },
        )
        turn = json.loads(await ws.recv())
        turns.append((thread["developerInstructions"], turn["params"]["input"]))
        await reply(turn["id"], {"turn": {"id": "u"}})
        item = {
            "type": "imageGeneration",
            "id": "picture",
            "status": "completed",
            "result": next(results),
        }
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(base64.b64decode(item["result"]))
        item["savedPath"] = str(saved)
        if len(turns) == 1:
            await ws.send(
                json.dumps(
                    {
                        "method": "item/completed",
                        "params": {"threadId": tid, "turnId": "u", "item": item},
                    }
                )
            )
        await ws.send(
            json.dumps(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": tid,
                        "turn": {"id": "u", "status": "completed", "items": [item]},
                    },
                }
            )
        )

    async with serve(fake, "127.0.0.1", 0) as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        account = Account(
            "a", url, home=tmp_path, limits=Limits(False), checked=time.monotonic()
        )
        pool = Pool([account], ledger, False)
        cfg = Settings(
            accounts={"a": {}},
            projects={"one": {"pin": "a", "providers": ["codex"]}},
            features={"a": {"defaults": {"image_references": True}}},
        )
        body = {**edit(settings={}, mask=None), "model": "a/artist"}
        api = gateway(cfg, {AUTH["Authorization"]: "one"}, pool)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api),
            base_url="https://test",
            headers=AUTH,
        ) as client:
            ok = await client.post(CHAT, json=body)
            assert ok.status_code == 200, ok.text[:256]
            assert not saved.exists()
            assert ok.json()["choices"][0]["message"]["images"] == [picture(SOURCE)]
            assert "Image 1 is the source" in turns[0][0]
            assert turns[0][1][1:] == [
                {"type": "image", "url": u} for u in [SOURCE, LOGO, STYLE]
            ]
            invalid = await client.post(CHAT, json=body)
            assert invalid.status_code == 502
            assert not saved.exists()
            assert invalid.json()["error"]["code"] == "codex_image_unavailable"
            cfg.features["a"].defaults.image_references = False
            restricted = await client.post(CHAT, json=body)
            assert restricted.status_code == 403
            assert len(turns) == 2
            auto = await client.post(
                CHAT, json={"model": body["model"], "messages": body["messages"]}
            )
            assert auto.status_code == 403
            assert returned not in auto.text
            assert not saved.exists()
            assert auto.json()["error"]["code"] == "image_references_disabled"
            assert "Return text only" in turns[2][0]
            generated = await client.post(
                "/v1/images/generations",
                json={"model": body["model"], "prompt": "A flower"},
            )
            assert generated.json()["data"] == [{"b64_json": returned}]
            edited = await client.post(
                "/v1/images/edits",
                json={
                    "model": body["model"],
                    "prompt": INSTRUCTION,
                    "images": [{"image_url": SOURCE}],
                },
            )
            assert edited.json()["data"] == [{"b64_json": returned}]
            varied = await client.post(
                "/v1/images/variations",
                json={"model": body["model"], "images": [{"image_url": SOURCE}]},
            )
            assert varied.json()["data"] == [{"b64_json": returned}]
            assert "Image 1 is the source" in turns[-1][0]
            assert not saved.exists()
            assert account.active == 0


async def test_reference_jobs_match_alias_permissions(storage):
    """Permissions must hold on direct, nested, named and queued paths."""
    names = ["studio", "second"]
    pair = {"targets": [{"alias": "pair"}]}
    all_members = {
        "strategy": "failover",
        "targets": [{"connection": n, "model": FLARE} for n in names],
    }
    config = Settings(
        providers={
            n: {"base_url": OPENAI_BASE, "provider_id": "openai"} for n in names
        },
        projects={"app": {"providers": names}},
        features={
            "studio": {
                "defaults": {"image_editing": False},
                "models": {FLARE: {"image_editing": True, "image_mask": False}},
            }
        },
        aliases={
            "pair": {
                **all_members,
                "image_references": False,
                "strategy": "round_robin",
            },
            "art": all_members,
            "team": pair,
            "noimages": {**all_members, "image_generation": False},
            "new": {**all_members, "image_editing": False},
            "nomask": {**all_members, "image_mask": False},
        },
    )
    key = "air_images"
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.identity = "owner"
        row.registered_at = 1
        row.config = config.model_dump()
        row.credentials = {
            n: db.seal("local", n, OPENAI_BASE, "fixture-" + n) for n in names
        }
        s.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                project="app",
                digest=db.digest(key),
                id="test",
                label="test",
                policy=Policy().model_dump(),
            )
        )
    output = png()
    calls = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": FLARE}, {"id": ASTRA}, {"id": "chat"}]}
            )
        assert req.url.path == "/v1/images/edits"
        assert req.headers["authorization"] == "Bearer fixture-second"
        data = json.loads(req.content)
        assert data["images"][0]["image_url"] == SOURCE
        assert data["mask"]["image_url"] == MASK
        calls.append(data)
        return generated(output)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router),
        base_url="http://test",
        headers={"Authorization": "Bearer " + key},
    ) as c:
        targets = (await c.get("/v1/models?purpose=image")).json()["data"]
        available = {item["id"] for item in targets}
        assert "noimages" not in available
        assert "art" in available
        for target, expected in [
            (TARGET + FLARE, "image_mask_disabled"),
            (TARGET + ASTRA, "image_editing_disabled"),
            ("pair", "image_references_disabled"),
            ("team", "image_references_disabled"),
            ("noimages", "image_generation_disabled"),
            ("new", "image_editing_disabled"),
            ("nomask", "image_mask_disabled"),
        ]:
            data = {**edit(), "model": target}
            preflight = (await c.post(CHAT + "/validate", json=data)).json()
            assert not preflight["valid"], (
                target,
                preflight,
            )
            assert preflight["error"] == expected, (
                target,
                preflight,
            )
            denied = await c.post(CHAT, json=data)
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == expected
            rejected = await c.post(
                "/v1/images/edits",
                json={
                    "model": target,
                    "prompt": INSTRUCTION,
                    "images": [{"image_url": url} for url in (SOURCE, LOGO, STYLE)],
                    "mask": {"image_url": MASK},
                },
            )
            assert rejected.status_code == 403
            assert rejected.json()["error"]["code"] == expected
        assert not calls
        detail = (await c.get("/v1/models/new?purpose=image")).json()
        assert "/v1/images/edits" not in detail["supported_endpoints"]
        assert "/v1/images/variations" not in detail["supported_endpoints"]
        denied = await c.post(
            "/v1/images/variations",
            json={"model": "new", "images": [{"image_url": SOURCE}]},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "image_editing_disabled"
        gallery = (await c.options(CHAT, params={"model": "team"})).json()
        assert all(not v["image_references"] for v in gallery["variants"])
        assert {v["image_mask"] for v in gallery["variants"]} == {True, False}
        assert all(
            v["image_preserve_unmasked"] == v["image_mask"] for v in gallery["variants"]
        )
        fresh = (await c.options(CHAT, params={"model": "new"})).json()
        assert all(
            not v["image_editing"] and not v["image_mask"] and v["image_references"]
            for v in fresh["variants"]
        )
        refs = {**edit(action="generate", mask=None), "model": "new"}
        assert (await c.post(CHAT + "/validate", json=refs)).json()["valid"]
        single = {**edit(parts=[picture(SOURCE)]), "model": "pair"}
        assert (await c.post(CHAT, json=single)).status_code == 200
        payload = {**edit(), "model": "art"}
        assert (await c.post(CHAT + "/validate", json=payload)).json()[
            "eligible_candidates"
        ] == 1
        headers = {"Idempotency-Key": "demo"}
        queued = await c.post("/v1/jobs", json=payload, headers=headers)
        assert queued.status_code == 202
        job_id = queued.json()["id"]
        assert (await c.post("/v1/jobs", json=payload, headers=headers)).json()[
            "id"
        ] == job_id
        assert len(calls) == 1
        job = await job_store.claim(storage)
        assert b"base64" not in job.request
        assert await router.jobs.execute(job) == "succeeded"
        result = await c.get("/v1/jobs/" + job_id + "/result")
        assert result.status_code == 200
        data = result.json()
        assert [
            item["purpose"] for item in data["input_messages"][0]["attachments"]
        ] == ["source", "reference", "reference", "mask"]
        assert data["choices"][0]["message"]["images"] == [
            picture("data:image/png;base64," + output)
        ]
        assert MASK not in result.text
        assert LOGO not in result.text
        reply = await c.post(
            "/v1/jobs/" + job_id + "/continue", json={"content": "Refine that edit"}
        )
        assert reply.status_code == 400
        assert reply.json()["error"]["code"] == "image_edit_requires_new_job"
        assert [entry["image_url"] for entry in calls[-1]["images"]] == [
            SOURCE,
            LOGO,
            STYLE,
        ]
        repeat = await c.post("/v1/jobs/" + job_id + "/restart")
        assert repeat.status_code == 202
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        assert len(calls) == 3
        assert calls[-1] == calls[-2]


@pytest.mark.parametrize("model", [FLARE, ASTRA])
def test_protected_png_matches_source_outside_mask_and_result_inside(model):
    size = (1536, 864)
    source = fixture_image((170, 150, 130, 100), size=size)
    rgba = bytes([0, 0, 0, 255]) * 768 + bytes([0, 0, 0, 0]) * 768
    buffer = io.BytesIO()
    Image.frombytes("RGBA", size, rgba * 864).save(buffer, "PNG")
    mask = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    output = png()

    def send(req):
        data = json.loads(req.content)
        assert b"preserve_unmasked" not in req.content
        assert (data["tools"][0] if model == ASTRA else data)["size"] == "1536x864"
        if model == ASTRA:
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "output": [
                        {
                            "type": "image_generation_call",
                            "result": output,
                            "status": "completed",
                        }
                    ],
                },
            )
        return generated(output)

    body = edit(
        model,
        settings={"preserve_unmasked": True},
        mask=mask,
        parts=[picture(source), picture(LOGO)],
    )
    with client(send) as c:
        response = c.post(CHAT, json=body)
        assert response.status_code == 200, response.text[:200]
        assert response.json()["input_messages"][0]["attachments"][-1][
            "preserve_unmasked"
        ]
        url = response.json()["choices"][0]["message"]["images"][0]["image_url"]["url"]
        with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as result:
            assert result.size == size
            assert result.getpixel((767, 400)) == (170, 150, 130, 100)
            assert result.getpixel((768, 400)) == (0, 0, 0, 255)
        body["image"]["preserve_unmasked"] = False
        response = c.post(
            CHAT, json={**body, "image": {**body["image"], "size": "1536x864"}}
        )
        assert response.json()["choices"][0]["message"]["images"] == [
            picture("data:image/png;base64," + output)
        ]


def test_protected_edit_requires_mask_and_same_dimensions():
    with client(no_send) as c:
        for payload, reason in (
            (
                edit(settings={"preserve_unmasked": True}, mask=None),
                "image_preservation_requires_mask",
            ),
            (
                edit(settings={"preserve_unmasked": True, "size": "1024x1024"}),
                "image_preservation_size_mismatch",
            ),
            (edit(settings={"preserve_unmasked": "true"}), "unsupported_image_options"),
            (edit(settings={"preserve_unmasked": True}), "unsupported_image_options"),
        ):
            r = c.post(CHAT, json=payload)
            assert r.status_code == 400
            assert r.json()["error"]["code"] == reason


def test_translucent_edit_on_flat_opaque_canvas():
    # A translucent overlay on top of the old object would leave it visible.
    # A separate transparent rectangle would reveal the viewer's page color.
    size = (1024, 1024)

    def part(im):
        out = io.BytesIO()
        im.save(out, "PNG")
        return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()

    navy = (16, 29, 49, 255)
    source = Image.new("RGBA", size, navy)
    source.paste((255, 124, 52, 255), (450, 450, 550, 550))
    mask = Image.new("RGBA", size, (0, 0, 0, 255))
    mask.paste((0, 0, 0, 0), (400, 400, 600, 600))
    output = Image.new("RGBA", size, (200, 150, 10, 0))
    output.putpixel((500, 500), (74, 227, 191, 128))

    def send(req):
        assert json.loads(req.content)["background"] == "opaque"
        return generated(part(output).split(",")[1])

    with client(send) as c:
        for uniform in (True, False):
            if not uniform:
                source.putpixel((399, 500), (255, 0, 0, 255))
            body = edit(
                settings={"preserve_unmasked": True},
                mask=part(mask),
                parts=[picture(part(source)), picture(LOGO)],
            )
            response = c.post(CHAT, json=body)
            assert response.status_code == 200, response.text[:300]
            url = response.json()["choices"][0]["message"]["images"][0]["image_url"][
                "url"
            ]
            with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as result:
                assert result.getpixel((399, 500)) == source.getpixel((399, 500))
                if uniform:
                    assert result.getpixel((510, 510)) == navy
                    assert result.getpixel((500, 500)) == (45, 128, 120, 255)
                else:
                    assert result.getpixel((500, 500)) == output.getpixel((500, 500))
