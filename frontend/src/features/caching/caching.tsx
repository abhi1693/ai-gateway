"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

import { Database, Plus } from "lucide-react";
import { Missing } from "@/features/resources/missing";
import { recordId, type View } from "@/features/resources/records";
import { Workspace } from "@/features/workspace/workspace";
import { canManage, type Context } from "@/features/workspace/context";
import { useGetWorkspaceCaching } from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Link } from "@/ui/atoms";
import { DetailHeader } from "@/ui/organisms/detail";
import { PageHeader } from "@/ui/organisms/page-header";
import { DefaultsForm } from "./defaults-form";
import { ConnectionForm } from "./connection-form";
import { ConnectionDetail } from "./connection-detail";
import { Overview } from "./overview";
import { LoadState } from "./load-state";
import { cacheHref } from "./policy";

type Page = View | "defaults";
export function Caching({ view }: Readonly<{ view: Page }>) {
  return (
    <Workspace
      title="Caching"
      customHeader
      pollWorkspace={view === "list" || view === "detail"}
    >
      {(ctx) => <Content ctx={ctx} view={view} />}
    </Workspace>
  );
}

function Content({ ctx, view }: Readonly<{ ctx: Context; view: Page }>) {
  const live = view === "list" || view === "detail";
  const query = useGetWorkspaceCaching({
    query: live ? poll(15000) : { refetchOnReconnect: false },
  });
  const editable = canManage(ctx.data.role);
  if (!editable && !live) return <Link href="/caching">View caching</Link>;
  const config = query.data;
  if (!config) return <LoadState query={query} />;
  const row = config.connections.find((c) => c.id === recordId());
  if ((view === "detail" || view === "edit") && !row)
    return <Missing href="/caching" />;
  const back = { href: "/caching", label: "Caching" };
  const renderView = () => {
    if (view === "list")
      return (
        <>
          <PageHeader
            title="Caching"
            action={
              editable && (
                <Link href="/caching/add" variant="primary">
                  <Plus />
                  Add cache
                </Link>
              )
            }
          />
          <Overview ctx={ctx} config={config} />
        </>
      );
    if (view === "defaults")
      return (
        <>
          <DetailHeader back={back} title="Workspace defaults" />
          <DefaultsForm ctx={ctx} config={config} />
        </>
      );
    return row && (view === "detail" || row.id === "local") ? (
      <ConnectionDetail ctx={ctx} config={config} row={row} />
    ) : (
      <>
        <DetailHeader
          back={row ? { href: cacheHref(row.id), label: row.name } : back}
          icon={<Database />}
          title={row ? "Edit cache" : "Add cache"}
        />
        <ConnectionForm ctx={ctx} config={config} row={row} />
      </>
    );
  };
  return (
    <>
      {query.isError && (
        <ErrorToast message="Could not refresh cache settings. Showing the last available data." />
      )}
      {renderView()}
    </>
  );
}
