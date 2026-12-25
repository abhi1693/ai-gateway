import { ChevronLeft, ChevronRight } from "lucide-react";
import { IconLink } from "@/ui/molecules";
import type { ChatDetail } from "@/lib/api/generated";
import { chatURL } from "./model";

export function Turns({ value }: Readonly<{ value: ChatDetail }>) {
  const { chat, number } = value;
  if (chat.turns === 1) return null;
  return (
    <nav aria-label="Saved turns" className="pg-turns">
      {number > 1 && (
        <IconLink
          variant="quiet"
          icon={ChevronLeft}
          label="Previous turn"
          href={chatURL(chat.id, number - 1)}
        />
      )}
      <span>
        Turn {number} of {chat.turns}
      </span>
      {number < chat.turns && (
        <IconLink
          variant="quiet"
          icon={ChevronRight}
          label="Next turn"
          href={chatURL(chat.id, number + 1)}
        />
      )}
    </nav>
  );
}
