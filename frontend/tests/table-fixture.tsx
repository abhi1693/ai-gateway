import { useState } from "react";
import { createRoot } from "react-dom/client";
import { Table, type Column } from "@/ui/organisms/table";

type Model = { name: string; requests: number };
const columns: Column<Model>[] = [
  { label: "Model", value: (row) => row.name },
  { label: "Requests", value: (row) => row.requests },
  { label: "Actions", render: (row) => <button>Open {row.name}</button> },
];
const few = [
  { name: "model-10", requests: 9 },
  { name: "Model-2", requests: 100 },
  { name: "model-1", requests: 20 },
];
const many = Array.from({ length: 23 }, (_, i) => ({
  name: `model-${i + 1}`,
  requests: i,
}));

function Fixture() {
  const [rows, setRows] = useState(many);
  return (
    <>
      <button onClick={() => setRows(many.map((row) => ({ ...row })))}>
        Refresh rows
      </button>
      <button onClick={() => setRows(many.slice(0, 12))}>Shrink rows</button>
      <Table label="few" rows={few} columns={columns} empty="None." />
      <Table label="many" rows={rows} columns={columns} empty="None." />
      <Table
        label="paged"
        rows={many}
        columns={columns}
        pager={<p>Server pager</p>}
        empty="None."
      />
    </>
  );
}
createRoot(document.getElementById("root")!).render(<Fixture />);
