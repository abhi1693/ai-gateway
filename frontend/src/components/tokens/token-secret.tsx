"use client";

import { Button } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { Panel } from "@/components/workspace/panel";

export function TokenSecret({
  value,
  done,
}: Readonly<{
  value: string;
  done: () => void;
}>) {
  return (
    <Panel title="Save your token">
      <p>
        This secret is shown once. Store it in your application’s secret
        manager.
      </p>
      <CopyField label="API token" value={value} autoFocus>
        <Button variant="primary" onClick={done}>
          Done
        </Button>
      </CopyField>
    </Panel>
  );
}
