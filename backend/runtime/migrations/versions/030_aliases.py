"""Replace routing resources with a single workspace alias graph.

This migration owns the previous wire shapes. Nothing in the serving process
parses them. Encrypted conversation content is immutable and never decrypted.
"""

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "030"
down_revision = "029"


def names_for(config: dict[str, Any]) -> dict[str, str]:
    used = set(config.get("routes", {}))
    mapping = {}
    for group in sorted(config.get("pools", {})):
        name = group
        suffix = 1
        while name in used:
            extra = f"-{suffix}"
            name = group[: 48 - len(extra)] + extra
            suffix += 1
        mapping[group] = name
        used.add(name)
    return mapping


def translate(value: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    row = dict(value)
    sources = [{"connection": n} for n in row.pop("connections", [])] + [
        {"alias": names.get(n, n)} for n in row.pop("pools", [])
    ]
    steps = row.pop("steps", [])
    models = row.pop("models", [])
    specs = steps or [{"model": m} for m in models] or [{}]
    targets = []
    for spec in specs:
        for source in sources:
            target = {**source, **spec}
            if not spec and "connection" in target:
                target["catalog"] = True
            if steps and not spec.get("reasoning_effort"):
                target["reasoning_effort"] = row.get("reasoning_effort")
            targets.append(target)
    if steps:
        row.pop("reasoning_effort", None)
    if row.get("strategy") in ("strict", "ordered"):
        strict = row["strategy"] == "strict"
        row["strategy"] = "direct" if len(targets) == 1 else "failover"
        row["require_primary"] = strict and len(targets) > 1
    # A migration must not silently enable another paid attempt.
    return {**row, "targets": targets, "retry_rate_limits": False}


def upgrade() -> None:
    op.execute("""
        ALTER TABLE routeversion RENAME TO aliasversion;
        ALTER TABLE aliasversion RENAME CONSTRAINT routeversion_pkey TO aliasversion_pkey;
        ALTER TABLE aliasversion RENAME CONSTRAINT routeversion_owner_fkey TO aliasversion_owner_fkey;
        CREATE TABLE aliasrotation (
            owner varchar NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            name varchar NOT NULL, fingerprint varchar NOT NULL, scores json NOT NULL,
            PRIMARY KEY(owner,name)
        );
        ALTER TABLE admissionlease ADD COLUMN alias_path jsonb NOT NULL DEFAULT '[]';
        ALTER TABLE costcall RENAME COLUMN route TO alias;
        ALTER TABLE costcall ADD COLUMN alias_path jsonb NOT NULL DEFAULT '[]';
        CREATE TEMP TABLE aliasmap(owner varchar PRIMARY KEY, names jsonb NOT NULL) ON COMMIT DROP;
    """)
    conn = op.get_bind()
    for owner, config, number in conn.execute(
        sa.text("SELECT id,config,revision FROM workspace FOR UPDATE")
    ):
        names = names_for(config)
        conn.execute(
            sa.text("INSERT INTO aliasmap VALUES (:owner,CAST(:names AS jsonb))"),
            {"owner": owner, "names": json.dumps(names)},
        )
        aliases = {
            name: translate(value, names)
            for name, value in config.pop("routes", {}).items()
        }
        permissions = config.pop("pool_features", {})
        for name, members in config.pop("pools", {}).items():
            flags = dict(permissions.get(name) or {})
            for key in ("structured_output", "web_search"):
                if key in flags:
                    flags[key] = "deny" if flags[key] is False else "allow"
            if "reasoning_effort" in flags:
                flags["allow_reasoning"] = flags.pop("reasoning_effort")
            data = {
                **{k: v for k, v in flags.items() if v is not None},
                "strategy": "round_robin",
                "published": False,
                "targets": [{"connection": n, "catalog": True} for n in members],
            }
            aliases[names[name]] = data
        for name, version, value in conn.execute(
            sa.text("SELECT name,revision,data FROM aliasversion WHERE owner=:owner"),
            {"owner": owner},
        ):
            conn.execute(
                sa.text("""
                UPDATE aliasversion SET data=CAST(:value AS json)
                WHERE owner=:owner AND name=:name AND revision=:version
            """),
                {
                    "owner": owner,
                    "name": name,
                    "version": version,
                    "value": json.dumps(translate(value, names)),
                },
            )
        for name in names.values():
            conn.execute(
                sa.text("""
                INSERT INTO aliasversion(owner,name,revision,created,data)
                VALUES (:owner,:name,:revision,extract(epoch from now()),CAST(:data AS json))
            """),
                {
                    "owner": owner,
                    "name": name,
                    "revision": number + 1,
                    "data": json.dumps(aliases[name]),
                },
            )
        config["aliases"] = aliases
        conn.execute(
            sa.text("""
            UPDATE workspace SET config=CAST(:config AS json), revision=revision+1 WHERE id=:owner
        """),
            {"owner": owner, "config": json.dumps(config)},
        )

    # Group names can collide with a saved route in the same workspace.
    # Rewrite receipts, monitoring and budgets with the same disambiguation.
    op.execute("""
        UPDATE apitoken SET policy=(policy::jsonb-'routes') ||
          jsonb_build_object('aliases',policy->'routes') WHERE policy::jsonb ? 'routes';

        CREATE FUNCTION pg_temp.alias_name(target text, names jsonb)
        RETURNS text LANGUAGE SQL IMMUTABLE AS $fn$
          SELECT CASE split_part(target,'/',1)
             WHEN 'provider' THEN substring(target FROM 10)
             WHEN 'route' THEN split_part(target,'/',2)
             WHEN 'pool' THEN coalesce(names->>split_part(target,'/',2),split_part(target,'/',2))
             ELSE target END
        $fn$;

        CREATE FUNCTION pg_temp.alias_path(entry text, child text, names jsonb)
        RETURNS jsonb LANGUAGE SQL IMMUTABLE AS $fn$
          SELECT to_jsonb(array_remove(ARRAY[entry, coalesce(names->>child,child)],NULL))
        $fn$;

        UPDATE admissionlease l SET alias_path=jsonb_build_array(pg_temp.alias_name(l.route,m.names))
          FROM aliasmap m WHERE l.owner=m.owner AND l.route ~ '^(pool|route)/';
        ALTER TABLE admissionlease DROP COLUMN route;
        UPDATE costcall c SET alias_path=pg_temp.alias_path(c.alias,c.pool,m.names),
          alias=coalesce(c.alias,m.names->>c.pool,c.pool)
          FROM aliasmap m WHERE c.owner=m.owner AND (c.alias IS NOT NULL OR c.pool IS NOT NULL);
        ALTER TABLE costcall DROP COLUMN pool;
        UPDATE costbudget b SET scope='alias',subject=CASE WHEN b.scope='pool'
             THEN coalesce(m.names->>b.subject,b.subject) ELSE b.subject END
          FROM aliasmap m WHERE b.owner=m.owner AND b.scope IN ('pool','route');

        UPDATE costbucket b SET data=(SELECT coalesce(jsonb_agg((x-'route'-'pool') ||
            jsonb_build_object('alias',coalesce(x->>'route',m.names->>(x->>'pool'),x->>'pool'),
            'alias_path',pg_temp.alias_path(x->>'route',x->>'pool',m.names)::text)), '[]')
            FROM jsonb_array_elements(b.data) x)
          FROM aliasmap m WHERE b.owner=m.owner AND b.data IS NOT NULL;

        UPDATE inferencejob j SET target=pg_temp.alias_name(j.target,m.names)
          FROM aliasmap m WHERE j.owner=m.owner AND j.target ~ '^(route|pool|provider)/';
        UPDATE requestlog l SET
            requested=pg_temp.alias_name(l.requested,m.names),
            data=l.data::jsonb || jsonb_build_object('requested',pg_temp.alias_name(l.requested,m.names)),
            monitor=CASE WHEN l.monitor->'calls' IS NULL THEN l.monitor ELSE
              jsonb_set(l.monitor,'{calls}',(SELECT coalesce(jsonb_agg(x ||
                jsonb_build_object('target',x->>'connection','alias_path',
                   pg_temp.alias_path(CASE WHEN l.requested LIKE 'route/%' THEN split_part(l.requested,'/',2) END,
                   CASE WHEN x->>'target' LIKE 'pool/%' THEN split_part(x->>'target','/',2) END,m.names))), '[]')
                FROM jsonb_array_elements(l.monitor->'calls') x)) END
          FROM aliasmap m WHERE l.owner=m.owner AND l.requested ~ '^(route|pool|provider)/';

        UPDATE monitorhour h SET data=(SELECT jsonb_object_agg(mode,
           CASE WHEN part ? 'targets' THEN jsonb_set(part,'{targets}',
             (SELECT coalesce(jsonb_object_agg(CASE WHEN label LIKE 'provider/%'
                 THEN split_part(label,'/',2) || '/' ELSE pg_temp.alias_name(label,m.names) END,stats),'{}')
              FROM jsonb_each(part->'targets') AS t(label,stats))) ELSE part END)
           FROM jsonb_each(h.data) AS d(mode,part))
          FROM aliasmap m WHERE h.owner=m.owner AND h.data IS NOT NULL;
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Nested alias graphs cannot be represented in the previous schema"
    )
