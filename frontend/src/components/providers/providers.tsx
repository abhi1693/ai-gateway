"use client";

import { localPage } from "@/lib/navigation";
import { getConnections, href } from "./connections";
import type { View } from "@/components/resources/records";
import { Workspace } from "@/components/workspace/workspace";
import type { Context } from "@/components/workspace/context";
import { providerGroups } from "./directory";
import { ProviderContent } from "./provider-content";

export function Providers({ view }: Readonly<{ view: View }>) {
  const pages = {
    list: (data: Context["data"]) =>
      providerGroups(data).find(
        (g) => g.id === new URLSearchParams(location.search).get("provider"),
      )?.name ?? "Provider accounts",
    add: "Add account",
    edit: (data: Context["data"]) => {
      const c = getConnections(data).find(
        (c) => href(c) + "/edit" === localPage(),
      );
      return c ? "Edit " + c.name : "Edit account";
    },
    detail: (data: Context["data"]) =>
      getConnections(data).find((c) => href(c) === localPage())?.name ??
      "Account details",
  };
  return (
    <Workspace title="Provider accounts" page={pages[view]} customHeader>
      {(ctx) => <ProviderContent ctx={ctx} view={view} />}
    </Workspace>
  );
}
