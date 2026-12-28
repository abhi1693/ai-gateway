import { organizationHref } from "./navigation";

const valid = /^[a-f0-9]{32}$/;

export function invitationId() {
  const id = new URLSearchParams(location.search).get("invitation");
  return id && valid.test(id) ? id : undefined;
}

// Keep only the public, email-bound link when a user needs to sign in again.
export function withInvitation(page: "/" | "/onboarding") {
  const id = invitationId();
  return id ? page + "?invitation=" + id : page;
}

export function accountHref(id: string, page = "/workspaces") {
  return organizationHref(page, id);
}
