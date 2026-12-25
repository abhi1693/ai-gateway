import { RotateCcw } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";
import { pending, type JobProps } from "./shared";
import { RestartDialog } from "./restart-dialog";

export function RestartJob(props: Readonly<JobProps>) {
  const { job, compact } = props;
  if (pending(job.status)) return null;
  if (!job.input_available) {
    const label = "Restart job " + job.id.slice(0, 8) + " with new input";
    return (
      <Link
        variant="secondary"
        className={compact ? "square" : undefined}
        href={"/playground?restart=" + job.id}
        aria-label={label}
        title={label}
      >
        <Icon icon={RotateCcw} />
        {!compact && "Restart job"}
      </Link>
    );
  }
  return <RestartDialog key={job.id} {...props} />;
}
