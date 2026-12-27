"use client";

import { Disclosure } from "@/ui/molecules/disclosure";
import { visit } from "@/lib/navigation";
import { RotateCcw } from "lucide-react";
import { Link } from "@/ui/atoms";
import { useUpdateAlias, type Report } from "@/lib/api/generated";
import { Confirm } from "@/ui/organisms/confirm";
import { canManage, type Context } from "@/features/workspace/context";
import { time } from "./format";

export function History({
  ctx,
  name,
  versions,
}: Readonly<{
  ctx: Context;
  name: string;
  versions: Report["versions"];
}>) {
  const restore = useUpdateAlias({ request: ctx.options });
  return (
    <>
      <p>
        Restoring creates a new version of this alias. Policy IDs and restores
        use the current versions of nested aliases. Account permissions and
        token limits still apply.
      </p>
      {versions.map((v, i) => (
        <div key={v.revision} className="alias-version">
          <div className="row">
            <div>
              <strong>
                {i === 0 ? "Current · " : ""}Revision {v.revision}
              </strong>
              <small>
                {v.created ? time(v.created) + " · " : ""}
                {v.policy_id}
              </small>
            </div>
            <div className="actions">
              <Link
                download={name + "-" + v.revision + ".json"}
                href={
                  "data:application/json;charset=utf-8," +
                  encodeURIComponent(JSON.stringify(v.alias, null, 2))
                }
                variant="secondary"
              >
                Export policy
              </Link>
              {canManage(ctx.data.role) && i > 0 && (
                <Confirm
                  danger={false}
                  icon={<RotateCcw />}
                  title={"Restore revision " + v.revision + "?"}
                  label="Restore"
                  busy={ctx.busy}
                  action={() =>
                    ctx.run(async () => {
                      await restore.mutateAsync({
                        name,
                        data: { revision: ctx.data.revision, alias: v.alias },
                      });
                      visit("/aliases/" + name);
                    }, "Alias version restored.")
                  }
                >
                  New requests will use this policy. Review the destinations and
                  evaluation settings before restoring.
                </Confirm>
              )}
            </div>
          </div>
          <Disclosure summary="View configuration">
            <pre>{JSON.stringify(v.alias, null, 2)}</pre>
          </Disclosure>
        </div>
      ))}
    </>
  );
}
