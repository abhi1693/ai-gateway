import { localPage } from "@/lib/navigation";

export type View = "list" | "add" | "detail" | "edit";

export function recordId() {
  const parts = localPage().split("/");
  return parts[1] === "providers" ? parts[3] : parts[2];
}
