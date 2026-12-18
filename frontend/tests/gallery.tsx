import { createRoot } from "react-dom/client";
import { useState } from "react";
import { Box, Database, Plus, Plug, Layers, KeyRound } from "lucide-react";
import { Brand } from "@/components/brand";
import {
  Badge,
  Button,
  Icon,
  Input,
  Label,
  Progress,
  Select,
} from "@/ui/atoms";
import { Combobox, CopyField, Field } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import { Confirm } from "@/ui/organisms/confirm";
import { WorkspaceLayout, PageHeader } from "@/ui/templates/workspace-layout";
import "@/ui/tokens.css";
import "@/app/globals.css";
import "@/ui/controls.css";
import "@/app/features.css";
import "@/ui/workspace.css";
const links = [
  ["Controls", "#controls", Database],
  ["Connections", "#connections", Plug],
  ["Limits", "#limits", Layers],
  ["Fields", "#fields", Box],
  ["Copy", "#copy", KeyRound],
] as const;
const rows = ["personal", "research", "local-inference-engineering-laboratory"];
function Gallery() {
  const [name, setName] = useState(rows[0]);
  const [notice, setNotice] = useState("");
  const [fail, setFail] = useState(true);
  return (
    <WorkspaceLayout
      brand={<Brand />}
      links={links}
      current="Controls"
      busy={false}
      logout={() => {}}
    >
      <div id="controls">
        <PageHeader title="Shared controls" />
        <p>Local preview with sample data. Changes last until you reload.</p>
        <section className="panel">
          <h2>Actions</h2>
          <div className="toolbar">
            <Button
              variant="primary"
              onClick={() => setNotice("Connection added.")}
            >
              <Icon icon={Plus} />
              Add connection
            </Button>
            <Button onClick={() => setNotice("")}>Cancel</Button>
            <Button disabled>Save changes</Button>
            <Confirm
              label="Disconnect"
              title="Disconnect personal?"
              busy={false}
              action={async () => {
                await new Promise((resolve) => setTimeout(resolve, 800));
                if (fail) return "This connection is in use.";
                setNotice("Disconnected.");
              }}
            >
              Applications using this connection will lose access.
            </Confirm>
            <Label className="check">
              <Input
                type="checkbox"
                checked={fail}
                onChange={(e) => setFail(e.target.checked)}
              />
              Simulate failure
            </Label>
          </div>
          <div role="status">{notice}</div>
        </section>
        <section className="panel" id="fields">
          <h2>Fields</h2>
          <div className="toolbar">
            <Field label="Connection name" hint="Use a unique name.">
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
              label="Search connections"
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
          <h2>Connections</h2>
          <Table
            label="connections"
            rows={rows}
            columns={[
              { label: "Connection", value: (v) => v },
              {
                label: "Status",
                render: (v) => (
                  <Badge muted={v !== name}>
                    {v === name ? "Selected" : "Available"}
                  </Badge>
                ),
              },
              {
                label: "Actions",
                render: (v) => (
                  <Button onClick={() => setName(v)} disabled={v === name}>
                    Select
                  </Button>
                ),
              },
            ]}
            empty="No connections."
          />
        </section>
        <section className="panel" id="copy">
          <h2>Copy</h2>
          <CopyField
            label="Route"
            value={"provider/" + name + "/example-model"}
          />
        </section>
      </div>
    </WorkspaceLayout>
  );
}
createRoot(document.getElementById("root")!).render(<Gallery />);
