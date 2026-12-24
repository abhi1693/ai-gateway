import { useState } from "react";
import { CircleCheck, HardDrive, MemoryStick, Plug } from "lucide-react";
import type { Context } from "@/components/workspace/context";
import {
  connectCache,
  editCache,
  type ConnectionInfo,
  type WorkspaceCaching,
} from "@/lib/api/generated";
import { visit } from "@/lib/navigation";
import { Button, Form, Input, Link } from "@/ui/atoms";
import { Checkbox, Field } from "@/ui/molecules/fields";
import { DetailList, DetailSection } from "@/ui/templates/detail";
import { bytes, cacheHref, KiB } from "./policy";
import { TestCache } from "./test-cache";

export function ConnectionForm({
  ctx,
  config,
  row,
}: Readonly<{
  ctx: Context;
  config: WorkspaceCaching;
  row?: ConnectionInfo;
}>) {
  const [revision] = useState(config.revision);
  const primary = row?.id === config.connection_id;
  const total = config.gateway.response_cache_max_bytes ?? 0;
  const driverKey = row?.driver ?? "memory";
  const driver = config.drivers.find(
    (d) =>
      d.key === driverKey &&
      d.fields.includes("memory_mib") &&
      d.fields.includes("entry_kib"),
  );
  const memoryCap = driver?.maximum.memory_mib ?? 0;
  const entryCap = driver?.maximum.entry_kib ?? 0;
  const [name, setName] = useState(row?.name ?? "");
  const [memory, setMemory] = useState(
    String(row?.memory_mib ?? driver?.defaults.memory_mib ?? ""),
  );
  const [entry, setEntry] = useState(
    String(row?.entry_kib ?? driver?.defaults.entry_kib ?? ""),
  );
  const [makeDefault, setMakeDefault] = useState(primary);
  const draft = {
    name: name.trim(),
    driver: driverKey,
    memory_mib: Number(memory),
    entry_kib: Number(entry),
  };
  const duplicate = config.connections.some(
    (c) =>
      c.id !== row?.id && c.name.toLowerCase() === draft.name.toLowerCase(),
  );
  const available = !!driver && memoryCap >= 1 && entryCap >= 1;
  const memoryOK =
    Number.isInteger(+memory) && +memory >= 1 && +memory <= memoryCap;
  const maxEntry = memoryOK ? Math.min(entryCap, +memory * KiB) : entryCap;
  const entryOK = Number.isInteger(+entry) && +entry >= 1 && +entry <= maxEntry;
  const valid = available && !!draft.name && !duplicate && memoryOK && entryOK;
  const shrinking = row && (row.memory_mib > +memory || row.entry_kib > +entry);
  function save() {
    if (!valid || ctx.busy) return;
    void ctx
      .run(
        async () => {
          const body = { ...draft, revision, make_default: makeDefault };
          const saved = row
            ? await editCache(row.id, body, ctx.options)
            : await connectCache(body, ctx.options);
          visit(cacheHref(saved.id));
        },
        row ? "Cache updated." : "Cache connected.",
      )
      .then((error) => {
        if (error)
          document
            .querySelector(".content > [role=alert]")
            ?.scrollIntoView({ block: "center" });
      });
  }
  return (
    <Form className="cache-view detail-layout" onSubmit={save}>
      <div className="detail-stack">
        <DetailSection title="Connection" icon={Plug}>
          <div className="detail-stack">
            <Field
              label="Cache name"
              error={duplicate ? "That name is already in use." : undefined}
            >
              {(p) => (
                <Input
                  {...p}
                  required
                  autoComplete="off"
                  maxLength={64}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. Article summaries"
                />
              )}
            </Field>
            <div className="cache-choice">
              <strong>Storage</strong>
              {available ? (
                <div className="cache-driver">
                  <span className="cache-icon">
                    <MemoryStick />
                  </span>
                  <div>
                    <strong>In memory</strong>
                    <small>Runs on this router. No credentials needed.</small>
                  </div>
                  <CircleCheck />
                </div>
              ) : (
                <small role="alert">
                  No compatible storage is available within this router’s
                  limits.
                </small>
              )}
            </div>
            <div className="cache-pair">
              <Field
                label="Memory limit (MiB)"
                hint={"1–" + memoryCap + " MiB"}
                error={
                  !memoryOK
                    ? "Enter a whole number from 1 to " + memoryCap + "."
                    : undefined
                }
              >
                {(p) => (
                  <Input
                    {...p}
                    type="number"
                    required
                    min={1}
                    max={memoryCap}
                    value={memory}
                    onChange={(e) => setMemory(e.target.value)}
                  />
                )}
              </Field>
              <Field
                label="Maximum entry size (KiB)"
                hint={"1–" + maxEntry + " KiB"}
                error={
                  !entryOK
                    ? "Enter a whole number from 1 to " + maxEntry + "."
                    : undefined
                }
              >
                {(p) => (
                  <Input
                    {...p}
                    type="number"
                    required
                    min={1}
                    max={maxEntry}
                    value={entry}
                    onChange={(e) => setEntry(e.target.value)}
                  />
                )}
              </Field>
            </div>
            {shrinking && valid && (
              <p className="detail-note">
                Lowering these limits removes entries that no longer fit,
                starting with oversized answers and then the least recently
                used.
              </p>
            )}
            <Checkbox
              checked={makeDefault}
              disabled={primary}
              onChange={(e) => setMakeDefault(e.target.checked)}
            >
              Use as the workspace default
            </Checkbox>
            <TestCache
              key={JSON.stringify([name, memory, entry, makeDefault])}
              draft={draft}
              options={ctx.options}
              disabled={!valid || ctx.busy}
            />
          </div>
        </DetailSection>
        <div className="actions">
          <Link variant="secondary" href={row ? cacheHref(row.id) : "/caching"}>
            Cancel
          </Link>
          <Button type="submit" disabled={!valid || ctx.busy} variant="primary">
            {row ? "Save changes" : "Connect cache"}
          </Button>
        </div>
      </div>
      <div className="detail-stack">
        <DetailSection title="Storage behaviour" icon={HardDrive}>
          <DetailList
            items={[
              ["Scope", "This workspace"],
              ["Available on", "This router"],
              ["Eviction", "Least recently used"],
              ["After restart", "Entries cleared"],
            ]}
          />
          <p className="detail-note">
            All caches on this router share {bytes(total)}. Setting a limit does
            not reserve memory.
          </p>
        </DetailSection>
        <p className="cache-note">
          Connecting a cache keeps your reuse policy unchanged. Choose when to
          reuse responses in workspace defaults or on each alias.
        </p>
      </div>
    </Form>
  );
}
