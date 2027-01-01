import type { CatalogDetails } from "@/lib/api/generated";
import { date } from "@/ui/date";
import { Disclosure } from "@/ui/molecules/disclosure";
import { DetailList, type DetailItem } from "@/ui/organisms/detail";

export function ProviderSpecifications({
  listing,
}: Readonly<{ listing: CatalogDetails }>) {
  const items: DetailItem[] = [["Listing status", listing.status]];
  if (listing.canonical_id) items.push(["Canonical ID", listing.canonical_id]);
  if (listing.capabilities.length)
    items.push([
      "Capabilities",
      listing.capabilities.map((name) => name.replaceAll("_", " ")).join(", "),
    ]);
  if (listing.parameters.length)
    items.push(["Supported parameters", listing.parameters.join(", ")]);
  if (listing.reasoning_efforts.length)
    items.push(["Reasoning levels", listing.reasoning_efforts.join(", ")]);
  return (
    <Disclosure className="detail-more" summary="Provider specifications">
      <DetailList items={items} />
      <p className="detail-note">
        AI Model Catalog
        {listing.checked && " · Checked " + date(listing.checked)}. Available
        features depend on the gateway adapter and your account.
      </p>
    </Disclosure>
  );
}
