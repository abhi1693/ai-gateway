import { createRoot } from "react-dom/client";
import { CopyButton, CopyField } from "@/ui/molecules/fields";
import { Notifications } from "@/ui/organisms/notifications";
import { WorkspaceSwitcher } from "@/ui/organisms/workspace-switcher";

const choices = ["Research", "Analysis"].map((label, index) => ({
  id: label,
  label,
  href: "/w/" + label + "/overview",
  current: index === 0,
  isDefault: index === 0,
}));

createRoot(document.getElementById("root")!).render(
  <>
    <Notifications />
    <WorkspaceSwitcher workspace="Research" choices={choices} />
    <CopyField label="Model ID" value="test/model" inline />
    <CopyField label="Token" value="synthetic" />
    <CopyField label="Payload" value={"first\nsecond"} multiline />
    <CopyButton value="A reply" />
    <CopyButton label="Copy JSON" value={() => '{"value":"fixture"}'} />
  </>,
);
