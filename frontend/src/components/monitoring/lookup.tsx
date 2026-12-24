import { fieldText } from "@/lib/field-value";
import { visit, scopedHref } from "@/lib/navigation";
import { Form, Button, Icon, Input, Label } from "@/ui/atoms";
import { Search } from "lucide-react";
import type { ListAccountLogsParams } from "@/lib/api/generated";
import { list, requestLink, traceLink, tracePattern } from "./links";

export function Lookup({
  params,
}: Readonly<{ params: ListAccountLogsParams }>) {
  return (
    <search className="monitor-lookup" aria-label="Find request">
      <Form
        action={scopedHref(list)}
        method="get"
        onSubmit={(values) => {
          const id = fieldText(values.get("id")).trim().toLowerCase();
          // An exact ID should find its record even outside the current period.
          visit(
            tracePattern.test(id)
              ? traceLink(id, params)
              : requestLink({
                  request_id: id,
                  workspace_id: params.workspace_id,
                  period: "30d",
                  mode: params.mode,
                }),
          );
        }}
      >
        <Label>
          Trace or request ID
          <Input
            required
            autoComplete="off"
            type="search"
            name="id"
            placeholder="Paste an ID"
            title="Use a 32-character trace ID or a 16-character request ID"
            pattern="([a-fA-F0-9]{16}){1,2}"
            maxLength={32}
          />
        </Label>
        <Button type="submit">
          <Icon icon={Search} />
          Find
        </Button>
      </Form>
    </search>
  );
}
