import { Trace } from "@/components/monitoring/trace";

export function generateStaticParams() {
  return [{ id: "record" }];
}

export default function Page() {
  return <Trace account />;
}
