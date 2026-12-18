import { Queries } from "@/components/queries";
import "./globals.css";
export const metadata = {
  title: "AI Router",
  description: "Manage your AI providers, model access and API tokens.",
};
export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Queries>{children}</Queries>
      </body>
    </html>
  );
}
