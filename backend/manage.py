#!/opt/codex/.venv/bin/python
"""Manage a verified user workspace via container operator access."""

import argparse
import asyncio
import json
import os
import sys
from typing import Any, TypedDict

from concurrency.async_work import file_io
from config.settings import Alias, Name, Project, Provider
from providers import definition
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db


async def alias_command(
    engine: AsyncEngine, row: db.Workspace, args: argparse.Namespace
) -> dict[str, Any]:
    """Run the normal workspace validators for both preview and apply."""
    from inference.execution import policy_id
    from protocols.contracts import unique_object

    TypeAdapter(Name).validate_python(args.name)
    current = db.configuration(row).aliases.get(args.name)
    if args.action == "export-alias":
        if current is None:
            raise ValueError("Unknown alias")
        return current.model_dump()
    if row.revision != args.revision:
        raise db.ConnectionConflict(
            "Workspace changed. Refresh the revision and retry."
        )
    raw = await file_io(sys.stdin.read, 262145)
    if len(raw) > 262144:
        raise ValueError("Alias too large")
    alias = Alias.model_validate(json.loads(raw, object_pairs_hook=unique_object))
    # Validate all references against this workspace without persisting the preview.
    db.validate_cache_reference(row, alias)
    aliases = {**row.config.get("aliases", {}), args.name: alias.model_dump()}
    preview = row.model_copy(update={"config": {**row.config, "aliases": aliases}})
    config = db.configuration(preview)
    if alias == current:
        change = "unchanged"
    else:
        change = "update" if current else "create"
    result = {
        "name": args.name,
        "revision": row.revision,
        "policy_id": policy_id(alias, config.aliases),
        "change": change,
        "applied": False,
    }
    if args.apply and change != "unchanged":
        saved = await db.mutate(
            engine,
            row.id,
            change + "_alias",
            name=args.name,
            revision=row.revision,
            alias=alias,
        )
        result.update(saved, applied=True)
    return result


async def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("show")
    commands.add_parser("export-alias", help="Print one alias as JSON").add_argument(
        "name"
    )
    sync = commands.add_parser(
        "apply-alias", help="Check alias JSON on stdin. Add --apply to save."
    )
    sync.add_argument("name")
    sync.add_argument("--revision", required=True, type=int)
    sync.add_argument("--apply", action="store_true")
    account = commands.add_parser(
        "set-account", help="Save a subscription account or read its API key from stdin"
    )
    account.add_argument("name")
    account.add_argument("--key-stdin", action="store_true")
    commands.add_parser("remove-account").add_argument("name")
    commands.add_parser("auto-reset").add_argument("state", choices=("on", "off"))
    project = commands.add_parser("set-project")
    project.add_argument("name")
    project.add_argument("--provider", action="append", required=True)
    project.add_argument("--pin")
    project.add_argument("--native", action="store_true")
    for command in ("enable", "disable", "add", "update", "remove", "revoke"):
        sub = commands.add_parser(command)
        sub.add_argument("name")
        if command in ("enable", "disable"):
            sub.add_argument("model")
        if command in ("add", "update"):
            sub.add_argument("url")
            sub.add_argument("--project", action="append", dest="projects")
            sub.add_argument("--private-http", action="store_true")
            sub.add_argument("--key-stdin", action="store_true")
            sub.add_argument("--token-field", default="max_tokens")
            sub.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()
    engine = db.engine()
    try:
        await execute(engine, args, parser)
    finally:
        await engine.dispose()


class ProviderOptions(TypedDict, total=False):
    provider: Provider
    projects: list[str] | None
    key: str | None


async def _change_account(
    session: AsyncSession,
    row: db.Workspace,
    args: argparse.Namespace,
    secret: str | None,
    parser: argparse.ArgumentParser,
) -> None:
    if row.config["accounts"].get(args.name, {}).get("home_id"):
        parser.error("Manage this subscription on the Providers page")
    if args.action == "set-account":
        db.set_account(row, args.name, secret)
        return
    accounts = dict(row.config["accounts"])
    if args.name not in accounts:
        parser.error("Unknown account")
    db.check_unused(row.config, args.name)
    await db.adjust_grants(session, row.id, "codex/" + args.name)
    row.rules = {k: v for k, v in row.rules.items() if k != args.name}
    del accounts[args.name]
    row.config = {**row.config, "accounts": accounts}
    row.config.get("features", {}).pop(args.name, None)


def _set_project(
    row: db.Workspace, args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    TypeAdapter(Name).validate_python(args.name)
    if args.name == "_personal":
        parser.error("Reserved project name")
    projects = dict(row.config["projects"])
    projects[args.name] = Project.model_validate(
        {
            **projects.get(args.name, {}),
            "providers": args.provider,
            "pin": args.pin,
            "codex": args.native,
        }
    ).model_dump()
    row.config = {**row.config, "projects": projects}


async def _configure_workspace(
    engine: AsyncEngine,
    args: argparse.Namespace,
    secret: str | None,
    parser: argparse.ArgumentParser,
) -> None:
    async with AsyncSession(engine) as session, session.begin():
        row = await db.require_workspace(session, args.workspace, lock=True)
        if args.action == "auto-reset":
            row.config = {**row.config, "auto_reset": args.state == "on"}
        elif args.action == "set-project":
            _set_project(row, args, parser)
        else:
            await _change_account(session, row, args, secret, parser)
        db.configuration(row)
        row.revision += 1


def _provider_options(
    args: argparse.Namespace, secret: str | None, parser: argparse.ArgumentParser
) -> ProviderOptions:
    if args.action not in ("add", "update"):
        return {}
    try:
        provider = Provider(
            base_url=args.url,
            provider_id=definition(args.url).id,
            allow_private_http=args.private_http,
            token_field=args.token_field,
            concurrency=args.concurrency,
        )
    except ValueError:
        parser.error("Invalid provider settings")
    options: ProviderOptions = {"provider": provider, "projects": args.projects}
    if args.key_stdin:
        options["key"] = secret
    return options


async def execute(
    engine: AsyncEngine, args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    async with AsyncSession(engine) as session:
        target = await session.get(db.Workspace, args.workspace)
        if not target or not target.identity or target.registered_at is None:
            parser.error("Unknown workspace")
    if args.action in ("export-alias", "apply-alias"):
        try:
            result = await alias_command(engine, target, args)
        except db.ConnectionConflict as exc:
            parser.error(str(exc))
        except (ValueError, TypeError, RecursionError, ArithmeticError):
            parser.error("Invalid alias or unavailable workspace reference")
        print(json.dumps(result, indent=2))
        return
    secret = (
        (await file_io(sys.stdin.readline)).strip()
        if getattr(args, "key_stdin", False)
        else None
    )
    try:
        if args.action in (
            "set-account",
            "remove-account",
            "auto-reset",
            "set-project",
        ):
            await _configure_workspace(engine, args, secret, parser)
            return
        result = await db.mutate(
            engine,
            args.workspace,
            args.action,
            name=getattr(args, "name", ""),
            model=getattr(args, "model", ""),
            **_provider_options(args, secret, parser),
        )
    except ValueError as e:
        parser.error(str(e))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
