import type { ReactNode } from "react";
import {
  Activity,
  History,
  Settings,
  Box,
  CircleUserRound,
  Database,
  KeyRound,
  LayoutDashboard,
  ListChecks,
  ScrollText,
  MessagesSquare,
  Plug,
  Server,
  Route,
  PanelsTopLeft,
  Users,
  Wallet,
} from "lucide-react";
import type { AccountInfo, WorkspaceInfo } from "@/lib/api/generated";

export const sections = [
  ["Workspaces", "/workspaces", PanelsTopLeft, "Organization"],
  ["Members", "/members", Users, "Organization"],
  ["Settings", "/settings", Settings, "Organization"],
  ["Audit history", "/audit", History, "Organization"],
  ["Activity", "/activity", Activity, "Monitoring"],
  ["Logs", "/logs", ScrollText, "Monitoring"],
  ["Budgets", "/budgets", Wallet, "Monitoring"],
  ["Providers", "/providers", Server, "Gateway"],
  ["Models", "/models", Box, "Gateway"],
  ["Caching", "/caching", Database, "Gateway"],
  ["Profile", "/profile", CircleUserRound, "Personal"],
] as const;

export const links = [
  ["Overview", "/overview", LayoutDashboard, "Workspace"],
  ["Playground", "/playground", MessagesSquare, "Workspace"],
  ["Logs", "/logs", ScrollText, "Workspace"],
  ["Jobs", "/jobs", ListChecks, "Workspace"],
  ["Provider accounts", "/providers/connections", Plug, "Gateway"],
  ["Models", "/models", Box, "Gateway"],
  ["Aliases", "/aliases", Route, "Gateway"],
  ["Caching", "/caching", Database, "Gateway"],
  ["API tokens", "/tokens", KeyRound, "Access & spend"],
  ["Budgets", "/budgets", Wallet, "Access & spend"],
] as const;

type Role = WorkspaceInfo["role"];

export const canManage = (role: Role) => role === "owner" || role === "admin";

// The profile belongs to the person, so the user menu links to it.
const shared = sections.filter(([title]) => title !== "Profile");

// Billing sees costs and budgets. Hide pages the server would refuse.
const billing = new Set(["/workspaces", "/members", "/activity", "/budgets"]);

export function accountSections(role: Role) {
  return role === "billing"
    ? sections.filter(([, href]) => billing.has(href))
    : shared.filter(
        ([title]) =>
          (title !== "Audit history" && title !== "Settings") ||
          canManage(role),
      );
}

const configuration = new Set([
  "Aliases",
  "Provider accounts",
  "API tokens",
  "Budgets",
  "Caching",
]);

export const readOnly = (role: Role, title: string) =>
  role === "member" && configuration.has(title);

type Session = {
  account: AccountInfo;
  options: RequestInit;
  busy: boolean;
  run: (
    task: () => Promise<unknown>,
    notice: string,
    destination?: string,
  ) => Promise<string | undefined>;
};

export type Context = Session & { data: WorkspaceInfo };

export type AccountContext = Session & { data: AccountInfo };

type Common = {
  standalone?: boolean;
  description?: string;
  customHeader?: boolean;
};

export type AccountProps = Common & {
  title: (typeof sections)[number][0];
  page?: string;
  action?: ReactNode | ((data: AccountInfo) => ReactNode);
  children: (ctx: AccountContext) => ReactNode;
};

type Heading = { title: string; icon: ReactNode; action?: ReactNode };

export type WorkspaceProps = Common & {
  pollWorkspace?: boolean;
  title: (typeof links)[number][0];
  action?: ReactNode | ((data: WorkspaceInfo) => ReactNode);
  page?: string | ((data: WorkspaceInfo) => string | Heading);
  children: (ctx: Context) => ReactNode;
};
