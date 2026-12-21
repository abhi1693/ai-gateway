import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import type { Context } from "@/components/workspace/context";
import {
  disconnectCache,
  getGetWorkspaceCachingQueryKey,
  type ConnectionInfo,
  type WorkspaceCaching,
} from "@/lib/api/generated";
import { replacePage } from "@/lib/navigation";
import { Button, Link, Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { Dialog } from "@/ui/organisms/dialog";
import { aliasHref } from "./policy";

export function DeleteCache({
  ctx,
  row,
  config,
  detail = false,
}: {
  ctx: Context;
  row: ConnectionInfo;
  config: WorkspaceCaching;
  detail?: boolean;
}) {
  const client = useQueryClient();
  // Do not let background refreshes change the confirmed scope or edit revision.
  const [draft, open] = useState<{
    config: WorkspaceCaching;
    row: ConnectionInfo;
  }>();
  const [selection, choose] = useState("");
  const [error, setError] = useState("");
  const subject = draft?.row ?? row;
  const snapshot = draft?.config ?? config;
  const primary = snapshot.connection_id === subject.id;
  const choices = snapshot.connections.filter(
    (c) => c.id !== subject.id && c.available,
  );
  const next = choices.find((c) => c.id === selection);
  const close = () => open(undefined);
  async function remove() {
    if (ctx.busy || !draft || subject.aliases.length || (primary && !next))
      return;
    setError("");
    const failure = await ctx.run(async () => {
      await disconnectCache(
        subject.id,
        {
          revision: snapshot.revision,
          ...(primary && { replacement_id: selection }),
        },
        ctx.options,
      );
      if (detail) replacePage("/caching");
      else
        await client.invalidateQueries({
          queryKey: getGetWorkspaceCachingQueryKey(),
        });
    }, "Cache deleted.");
    if (failure) setError(failure);
    else close();
  }
  return (
    <>
      <Button
        variant="danger"
        aria-haspopup="dialog"
        aria-label={"Delete cache " + row.name}
        disabled={ctx.busy}
        onClick={() => {
          choose(
            choices.find((c) => c.id === "local")?.id ?? choices[0]?.id ?? "",
          );
          setError("");
          open({ config, row });
        }}
      >
        <Trash2 />
        Delete cache
      </Button>
      {draft && (
        <Dialog
          title={"Delete " + subject.name + "?"}
          onDismiss={close}
          busy={ctx.busy}
        >
          {subject.aliases.length ? (
            <>
              <p>
                Reassign these aliases before deleting this cache. Choose
                Inherit or another cache in each alias.
              </p>
              <div className="cache-links">
                {subject.aliases.map((name) => (
                  <Link key={name} href={aliasHref(name)}>
                    {name}
                  </Link>
                ))}
              </div>
            </>
          ) : primary && !next ? (
            <>
              <p>
                This is the only available workspace cache. Connect a
                replacement before deleting it.
              </p>
              <Link href="/caching/add">Add cache</Link>
            </>
          ) : (
            <>
              {primary && next && (
                <>
                  <p>
                    This is the workspace default. Aliases that inherit it will
                    switch to <strong>{next.name}</strong>. Their settings will
                    stay the same.
                  </p>
                  {choices.length > 1 && (
                    <Field label="New default cache">
                      {(p) => (
                        <Select
                          {...p}
                          value={selection}
                          onChange={(e) => choose(e.target.value)}
                        >
                          {choices.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name}
                            </option>
                          ))}
                        </Select>
                      )}
                    </Field>
                  )}
                </>
              )}
              <p>
                Delete {subject.name} and all its stored responses from this
                workspace. Chat history stays intact. This cannot be undone.
              </p>
            </>
          )}
          {error && <p role="alert">{error}</p>}
          <div className="actions">
            <Button disabled={ctx.busy} onClick={close}>
              Cancel
            </Button>
            {!subject.aliases.length && (!primary || next) && (
              <Button
                variant="destructive"
                disabled={ctx.busy}
                onClick={() => void remove()}
              >
                {primary
                  ? next?.id === "local"
                    ? "Switch to Local and delete"
                    : "Switch and delete"
                  : "Delete cache"}
              </Button>
            )}
          </div>
        </Dialog>
      )}
    </>
  );
}
