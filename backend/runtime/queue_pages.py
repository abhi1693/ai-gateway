"""Cursor pagination for authorized, creation-ordered queue resources."""

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from fastapi import HTTPException
from sqlalchemy import tuple_
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar


class Resource(Protocol):
    id: str
    created: float


async def page[T: Resource](
    session: AsyncSession,
    query: SelectOfScalar[T],
    model: type[T],
    params: Mapping[str, str],
    *,
    identifier: Callable[[str], str],
    missing: str,
    maximum: int = 100,
) -> tuple[Sequence[T], bool]:
    order = params.get("order", "desc")
    raw_limit = params.get("limit", str(min(50, maximum)))
    if (
        order not in ("asc", "desc")
        or not re.fullmatch(r"(?a)[1-9]\d{0,4}", raw_limit)
        or int(raw_limit) > maximum
    ):
        raise HTTPException(400, "invalid_request")
    limit = int(raw_limit)
    if "after" in params:
        cursor = (
            await session.exec(
                query.where(col(model.id) == identifier(params["after"]))
            )
        ).first()
        if cursor is None:
            raise HTTPException(404, missing)
        key = tuple_(col(model.created), col(model.id))
        point = (cursor.created, cursor.id)
        query = query.where(key < point if order == "desc" else key > point)
    sort = (
        (col(model.created).desc(), col(model.id).desc())
        if order == "desc"
        else (col(model.created), col(model.id))
    )
    rows = (await session.exec(query.order_by(*sort).limit(limit + 1))).all()
    return rows[:limit], len(rows) > limit


type Payload = dict[str, Any]


def listing(data: Sequence[Payload], has_more: bool) -> Payload:
    return {
        "object": "list",
        "data": data,
        "has_more": has_more,
        "first_id": data[0]["id"] if data else None,
        "last_id": data[-1]["id"] if data else None,
    }


def item_page(
    values: Sequence[Payload], params: Mapping[str, str], kind: str
) -> Payload:
    order = params.get("order", "desc")
    limit = params.get("limit", "20")
    if (
        order not in ("asc", "desc")
        or not re.fullmatch(r"(?a)[1-9]\d?|100", limit)
        or set(params) - {"order", "limit", "after"}
    ):
        raise HTTPException(400, f"invalid_{kind}_request")
    if order == "desc":
        values = values[::-1]
    if "after" in params:
        values = values[position(values, params["after"], kind) + 1 :]
    return listing(values[: int(limit)], len(values) > int(limit))


def position(values: Sequence[Payload], key: str, kind: str) -> int:
    for index, entry in enumerate(values):
        if entry["id"] == key:
            return index
    raise HTTPException(404, kind + "_item_not_found")
