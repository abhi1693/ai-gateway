import { useState } from "react";
import { createRoot } from "react-dom/client";
import { Combobox } from "@/ui/molecules/combobox";
import { Confirm } from "@/ui/organisms/confirm";
import { DetailHeader } from "@/ui/organisms/detail-header";
import { Pager } from "@/ui/organisms/pager";
import { UsageChart } from "@/ui/organisms/usage-chart";
import { Notifications } from "@/ui/organisms/notifications";

const choices = [
  { value: "", label: "Pick a city", disabled: true },
  { value: "ny", label: "New York", group: "America", icon: <span>NY</span> },
  { value: "mtl", label: "Montréal", group: "America", disabled: true },
  { value: "paris", label: "Paris", group: "Europe" },
];

function Controls() {
  const [city, setCity] = useState("");
  const [locked, setLocked] = useState(false);
  const [page, setPage] = useState(0);
  const [limit, setLimit] = useState(10);
  const [attempts, setAttempts] = useState(0);
  const [back, setBack] = useState(false);
  return (
    <>
      <Notifications />
      <DetailHeader
        title={back ? "History" : "Activity"}
        back={{ label: "Return to history", onClick: () => setBack(true) }}
      />
      <Combobox
        label="City"
        value={city}
        choices={choices}
        onChange={setCity}
        required
        disabled={locked}
      />
      <button onClick={() => setLocked(!locked)}>Toggle lock</button>
      <section aria-label="Counted">
        <Pager
          pageIndex={page}
          setPage={setPage}
          total={0}
          pageSize={limit}
          setPageSize={setLimit}
        />
      </section>
      <section aria-label="Cursor">
        <Pager pageIndex={page} setPage={setPage} hasNext={page < 1} />
      </section>
      <Confirm
        title="Retry request?"
        label="Retry"
        busy={false}
        danger={false}
        action={async () => {
          setAttempts(attempts + 1);
          if (attempts === 0) throw new Error("hidden diagnosis");
          if (attempts === 1) return "Not yet available.";
        }}
      >
        A retry may contact the provider.
      </Confirm>
      <div style={{ width: "min(100%, 600px)" }}>
        <UsageChart
          name="Usage"
          starts={[0, 60, 120]}
          labels={["A", "B", "C"]}
          fullLabels={["First", "Second", "Third"]}
          series={[
            { label: "Tokens", values: [0, null, 8] },
            { label: "Requests", values: [2, 1, 2], color: 2 },
          ]}
          format={String}
        />
      </div>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<Controls />);
