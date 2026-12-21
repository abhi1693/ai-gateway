import type { ReactNode } from "react";
import {
  Activity,
  Box,
  CircleUserRound,
  Database,
  KeyRound,
  LayoutDashboard,
  ListChecks,
  ListFilter,
  MessagesSquare,
  Plug,
  Server,
  Route,
  PanelsTopLeft,
  Wallet,
} from "lucide-react";
import type { AccountInfo, WorkspaceInfo } from "@/lib/api/generated";

export const sections = [
  ["Workspaces", "/account/workspaces", PanelsTopLeft],
  ["Profile", "/account/profile", CircleUserRound],
  ["Activity", "/account/activity", Activity],
  ["Logs", "/account/logs", ListFilter],
  ["Budgets", "/account/budgets", Wallet],
  ["Caching", "/account/caching", Database],
  ["Providers", "/account/providers", Server],
  ["Models", "/account/models", Box],
] as const;

export const links = [
  ["Overview", "/overview", LayoutDashboard],
  ["Playground", "/playground", MessagesSquare],
  ["Logs", "/logs", ListFilter],
  ["Jobs", "/jobs", ListChecks],
  ["Aliases", "/aliases", Route],
  ["Caching", "/caching", Database],
  ["Models", "/models", Box],
  ["Provider accounts", "/providers/connections", Plug],
  ["API tokens", "/tokens", KeyRound],
  ["Budgets", "/budgets", Wallet],
] as const;

type Session = {
  account: AccountInfo;
  options: RequestInit;
  busy: boolean;
  run: (
    task: () => Promise<unknown>,
    notice: string,
  ) => Promise<string | undefined>;
};

export type Context = Session & { data: WorkspaceInfo };

export type AccountContext = Session & { data: AccountInfo };

type Common = { description?: string; customHeader?: boolean };

export type AccountProps = Common & {
  title: (typeof sections)[number][0];
  page?: string;
  action?: ReactNode;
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
