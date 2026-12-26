"""Keep generated images within one turn and clean up only worker-owned files."""

import base64
import os
from uuid import uuid4

import pytest
from media import codex_images as images
from test_image_inputs import fixture_image

GIF = fixture_image("blue", "GIF")
PAYLOAD = GIF.split(",", 1)[1]
ITEM = {"id": "art:1", "status": "completed", "result": PAYLOAD}


@pytest.fixture
def saved(tmp_path):
    thread = str(uuid4())
    path = tmp_path / "generated_images" / thread / "art_1.gif"
    path.parent.mkdir(parents=True)
    path.write_bytes(base64.b64decode(PAYLOAD))
    return images.TurnImages(tmp_path, thread), path


@pytest.mark.parametrize("event", ["repeat", "failed"])
async def test_terminal_item_disposes_transient_copy_even_if_not_delivered(
    saved, event
):
    turn, path = saved
    if event == "repeat":
        await turn.capture(ITEM)
    await turn.capture({**ITEM, "savedPath": str(path), "failure": event == "failed"})
    turn.cleanup()
    assert not path.exists()
    assert turn.urls == ([GIF] if event == "repeat" else [])


async def test_local_fallback_accepts_encoded_filename_and_preserves_siblings(saved):
    turn, path = saved
    sibling = path.with_name("unrelated.gif")
    sibling.write_bytes(b"other")
    await turn.capture(
        {**ITEM, "result": None, "fileId": "worker", "savedPath": str(path)}
    )
    assert turn.urls == [GIF]
    assert turn.size == len(GIF)
    turn.cleanup()
    assert sibling.read_bytes() == b"other"
    assert not path.exists()


@pytest.mark.parametrize("kind", ["untrusted", "link", "symlink", "oversize"])
async def test_untrusted_saved_files_are_not_returned(
    saved, tmp_path, monkeypatch, kind
):
    turn, path = saved
    original = tmp_path / "original.gif"
    original.write_bytes(path.read_bytes())
    if kind == "link":
        path.unlink()
        os.link(original, path)
    elif kind == "symlink":
        path.unlink()
        path.symlink_to(original)
    elif kind == "untrusted":
        path = original
    else:
        monkeypatch.setattr(images, "OUTPUT_LIMIT", 16)
    await turn.capture(
        {**ITEM, "result": None, "fileId": "worker", "savedPath": str(path)}
    )
    assert turn.unusable
    assert not turn.urls
    turn.cleanup()
    assert original.read_bytes() == base64.b64decode(PAYLOAD)


@pytest.mark.parametrize("data", [b"<svg/>", b"GIF89a" + bytes(7) + b";"])
async def test_unsupported_or_zero_pixel_output_is_not_an_image(data):
    turn = images.TurnImages(None, "thread")
    await turn.capture({**ITEM, "result": base64.b64encode(data).decode()})
    assert turn.unusable
    assert not turn.urls
    turn.cleanup()


@pytest.mark.parametrize("extra", [{"id": ""}, {"result": None}, {"id": "x" * 513}])
async def test_malformed_output_invalidates_the_turn(extra):
    turn = images.TurnImages(None, "thread")
    await turn.capture({**ITEM, **extra})
    assert turn.unusable
    assert not turn.urls


async def test_unbounded_series_of_failed_items_invalidates_the_turn():
    turn = images.TurnImages(None, "thread")
    for index in range(32):
        await turn.capture({"id": str(index), "status": "failed"})
    assert not turn.unusable
    await turn.capture(ITEM)
    assert turn.unusable
    assert not turn.urls


def test_missing_directory_is_safe_and_cleanup_failures_do_not_log_paths(saved, caplog):
    turn, path = saved
    path.unlink()
    path.parent.rmdir()
    turn.cleanup()
    assert not caplog.records
    path.parent.write_bytes(b"unexpected")
    turn.cleanup()
    assert "Codex image cleanup failed" in caplog.text
    assert str(path.parent) not in caplog.text


async def test_failed_turn_removes_verified_files_without_publishing_any_image(saved):
    from protocols import codex_chat

    turn, path = saved
    data = {
        "status": "failed",
        "error": {"code": "rate_limit_exceeded"},
        "items": [{"type": "imageGeneration", **ITEM, "savedPath": str(path)}],
    }
    with pytest.raises(codex_chat.Rejection) as denied:
        await codex_chat._finish_turn(data, None, 0, turn, None, None)
    assert denied.value.code == "codex_rate_limited"
    assert turn.urls == []
    turn.cleanup()
    assert not path.exists()


@pytest.mark.parametrize("items", [[None], 123])
async def test_failed_turn_keeps_original_error_on_malformed_items(items):
    from protocols import codex_chat

    data = {
        "status": "failed",
        "error": {"code": "rate_limit_exceeded"},
        "items": items,
    }
    with pytest.raises(codex_chat.Rejection) as denied:
        await codex_chat._finish_turn(
            data, None, 0, images.TurnImages(None, "t"), None, None
        )
    assert denied.value.code == "codex_rate_limited"
