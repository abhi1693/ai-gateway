import type { ReactNode } from "react";
import { Plug } from "lucide-react";
import { DetailSection } from "@/ui/organisms/detail";
import { inSetup } from "../workspace/setup-path";

export function ConnectionFields({
  name,
  credentials,
  endpoint,
  local,
  options,
  check,
  permissions,
  circuit,
  help,
}: Readonly<{
  name: ReactNode;
  credentials: ReactNode;
  endpoint?: ReactNode;
  local?: boolean;
  options: ReactNode;
  check?: ReactNode;
  permissions?: ReactNode;
  circuit: ReactNode;
  help?: ReactNode;
}>) {
  if (inSetup())
    return (
      <>
        {help}
        {local && endpoint}
        {credentials}
        {check}
      </>
    );
  return (
    <>
      <div className={permissions ? "detail-layout" : "detail-stack"}>
        <DetailSection title="Connection" icon={Plug}>
          {help}
          <div className="provider-fields">
            {name}
            {endpoint}
            {credentials}
            {options}
          </div>
          {check}
        </DetailSection>
        {permissions}
      </div>
      {circuit}
    </>
  );
}
