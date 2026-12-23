"use client";

import { useLayoutEffect, useState } from "react";
import {
  useCreateAlias,
  useUpdateAlias,
  useListModels,
  type Alias,
} from "@/lib/api/generated";
import { visit } from "@/lib/navigation";
import { Button, Form, Link } from "@/ui/atoms";
import { Segments } from "@/ui/molecules/segments";
import { Panel } from "@/components/workspace/panel";
import type { Context } from "@/components/workspace/context";
import { AliasCache } from "@/components/caching/alias-cache";
import { AliasResponses } from "./alias-responses";
import { AliasRouting } from "./alias-routing";
import { settingCounts } from "./controls";
import { Budgets } from "./budgets";
import { CandidateFilters } from "./candidate-filters";
import { prepareAlias, type EditorProblem } from "./editor-validation";
import { modelsFor, enabledModels } from "./graph";
import { href } from "./policy";
import { TaskRules } from "./task-rules";

const sections = {
  routing: "Routing",
  responses: "Responses",
  caching: "Caching",
  rules: "Task rules",
  limits: "Limits",
};
type Section = keyof typeof sections;

export function AliasEditor({
  ctx,
  name,
  current,
}: {
  ctx: Context;
  name: string;
  current?: Alias;
}) {
  const { data, busy, options, run } = ctx;
  const create = useCreateAlias({ request: options });
  const update = useUpdateAlias({ request: options });
  const catalog = useListModels();
  const [section, setSection] = useState<Section>(() =>
    location.hash === "#caching" ? "caching" : "routing",
  );
  const [loadCache, setLoadCache] = useState(section === "caching");
  const [problem, setProblem] = useState<EditorProblem>();
  const [aliasName, setName] = useState(current ? name : "");
  const [alias, setAlias] = useState<Alias>(
    current ?? { strategy: "direct", targets: [{}] },
  );
  const [rules, setRules] = useState(Object.entries(current?.task_rules ?? {}));
  const [schema, setSchema] = useState(
    current?.output_schema
      ? JSON.stringify(current.output_schema, null, 2)
      : null,
  );
  const connections = [
    ...data.subscriptions,
    ...data.managed_accounts,
    ...Object.keys(data.providers).filter(
      (n) => data.providers[n].provider_id !== "typesafe",
    ),
  ];
  const sources = { catalog: catalog.data ?? [], connections };
  const models = modelsFor(alias.targets, data.aliases, sources.catalog);
  const decisionModels = enabledModels(
    sources.catalog,
    alias.decision?.connection ?? "",
  ).sort();
  function change(values: Partial<Alias>) {
    setAlias((previous) => ({ ...previous, ...values }));
    setProblem(undefined);
  }
  function open(page: Section) {
    const form = document.querySelector(".alias-policy");
    if (form && form.getBoundingClientRect().top < 0)
      form.scrollIntoView({ block: "start" });
    if (page === "caching") setLoadCache(true);
    setSection(page);
    setProblem(undefined);
  }
  useLayoutEffect(() => {
    if (!problem) return;
    const field = document.getElementById(problem.field);
    if (!field) return;
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", "alias-error");
    field.focus({ preventScroll: true });
    field.scrollIntoView({ block: "center" });
    return () => {
      field.removeAttribute("aria-invalid");
      field.removeAttribute("aria-describedby");
    };
  }, [problem]);
  function submit(values: FormData, form: HTMLFormElement) {
    if (busy || catalog.isLoading) return;
    const result = prepareAlias({
      alias,
      name: aliasName,
      editing: !!current,
      graph: data.aliases,
      catalog: sources.catalog,
      models,
      decisionModels,
      rules,
      schema,
      form,
      values,
    });
    if ("message" in result) {
      const panel = document
        .getElementById(result.field)
        ?.closest<HTMLElement>("[data-section]");
      if (panel) setSection(panel.dataset.section as Section);
      setProblem(result);
      return;
    }
    setProblem(undefined);
    void run(
      async () => {
        await (current ? update : create).mutateAsync({
          name: aliasName,
          data: { alias: result, revision: data.revision },
        });
        visit(href(aliasName));
      },
      current ? "Alias updated." : "Alias created.",
    ).then((error) => {
      if (error)
        form
          .closest(".content")
          ?.querySelector('[role="alert"]')
          ?.scrollIntoView({ block: "center" });
    });
  }

  if (!connections.length)
    return (
      <Panel title="No chat provider accounts">
        <Link href="/providers/connections/add">Add a provider account</Link> to
        create your first alias.
      </Panel>
    );

  return (
    <section className="panel alias-config">
      <Form
        className="alias-editor alias-policy"
        noValidate
        onFocus={(event) => {
          const field = event.target;
          if (!field.closest("[data-section]") || field.closest(".combo-popup"))
            return;
          const rect = field.getBoundingClientRect();
          const tabs = event.currentTarget.querySelector(".section-tabs");
          const bar = event.currentTarget.querySelector(".save-bar");
          if (
            tabs &&
            bar &&
            (rect.top < tabs.getBoundingClientRect().bottom ||
              rect.bottom > bar.getBoundingClientRect().top)
          )
            field.scrollIntoView({ block: "center" });
        }}
        onChange={() => setProblem(undefined)}
        onSubmit={submit}
      >
        <Segments
          variant="tabs"
          label="Alias settings"
          options={sections}
          counts={settingCounts(alias, rules, schema)}
          selected={section}
          onChange={open}
        />
        {catalog.isError && (
          <p role="alert">
            The model catalog could not load. Check your provider accounts and
            try again.
          </p>
        )}
        {/* Keep the panels mounted so unfinished input, including JSON and decimal values, survives navigation. */}
        <div data-section="routing" hidden={section !== "routing"}>
          <AliasRouting
            alias={alias}
            change={change}
            name={aliasName}
            setName={setName}
            editing={!!current}
            data={data}
            models={models}
            decisionModels={decisionModels}
            loading={catalog.isLoading}
            {...sources}
          />
        </div>
        <div data-section="responses" hidden={section !== "responses"}>
          <AliasResponses
            searxng={!!data.searxng_configured}
            alias={alias}
            change={change}
            schema={schema}
            setSchema={setSchema}
            {...sources}
          />
        </div>
        <div data-section="caching" hidden={section !== "caching"}>
          {loadCache && (
            <AliasCache alias={alias} change={change} graph={data.aliases} />
          )}
        </div>
        <div data-section="rules" hidden={section !== "rules"}>
          <TaskRules
            rules={rules}
            change={(next) => {
              setRules(next);
              setProblem(undefined);
            }}
            models={models}
            rollout={alias.strategy === "canary"}
            routing={() => open("routing")}
          />
        </div>
        <div data-section="limits" hidden={section !== "limits"}>
          <div className="alias-columns">
            <Budgets alias={alias} change={change} />
            <CandidateFilters alias={alias} change={change} />
          </div>
        </div>
        <div className="actions save-bar">
          {catalog.isLoading && <small role="status">Loading models…</small>}
          {problem && (
            <small id="alias-error" role="alert">
              {problem.message}
            </small>
          )}
          <Link variant="secondary" href={current ? href(name) : "/aliases"}>
            Cancel
          </Link>
          <Button
            type="submit"
            variant="primary"
            disabled={busy || catalog.isLoading}
            aria-busy={busy}
          >
            {busy ? "Saving…" : "Save alias"}
          </Button>
        </div>
      </Form>
    </section>
  );
}
