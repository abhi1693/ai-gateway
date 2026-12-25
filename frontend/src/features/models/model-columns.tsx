import type { Model } from "@/features/models/workspace-models";
import { Badge } from "@/ui/atoms";
import type { Column } from "@/ui/organisms/table";
import { display } from "./specifications";

export const modelLimit = (model: Model) =>
  model.info?.values.context ?? model.info?.values.input;

export const contextColumn: Column<Model> = {
  label: "Context / input",
  value: (m) => Number(modelLimit(m) ?? -1),
  render: (m) => display(modelLimit(m)),
};

const access = (model: Model) => (model.enabled ? "Enabled" : "Disabled");

export const accessColumn: Column<Model> = {
  label: "Access",
  value: access,
  render: (m) => <Badge muted={!m.enabled}>{access(m)}</Badge>,
};
