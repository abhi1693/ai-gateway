import { Trace } from "@/features/monitoring/trace";

export function generateStaticParams() {
  return [{ id: "record" }];
}

export default function Page() {
  return <Trace account />;
}
