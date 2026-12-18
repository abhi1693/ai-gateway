"""Private, minute-bucketed inference counters. No payloads or IDs from replies."""

import json
import time

import database as db
from jsonschema import Draft202012Validator, SchemaError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

WINDOWS = {"5m": 300, "1h": 3600, "24h": 86400, "7d": 604800, "30d": 2592000}


def simple_schema(schema, depth=0):
    # No remote references, regex evaluation, recursion or combinatorial operators.
    if (
        not isinstance(schema, dict)
        or depth > 12
        or schema.keys()
        - {
            "type",
            "description",
            "title",
            "enum",
            "const",
            "properties",
            "additionalProperties",
            "items",
            "required",
            "minimum",
            "maximum",
            "minLength",
            "maxLength",
            "minItems",
            "maxItems",
            "format",
        }
    ):
        return False
    props = schema.get("properties", {})
    return (
        isinstance(props, dict)
        and type(schema.get("additionalProperties", True)) is bool
        and all(simple_schema(v, depth + 1) for v in props.values())
        and ("items" not in schema or simple_schema(schema["items"], depth + 1))
    )


def validate(content, schema):
    if schema is not None:
        if not simple_schema(schema):
            return None
        try:
            if len(str(schema)) > 8192:
                return None
            Draft202012Validator.check_schema(schema)
        except (SchemaError, RecursionError, ValueError, TypeError, ArithmeticError):
            return None
    try:
        value = json.loads(content)
        if schema is None:
            return isinstance(value, dict)
        return Draft202012Validator(schema).is_valid(value)
    except (ValueError, RecursionError, TypeError, ArithmeticError):
        return False


class Observation:
    def __init__(self):
        self.start = time.monotonic()
        self.model = None
        self.dispatched = None
        self.first = None
        self.status = 0
        self.success = False
        self.structured = False
        self.valid = None
        self.schema = None
        self.content = None
        self.finished = None

    def dispatch(self):
        self.dispatched = time.monotonic()

    def token(self):
        if self.first is None:
            self.first = time.monotonic()

    def completed(self, content=None):
        self.success = True
        self.finished = time.monotonic()
        if self.structured and isinstance(content, str) and len(content) <= 65536:
            self.content = content

    def check_output(self):
        if self.content is not None:
            self.valid = validate(self.content, self.schema)
            self.content = None
            self.schema = None


def record(session, meter):
    obs = meter.observation
    if not obs.model or obs.dispatched is None:
        return
    stats = meter.stats
    inputs = stats.get("prompt_tokens", stats.get("input_tokens"))
    outputs = stats.get("completion_tokens", stats.get("output_tokens"))
    reported = all(type(v) is int and 0 <= v <= 10**10 for v in (inputs, outputs))
    values = {
        "requests": 1,
        "success": int(obs.success),
        "timeouts": int(obs.status in (408, 504)),
        "limited": int(obs.status == 429),
        "duration": int(1000 * ((obs.finished or time.monotonic()) - obs.start)),
        "first_ms": int(1000 * (obs.first - obs.start)) if obs.first else 0,
        "first_count": int(obs.first is not None),
        "input_tokens": inputs if reported else 0,
        "output_tokens": outputs if reported else 0,
        "samples": int(reported),
        "queue_ms": int(1000 * (obs.dispatched - obs.start)),
        "structured": int(obs.structured),
        "valid": int(bool(obs.valid)),
        "checked_schema": int(obs.valid is not None),
    }
    table = db.ModelMinute.__table__
    stmt = insert(table).values(
        owner=meter.owner,
        name=meter.connection,
        model=obs.model,
        minute=int(time.time()) // 60 * 60,
        **values,
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=list(table.primary_key.columns),
            set_={k: table.c[k] + v for k, v in values.items()},
        )
    )


def summary(session, owner, now, *, targets=None):
    periods = WINDOWS if targets is None else {"24h": WINDOWS["24h"]}
    table = db.ModelMinute.__table__
    cols = table.c
    totals = [
        func.sum(c).filter(cols.minute > now - seconds).label(c.name + "_" + window)
        for window, seconds in periods.items()
        for c in table.columns
        if not c.primary_key
    ]
    results = {}
    query = (
        select(cols.name, cols.model, *totals)
        .where(cols.owner == owner, cols.minute > now - max(periods.values()))
        .group_by(cols.name, cols.model)
    )
    if targets is not None:
        query = query.where(cols.name.in_(targets))
    for row in session.execute(query).mappings():
        windows = {}
        for window in periods:
            values = {
                c.name: int(row[c.name + "_" + window] or 0)
                for c in table.columns
                if not c.primary_key
            }
            n = values["requests"]
            if not n:
                continue
            duration = values["duration"]
            samples = values["samples"]
            item = {
                "requests": n,
                "success_pct": 100 * values["success"] / n,
                "timeouts": values["timeouts"],
                "limited": values["limited"],
                "duration_ms": duration / n,
                "dispatch_ms": values["queue_ms"] / n,
                "samples": samples,
                "structured": values["structured"],
            }
            if values["first_count"]:
                item["first_ms"] = values["first_ms"] / values["first_count"]
            if values["checked_schema"]:
                item["structured_valid_pct"] = (
                    100 * values["valid"] / values["checked_schema"]
                )
            if samples:
                item.update(
                    input_tokens=values["input_tokens"],
                    output_tokens=values["output_tokens"],
                )
                if samples == n and duration:
                    item["output_per_second"] = (
                        1000 * values["output_tokens"] / duration
                    )
            windows[window] = item
        results[row["name"], row["model"]] = windows
    return results
