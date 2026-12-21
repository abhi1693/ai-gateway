"use client";

import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import remarkGfm from "remark-gfm";
import { Link } from "@/ui/atoms";
import { TableFrame } from "@/ui/molecules/table-frame";
import { CopyButton } from "@/ui/molecules/fields";

export function Markdown() {
  return (
    <MarkdownTextPrimitive
      className="pg-markdown"
      smooth={false}
      defer
      skipHtml
      remarkPlugins={[remarkGfm]}
      components={{
        // Model output is untrusted. Never issue automatic network requests.
        img: ({ alt }) => <span>{alt || "External image"}</span>,
        a: ({ children, href }) =>
          href && /^https?:\/\/[^\s]/i.test(href) ? (
            <Link
              href={href}
              target="_blank"
              rel="noopener noreferrer nofollow"
            >
              {children}
            </Link>
          ) : (
            <span>{children}</span>
          ),
        table: ({ children }) => (
          <TableFrame label="Message table">{children}</TableFrame>
        ),
        CodeHeader: ({ language, code }) => (
          <div className="pg-code-title">
            <span>{language || "Code"}</span>
            <CopyButton label="Copy code" value={code} />
          </div>
        ),
      }}
    />
  );
}
