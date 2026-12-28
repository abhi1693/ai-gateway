import type { Member, AccountRef } from "@/lib/api/generated";

export type Role = AccountRef["role"];

export const roles: Record<Role, { label: string; access: string }> = {
  owner: {
    label: "Owner",
    access: "Full control, including owners and admins.",
  },
  admin: {
    label: "Admin",
    access: "Configure workspaces and manage members.",
  },
  member: {
    label: "Member",
    access: "View workspaces and use the Playground.",
  },
  billing: { label: "Billing", access: "View costs and manage budgets." },
};

// Only an owner can manage owners and admins.
export function grantable(actor: Role): Role[] {
  if (actor === "owner") return ["owner", "admin", "member", "billing"];
  return actor === "admin" ? ["member", "billing"] : [];
}

export function memberName(member: Member) {
  return member.name || member.email || "Unnamed member";
}
