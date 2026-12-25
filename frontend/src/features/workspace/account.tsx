"use client";

import type { AccountProps } from "./context";
import { Shell } from "./shell";

export function Account(props: AccountProps) {
  return <Shell {...props} scope="account" />;
}
