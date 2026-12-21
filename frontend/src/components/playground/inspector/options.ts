import type { Line, Options } from "@/components/playground/model";
import type { Targets } from "@/components/playground/targets";
import type { UpdateOptions } from "@/components/playground/files/inputs";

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
