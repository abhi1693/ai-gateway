import base64
import json
from io import BytesIO

import httpx
import pytest
from media import content_files, image_edits
from openai import OpenAI
from starlette.datastructures import FormData, UploadFile
from test_image_inputs import INSTRUCTION, LOGO, MASK, SOURCE, generated, picture
from test_openai_images import FLARE, TARGET, client
from test_openrouter_images import NAME, PNG
from test_openrouter_images import client as router_client

PATH = "/v1/images/edits"
BODY = {"model": TARGET + FLARE, "prompt": INSTRUCTION}
IMAGES = [{"image_url": url} for url in (SOURCE, LOGO)]


def raw(url):
    return base64.b64decode(url.split(",")[1])


@pytest.mark.parametrize("size", [None, -1])
def test_invalid_upload_size_rejected_before_read(size):
    with BytesIO(raw(SOURCE)) as stream:
        part = UploadFile(stream, size=size)
        with pytest.raises(content_files.FileProblem, match="invalid_image_input"):
            image_edits.fields(FormData({"image": part}))
        assert stream.tell() == 0


def test_sdk_multipart_and_json():
    def send(req):
        assert req.url.path == PATH
        upstream = json.loads(req.content)
        assert upstream["images"] == IMAGES
        assert upstream["mask"] == {"image_url": MASK}
        assert upstream["prompt"].endswith(INSTRUCTION)
        assert upstream["output_format"] == "png"
        return generated(SOURCE.split(",")[1])

    with client(send) as c:
        detail = c.get("/v1/models/" + BODY["model"] + "?purpose=image").json()
        assert PATH in detail["supported_endpoints"]
        assert detail["capabilities"][0]["image_mask"]
        sdk = OpenAI(
            api_key=c.headers["authorization"].split()[1],
            base_url="http://testserver/v1",
            http_client=c,
            max_retries=0,
        )
        result = sdk.images.edit(
            **BODY,
            image=[
                ("source.png", raw(SOURCE), "image/png"),
                ("logo.webp", raw(LOGO), "image/webp"),
            ],
            mask=("mask.png", raw(MASK), "image/png"),
            n=1,
            stream=False,
        )
        assert result.data[0].b64_json == SOURCE.split(",")[1]
        response = c.post(
            PATH, json={**BODY, "images": IMAGES, "mask": {"image_url": MASK}}
        )
        assert response.status_code == 200, response.text[:200]
        assert response.json()["usage"]["total_tokens"] == 59
        assert response.json()["data"] == [{"b64_json": SOURCE.split(",")[1]}]
        assert LOGO not in response.text


def test_router_source_and_mask_policy():
    def send(req):
        assert req.url.path.endswith("/images")
        data = json.loads(req.content)
        assert data["input_references"] == [picture(SOURCE)]
        assert "Image 1 is the source" in data["prompt"]
        return httpx.Response(200, json={"data": [{"b64_json": PNG.split(",")[1]}]})

    with router_client(send) as c:
        body = {**BODY, "model": TARGET + NAME}
        res = c.post(
            PATH,
            data=body,
            files={"image": ("upload", raw(SOURCE), "application/octet-stream")},
        )
        assert res.status_code == 200, res.text[:200]
        assert res.json()["data"] == [{"b64_json": PNG.split(",")[1]}]
        rejected = c.post(
            PATH, json={**body, "images": IMAGES, "mask": {"image_url": MASK}}
        )
        assert rejected.status_code == 400
        assert rejected.json()["error"]["code"] == "unsupported_image_mask"


def test_invalid_edits_never_dispatch():
    with client(lambda _: pytest.fail("unexpected generation")) as c:
        for images in (
            [],
            IMAGES * 4,
            [{"image_url": "https://example.invalid/private"}],
            [{"file_id": "file-1"}],
            [{"image_url": "data:image/png;base64,AAAA"}],
        ):
            assert c.post(PATH, json={**BODY, "images": images}).status_code == 400
        file = ("pic.png", raw(SOURCE), "image/png")
        for parts in (
            [("image", file), ("mask", file), ("mask", file)],
            [("image", file)] * 7,
            [("image", ("bad.png", raw(LOGO), "image/png"))],
        ):
            assert c.post(PATH, data=BODY, files=parts).status_code == 400
        request = httpx.Request(
            "POST", "http://testserver" + PATH, data=BODY, files={"image": file}
        )
        incomplete = request.read().rsplit(b"--", 2)[0]
        assert (
            c.post(
                PATH,
                content=incomplete,
                headers={"Content-Type": request.headers["Content-Type"]},
            ).status_code
            == 400
        )
        assert (
            c.post(
                PATH, content=b"bad", headers={"Content-Type": "multipart/form-data"}
            ).status_code
            == 400
        )
        assert (
            c.post(
                "/v1/images/generations", data=BODY, files={"image": file}
            ).status_code
            == 415
        )


VARIATIONS = "/v1/images/variations"


def test_variation_sdk():
    def send(req):
        assert req.url.path == PATH
        data = json.loads(req.content)
        assert data["images"] == IMAGES[:1]
        assert "mask" not in data
        assert "distinct variation" in data["prompt"]
        return generated(SOURCE.split(",")[1])

    with client(send) as c:
        model = BODY["model"]
        detail = c.get("/v1/models/" + model + "?purpose=image").json()
        assert VARIATIONS in detail["supported_endpoints"]
        sdk = OpenAI(
            api_key=c.headers["authorization"].split()[1],
            base_url="http://testserver/v1",
            http_client=c,
            max_retries=0,
        )
        source_image = ("file.png", raw(SOURCE), "image/png")
        with pytest.warns(DeprecationWarning):
            result = sdk.images.create_variation(
                model=model,
                image=source_image,
                n=1,
                response_format="b64_json",
            )
        assert result.data[0].b64_json == SOURCE.split(",")[1]


def test_openrouter_variation():
    def send(req):
        assert req.url.path.endswith("/images")
        data = json.loads(req.content)
        assert data["input_references"] == [picture(SOURCE)]
        assert "distinct variation" in data["prompt"]
        return httpx.Response(200, json={"data": [{"b64_json": PNG.split(",")[1]}]})

    with router_client(send) as c:
        model = TARGET + NAME
        result = c.post(VARIATIONS, json={"model": model, "images": IMAGES[:1]})
        assert result.status_code == 200, result.text[:200]
        assert result.json()["data"] == [{"b64_json": PNG.split(",")[1]}]


def test_invalid_variation_never_dispatches():
    with client(lambda _: pytest.fail("unexpected generation")) as c:
        body = {"model": BODY["model"], "images": IMAGES[:1]}
        for bad in (
            {"images": []},
            {"images": IMAGES},
            {"images": [{"image_url": "https://example.com/private"}]},
            {"mask": {"image_url": MASK}},
            {"prompt": "change it"},
            {"n": 2},
            {"response_format": "url"},
        ):
            assert c.post(VARIATIONS, json={**body, **bad}).status_code == 400
        assert c.post(VARIATIONS, content=b"no").status_code == 415
