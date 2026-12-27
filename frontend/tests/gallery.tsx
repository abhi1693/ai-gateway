import { Notifications } from "@/ui/organisms/notifications";
import "@/ui/notifications.css";
import { createRoot } from "react-dom/client";
import { useState } from "react";
import { Box, Database, Plus, Plug, Layers, KeyRound } from "lucide-react";
import { BrandMark } from "@/ui/molecules/brand";
import { Badge, Button, Icon, Input, Label, Progress } from "@/ui/atoms";
import { Combobox, Select } from "@/ui/molecules";
import { Checkbox, CopyField, Field } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import { Confirm } from "@/ui/organisms/confirm";
import { WorkspaceLayout } from "@/ui/templates/workspace-layout";
import { PageHeader } from "@/ui/organisms/page-header";
import "@/ui/tokens.css";
import "@/app/globals.css";
import "@/ui/controls.css";
import "@/app/features.css";
import "@/ui/workspace.css";
import "@/ui/table.css";
const links = [
  ["Controls", "#controls", Database, "Components"],
  ["Provider accounts", "#connections", Plug, "Components"],
  ["Limits", "#limits", Layers, "Components"],
  ["Fields", "#fields", Box, "Components"],
  ["Copy", "#copy", KeyRound, "Components"],
] as const;
const rows = ["personal", "research", "local-inference-engineering-laboratory"];
function Gallery() {
  const [name, setName] = useState(rows[0]);
  const [notice, setNotice] = useState("");
  const [fail, setFail] = useState(true);
  return (
    <WorkspaceLayout
      links={links}
      current="Controls"
      scope={{
        mark: <BrandMark />,
        account: "Acme",
        accounts: [
          { id: "a", label: "Acme", href: "#a", current: true, own: true },
          { id: "b", label: "Client", href: "#b", current: false, own: false },
        ],
        workspace: "Studio",
        choices: [
          {
            id: "s",
            label: "Studio",
            href: "#s",
            current: true,
            isDefault: true,
          },
        ],
        canCreate: true,
      }}
    >
      <div id="controls">
        <PageHeader title="Shared controls" />
        <p>Local preview with sample data. Changes last until you reload.</p>
        <section className="panel">
          <h2>Actions</h2>
          <div className="toolbar">
            <Button
              variant="primary"
              onClick={() => setNotice("Provider account added.")}
            >
              <Icon icon={Plus} />
              Add account
            </Button>
            <Button onClick={() => setNotice("")}>Cancel</Button>
            <Button disabled>Save changes</Button>
            <Confirm
              label="Disconnect"
              title="Disconnect personal?"
              busy={false}
              action={async () => {
                await new Promise((resolve) => setTimeout(resolve, 800));
                if (fail) return "This provider account is in use.";
                setNotice("Disconnected.");
              }}
            >
              Applications using this provider account will lose access.
            </Confirm>
            <Checkbox
              checked={fail}
              onChange={(e) => setFail(e.target.checked)}
            >
              Simulate failure
            </Checkbox>
          </div>
          <output className="status-block">{notice}</output>
        </section>
        <section className="panel" id="fields">
          <h2>Fields</h2>
          <div className="toolbar">
            <Field label="Account name" hint="Use a unique name.">
              {(props) => <Input {...props} defaultValue="personal" />}
            </Field>
            <Label>
              Provider
              <Select>
                <option>OpenAI</option>
                <option>Groq</option>
              </Select>
            </Label>
            <Combobox
              value={name}
              onChange={setName}
              choices={rows.map((label) => ({ label, value: label }))}
              label="Search provider accounts"
            />
          </div>
          <Field
            label="Endpoint URL"
            error="Enter a complete URL including the protocol."
          >
            {(props) => <Input {...props} defaultValue="inference" />}
          </Field>
        </section>
        <section className="panel" id="limits">
          <h2>Limits</h2>
          <div className="usage-grid">
            {[66, 8].map((n) => (
              <div key={n} className="usage-card">
                {n}% remaining
                <Progress value={n} label="Remaining quota" />
              </div>
            ))}
          </div>
        </section>
        <section id="connections" className="panel">
          <h2>Provider accounts</h2>
          <Table
            label="provider accounts"
            rows={rows.map((account) => ({ account }))}
            columns={[
              { label: "Provider account", value: ({ account }) => account },
              {
                label: "Status",
                render: ({ account }) => (
                  <Badge muted={account !== name}>
                    {account === name ? "Selected" : "Available"}
                  </Badge>
                ),
              },
              {
                label: "Actions",
                rowAction: true,
                render: ({ account }) => (
                  <Button
                    onClick={() => setName(account)}
                    disabled={account === name}
                  >
                    Select
                  </Button>
                ),
              },
            ]}
            empty="No provider accounts."
          />
        </section>
        <section className="panel" id="copy">
          <h2>Copy</h2>
          <CopyField label="Model ID" value={"" + name + "/example-model"} />
        </section>
      </div>
    </WorkspaceLayout>
  );
}
createRoot(document.getElementById("root")!).render(
  <>
    <Notifications />
    <Gallery />
  </>,
);
