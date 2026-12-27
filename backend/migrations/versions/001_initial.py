"""PostgreSQL tables, constraints and indexes."""

from alembic import op

revision = "schema"
down_revision = None


def upgrade():
    op.execute("""
CREATE TABLE providercircuit (
    owner character varying NOT NULL,
    connection character varying NOT NULL,
    model character varying NOT NULL,
    revision integer NOT NULL,
    failures integer NOT NULL,
    openings integer NOT NULL,
    retry_at double precision NOT NULL,
    probes jsonb NOT NULL,
    reason character varying NOT NULL,
    updated double precision NOT NULL
);
    """)
    op.execute("""
CREATE TABLE accountprofile (
    identity character varying NOT NULL,
    cache_config jsonb DEFAULT '{}'::jsonb NOT NULL,
    cache_revision integer DEFAULT 1 NOT NULL
);
    """)
    op.execute("""
CREATE TABLE admissionlease (
    trace_id character varying(32) NOT NULL,
    owner character varying NOT NULL,
    project character varying NOT NULL,
    connection character varying,
    created double precision NOT NULL,
    expires double precision NOT NULL,
    alias_path jsonb DEFAULT '[]'::jsonb NOT NULL
);
    """)
    op.execute("""
CREATE TABLE aliasrotation (
    owner character varying NOT NULL,
    name character varying NOT NULL,
    fingerprint character varying NOT NULL,
    scores json NOT NULL
);
    """)
    op.execute("""
CREATE TABLE aliasversion (
    owner character varying CONSTRAINT routeversion_owner_not_null NOT NULL,
    name character varying CONSTRAINT routeversion_name_not_null NOT NULL,
    revision integer CONSTRAINT routeversion_revision_not_null NOT NULL,
    created bigint CONSTRAINT routeversion_created_not_null NOT NULL,
    data json CONSTRAINT routeversion_data_not_null NOT NULL
);
    """)
    op.execute("""
CREATE TABLE apitoken (
    digest character varying(64) NOT NULL,
    id character varying(64) NOT NULL,
    owner character varying(64) NOT NULL,
    issued_to character varying(64),
    policy json DEFAULT '{}'::json NOT NULL,
    activity json DEFAULT '{}'::json NOT NULL,
    label character varying(100) NOT NULL,
    project character varying(48) NOT NULL,
    created bigint NOT NULL,
    rate_window double precision[],
    CONSTRAINT token_window_outside_activity CHECK (((activity -> 'recent'::text) IS NULL))
);
    """)
    op.execute("""
CREATE TABLE batchinput (
    id character varying NOT NULL,
    owner character varying NOT NULL,
    token_id character varying NOT NULL,
    scope character varying NOT NULL,
    created double precision NOT NULL,
    payload bytea NOT NULL,
    size_bytes integer NOT NULL
);
    """)
    op.execute("""
CREATE TABLE browser (
    digest character varying(64) NOT NULL,
    expires bigint NOT NULL,
    data json NOT NULL
);
    """)
    op.execute("""
CREATE TABLE cataloghour (
    bucket bigint NOT NULL,
    provider text NOT NULL,
    model_id text NOT NULL,
    offering text NOT NULL,
    operation text NOT NULL,
    role text NOT NULL,
    calls bigint NOT NULL,
    successes bigint NOT NULL,
    duration_ms bigint NOT NULL,
    histogram bigint[] NOT NULL,
    refreshed bigint NOT NULL
);
    """)
    op.execute("""
CREATE TABLE catalogmodel (
    revision text NOT NULL,
    id text NOT NULL,
    canonical_id text,
    name text NOT NULL,
    description text NOT NULL,
    family text,
    released text
);
    """)
    op.execute("""
CREATE TABLE catalogoffering (
    revision text NOT NULL,
    id text NOT NULL,
    provider text NOT NULL,
    model_id text NOT NULL,
    channel text NOT NULL,
    upstream_id text NOT NULL,
    source text NOT NULL,
    reviewed text NOT NULL,
    hints jsonb NOT NULL,
    facts jsonb NOT NULL
);
    """)
    op.execute("""
CREATE TABLE catalogpending (
    bucket bigint NOT NULL
);
    """)
    op.execute("""
CREATE TABLE catalogprovider (
    revision text NOT NULL,
    id text NOT NULL,
    name text NOT NULL,
    profile jsonb NOT NULL
);
    """)
    op.execute("""
CREATE TABLE catalogrevision (
    id text NOT NULL,
    published bigint NOT NULL,
    model_count integer NOT NULL,
    offering_count integer NOT NULL
);
    """)
    op.execute("""
CREATE TABLE catalogstate (
    singleton boolean NOT NULL,
    revision text NOT NULL,
    checked bigint NOT NULL,
    failed bigint,
    pinned boolean DEFAULT false NOT NULL,
    CONSTRAINT catalogstate_singleton_check CHECK (singleton)
);
    """)
    op.execute("""
CREATE TABLE connectionusage (
    owner character varying(64) NOT NULL,
    name character varying(48) NOT NULL,
    activity json NOT NULL
);
    """)
    op.execute("""
CREATE TABLE costadjustment (
    call_id character varying NOT NULL,
    revision integer NOT NULL,
    created bigint NOT NULL,
    actor character varying NOT NULL,
    reason character varying NOT NULL,
    previous jsonb NOT NULL,
    updated jsonb NOT NULL
);
    """)
    op.execute("""
CREATE TABLE costbucket (
    owner character varying NOT NULL,
    span integer NOT NULL,
    bucket bigint NOT NULL,
    data jsonb
);
    """)
    op.execute("""
CREATE TABLE costbudget (
    id character varying NOT NULL,
    identity character varying NOT NULL,
    owner character varying,
    scope character varying NOT NULL,
    subject character varying NOT NULL,
    period character varying NOT NULL,
    mode character varying NOT NULL,
    limit_usd numeric(34,12) NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    period_count integer DEFAULT 1 NOT NULL,
    provider character varying,
    token_counting character varying DEFAULT 'estimated'::character varying NOT NULL,
    safety_margin_pct integer DEFAULT 10 NOT NULL,
    CONSTRAINT costbudget_limit_usd_check CHECK ((limit_usd > (0)::numeric)),
    CONSTRAINT costbudget_mode_check CHECK (((mode)::text = ANY ((ARRAY['track'::character varying, 'enforce'::character varying])::text[]))),
    CONSTRAINT costbudget_period_check CHECK (((((period)::text = 'hour'::text) AND ((period_count >= 1) AND (period_count <= 840))) OR (((period)::text = 'day'::text) AND ((period_count >= 1) AND (period_count <= 365))) OR (((period)::text = 'month'::text) AND ((period_count >= 1) AND (period_count <= 12))))),
    CONSTRAINT costbudget_provider_check CHECK (((provider IS NULL) OR (((scope)::text = 'model'::text) AND ((provider)::text <> ''::text))))
);
    """)
    op.execute("""
CREATE TABLE costcall (
    id character varying NOT NULL,
    owner character varying NOT NULL,
    trace_id character varying NOT NULL,
    ordinal integer NOT NULL,
    role character varying NOT NULL,
    created double precision NOT NULL,
    token_id character varying NOT NULL,
    provider character varying,
    connection_id character varying,
    connection character varying,
    channel character varying NOT NULL,
    model character varying NOT NULL,
    canonical character varying,
    offering character varying,
    operation character varying NOT NULL,
    alias character varying,
    version character varying,
    source character varying NOT NULL,
    benchmark boolean DEFAULT false NOT NULL,
    chat_id character varying,
    turn_id character varying,
    job_id character varying,
    payer character varying DEFAULT 'workspace'::character varying NOT NULL,
    state character varying NOT NULL,
    usd numeric(34,12),
    reserved numeric(34,12) DEFAULT 0 NOT NULL,
    savings numeric(34,12),
    tokens bigint,
    success boolean,
    outcome character varying,
    accepted boolean,
    elapsed_ms bigint,
    details jsonb NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    alias_path jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT costcall_reserved_check CHECK ((reserved >= (0)::numeric)),
    CONSTRAINT costcall_usd_check CHECK ((usd >= (0)::numeric))
);
    """)
    op.execute("""
CREATE TABLE costperiod (
    budget_id character varying NOT NULL,
    start bigint NOT NULL,
    spent numeric(34,12) NOT NULL,
    reserved numeric(34,12) NOT NULL,
    unresolved bigint NOT NULL,
    CONSTRAINT costperiod_check CHECK (((spent >= (0)::numeric) AND (reserved >= (0)::numeric) AND (unresolved >= 0)))
);
    """)
    op.execute("""
CREATE TABLE coststatement (
    id character varying NOT NULL,
    owner character varying NOT NULL,
    provider character varying NOT NULL,
    connection_id character varying,
    start bigint NOT NULL,
    "end" bigint NOT NULL,
    usd numeric(34,12) NOT NULL,
    created bigint NOT NULL,
    CONSTRAINT coststatement_usd_check CHECK ((usd >= (0)::numeric))
);
    """)
    op.execute("""
CREATE TABLE inferencejob (
    id character varying NOT NULL,
    owner character varying NOT NULL,
    token_id character varying NOT NULL,
    scope character varying NOT NULL,
    dedupe character varying NOT NULL,
    fingerprint character varying NOT NULL,
    status character varying NOT NULL,
    created double precision NOT NULL,
    deadline double precision NOT NULL,
    available double precision NOT NULL,
    started double precision,
    finished double precision,
    ticket character varying,
    lease_until double precision,
    expires double precision,
    trace_id character varying,
    error_code character varying,
    http_status integer,
    request bytea,
    response bytea,
    target character varying,
    provider_status integer,
    restart_of character varying,
    provider_error jsonb,
    cost_reason character varying,
    batch boolean DEFAULT false NOT NULL,
    group_id character varying,
    group_item bytea,
    video_options jsonb,
    CONSTRAINT ck_job_queued_input CHECK ((((status)::text <> 'queued'::text) OR (request IS NOT NULL))),
    CONSTRAINT inferencejob_check CHECK ((((status)::text = ANY ((ARRAY['running'::character varying, 'cancelling'::character varying])::text[])) = ((ticket IS NOT NULL) AND (lease_until IS NOT NULL)))),
    CONSTRAINT inferencejob_check1 CHECK ((((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'cancelling'::character varying])::text[])) = (finished IS NULL))),
    CONSTRAINT inferencejob_check3 CHECK ((((status)::text = 'succeeded'::text) = (response IS NOT NULL))),
    CONSTRAINT inferencejob_provider_status_check CHECK (((provider_status >= 100) AND (provider_status <= 599))),
    CONSTRAINT inferencejob_status_check CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'cancelling'::character varying, 'cancelled'::character varying, 'succeeded'::character varying, 'failed'::character varying, 'expired'::character varying, 'interrupted'::character varying])::text[]))),
    playground_author character varying(64)
);
    """)
    op.execute("""
CREATE TABLE inventorysnapshot (
    owner character varying NOT NULL,
    name character varying NOT NULL,
    checked bigint NOT NULL,
    data json NOT NULL
);
    """)
    op.execute("""
CREATE TABLE modelminute (
    owner character varying NOT NULL,
    name character varying NOT NULL,
    model character varying NOT NULL,
    minute bigint NOT NULL,
    requests bigint NOT NULL,
    success bigint NOT NULL,
    timeouts bigint NOT NULL,
    limited bigint NOT NULL,
    duration bigint NOT NULL,
    first_ms bigint NOT NULL,
    first_count bigint NOT NULL,
    input_tokens bigint NOT NULL,
    output_tokens bigint NOT NULL,
    samples bigint NOT NULL,
    queue_ms bigint NOT NULL,
    structured bigint NOT NULL,
    valid bigint NOT NULL,
    checked_schema bigint NOT NULL
);
    """)
    op.execute("""
CREATE TABLE modeloverride (
    owner character varying NOT NULL,
    name character varying NOT NULL,
    model character varying NOT NULL,
    checked bigint NOT NULL,
    data json NOT NULL
);
    """)
    op.execute("""
CREATE TABLE monitorhour (
    owner character varying NOT NULL,
    bucket bigint NOT NULL,
    data jsonb,
    refreshed bigint
);
    """)
    op.execute("""
CREATE TABLE oauthrefresh (
    owner character varying NOT NULL,
    name character varying NOT NULL,
    ticket character varying NOT NULL,
    expires timestamp with time zone NOT NULL
);
    """)
    op.execute("""
CREATE TABLE playgroundchat (
    id character varying NOT NULL,
    owner character varying NOT NULL,
    title bytea NOT NULL,
    updated double precision NOT NULL,
    head character varying NOT NULL,
    turns integer NOT NULL,
    author character varying(64)
);
    """)
    op.execute("""
CREATE TABLE playgroundmessage (
    id character varying NOT NULL,
    chat character varying NOT NULL,
    content bytea NOT NULL
);
    """)
    op.execute("""
CREATE TABLE playgroundturn (
    id character varying NOT NULL,
    chat character varying NOT NULL,
    number integer NOT NULL,
    token_id character varying NOT NULL,
    created double precision NOT NULL,
    status character varying NOT NULL,
    request bytea NOT NULL,
    response bytea,
    duration_ms integer,
    first_token_ms integer,
    http_status integer,
    request_id character varying,
    trace_id character varying
);
    """)
    op.execute("""
CREATE TABLE publicfeed (
    key character varying NOT NULL,
    checked bigint NOT NULL,
    data json NOT NULL
);
    """)
    op.execute("""
CREATE TABLE requestlog (
    trace_id character varying(32) NOT NULL,
    owner character varying NOT NULL,
    token_id character varying NOT NULL,
    scope character varying(64) NOT NULL,
    requested character varying NOT NULL,
    created double precision NOT NULL,
    dedupe character varying(64),
    data json NOT NULL,
    monitor jsonb,
    delivery jsonb
);
    """)
    op.execute("""
CREATE TABLE resetattempt (
    owner character varying(64) NOT NULL,
    key character varying(36) NOT NULL,
    account character varying(64) NOT NULL,
    at bigint NOT NULL,
    outcome character varying(32) NOT NULL
);
    """)
    op.execute("""
CREATE TABLE sessionpin (
    digest character varying NOT NULL,
    token_id character varying NOT NULL,
    target character varying NOT NULL,
    expires double precision NOT NULL
);
    """)
    op.execute("""
CREATE TABLE storedresponse (
    id character varying NOT NULL,
    owner character varying NOT NULL,
    token_id character varying NOT NULL,
    scope character varying NOT NULL,
    expires double precision NOT NULL,
    payload bytea NOT NULL
);
    """)
    op.execute("""
CREATE TABLE workerstatus (
    name character varying NOT NULL,
    heartbeat bigint NOT NULL,
    cleanup bigint NOT NULL,
    interrupted bigint NOT NULL
);
    """)
    op.execute("""
CREATE TABLE workspace (
    id character varying(64) NOT NULL,
    identity character varying(64),
    registered_at bigint,
    revision integer NOT NULL,
    config json NOT NULL,
    rules json NOT NULL,
    credentials json NOT NULL,
    name character varying(80) DEFAULT 'Default workspace'::character varying NOT NULL,
    description character varying(500) DEFAULT ''::character varying NOT NULL,
    is_default boolean DEFAULT true NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    connection_ids jsonb DEFAULT '{}'::jsonb NOT NULL,
    cache_config jsonb DEFAULT '{}'::jsonb NOT NULL,
    cache_revision integer DEFAULT 1 NOT NULL
);
    """)
    op.execute("""
ALTER TABLE ONLY accountprofile
    ADD CONSTRAINT accountprofile_pkey PRIMARY KEY (identity);
    """)
    op.execute("""
ALTER TABLE ONLY admissionlease
    ADD CONSTRAINT admissionlease_pkey PRIMARY KEY (trace_id);
    """)
    op.execute("""
ALTER TABLE ONLY aliasrotation
    ADD CONSTRAINT aliasrotation_pkey PRIMARY KEY (owner, name);
    """)
    op.execute("""
ALTER TABLE ONLY aliasversion
    ADD CONSTRAINT aliasversion_pkey PRIMARY KEY (owner, name, revision);
    """)
    op.execute("""
ALTER TABLE ONLY apitoken
    ADD CONSTRAINT apitoken_id_key UNIQUE (id);
    """)
    op.execute("""
ALTER TABLE ONLY apitoken
    ADD CONSTRAINT apitoken_pkey PRIMARY KEY (digest);
    """)
    op.execute("""
ALTER TABLE ONLY batchinput
    ADD CONSTRAINT batchinput_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY browser
    ADD CONSTRAINT browser_pkey PRIMARY KEY (digest);
    """)
    op.execute("""
ALTER TABLE ONLY cataloghour
    ADD CONSTRAINT cataloghour_pkey PRIMARY KEY (bucket, provider, model_id, offering, operation, role);
    """)
    op.execute("""
ALTER TABLE ONLY catalogmodel
    ADD CONSTRAINT catalogmodel_pkey PRIMARY KEY (revision, id);
    """)
    op.execute("""
ALTER TABLE ONLY catalogmodel
    ADD CONSTRAINT catalogmodel_revision_canonical_id_key UNIQUE (revision, canonical_id);
    """)
    op.execute("""
ALTER TABLE ONLY catalogoffering
    ADD CONSTRAINT catalogoffering_pkey PRIMARY KEY (revision, id);
    """)
    op.execute("""
ALTER TABLE ONLY catalogoffering
    ADD CONSTRAINT catalogoffering_revision_provider_channel_upstream_id_key UNIQUE (revision, provider, channel, upstream_id);
    """)
    op.execute("""
ALTER TABLE ONLY catalogpending
    ADD CONSTRAINT catalogpending_pkey PRIMARY KEY (bucket);
    """)
    op.execute("""
ALTER TABLE ONLY catalogprovider
    ADD CONSTRAINT catalogprovider_pkey PRIMARY KEY (revision, id);
    """)
    op.execute("""
ALTER TABLE ONLY catalogrevision
    ADD CONSTRAINT catalogrevision_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY catalogstate
    ADD CONSTRAINT catalogstate_pkey PRIMARY KEY (singleton);
    """)
    op.execute("""
ALTER TABLE ONLY connectionusage
    ADD CONSTRAINT connectionusage_pkey PRIMARY KEY (owner, name);
    """)
    op.execute("""
ALTER TABLE ONLY costadjustment
    ADD CONSTRAINT costadjustment_pkey PRIMARY KEY (call_id, revision);
    """)
    op.execute("""
ALTER TABLE ONLY costbucket
    ADD CONSTRAINT costbucket_pkey PRIMARY KEY (owner, span, bucket);
    """)
    op.execute("""
ALTER TABLE ONLY costbudget
    ADD CONSTRAINT costbudget_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY costbudget
    ADD CONSTRAINT costbudget_target_interval UNIQUE NULLS NOT DISTINCT (identity, owner, scope, subject, provider, period, period_count);
    """)
    op.execute("""
ALTER TABLE ONLY costcall
    ADD CONSTRAINT costcall_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY costcall
    ADD CONSTRAINT costcall_trace_id_role_ordinal_key UNIQUE (trace_id, role, ordinal);
    """)
    op.execute("""
ALTER TABLE ONLY costperiod
    ADD CONSTRAINT costperiod_pkey PRIMARY KEY (budget_id, start);
    """)
    op.execute("""
ALTER TABLE ONLY coststatement
    ADD CONSTRAINT coststatement_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY inferencejob
    ADD CONSTRAINT inferencejob_dedupe_key UNIQUE (dedupe);
    """)
    op.execute("""
ALTER TABLE ONLY inferencejob
    ADD CONSTRAINT inferencejob_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY inventorysnapshot
    ADD CONSTRAINT inventorysnapshot_pkey PRIMARY KEY (owner, name);
    """)
    op.execute("""
ALTER TABLE ONLY modelminute
    ADD CONSTRAINT modelminute_pkey PRIMARY KEY (owner, name, model, minute);
    """)
    op.execute("""
ALTER TABLE ONLY modeloverride
    ADD CONSTRAINT modeloverride_pkey PRIMARY KEY (owner, name, model);
    """)
    op.execute("""
ALTER TABLE ONLY monitorhour
    ADD CONSTRAINT monitorhour_pkey PRIMARY KEY (owner, bucket);
    """)
    op.execute("""
ALTER TABLE ONLY oauthrefresh
    ADD CONSTRAINT oauthrefresh_pkey PRIMARY KEY (owner, name);
    """)
    op.execute("""
ALTER TABLE ONLY playgroundchat
    ADD CONSTRAINT playgroundchat_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY playgroundmessage
    ADD CONSTRAINT playgroundmessage_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY playgroundturn
    ADD CONSTRAINT playgroundturn_chat_number_key UNIQUE (chat, number);
    """)
    op.execute("""
ALTER TABLE ONLY playgroundturn
    ADD CONSTRAINT playgroundturn_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY providercircuit
    ADD CONSTRAINT providercircuit_pkey PRIMARY KEY (owner, connection, model);
    """)
    op.execute("""
ALTER TABLE ONLY publicfeed
    ADD CONSTRAINT publicfeed_pkey PRIMARY KEY (key);
    """)
    op.execute("""
ALTER TABLE ONLY requestlog
    ADD CONSTRAINT requestlog_dedupe_key UNIQUE (dedupe);
    """)
    op.execute("""
ALTER TABLE ONLY requestlog
    ADD CONSTRAINT requestlog_pkey PRIMARY KEY (trace_id);
    """)
    op.execute("""
ALTER TABLE ONLY resetattempt
    ADD CONSTRAINT resetattempt_pkey PRIMARY KEY (owner, key);
    """)
    op.execute("""
ALTER TABLE ONLY sessionpin
    ADD CONSTRAINT sessionpin_pkey PRIMARY KEY (digest);
    """)
    op.execute("""
ALTER TABLE ONLY storedresponse
    ADD CONSTRAINT storedresponse_pkey PRIMARY KEY (id);
    """)
    op.execute("""
ALTER TABLE ONLY workerstatus
    ADD CONSTRAINT workerstatus_pkey PRIMARY KEY (name);
    """)
    op.execute("""
ALTER TABLE ONLY workspace
    ADD CONSTRAINT workspace_pkey PRIMARY KEY (id);
    """)
    op.execute("""
CREATE INDEX catalogoffering_model ON catalogoffering USING btree (revision, model_id);
    """)
    op.execute("""
CREATE INDEX cost_budget_scope ON costbudget USING btree (identity, owner);
    """)
    op.execute("""
CREATE INDEX cost_chat ON costcall USING btree (owner, chat_id) WHERE (chat_id IS NOT NULL);
    """)
    op.execute("""
CREATE INDEX cost_connection ON costcall USING btree (owner, connection_id, model, created);
    """)
    op.execute("""
CREATE INDEX cost_dirty ON costbucket USING btree (bucket) WHERE (data IS NULL);
    """)
    op.execute("""
CREATE INDEX cost_job ON costcall USING btree (owner, job_id) WHERE (job_id IS NOT NULL);
    """)
    op.execute("""
CREATE INDEX cost_owner_time ON costcall USING btree (owner, created DESC, id);
    """)
    op.execute("""
CREATE INDEX cost_pending ON costcall USING btree (created) WHERE ((state)::text = 'pending'::text);
    """)
    op.execute("""
CREATE INDEX cost_provider ON costcall USING btree (owner, provider, created);
    """)
    op.execute("""
CREATE INDEX cost_raw_cleanup ON costcall USING btree (created);
    """)
    op.execute("""
CREATE INDEX cost_statement_owner ON coststatement USING btree (owner, created);
    """)
    op.execute("""
CREATE INDEX ix_admission_owner ON admissionlease USING btree (owner, expires);
    """)
    op.execute("""
CREATE INDEX ix_admission_project_created ON admissionlease USING btree (owner, project, created);
    """)
    op.execute("""
CREATE INDEX ix_apitoken_owner ON apitoken USING btree (owner);
    """)
    op.execute("""
CREATE INDEX ix_batchinput_owner ON batchinput USING btree (owner, created);
    """)
    op.execute("""
CREATE INDEX ix_browser_expires ON browser USING btree (expires);
    """)
    op.execute("""
CREATE INDEX ix_job_active ON inferencejob USING btree (owner, lease_until) WHERE (finished IS NULL);
    """)
    op.execute("""
CREATE INDEX ix_job_cleanup ON inferencejob USING btree (finished);
    """)
    op.execute("""
CREATE INDEX ix_job_expiry ON inferencejob USING btree (expires) WHERE (response IS NOT NULL);
    """)
    op.execute("""
CREATE INDEX ix_job_group ON inferencejob USING btree (group_id) WHERE (group_id IS NOT NULL);
    """)
    op.execute("""
CREATE INDEX ix_job_history ON inferencejob USING btree (owner, created, id);
    """)
    op.execute("""
CREATE INDEX ix_job_owner ON inferencejob USING btree (owner, token_id, scope, created, id);
    """)
    op.execute("""
CREATE INDEX ix_job_queue ON inferencejob USING btree (available, created, id) WHERE (finished IS NULL);
    """)
    op.execute("""
CREATE INDEX ix_job_video ON inferencejob USING btree (owner, token_id, scope, created, id) WHERE (video_options IS NOT NULL);
    """)
    op.execute("""
CREATE INDEX ix_modelminute_minute ON modelminute USING btree (minute);
    """)
    op.execute("""
CREATE INDEX ix_monitor_pending ON monitorhour USING btree (bucket) WHERE (data IS NULL);
    """)
    op.execute("""
CREATE INDEX ix_requests_created ON requestlog USING btree (created);
    """)
    op.execute("""
CREATE INDEX ix_requests_owner ON requestlog USING btree (owner, requested, created);
    """)
    op.execute("""
CREATE INDEX ix_requests_timeline ON requestlog USING btree (owner, created, trace_id);
    """)
    op.execute("""
CREATE INDEX ix_requests_token ON requestlog USING btree (token_id, scope, created);
    """)
    op.execute("""
CREATE INDEX ix_resetattempt_owner_at ON resetattempt USING btree (owner, at);
    """)
    op.execute("""
CREATE INDEX ix_sessionpin_expires ON sessionpin USING btree (expires);
    """)
    op.execute("""
CREATE INDEX ix_sessionpin_token ON sessionpin USING btree (token_id);
    """)
    op.execute("""
CREATE INDEX ix_storedresponse_expires ON storedresponse USING btree (expires);
    """)
    op.execute("""
CREATE INDEX playground_history ON playgroundchat USING btree (owner, updated DESC, id DESC);
    """)
    op.execute("""
CREATE INDEX playground_messages ON playgroundmessage USING btree (chat);
    """)
    op.execute("""
CREATE UNIQUE INDEX ux_workspace_default ON workspace USING btree (identity) WHERE is_default;
    """)
    op.execute("""
CREATE UNIQUE INDEX ux_workspace_name ON workspace USING btree (identity, lower((name)::text));
    """)
    op.execute("""
ALTER TABLE ONLY admissionlease
    ADD CONSTRAINT admissionlease_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY aliasrotation
    ADD CONSTRAINT aliasrotation_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY aliasversion
    ADD CONSTRAINT aliasversion_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY apitoken
    ADD CONSTRAINT apitoken_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY batchinput
    ADD CONSTRAINT batchinput_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY catalogmodel
    ADD CONSTRAINT catalogmodel_revision_fkey FOREIGN KEY (revision) REFERENCES catalogrevision(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY catalogoffering
    ADD CONSTRAINT catalogoffering_revision_model_id_fkey FOREIGN KEY (revision, model_id) REFERENCES catalogmodel(revision, id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY catalogoffering
    ADD CONSTRAINT catalogoffering_revision_provider_fkey FOREIGN KEY (revision, provider) REFERENCES catalogprovider(revision, id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY catalogprovider
    ADD CONSTRAINT catalogprovider_revision_fkey FOREIGN KEY (revision) REFERENCES catalogrevision(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY catalogstate
    ADD CONSTRAINT catalogstate_revision_fkey FOREIGN KEY (revision) REFERENCES catalogrevision(id);
    """)
    op.execute("""
ALTER TABLE ONLY connectionusage
    ADD CONSTRAINT connectionusage_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY costadjustment
    ADD CONSTRAINT costadjustment_call_id_fkey FOREIGN KEY (call_id) REFERENCES costcall(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY costbucket
    ADD CONSTRAINT costbucket_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY costbudget
    ADD CONSTRAINT costbudget_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY costcall
    ADD CONSTRAINT costcall_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY costperiod
    ADD CONSTRAINT costperiod_budget_id_fkey FOREIGN KEY (budget_id) REFERENCES costbudget(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY coststatement
    ADD CONSTRAINT coststatement_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY inferencejob
    ADD CONSTRAINT inferencejob_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY inventorysnapshot
    ADD CONSTRAINT inventorysnapshot_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY modelminute
    ADD CONSTRAINT modelminute_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY modeloverride
    ADD CONSTRAINT modeloverride_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY monitorhour
    ADD CONSTRAINT monitorhour_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY oauthrefresh
    ADD CONSTRAINT oauthrefresh_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY playgroundchat
    ADD CONSTRAINT playgroundchat_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY playgroundmessage
    ADD CONSTRAINT playgroundmessage_chat_fkey FOREIGN KEY (chat) REFERENCES playgroundchat(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY playgroundturn
    ADD CONSTRAINT playgroundturn_chat_fkey FOREIGN KEY (chat) REFERENCES playgroundchat(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY providercircuit
    ADD CONSTRAINT providercircuit_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY requestlog
    ADD CONSTRAINT requestlog_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY requestlog
    ADD CONSTRAINT requestlog_token_id_fkey FOREIGN KEY (token_id) REFERENCES apitoken(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY resetattempt
    ADD CONSTRAINT resetattempt_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY sessionpin
    ADD CONSTRAINT sessionpin_token_id_fkey FOREIGN KEY (token_id) REFERENCES apitoken(id) ON DELETE CASCADE;
    """)
    op.execute("""
ALTER TABLE ONLY storedresponse
    ADD CONSTRAINT storedresponse_owner_fkey FOREIGN KEY (owner) REFERENCES workspace(id) ON DELETE CASCADE;
    """)
    op.execute("""
CREATE TABLE organization (
    id character varying(64) PRIMARY KEY,
    public_id character varying(32) NOT NULL UNIQUE,
    name character varying(80) NOT NULL,
    created bigint NOT NULL
);
    """)
    op.execute("""
CREATE TABLE membership (
    organization character varying(64) NOT NULL
        REFERENCES organization(id) ON DELETE CASCADE,
    identity character varying(64) NOT NULL,
    public_id character varying(32) NOT NULL UNIQUE,
    role character varying(16) NOT NULL
        CHECK (role IN ('owner', 'admin', 'member', 'billing')),
    name character varying(120),
    email character varying(254),
    created bigint NOT NULL,
    PRIMARY KEY (organization, identity)
);
    """)
    op.execute("""
CREATE INDEX membership_identity ON membership(identity)
    """)
    op.execute("""
CREATE TABLE invitation (
    id character varying(32) PRIMARY KEY,
    digest character varying(64) NOT NULL UNIQUE,
    organization character varying(64) NOT NULL
        REFERENCES organization(id) ON DELETE CASCADE,
    inviter character varying(64) NOT NULL,
    role character varying(16) NOT NULL
        CHECK (role IN ('owner', 'admin', 'member', 'billing')),
    email character varying(254),
    created bigint NOT NULL,
    expires bigint NOT NULL
);
    """)
    op.execute("""
CREATE INDEX invitation_organization ON invitation(organization)
    """)
    op.execute("""
CREATE TABLE auditevent (
    position bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id character varying(32) NOT NULL UNIQUE,
    organization character varying(64) NOT NULL REFERENCES organization(id),
    created bigint NOT NULL,
    actor_id character varying(32) NOT NULL,
    actor character varying(120),
    action character varying(48) NOT NULL,
    target_id text NOT NULL,
    label text,
    workspace_id character varying(64),
    before text,
    after text
);
    """)
    op.execute("""
CREATE INDEX auditevent_organization ON auditevent(organization, position DESC)
    """)
    op.execute("""
CREATE TABLE retainedcost (
    workspace_id character varying(64) NOT NULL,
    span integer NOT NULL CHECK (span IN (3600, 86400)),
    bucket bigint NOT NULL,
    organization character varying(64) NOT NULL REFERENCES organization(id),
    workspace_name character varying(80) NOT NULL,
    deleted bigint NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (workspace_id, span, bucket)
);
    """)
    op.execute("""
CREATE INDEX retainedcost_organization ON retainedcost(organization, bucket)
    """)
    op.execute("""
ALTER TABLE workspace ADD CONSTRAINT workspace_organization_fkey
    FOREIGN KEY (identity) REFERENCES organization(id);
    """)
    op.execute("""
CREATE TABLE registeredidentity (
    identity character varying(64) PRIMARY KEY
);
    """)
    op.execute("""
CREATE TABLE workspaceanswer (
    owner character varying PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE
)
    """)


def downgrade():
    raise RuntimeError("Cannot downgrade the schema baseline")
