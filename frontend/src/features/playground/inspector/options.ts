import type { Line, Options } from "@/features/playground/model";
import type { Targets } from "@/features/playground/targets";
import type { UpdateOptions } from "@/features/playground/files/inputs";

export const tabs = ["Settings", "Messages", "Request", "Response"] as const;

export type Tab = (typeof tabs)[number];

export type SettingsProps = {
  opts: Options;
  update: UpdateOptions;
  targets: Targets;
  busy: boolean;
};

export type MessagesProps = {
  lines: Line[];
  change: (next: Line[]) => void;
  focus?: string;
  busy: boolean;
};
