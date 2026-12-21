// Static Next exports load a fresh document (and query cache) on each navigation.
// Scope belongs to this tab's address. Never read a shared last-used workspace.
const prefix = /^\/w\/([a-f0-9]{32})(?=\/|$)/;
const internal =
  /^\/(?:providers|models|aliases|tokens|jobs|playground|overview|logs|budgets|caching)(?:[/?#]|$)/;

export function workspaceId() {
  if (typeof window !== "undefined")
    return location.pathname.match(prefix)?.[1];
}

export function localPage() {
  return location.pathname.replace(prefix, "");
}

export function workspaceHref(id: string, page = "/overview") {
  return "/w/" + id + page;
}

export function scopedHref(href: string) {
  const id = workspaceId();
  if (
    !id &&
    typeof window !== "undefined" &&
    location.pathname.startsWith("/account/") &&
    /^\/(?:activity|logs|budgets|caching)(?:[/?#]|$)/.test(href)
  ) {
    return "/account" + href;
  }
  return id && internal.test(href) ? workspaceHref(id, href) : href;
}

export function visit(href: string) {
  location.assign(scopedHref(href));
}

export function replacePage(href: string) {
  location.replace(scopedHref(href));
}
