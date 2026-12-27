// Browser journeys through the static export. Only the HTTP boundary is replaced.
const { test: base, expect } = require("@playwright/test");
const { serveAsset } = require("./workspace.cjs");
const {
  account,
  workspace,
  usage,
  costs,
  controls,
  registry,
} = require("./app-data.ts");
const collect = require("./coverage.cjs");

const origin = "https://router.invalid";

function respond(route, app) {
  const request = route.request();
  const { pathname, origin: host } = new URL(request.url());
  if (host !== origin) return route.abort();
  const { data, identity } = app;
  const prefix = app.root + "/w/" + data.owner;
  if (pathname.startsWith("/api/workspace")) {
    expect(request.headers()["x-workspace-id"]).toBe(data.owner);
  }
  if (pathname === "/api/account") return route.fulfill({ json: identity });
  if (pathname === "/api/account/catalog")
    return route.fulfill({ json: registry });
  if (pathname === "/api/workspace") return route.fulfill({ json: data });
  if (pathname === "/api/workspace/models") return route.fulfill({ json: [] });
  if (pathname.endsWith("/costs/budgets"))
    return route.fulfill({ json: controls });
  if (pathname.endsWith("/costs")) return route.fulfill({ json: costs });
  if (pathname.endsWith("/usage")) return route.fulfill({ json: usage });
  const path = pathname.startsWith(prefix + "/")
    ? pathname.slice(prefix.length)
    : pathname;
  return serveAsset(route, path, () => {
    app.unexpected.push(request.method() + " " + pathname);
    return route.abort();
  });
}

const test = base.extend({
  app: async ({ page }, use, info) => {
    const coverage = await collect(page, info.testId);
    const data = workspace();
    const unexpected = [];
    page.on("pageerror", (error) => unexpected.push(error.message));
    const app = {
      data,
      identity: account(),
      setRole(role) {
        this.data.role = role;
        this.identity.account = {
          ...this.identity.account,
          id: "a".repeat(32),
          role,
          own: false,
          name: "Studio team",
        };
        this.identity.accounts = [this.identity.account];
      },
      unexpected,
      snapshot: async () => coverage?.snapshot(),
      get root() {
        return "/o/" + this.identity.account.id;
      },
      get workspaceRoot() {
        return this.root + "/w/" + data.owner;
      },
      open: (path) => page.goto(origin + app.workspaceRoot + path),
      account: (path, id = app.identity.account.id) =>
        page.goto(origin + "/o/" + id + "/" + path),
      button: (name) => page.getByRole("button", { name, exact: true }),
      error: (message) =>
        page
          .locator("[data-sonner-toast][data-type=error]")
          .filter({ hasText: message }),
    };
    app.serve = (route) => respond(route, app);
    await page.route("**/*", app.serve);
    await use(app);
    await coverage?.finish();
    expect(unexpected).toEqual([]);
  },
});

module.exports = { test, expect };
