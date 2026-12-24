"use client";

import { ShieldCheck } from "lucide-react";
import type { FeatureFlags } from "@/lib/api/generated";
import { DetailSection } from "@/ui/templates/detail";
import { FeatureFields } from "@/components/features/feature-fields";
import type { Context } from "@/components/workspace/context";

export function ProviderPermissions({
  data,
  account,
  draft,
  disabled,
}: Readonly<{
  data: Context["data"];
  account?: string;
  draft?: FeatureFlags;
  disabled: boolean;
}>) {
  return (
    <DetailSection title="Default permissions" icon={ShieldCheck}>
      <p className="detail-note">
        Applies to supported models unless overridden per model.
      </p>
      <div className="provider-permissions">
        <FeatureFields
          compact
          flags={
            draft ?? (account ? data.features[account]?.defaults : undefined)
          }
          base={(k) => data.feature_defaults[k] ?? false}
          busy={disabled}
        />
      </div>
    </DetailSection>
  );
}
