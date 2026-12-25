import { scoutUrl } from "@/components/brand";
import { Notifications } from "@/ui/organisms/notifications";
import "@/ui/notifications.css";
import { Queries } from "@/components/queries";
import "@/ui/tokens.css";
import "./globals.css";
import "@/ui/controls.css";
import "@/app/features.css";
import "@/ui/workspace.css";
import "@/ui/table.css";
import "./monitoring.css";
import "./jobs.css";
import "./playground.css";
import "./account.css";
import "./registry.css";
import "./costs.css";
import "@/ui/detail.css";
import "./caching.css";
export const metadata = {
  title: "AI Gateway",
  icons: { icon: { url: scoutUrl, type: "image/svg+xml" } },
  description: "Manage your AI providers, model access and API tokens.",
};
export default function Layout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <Notifications />
        <Queries>{children}</Queries>
      </body>
    </html>
  );
}
