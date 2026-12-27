// Static Next exports load a fresh document (and query cache) on each navigation.
// Scope belongs to this tab's address. Never read a shared last-used workspace.
const scope =
  /^\/o\/([a-f0-9]{32})(?:\/w\/([a-f0-9]{32})|(?!\/w(?:\/|$)))(?=\/|$)/;
const workspacePages =
  /^\/(?:setup|providers|models|aliases|tokens|jobs|playground|overview|logs|budgets|caching)(?:[/?#]|$)/;
const organizationPages =
  /^\/(?:workspaces|members|settings|edit|audit|profile|activity|logs|budgets|caching|providers|models)(?:[/?#]|$)/;

function currentScope() {
  if (typeof window !== "undefined") return scope.exec(location.pathname);
}

export function accountId() {
  return currentScope()?.[1];
}

export function workspaceId() {
  return currentScope()?.[2];
}

export function localPage() {
  return location.pathname.replace(scope, "");
}

export function organizationHref(page: string, id = accountId()) {
  return id ? "/o/" + id + page : page;
}

export function workspaceHref(
  id: string,
  page = "/overview",
  org = accountId(),
) {
  return organizationHref("/w/" + id + page, org);
}

export function scopedHref(href: string) {
  const current = currentScope();
  if (!current) return href;
  const pages = current[2] ? workspacePages : organizationPages;
  return pages.test(href) ? current[0] + href : href;
}

let target: string | undefined;
export function navigationTarget() {
  return target;
}

function destination(href: string) {
  const url = scopedHref(href);
  const next = new URL(url, location.href);
  target = next.origin === location.origin ? next.pathname : undefined;
  return url;
}

export function visit(href: string) {
  location.assign(destination(href));
}

export function replacePage(href: string) {
  location.replace(destination(href));
}
