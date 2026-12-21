"use client";

import { useState } from "react";
import { Globe, ArrowUpRight } from "lucide-react";
import { Button, Icon, Link } from "@/ui/atoms";
import { Dialog } from "@/ui/organisms/dialog";
import { ms } from "@/components/monitoring/format";
import { record } from "@/components/playground/model";

export function SearchActivity({
  response,
}: {
  response?: Record<string, unknown> | null;
}) {
  const [open, setOpen] = useState(false);
  if (response?.web_search_provider !== "searxng") return null;
  const details = record(response.web_search_details);
  const sources = Array.isArray(details.sources)
    ? details.sources.flatMap((item: unknown) => {
        const { url, title } = record(item);
        if (typeof url !== "string" || !URL.canParse(url)) return [];
        const source = new URL(url);
        if (
          !["http:", "https:"].includes(source.protocol) ||
          source.username ||
          source.password
        )
          return [];
        return [
          {
            url,
            host: source.hostname,
            title:
              typeof title === "string" && title.trim()
                ? title
                : source.hostname,
          },
        ];
      })
    : [];
  const label = "SearXNG · 1 search";
  if (!sources.length) return <small>{label}</small>;
  return (
    <>
      <Button
        variant="quiet"
        className="search-activity"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        <Icon icon={Globe} />
        {label}
      </Button>
      {open && (
        <Dialog
          title="SearXNG search"
          className="search-details"
          onDismiss={() => setOpen(false)}
        >
          {typeof details.query === "string" && (
            <div>
              <small>Search query</small>
              <p>{details.query}</p>
            </div>
          )}
          <div className="search-summary">
            <strong>Sources ({sources.length})</strong>
            {typeof details.duration_ms === "number" && (
              <small>Retrieved in {ms(details.duration_ms)}</small>
            )}
          </div>
          <ol>
            {sources.map(({ url, host, title }) => (
              <li key={url}>
                <Link href={url} target="_blank" rel="noopener noreferrer">
                  {title} <Icon icon={ArrowUpRight} />
                </Link>
                <small>{host}</small>
              </li>
            ))}
          </ol>
        </Dialog>
      )}
    </>
  );
}
