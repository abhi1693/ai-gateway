#!/opt/codex/.venv/bin/python
"""Manage a verified user workspace via container operator access."""

import argparse
import json
import os
import sys

import database as db
from providers import definition
from pydantic import TypeAdapter
from settings import Name, Project, Provider
from sqlmodel import Session


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("show")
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
    with Session(engine) as session:
        target = session.get(db.Workspace, args.workspace)
        if not target or not target.identity or target.registered_at is None:
            parser.error("Unknown workspace")
    if args.action in ("set-account", "remove-account", "auto-reset", "set-project"):
        try:
            with Session(engine) as s, s.begin():
                row = s.get(db.Workspace, args.workspace, with_for_update=True)
                if args.action in ("set-account", "remove-account") and row.config[
                    "accounts"
                ].get(args.name, {}).get("home_id"):
                    parser.error("Manage this subscription on the Providers page")
                if args.action == "set-account":
                    db.set_account(
                        row,
                        args.name,
                        sys.stdin.readline().strip() if args.key_stdin else None,
                    )
                elif args.action == "remove-account":
                    accounts = dict(row.config["accounts"])
                    if args.name not in accounts:
                        parser.error("Unknown account")
                    db.check_unpooled(row.config, args.name)
                    db.adjust_grants(s, row.id, "codex/" + args.name)
                    row.rules = {k: v for k, v in row.rules.items() if k != args.name}
                    del accounts[args.name]
                    row.config = {**row.config, "accounts": accounts}
                    row.config.get("features", {}).pop(args.name, None)
                elif args.action == "auto-reset":
                    row.config = {**row.config, "auto_reset": args.state == "on"}
                else:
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
                db.configuration(row)
                row.revision += 1
        except ValueError as exc:
            parser.error(str(exc))
        return
    kw = {}
    if args.action in ("add", "update"):
        kw["provider"] = Provider(
            base_url=args.url,
            provider_id=definition(args.url).id,
            allow_private_http=args.private_http,
            token_field=args.token_field,
            concurrency=args.concurrency,
        )
        kw["projects"] = args.projects
        if args.key_stdin:
            kw["key"] = sys.stdin.readline().strip()
    try:
        result = db.mutate(
            engine,
            args.workspace,
            args.action,
            name=getattr(args, "name", ""),
            model=getattr(args, "model", ""),
            **kw,
        )
    except ValueError as e:
        parser.error(str(e))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
