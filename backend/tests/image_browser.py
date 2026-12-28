"""A synthetic user submits through the actual Playground, history and provider adapter."""

import json
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser
from test_image_inputs import LOGO, STYLE, fixture_image, generated
from test_openai_images import FLARE, png
from test_openrouter_images import ROW

import catalog

SOURCE = fixture_image("navy", size=(1536, 864))
MASK = fixture_image((0, 0, 0, 0), size=(1536, 864))


def check_images(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as client:
        assert idp.login(client, "artist", register=True).status_code == 303
        w = "/api/workspace"
        client.headers.update(
            {"origin": origin, "X-CSRF-Token": client.get(w).json()["csrf_token"]}
        )

        def create(path, **data):
            if path.startswith("aliases/"):
                data["revision"] = client.get(w).json()["revision"]
            client.post(w + "/" + path, json=data).raise_for_status()

        for name in ("one", "two"):
            create(
                "providers/" + name,
                provider_id="openai",
                method="api_key",
                api_key="synthetic",
            )
        create(
            "aliases/studio",
            alias={
                "strategy": "round_robin",
                "targets": [{"connection": n, "model": FLARE} for n in ("one", "two")],
            },
        )
        create(
            "providers/network",
            provider_id="openrouter",
            method="api_key",
            api_key="synthetic",
        )
        create(
            "aliases/art",
            alias={"targets": [{"alias": "studio"}]},
        )
        create(
            "aliases/plain",
            alias={
                "targets": [{"connection": "one", "model": FLARE}],
                "image_mask": False,
            },
        )
        create("tokens", name="Notebook")
        subprocess.run(
            ["node", "tests/image-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "workspace": client.headers["X-Workspace-ID"],
                    "organization": client.get("/api/account").json()["account"]["id"],
                    "cookies": dict(client.cookies),
                    "model": FLARE,
                    "source": SOURCE,
                    "logo": LOGO,
                    "style": STYLE,
                    "mask": MASK,
                    "animated": fixture_image("red", animated=True),
                    "animatedWebp": fixture_image("red", "WEBP", animated=True),
                    # The fully transparent test mask selects the entire
                    # black provider PNG, returned as a protected RGBA image.
                    "result": fixture_image((0, 0, 0, 255), size=(1536, 864)).split(
                        ","
                    )[1],
                }
            ),
            text=True,
            timeout=90,
            check=True,
        )


async def test_image_browser(storage, monkeypatch):
    calls = []

    def send(req):
        if req.url.host == "openrouter.ai":
            assert req.method == "GET"
            if req.url.path in {
                "/api/v1/videos/models",
                "/api/v1/embeddings/models",
                "/api/v1/audio/speech/models",
            }:
                return httpx.Response(200, json={"data": []})
            if req.url.path == "/api/v1/images/models":
                return httpx.Response(200, json={"data": [ROW]})
            assert req.url.path == "/api/v1/models/user"
            return httpx.Response(200, json={"data": [{"id": "other-chat"}]})
        assert req.url.host == "api.openai.com"
        if req.method == "GET":
            assert req.url.path == "/v1/models"
            return httpx.Response(200, json={"data": [{"id": FLARE}]})
        assert req.url.path == "/v1/images/edits"
        body = json.loads(req.content)
        calls.append(body)
        assert body["images"] == [{"image_url": url} for url in (SOURCE, LOGO, STYLE)]
        assert body["mask"] == {"image_url": MASK}
        assert body["background"] == "opaque"
        assert body["size"] == "1536x864" and body["quality"] == "low"
        assert body["prompt"].endswith("Replace the badge with reference 1.")
        return generated(png())

    # Catalog refresh and inference both stay inside the test network.
    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(send)
    )
    await run_browser(storage, monkeypatch, send, check_images)
    assert len(calls) == 1
