"""Shared in-memory multipart parser for bounded gateway uploads."""

from collections.abc import AsyncGenerator, Callable

from concurrency.async_work import compute
from media import content_files
from starlette.datastructures import FormData, Headers
from starlette.formparsers import MultiPartException, MultiPartParser


class UploadParser(MultiPartParser):
    # The gateway bounds the complete body. Keep private uploads off disk.
    spool_max_size = content_files.WIRE_LIMIT
    complete = False

    def on_end(self) -> None:
        self.complete = True


async def multipart[T](
    headers: Headers,
    stream: AsyncGenerator[bytes, None],
    fields: Callable[[FormData], T],
    *,
    max_files: int = content_files.MAX_FILES,
) -> T:
    parser = UploadParser(
        headers,
        stream,
        max_files=max_files,
        max_fields=12,
        max_part_size=content_files.TEXT_LIMIT,
    )
    try:
        form = await parser.parse()
    except MultiPartException:
        raise ValueError from None
    try:
        if not parser.complete:
            raise ValueError
        return await compute(fields, form)
    finally:
        await form.close()
