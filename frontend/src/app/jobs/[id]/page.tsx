import { JobDetails } from "@/features/jobs/job-details";
export function generateStaticParams() {
  return [{ id: "record" }];
}
export default function Page() {
  return <JobDetails />;
}
