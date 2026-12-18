import type { ReactNode } from "react";
// FastAPI serves this exported template at each authenticated record URL.
export function generateStaticParams() {
  return [{ id: "record" }];
}
export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
