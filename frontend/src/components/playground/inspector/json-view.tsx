import { CopyButton } from "@/ui/molecules/fields";
import { displayJSON, type Payload } from "@/components/playground/model";

export function JsonView({
  title,
  value,
}: Readonly<{ title: string; value: Payload }>) {
  return (
    <section className="pg-json">
      <div>
        <strong>{title}</strong>
        <CopyButton
          value={() => JSON.stringify(value, null, 2)}
          label={"Copy " + title.toLowerCase()}
        />
      </div>
      <pre aria-label={title} role="region">
        {displayJSON(value)}
      </pre>
    </section>
  );
}
