import { Check } from "lucide-react";
import { Icon } from "@/ui/atoms";
import type { WorkspaceInfo } from "@/lib/api/generated";
export function hasProvider(data: WorkspaceInfo) {
  return (
    Object.keys(data.providers).length > 0 ||
    data.subscriptions.length > 0 ||
    data.managed_accounts.length > 0
  );
}

export type SetupStep = "organization" | "provider";
export function Progress({ step }: Readonly<{ step: SetupStep }>) {
  const steps = [
    {
      title: "Create your organization",
      short: "Organization",
      done: step === "provider",
      current: step === "organization",
    },
    {
      title: "Connect a provider account",
      short: "Provider",
      done: false,
      current: step === "provider",
    },
  ];
  return (
    <ol aria-label="Workspace setup">
      {steps.map(({ title, short, done, current }, index) => (
        <li
          key={title}
          className={done ? "done" : undefined}
          aria-current={current ? "step" : undefined}
        >
          <span className="setup-mark" aria-hidden>
            {done ? <Icon icon={Check} /> : index + 1}
          </span>
          <span className="setup-short" aria-hidden>
            {short}
          </span>
          <span className="setup-label">
            {title}
            {done && <small>Done</small>}
          </span>
        </li>
      ))}
    </ol>
  );
}
