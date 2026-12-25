"use client";

import { SearchActivity } from "@/features/monitoring/search-activity";
import { useMemo, useState } from "react";
import { MessagesSquare } from "lucide-react";
import {
  getGetWorkspaceJobResultQueryKey,
  useGetWorkspaceJobResult,
  type WorkspaceJob,
} from "@/lib/api/generated";
import { Button, Icon, Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { CopyField } from "@/ui/molecules/fields";
import type { Context } from "@/features/workspace/context";
import { JobError } from "./job-error";
import { toLines, responseLine } from "@/features/playground/model";
import { JobConversation } from "@/features/playground/thread/job-conversation";
import { lastPrompt, suggestedOutput } from "@/features/media/formats";

export function JobOutput({
  job,
  ctx,
}: Readonly<{ job: WorkspaceJob; ctx: Context }>) {
  const id = job.id,
    owner = ctx.data.owner;
  const [raw, setRaw] = useState(false);
  const result = useGetWorkspaceJobResult(id, {
    query: {
      queryKey: [...getGetWorkspaceJobResultQueryKey(id), owner],
      gcTime: 0,
      retry: false,
      refetchOnReconnect: false,
      refetchOnWindowFocus: false,
    },
  });
  const conversation = useMemo(() => {
    if (!result.data) return [];
    const messages = toLines(result.data.input_messages, true);
    const answer = responseLine(result.data, id);
    return answer ? [...messages, answer] : messages;
  }, [result.data, id]);
  if (result.isError)
    return (
      <>
        <JobError error={result.error} />
        <Button onClick={() => void result.refetch()}>Try again</Button>
      </>
    );
  if (!result.data)
    return <output className="status-block">Loading result…</output>;
  const data = result.data;
  const answer = conversation.at(-1);
  const text = answer?.role === "assistant" ? answer.text : "";
  const items = answer?.files ?? [];
  const hasAnswer = !!text || items.length > 0;
  const json = raw || !hasAnswer;
  const original = lastPrompt(data.input_messages);
  const automatic = data.requested_output === "auto";
  const missing = automatic && !items.length && suggestedOutput(original);
  const previousExport = ["mp4", "mp3", "wav"].includes(
    String(data.requested_output),
  );
  const opened = (data.web_operations as { openPage?: number } | undefined)
    ?.openPage;
  return (
    <div className="job-result">
      <div className="job-actions">
        {hasAnswer && (
          <Select
            aria-label="Result format"
            value={raw ? "json" : "answer"}
            onChange={(e) => setRaw(e.target.value === "json")}
          >
            <option value="answer">Answer</option>
            <option value="json">Full JSON</option>
          </Select>
        )}
        {!!text && !items.length && (
          <small>Text only{automatic ? " · Automatic" : ""}</small>
        )}
        {previousExport && <small>Previous export</small>}
        <SearchActivity response={data} />
        {!data.web_search_provider &&
          typeof data.web_search_calls === "number" && (
            <small>Web searches · {data.web_search_calls}</small>
          )}
        {typeof opened === "number" && <small>Pages opened · {opened}</small>}
        {original && (
          <Link variant="secondary" href={"/playground?from=" + id}>
            Reuse prompt
          </Link>
        )}
        {!previousExport && text && original && (
          <Link variant="primary" href={"/playground?job=" + id}>
            <Icon icon={MessagesSquare} /> Continue in Playground
          </Link>
        )}
      </div>
      {!json && (
        <>
          {missing && (
            <p className="job-suggestion">
              {missing === "video"
                ? "This job returned text. Reuse the prompt and choose a video model to generate an MP4."
                : "Automatic accepted a text answer. Reuse the prompt and select an output format to require a downloadable file."}
            </p>
          )}
          <JobConversation lines={conversation} jobId={id} />
        </>
      )}
      {json ? (
        <CopyField
          label="Full response"
          multiline
          value={JSON.stringify(data, null, 2)}
        />
      ) : null}
    </div>
  );
}
