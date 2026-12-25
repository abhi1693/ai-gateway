import { CopyButton } from "@/ui/molecules/fields";
import { displayJSON, type Payload } from "@/features/playground/model";

export function JsonView({
  title,
  value,
}: Readonly<{ title: string; value: Payload }>) {
  return (
    <section className="pg-json" aria-label={title}>
      <div>
        <strong>{title}</strong>
        <CopyButton
          value={() => JSON.stringify(value, null, 2)}
          label={"Copy " + title.toLowerCase()}
        />
      </div>
      <pre>{displayJSON(value)}</pre>
    </section>
  );
}
