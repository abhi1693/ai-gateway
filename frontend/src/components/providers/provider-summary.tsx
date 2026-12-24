import type { Profile } from "@/lib/api/generated";
import { External } from "@/components/registry/external";

export function ProviderSummary({
  profile: p,
}: Readonly<{ profile: Profile }>) {
  return (
    <>
      <p className="catalog-intro">{p.description}</p>
      <div className="catalog-sources">
        <External href={p.docs}>Documentation</External>
        <External href={p.homepage}>Website</External>
        {p.status && <External href={p.status}>Service status</External>}
      </div>
    </>
  );
}
