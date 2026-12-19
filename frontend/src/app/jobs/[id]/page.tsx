import { JobDetails } from "@/components/jobs/detail";
export function generateStaticParams() {
  return [{ id: "record" }];
}
export default function Page() {
  return <JobDetails />;
}
