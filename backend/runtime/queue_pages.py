"""Cursor pagination for authorized, creation-ordered queue resources."""

import re

from fastapi import HTTPException
from sqlalchemy import tuple_


async def page(session, query, model, params, *, identifier, missing, maximum=100):
    order = params.get("order", "desc")
    limit = params.get("limit", str(min(50, maximum)))
    if (
        order not in ("asc", "desc")
        or not re.fullmatch("[1-9][0-9]{0,4}", limit)
        or int(limit) > maximum
    ):
        raise HTTPException(400, "invalid_request")
    limit = int(limit)
    if "after" in params:
        cursor = (
            await session.exec(query.where(model.id == identifier(params["after"])))
        ).first()
        if cursor is None:
            raise HTTPException(404, missing)
        key = tuple_(model.created, model.id)
        point = (cursor.created, cursor.id)
        query = query.where(key < point if order == "desc" else key > point)
    sort = (
        (model.created.desc(), model.id.desc())
        if order == "desc"
        else (model.created, model.id)
    )
    rows = (await session.exec(query.order_by(*sort).limit(limit + 1))).all()
    return rows[:limit], len(rows) > limit


def listing(data, has_more):
    return {
        "object": "list",
        "data": data,
        "has_more": has_more,
        "first_id": data[0]["id"] if data else None,
        "last_id": data[-1]["id"] if data else None,
    }


def item_page(values, params, kind):
    order = params.get("order", "desc")
    limit = params.get("limit", "20")
    if (
        order not in ("asc", "desc")
        or not re.fullmatch("[1-9][0-9]?|100", limit)
        or set(params) - {"order", "limit", "after"}
    ):
        raise HTTPException(400, f"invalid_{kind}_request")
    if order == "desc":
        values = values[::-1]
    if "after" in params:
        values = values[position(values, params["after"], kind) + 1 :]
    return listing(values[: int(limit)], len(values) > int(limit))


def position(values, key, kind):
    for index, entry in enumerate(values):
        if entry["id"] == key:
            return index
    raise HTTPException(404, kind + "_item_not_found")
