"""Shared in-memory multipart parser for bounded gateway uploads."""

import content_files
from async_work import compute
from starlette.formparsers import MultiPartException, MultiPartParser


class UploadParser(MultiPartParser):
    # The gateway bounds the complete body. Keep private uploads off disk.
    spool_max_size = content_files.WIRE_LIMIT
    complete = False

    def on_end(self):
        self.complete = True


async def multipart(headers, stream, fields, *, max_files=content_files.MAX_FILES):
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
