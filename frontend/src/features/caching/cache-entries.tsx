import { ErrorToast } from "@/ui/organisms/notifications";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { RefreshCw, Rows3 } from "lucide-react";
import { date } from "@/features/monitoring/format";
import { traceLink } from "@/features/monitoring/links";
import { chatURL } from "@/features/playground/model";
import {
  type CachedEntry,
  type ConnectionInfo,
  getGetWorkspaceCachingQueryKey,
  useGetCachedAnswer,
  useListCacheEntries,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { ApiError } from "@/lib/api/request";
import { Button, Link } from "@/ui/atoms";
import { TableTools } from "@/ui/molecules/table-tools";
import { Dialog } from "@/ui/organisms/dialog";
import { Pager } from "@/ui/organisms/pager";
import { Table } from "@/ui/organisms/table";
import { DetailSection } from "@/ui/organisms/detail";
import { bytes } from "./policy";

function SavedTime({ unix }: Readonly<{ unix: number }>) {
  const when = new Date(unix * 1000);
  return (
    <time dateTime={when.toISOString()} title={date(unix)}>
      {when.toLocaleTimeString()}
      <small>
        {when.toLocaleDateString(undefined, { month: "short", day: "numeric" })}
      </small>
    </time>
  );
}

function AnswerDialog({
  cid,
  entry,
  close,
}: Readonly<{
  cid: string;
  entry: CachedEntry;
  close: () => void;
}>) {
  // The answer is fetched only while explicitly open. Never poll or retain it.
  const result = useGetCachedAnswer(cid, entry.trace_id, {
    query: {
      gcTime: 0,
      retry: false,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
    },
  });
  const renderAnswer = () => {
    if (result.isError)
      return result.error instanceof ApiError && result.error.status === 404 ? (
        <p role="alert">This cached response is no longer available.</p>
      ) : (
        <ErrorToast message="Could not open the cached answer. Close and try again." />
      );
    if (!result.data)
      return <output className="status-block">Loading answer…</output>;
    // The choices in a saved trace are immutable. Their text may repeat
    // and must not be retained in the React keys.
    const choices = result.data.answers.map((answer, index) => ({
      label: "Choice " + (index + 1),
      answer,
    }));
    return (
      <div className="cache-answer-body">
        {choices.map(({ label, answer }) => (
          <div key={entry.trace_id + ":" + label}>
            {choices.length > 1 && <strong>{label}</strong>}
            <pre dir="auto">{answer}</pre>
          </div>
        ))}
      </div>
    );
  };
  return (
    <Dialog title="Cached answer" className="cache-answer" onDismiss={close}>
      <div className="cache-answer-meta">
        <strong>{entry.requested}</strong>
        <span>Saved {date(entry.created)}</span>
        <Link href={traceLink(entry.trace_id)}>View trace</Link>
      </div>
      {renderAnswer()}
    </Dialog>
  );
}

export function CacheEntries({ row }: Readonly<{ row: ConnectionInfo }>) {
  const client = useQueryClient();
  const [selected, setSelected] = useState<CachedEntry>();
  const [filter, setFilter] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const [limit, setLimit] = useState(10);
  useEffect(() => {
    if (filter.trim() === search) return;
    const timer = setTimeout(() => {
      setPage(0);
      setSearch(filter.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [filter, search]);
  const query = useListCacheEntries(
    row.id,
    { offset: page * limit, limit, search },
    {
      query: { ...poll(15000), gcTime: 0, enabled: row.available },
    },
  );
  const total = query.data?.total;
  useEffect(() => {
    if (total !== undefined && page && page * limit >= total)
      setPage(Math.max(0, Math.ceil(total / limit) - 1));
  }, [page, limit, total]);
  function refresh() {
    void query.refetch();
    void client.invalidateQueries({
      queryKey: getGetWorkspaceCachingQueryKey(),
    });
  }
  const unavailable = !row.available || query.isError;
  let empty;
  if (unavailable) empty = "Could not load cached responses.";
  else if (query.isPending) empty = "Loading cached responses…";
  else if (search) empty = "No matching cached responses.";
  else empty = "No cached responses.";
  return (
    <DetailSection
      title="Cached responses"
      icon={Rows3}
      action={
        <Button
          variant="quiet"
          onClick={refresh}
          disabled={query.isFetching || !row.available}
        >
          <RefreshCw /> Refresh
        </Button>
      }
    >
      <div className="cache-entries">
        <Table
          label="Cached responses"
          rows={!unavailable && query.data ? query.data.items : []}
          rowId={(item) => item.trace_id}
          empty={empty}
          tools={
            <TableTools
              search={{
                label: "Search cached responses",
                value: filter,
                maxLength: 128,
                onChange: (event) => setFilter(event.target.value),
              }}
            >
              <span>Most recently used first</span>
            </TableTools>
          }
          columns={[
            {
              label: "Target",
              render: (item) => (
                <>
                  <strong>{item.requested}</strong>
                  {item.requested !== item.connection + "/" + item.model && (
                    <small>
                      {item.connection}/{item.model}
                    </small>
                  )}
                </>
              ),
            },
            {
              label: "Source",
              render: (item) => (
                <>
                  {item.chat_id && item.turn ? (
                    <Link href={chatURL(item.chat_id, item.turn)}>
                      Playground · Turn {item.turn}
                    </Link>
                  ) : (
                    "API"
                  )}
                  <small>{item.streaming ? "Stream" : "JSON"}</small>
                </>
              ),
            },
            {
              label: "Trace",
              render: (item) => (
                <Link href={traceLink(item.trace_id)} title={item.trace_id}>
                  <code>{item.trace_id.slice(0, 8)}</code>
                </Link>
              ),
            },
            {
              label: "Saved",
              render: (item) => <SavedTime unix={item.created} />,
            },
            {
              label: "Expires",
              render: (item) => <SavedTime unix={item.expires} />,
            },
            { label: "Hits", render: (item) => item.hits.toLocaleString() },
            { label: "Size", render: (item) => bytes(item.size_bytes) },
            {
              label: "Answer",
              rowAction: true,
              render: (item) => (
                <Button
                  variant="quiet"
                  aria-haspopup="dialog"
                  onClick={() => setSelected(item)}
                >
                  View answer
                </Button>
              ),
            },
          ]}
          pager={
            !unavailable && total !== undefined && total > 10 ? (
              <Pager
                total={total}
                pageIndex={page}
                setPage={setPage}
                pageSize={limit}
                setPageSize={(size) => {
                  setLimit(size);
                  setPage(0);
                }}
              />
            ) : null
          }
        />
      </div>
      {selected && (
        <AnswerDialog
          cid={row.id}
          entry={selected}
          close={() => setSelected(undefined)}
        />
      )}
    </DetailSection>
  );
}
