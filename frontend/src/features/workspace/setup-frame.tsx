import type { ReactNode } from "react";
import { Link } from "@/ui/atoms";
import { Brand } from "@/ui/molecules/brand";
import { Progress, type SetupStep } from "./setup-progress";

export function SetupFrame({
  children,
  step,
}: Readonly<{ children: ReactNode; step?: SetupStep }>) {
  return (
    <div className="setup-flow">
      <div className="setup-bar">
        <Brand />
        {step === "provider" && <Link href="/overview">Skip for now</Link>}
      </div>
      <main className="setup">
        {step && <Progress step={step} />}
        {children}
      </main>
    </div>
  );
}
