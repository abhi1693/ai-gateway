import type { WorkspaceSummary, Spend } from "@/lib/api/generated";

export type Editor =
  | { action: "create"; item?: undefined }
  | { action: "edit" | "delete"; item: WorkspaceSummary };

export type DirectoryRow = WorkspaceSummary & {
  usage?: Spend;
  remaining?: string;
};
