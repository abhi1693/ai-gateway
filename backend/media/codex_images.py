"""Generated images are output of one ephemeral Codex turn, never public files."""

import base64
import logging
import os
import re
import stat
import struct
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import Any
from uuid import UUID

from concurrency.async_work import compute, file_io
from media import content_files

OUTPUT_LIMIT = 8 * 1024**2
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _data_url(value: str) -> str:
    # A provider-supplied path, URL, SVG or HTML must never become an image link.
    raw = base64.b64decode(value, validate=True)
    if (
        len(raw) >= 33
        and raw.startswith(b"\x89PNG\r\n\x1a\n")
        and raw[8:16] == b"\x00\x00\x00\x0dIHDR"
        and raw.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
    ):
        kind = "png"
        width, height = struct.unpack(">II", raw[16:24])
    elif (
        len(raw) >= 14 and raw.startswith((b"GIF87a", b"GIF89a")) and raw.endswith(b";")
    ):
        kind = "gif"
        width, height = struct.unpack("<HH", raw[6:10])
    else:
        raise ValueError
    if not 0 < width * height <= 64 * 1024**2:
        raise ValueError
    return f"data:image/{kind};base64,{value}"


@contextmanager
def _directory(home: Path, thread: str) -> Iterator[tuple[int, int]]:
    # Pin every directory component before accessing the worker's transient copy.
    with ExitStack() as stack:
        root = os.open(home, _DIRECTORY)
        stack.callback(os.close, root)
        fd = os.open("generated_images", _DIRECTORY, dir_fd=root)
        stack.callback(os.close, fd)
        folder = os.open(thread, _DIRECTORY, dir_fd=fd)
        stack.callback(os.close, folder)
        yield fd, folder


def _read(home: Path, thread: str, name: str) -> str:
    with _directory(home, thread) as (_, fd):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            data = source.read(OUTPUT_LIMIT * 3 // 4 + 1)
            if len(data) > OUTPUT_LIMIT * 3 // 4:
                raise ValueError
            return base64.b64encode(data).decode("ascii")


class TurnImages:
    def __init__(self, home: Path | None, thread: str) -> None:
        self.home = home
        self.thread = thread
        self.ids: set[str] = set()
        self.files: set[str] = set()
        self.urls: list[str] = []
        self.size = 0
        self.attempted = False
        self.unusable = False

    def _local_name(self, item: dict[str, Any]) -> str | None:
        # The CLI uses the thread UUID and sanitized tool ID. Compare the full
        # path, then use only our own derived basename for I/O.
        path = item.get("savedPath")
        if not self.home or not path or str(UUID(self.thread)) != self.thread:
            return None
        stem = re.sub(r"[^a-zA-Z0-9_-]", "_", item["id"])
        for suffix in (".png", ".gif"):
            name = stem + suffix
            if path == str(self.home / "generated_images" / self.thread / name):
                return name
        return None

    async def discard_turn(self, items: object) -> None:
        """Track temporary files without decoding output or masking a turn error."""
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, dict) and item.get("type") == "imageGeneration":
                await self.capture(item, discard=True)

    async def capture(self, item: dict[str, Any], *, discard: bool = False) -> None:
        self.attempted = True
        try:
            await self._capture(item, discard)
        except (OSError, ValueError, TypeError):
            # Keep consuming the turn for its usage report. Never send a
            # partial set of attachments when a completed image is unusable.
            self.unusable = True

    async def _capture(self, item: dict[str, Any], discard: bool) -> None:
        identifier = item.get("id")
        if not isinstance(identifier, str) or not 0 < len(identifier) <= 512:
            raise ValueError
        if identifier not in self.ids and len(self.ids) >= 32:
            raise ValueError
        # The worker may only report the saved path in the terminal event.
        # A failed or repeated image still needs its local copy removed.
        name = self._local_name(item)
        if name:
            self.files.add(name)
        if identifier in self.ids:
            return
        self.ids.add(identifier)
        if discard or item.get("status") != "completed" or item.get("failure"):
            return
        value = item.get("result")
        if not value and name and self.home and item.get("fileId"):
            value = await file_io(_read, self.home, self.thread, name)
        if (
            not isinstance(value, str)
            or self.size + len(value) > OUTPUT_LIMIT
            or len(self.urls) >= content_files.MAX_FILES
        ):
            raise ValueError
        url = await compute(_data_url, value)
        # A valid header and trailer can hide a corrupt image. Check the full
        # file before returning any image, including automatic streamed turns.
        ext = "png" if url.startswith("data:image/png;") else "gif"
        await content_files.worker({"op": "extract", "files": [(ext, value)]})
        self.size += len(url)
        self.urls.append(url)

    def cleanup(self) -> None:
        if self.home is None:
            return
        # Retention is controlled by the encrypted job result. Do not leave a
        # second unencrypted copy in the persistent subscription home.
        try:
            with _directory(self.home, self.thread) as (parent, fd):
                for name in self.files:
                    with suppress(FileNotFoundError):
                        os.unlink(name, dir_fd=fd)
                # Never remove unrelated files if the worker added something.
                with suppress(OSError):
                    os.rmdir(self.thread, dir_fd=parent)
        except FileNotFoundError:
            pass
        except OSError:
            logging.getLogger("router").warning("Codex image cleanup failed")
