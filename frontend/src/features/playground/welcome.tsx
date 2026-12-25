import { CodeXml, FileText, MessageSquarePlus } from "lucide-react";
import { BrandMark } from "@/ui/molecules/brand";
import { Button, Icon } from "@/ui/atoms";
import type { Tab } from "./inspector/options";

export function Welcome({
  prompt,
  open,
}: Readonly<{
  prompt: (s: string) => void;
  open: (tab: Tab) => void;
}>) {
  return (
    <div className="pg-welcome">
      <BrandMark className="pg-brand" />
      <h2>What would you like to try?</h2>
      <div className="pg-starters">
        <Button
          variant="quiet"
          onClick={() =>
            prompt("Summarize the following in three bullet points:\n\n")
          }
        >
          <Icon icon={FileText} />
          Summarize text
        </Button>
        <Button
          variant="quiet"
          onClick={() =>
            prompt("Explain this code and suggest improvements:\n\n")
          }
        >
          <Icon icon={CodeXml} />
          Review code
        </Button>
        <Button variant="quiet" onClick={() => open("Messages")}>
          <Icon icon={MessageSquarePlus} />
          Add context
        </Button>
      </div>
    </div>
  );
}
