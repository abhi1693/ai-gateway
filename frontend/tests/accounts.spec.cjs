const { test, expect } = require("./screen.cjs");
const { accountToken } = require("./trace-data.ts");
const { budget, budgets } = require("./budget-data.ts");
const { costReport } = require("./cost-data.ts");
const {
  authRedirect,
  error,
  unmeteredActivity,
  onboarding,
} = require("./app-data.ts");

const home = "https://router.invalid/";

test("signing out clears this tab and every other open tab", async ({
  app,
  page,
}) => {
  const peer = await page.context().newPage();
  await peer.route("**/*", app.serve);
  try {
    await peer.goto(home + "account/workspaces");
    await expect(peer.getByRole("button", { name: "User menu" })).toBeVisible();
    await app.account("workspaces");
    await app.button("User menu").click();
    await expect(page.getByRole("banner")).toContainText("River");
    await expect(app.button("Organization menu")).toBeVisible();
    await page.route("**/auth/logout", (route) => {
      expect(route.request().headers()["x-csrf-token"]).toBe(
        app.identity.csrf_token,
      );
      return route.fulfill({ status: 204 });
    });
    await app.snapshot();
    await app.button("Sign out").click();
    for (const tab of [page, peer]) {
      await expect(tab).toHaveURL(home);
      await expect(
        tab.getByRole("button", { name: "Sign in", exact: true }),
      ).toBeVisible();
    }
  } finally {
    await peer.close();
  }
});

test("a failed sign-out keeps the session visible and can be retried", async ({
  app,
  page,
}) => {
  await app.account("workspaces");
  await page.route("**/auth/logout", (route) =>
    route.fulfill({ status: 403, json: error("Sign in again") }),
  );
  await page.route(
    "**/auth/logout",
    (route) => route.fulfill({ status: 500, json: error("Unavailable") }),
    { times: 1 },
  );
  await app.button("User menu").click();
  await app.button("Sign out").click();
  await expect(app.error("Couldn’t sign out.")).toBeVisible();
  await expect(page).toHaveURL(/\/o\/[a-f0-9]{32}\/workspaces$/);
  await expect(app.button("Sign out")).toBeEnabled();
  // Another tab may have ended this session already.
  await app.snapshot();
  await app.button("Sign out").click();
  await expect(page).toHaveURL(home);
});

test("public forms avoid private account requests and report a failed sign-in on submit", async ({
  app,
  page,
}) => {
  const requests = [];
  await page.route("**/api/account", (route) => {
    requests.push(route.request().url());
    return route.fulfill({ status: 401, json: error("Sign in required") });
  });
  await page.route("**/auth/start", (route) =>
    route.fulfill({ status: 400, json: error("Unrecognized host") }),
  );
  for (const path of ["register", ""]) {
    await page.goto(home + path);
    await expect(page.getByRole("form").getByRole("button")).toBeEnabled();
    await expect(
      page.getByRole("form").getByRole("alert", { includeHidden: true }),
    ).toBeEmpty();
    await expect(page.locator("[data-sonner-toast]")).toHaveCount(0);
    expect(requests).toEqual([]);
  }
  await app.button("Sign in").click();
  await expect(app.error("Sign-in could not start.")).toBeVisible();
  await expect(app.button("Sign in")).toBeEnabled();
});

test("registration holds both actions while the provider opens", async ({
  app,
  page,
}) => {
  const pending = Promise.withResolvers();
  const invitation = "a".repeat(32);
  await page.route("**/auth/start", async (route) => {
    expect(route.request().postDataJSON()).toEqual({
      intent: "register",
      invitation,
    });
    await pending.promise;
    return route.fulfill({ status: 503, json: error("Unavailable") });
  });
  const query = "?invitation=" + invitation;
  await page.goto(home + query);
  const create = page.getByRole("form").getByRole("link");
  await expect(create).toHaveAttribute("href", "/register" + query);
  await create.click();
  await expect(app.button("Sign in")).toBeDisabled();
  await expect(create).toBeDisabled();
  pending.resolve();
  await expect(create).toBeEnabled();
  await expect(app.button("Sign in")).toBeEnabled();
});

test("registration retries after an unavailable server and opens the identity provider", async ({
  app,
  page,
}) => {
  await page.route("**/auth/start", (route) =>
    route.fulfill({ json: authRedirect("https://identity.test/join") }),
  );
  await page.route(
    "**/auth/start",
    (route) => route.fulfill({ status: 503, json: error("Unavailable") }),
    { times: 1 },
  );
  await page.route("https://identity.test/join", (route) =>
    route.fulfill({ status: 204 }),
  );
  await page.goto(home + "?registration=required");
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "No account found.",
  );
  await page.getByRole("link", { name: "Create account" }).click();
  await expect(app.error("Registration could not start.")).toBeVisible();
  const redirected = page.waitForRequest("https://identity.test/join");
  await page.getByRole("link", { name: "Create account" }).click();
  expect((await redirected).isNavigationRequest()).toBe(true);
  await expect(
    page.getByRole("link", { name: "Opening registration…" }),
  ).toBeDisabled();
});

test("the directory sorts monthly spend and shows the single month budget only", async ({
  app,
  page,
}) => {
  const alternate = "32".repeat(16);
  app.identity.workspaces.push({
    ...app.identity.workspaces[0],
    id: alternate,
    name: "Personal",
    is_default: false,
  });
  const monthly = budget({ period: "month" });
  await page.route("**/api/account/costs/budgets", (route) =>
    route.fulfill({
      json: budgets(true, [
        monthly,
        budget({
          id: "quarter",
          period: "month",
          period_count: 3,
          available: "37",
        }),
        budget({ id: "daily", subject: alternate, available: "41" }),
      ]),
    }),
  );
  const spend = costReport();
  spend.groups[0].id = app.data.owner;
  spend.groups[0].name = "Studio";
  spend.groups[0].current.known = "6";
  await page.route("**/api/account/costs?*", (route) =>
    route.fulfill({ json: spend }),
  );
  await app.account("workspaces");
  const table = page.getByRole("table", { name: "workspaces" });
  const rows = table.getByRole("row");
  await expect(rows.filter({ hasText: "Studio" })).toContainText(
    "$12.00 remaining",
  );
  await expect(
    page.getByRole("link", { name: "Studio costs this month" }),
  ).toHaveText("$6.00");
  await expect(rows.filter({ hasText: "Personal" })).toContainText("No calls");
  await expect(rows.filter({ hasText: "Personal" })).not.toContainText(
    "remaining",
  );
  const sort = table
    .getByRole("columnheader", { name: "Spend · month" })
    .getByRole("button");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Studio");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Personal");
});

test("an unmetered request shows activity without inventing spend or token counts", async ({
  app,
  page,
}) => {
  await page.route("**/api/account/activity?*", (route) =>
    route.fulfill({ json: unmeteredActivity() }),
  );
  await app.account("activity");
  await expect(page.getByText("No token counts were reported.")).toBeVisible();
  await expect(
    page.getByText("No token counts reported", { exact: true }),
  ).toHaveCount(3);
  await app.button("API spend").click();
  await expect(
    page.getByText("No price estimates are available for these calls."),
  ).toBeVisible();
  await expect(
    page.getByText("No spend recorded", { exact: true }),
  ).toHaveCount(3);
  await app.button("Requests").click();
  for (const name of ["Nightly", "Studio", "Chat"]) {
    const row = page
      .getByRole("listitem")
      .filter({ has: page.getByRole("link", { name, exact: true }) });
    await expect(row).toContainText("1");
  }
  await expect(page.getByText("No spend recorded")).toHaveCount(0);
});

test("the profile distinguishes never used tokens when sorting by last use", async ({
  app,
  page,
}) => {
  await page.route("**/api/account/activity?*", (route) =>
    route.fulfill({ json: unmeteredActivity() }),
  );
  const nightly = accountToken("Nightly", "aa".repeat(16), app.data.owner);
  const backup = accountToken("Backup", "bb".repeat(16), app.data.owner);
  nightly.last_used = Math.floor(Date.now() / 1000) - 60;
  await page.route("**/api/account/tokens", (route) =>
    route.fulfill({ json: [backup, nightly] }),
  );
  await app.account("profile");
  const table = page.getByRole("table", { name: "API tokens" });
  const rows = table.getByRole("row");
  await expect(rows.filter({ hasText: "Backup" })).toContainText("Never");
  const sort = table
    .getByRole("columnheader", { name: "Last used" })
    .getByRole("button");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Nightly");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Backup");
});

test("sign-in starts with a single form and keeps only a valid public invitation", async ({
  app,
  page,
}) => {
  const create = page.getByRole("link", { name: "Create account" });
  const form = page.getByRole("form", { name: "Sign in to AI Gateway" });
  await page.goto(home + "?invitation=invalid");
  await expect(create).toHaveAttribute("href", "/register");
  await expect(form.getByRole("button")).toHaveText("Sign in");
  await expect(form.locator("input, select, textarea")).toHaveCount(0);
  const invitation = "3".repeat(32);
  const query = "?invitation=" + invitation;
  await page.goto(home + query + "&token=private&provider=other");
  await expect(create).toHaveAttribute("href", "/register" + query);
  const intents = [];
  await page.route("**/auth/start", (route) => {
    const req = route.request();
    expect(req.method()).toBe("POST");
    expect(req.url()).toBe(home + "auth/start");
    const body = req.postDataJSON();
    expect(body).toEqual({
      intent: intents.length ? "register" : "login",
      invitation,
    });
    intents.push(body.intent);
    return route.fulfill({ status: 503, json: error("Unavailable") });
  });
  await app.button("Sign in").click();
  await expect(app.error("Sign-in could not start.")).toBeVisible();
  await create.click();
  await expect(app.error("Registration could not start.")).toBeVisible();
  expect(intents).toEqual(["login", "register"]);
});

test("opening the registration link separately requires an explicit submit and links back to sign-in", async ({
  app,
  page,
}) => {
  const invitation = "2".repeat(32);
  const query = "?invitation=" + invitation;
  let attempts = 0;
  await page.route("**/auth/start", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      intent: "register",
      invitation,
    });
    attempts++;
    return route.fulfill({ status: 403, json: error("Invalid origin") });
  });
  await page.goto(home + "register" + query);
  const back = page.getByRole("link", { name: "Sign in" });
  await expect(back).toHaveAttribute("href", "/" + query);
  await expect(
    page.getByRole("form", { name: "Create your account" }),
  ).toBeVisible();
  expect(attempts).toBe(0);
  await app.button("Create account").click();
  await expect(app.error("Registration could not start.")).toBeVisible();
  expect(attempts).toBe(1);
  await back.click();
  await expect(app.button("Sign in")).toBeEnabled();
  await expect(page).toHaveURL(home + query);
});

test("a malformed authorization response stays on the sign-in form", async ({
  app,
  page,
}) => {
  await page.route("**/auth/start", (route) =>
    route.fulfill({ json: authRedirect("http://untrusted.test/authorize") }),
  );
  await page.goto(home);
  await app.button("Sign in").click();
  await expect(app.error("Sign-in could not start.")).toBeVisible();
  await expect(page).toHaveURL(home);
  await expect(app.button("Sign in")).toBeEnabled();
});

test("the gateway introduction fits beside both forms and yields to sign-in on small screens", async ({
  page,
  app,
}) => {
  const brand = page.getByText("AI Gateway", { exact: true });
  const introduction = page.getByRole("heading", {
    name: "Switch models without changing your app.",
  });
  const panel = page.locator("section").filter({ has: brand });
  const form = page.getByRole("form");
  for (const route of ["", "register"]) {
    await page.goto(home + route);
    await expect(form.getByRole("button")).toBeEnabled();
    await expect(panel.getByRole("paragraph")).toHaveCount(0);
    for (const [width, height] of [
      [1916, 902],
      [1280, 720],
      [901, 521],
      [900, 720],
      [1024, 520],
      [390, 844],
    ]) {
      await page.setViewportSize({ width, height });
      await expect(brand).toBeInViewport({ ratio: 1 });
      await expect(form.getByRole("link")).toBeInViewport({ ratio: 1 });
      if (width > 900 && height > 520) {
        await expect(introduction).toBeInViewport({ ratio: 1 });
        const heading = await introduction.boundingBox();
        const logo = await brand.boundingBox();
        const fields = await form.boundingBox();
        expect(heading.y).toBeGreaterThan(logo.y + logo.height);
        expect(heading.x + heading.width).toBeLessThan(fields.x);
      } else {
        await expect(introduction).toBeHidden();
      }
      expect(
        await page.evaluate(() => document.documentElement.scrollHeight),
      ).toBe(height);
    }
  }
});

test("the routing illustration loads alongside styles on desktop and stays off small screens", async ({
  app,
  page,
}) => {
  const images = [];
  page.on("request", (request) => {
    if (request.url().includes("/routing.")) images.push(request.url());
  });
  for (const [width, height] of [
    [390, 844],
    [1024, 520],
  ]) {
    await page.setViewportSize({ width, height });
    await page.goto(home);
    await expect(app.button("Sign in")).toBeEnabled();
    expect(images).toHaveLength(0);
  }

  await page.goto("about:blank");
  const styles = Promise.withResolvers();
  await page.route("**/*.css", async (route) => {
    await styles.promise;
    await route.fallback();
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(home + "register", { waitUntil: "commit" });
  try {
    await expect.poll(() => images.length).toBe(1);
  } finally {
    styles.resolve();
  }
  await page.waitForLoadState("load");
  await expect(app.button("Create account")).toBeEnabled();
  expect(images).toHaveLength(1);
});

test("doubling text size keeps the introduction and account actions in view", async ({
  app,
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto(home);
  await expect(app.button("Sign in")).toBeEnabled();
  await page.addStyleTag({ content: ":root { font-size: 200%; }" });
  await expect(page.getByRole("heading", { level: 2 })).toBeInViewport({
    ratio: 1,
  });
  await expect(app.button("Sign in")).toBeInViewport({ ratio: 1 });
  await expect(
    page.getByRole("link", { name: "Create account" }),
  ).toBeInViewport({
    ratio: 1,
  });
  expect(
    await page.evaluate(() => [
      document.documentElement.scrollWidth,
      document.documentElement.scrollHeight,
    ]),
  ).toEqual([1024, 768]);
});

for (const width of [320, 390, 760, 761, 767, 1024, 1440]) {
  test(`authentication keeps each action below the heading at ${width}px`, async ({
    page,
    app,
  }) => {
    await page.setViewportSize({ width, height: 592 });
    for (const route of ["", "register"]) {
      await page.goto(home + route);
      const form = page.getByRole("form");
      const action = form.getByRole("button");
      const alternate = form.getByRole("link");
      await expect(action).toBeEnabled();
      const heading = await form.getByRole("heading").boundingBox();
      const button = await action.boundingBox();
      const link = await alternate.boundingBox();
      const region = await form.boundingBox();
      expect(button.y).toBeGreaterThanOrEqual(heading.y + heading.height);
      expect(button.width).toBeCloseTo(region.width, 0);
      expect(link.y).toBeGreaterThanOrEqual(button.y + button.height);
      expect(link.x).toBeGreaterThanOrEqual(button.x);
      expect(link.x + link.width).toBeLessThanOrEqual(
        button.x + button.width + 1,
      );
      expect(link.y + link.height).toBeLessThanOrEqual(592);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(width);
      await page.keyboard.press("Tab");
      await expect(action).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(alternate).toBeFocused();
    }
  });
}

test("a failed or expired handoff offers a retry without reflecting provider errors", async ({
  page,
  app,
}) => {
  await page.goto(home + "?auth=expired&error_description=private");
  const alert = page.getByRole("form").getByRole("alert");
  await expect(alert).toHaveText(/expired/i);
  await expect(app.button("Sign in")).toBeEnabled();
  await page.goto(home + "register?auth=failed&error_description=private");
  await expect(alert).toHaveText(/try again/i);
  await expect(page.getByText("private")).toHaveCount(0);
  await expect(app.button("Create account")).toBeEnabled();
});

test("a Clerk outage keeps users on the gateway and offers a retry", async ({
  app,
  page,
}) => {
  const html = require("node:fs").readFileSync(
    require("node:path").resolve(__dirname, "../out/index.html"),
    "utf8",
  );
  const key = "pk_test_" + Buffer.from("login.test$").toString("base64url");
  await page.route(home, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: html.replace(
        "</head>",
        '<meta name="clerk-publishable-key" content="' + key + '"></head>',
      ),
    }),
  );
  const unavailable = Promise.withResolvers();
  await page.route("https://login.test/**", async (route) => {
    await unavailable.promise;
    await route.abort();
  });
  await page.goto(home, { waitUntil: "domcontentloaded" });
  try {
    const loading = page.getByRole("status", { name: "Loading sign-in" });
    await expect(loading).toBeVisible();
    await expect(loading).toHaveText("");
    await expect
      .poll(() =>
        loading.evaluate(
          (node) => node.getAnimations({ subtree: true }).length,
        ),
      )
      .toBeGreaterThan(0);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect
      .poll(() =>
        loading.evaluate(
          (node) => node.getAnimations({ subtree: true }).length,
        ),
      )
      .toBe(0);
    await expect(loading).toBeVisible();
    await expect(app.button("Sign in")).toHaveCount(0);
  } finally {
    unavailable.resolve();
  }
  await expect(app.button("Try again")).toBeVisible({ timeout: 20000 });
  await expect(
    page.getByRole("status", { name: "Loading sign-in" }),
  ).toHaveCount(0);
  await expect(page).toHaveURL(home);
});

async function clerkPage(page, sdk) {
  await page.route("**/api/onboarding", (route) =>
    route.fulfill({ json: onboarding }),
  );
  const key = "pk_test_" + Buffer.from("login.test$").toString("base64url");
  await page.route(home + "**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!["/", "/register"].includes(path)) return route.fallback();
    const html = require("node:fs").readFileSync(
      require("node:path").resolve(
        __dirname,
        path === "/" ? "../out/index.html" : "../out/register.html",
      ),
      "utf8",
    );
    await route.fulfill({
      contentType: "text/html",
      body: html.replace(
        "</head>",
        '<meta name="clerk-publishable-key" content="' + key + '"></head>',
      ),
    });
  });
  await page.route("https://login.test/**", (route) =>
    route.fulfill({
      contentType: "application/javascript",
      headers: { "access-control-allow-origin": "*" },
      body: sdk,
    }),
  );
  await page.route("**/auth/clerk", (route) =>
    route.fulfill({ json: authRedirect("/onboarding") }),
  );
}

test("Clerk uses gateway controls and follows the configured identifiers", async ({
  page,
  app,
}) => {
  await clerkPage(
    page,
    `
    window.Clerk={load:async()=>{},client:{signIn:{create:async ({identifier,password})=>{
      if(identifier==="river" && password==="correct")return {status:"complete",createdSessionId:"session"};
      throw {errors:[{longMessage:"Check your credentials."}]}
    }}},setActive:async function(){this.session={getToken:async()=>"signed"}},
    __internal_environment:{userSettings:{enabledFirstFactorIdentifiers:["username"],attributes:{username:{enabled:true,required:true},password:{enabled:true,required:true}},socialProviderStrategies:[],signUp:{mode:"public"}}}};
  `,
  );
  await page.goto(home);
  await expect(page.getByLabel("Username")).toBeVisible();
  await expect(page.getByLabel("Email address")).toHaveCount(0);
  await page.getByRole("link", { name: "Create account" }).click();
  await expect(
    page.getByRole("heading", { name: "Create your account" }),
  ).toBeVisible();
  await expect(page.getByLabel("Username")).toHaveAttribute("required", "");
  await page.getByRole("link", { name: "Sign in" }).click();
  await page.getByLabel("Username").fill("river");
  await page.getByLabel("Password", { exact: true }).fill("wrong");
  await app.button("Sign in").click();
  await expect(page.locator("form").getByRole("alert")).toContainText(
    "Check your credentials.",
  );
  await page.getByLabel("Password", { exact: true }).fill("correct");
  await app.button("Sign in").click();
  await expect(page).toHaveURL(home + "onboarding");
  await expect(
    page.getByRole("heading", { name: "Create your organization" }),
  ).toBeVisible();
});

function codeProvider() {
  const verify = async ({ code }) => {
    if (code === "123456")
      return { status: "complete", createdSessionId: "active" };
    throw { errors: [{ message: "Invalid verification code" }] };
  };
  const email = {
    enabled: true,
    required: true,
    first_factors: ["email_code"],
    verifications: ["email_code"],
  };
  window.Clerk = {
    load: async () => {},
    client: {
      signUp: {
        async create({ emailAddress }) {
          if (emailAddress !== "river@example.test") throw new Error();
          return { missingFields: [], unverifiedFields: ["email_address"] };
        },
        prepareEmailAddressVerification: async () => {},
        attemptEmailAddressVerification: verify,
      },
      signIn: {
        async create({ identifier }) {
          if (identifier !== "river@example.test") throw new Error();
          return {
            supportedFirstFactors: [
              { strategy: "email_code", emailAddressId: "email" },
            ],
            prepareFirstFactor: async () => {},
          };
        },
        attemptFirstFactor: verify,
      },
    },
    async setActive() {
      this.session = { getToken: async () => "signed" };
    },
    __internal_environment: {
      userSettings: {
        enabledFirstFactorIdentifiers: ["email_address"],
        attributes: { email_address: email },
        socialProviderStrategies: [],
        signUp: { mode: "public" },
      },
    },
  };
}
for (const register of [true, false]) {
  test(
    "Clerk verifies a code for " +
      (register ? "registration" : "passwordless sign-in"),
    async ({ page, app }) => {
      await clerkPage(page, "(" + codeProvider.toString() + ")()");
      const invitation = "a".repeat(32);
      await page.goto(
        home + (register ? "register" : "") + "?invitation=" + invitation,
      );
      await page.getByLabel("Email address").fill("river@example.test");
      await expect(page.getByLabel("Password")).toHaveCount(0);
      await app.button(register ? "Create account" : "Send code").click();
      await app.button("Resend code").click();
      await page
        .getByLabel("Verification code", { exact: true })
        .fill("456789");
      await app.button("Verify code").click();
      await expect(page.getByText("Invalid verification code")).toBeVisible();
      await page
        .getByLabel("Verification code", { exact: true })
        .fill("123456");
      const request = page.waitForRequest("**/auth/clerk");
      await app.button("Verify code").click();
      expect((await request).postDataJSON()).toEqual({
        intent: register ? "register" : "login",
        token: "signed",
        invitation,
      });
      await expect(page).toHaveURL(home + "onboarding");
      await expect(
        page.getByRole("heading", { name: "Create your organization" }),
      ).toBeVisible();
    },
  );
}

test("Clerk redirects unsupported registration requirements to the configured provider", async ({
  app,
  page,
}) => {
  await clerkPage(
    page,
    `window.Clerk={load:async()=>{},client:{},__internal_environment:{displayConfig:{signUpUrl:"https://accounts.test/signup"},userSettings:{enabledFirstFactorIdentifiers:[],attributes:{},signUp:{mode:"public",legal_consent_enabled:true}}}}`,
  );
  await page.route("https://accounts.test/**", (route) =>
    route.fulfill({ body: "Provider terms" }),
  );
  await page.goto(home + "register");
  await expect(page.getByText("Provider terms")).toBeVisible();
  expect(new URL(page.url()).searchParams.get("redirect_url")).toBe(
    home + "register?complete=1",
  );
});

for (const [path, width] of [
  ["", 1440],
  ["register", 320],
]) {
  test(
    "many Clerk providers fit in two rows at " + width,
    async ({ app, page }) => {
      await page.setViewportSize({ width, height: 844 });
      const names = [
        "AgentID",
        "Facebook",
        "GitHub",
        "Google",
        "LinkedIn",
        "X / Twitter",
        "Other provider",
      ];
      await clerkPage(
        page,
        `(${codeProvider.toString()})();
   const settings = window.Clerk.__internal_environment.userSettings;
   settings.socialProviderStrategies = ${JSON.stringify(names)}.map(name=>"oauth_"+name);
   settings.social = Object.fromEntries(settings.socialProviderStrategies.map((key,i)=>[key,{enabled:true,authenticatable:true,name:${JSON.stringify(names)}[i]}]));
   const redirect=async ({strategy})=>location.assign("https://social.test/"+strategy);
   window.Clerk.client.signIn.authenticateWithRedirect=redirect;
   window.Clerk.client.signUp.authenticateWithRedirect=redirect;`,
      );
      await page.route("https://social.test/**", (route) =>
        route.fulfill({ body: "Social sign-in" }),
      );
      await page.goto(home + path);
      const buttons = page.getByRole("button", { name: /^Continue with / });
      await expect(buttons).toHaveCount(6);
      const rows = await buttons.evaluateAll((nodes) =>
        nodes.map((node) => node.getBoundingClientRect().top),
      );
      expect(new Set(rows).size).toBe(2);
      await expect(page.getByLabel("Email address")).toBeInViewport({
        ratio: 1,
      });
      await app.button("More sign-in options").click();
      await expect(buttons).toHaveCount(7);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(width);
      await app.button("Fewer sign-in options").click();
      await expect(buttons).toHaveCount(6);
      await app.button("Continue with Google").click();
      await expect(page).toHaveURL("https://social.test/oauth_Google");
    },
  );
}

test("an unfinished Clerk signup cannot hide SSO on a fresh registration visit", async ({
  app,
  page,
}) => {
  await clerkPage(
    page,
    `(${codeProvider.toString()})();
    const clerk=window.Clerk;
    const settings=clerk.__internal_environment.userSettings;
    settings.socialProviderStrategies=["oauth_google"];
    settings.social={oauth_google:{name:"Google",enabled:true,authenticatable:true}};
    settings.attributes.password={enabled:true,required:true};
    clerk.client.signUp.status="missing_requirements";
    clerk.client.signUp.missingFields=["email_address","password"];
    clerk.client.signUp.authenticateWithRedirect=async ({strategy})=>location.assign("https://social.test/"+strategy);
  `,
  );
  await page.route("https://social.test/**", (route) =>
    route.fulfill({ body: "Social sign-up" }),
  );
  await page.goto(home + "register");
  await expect(page.getByLabel("Email address")).toBeVisible();
  await expect(page.getByLabel("Password")).toBeVisible();
  await expect(app.button("Continue with Google")).toBeVisible();
  await app.button("Continue with Google").click();
  await expect(page).toHaveURL("https://social.test/oauth_google");
});

test("Clerk's OAuth return asks only for missing details and preserves the invitation", async ({
  app,
  page,
}) => {
  const invitation = "b".repeat(32);
  await clerkPage(
    page,
    `(${codeProvider.toString()})();
    const clerk=window.Clerk;
    const settings=clerk.__internal_environment.userSettings;
    settings.socialProviderStrategies=["oauth_google"];
    settings.social={oauth_google:{name:"Google",enabled:true,authenticatable:true}};
    settings.attributes.first_name={enabled:true,required:true};
    clerk.client.signUp.status="missing_requirements";
    clerk.client.signUp.missingFields=["first_name"];
    clerk.client.signUp.update=async ({firstName})=>firstName==="River"?{status:"complete",createdSessionId:"active"}:{};
    clerk.handleRedirectCallback=async ({continueSignUpUrl})=>location.assign(continueSignUpUrl);
  `,
  );
  await page.goto(home + "?invitation=" + invitation + "&oauth=1");
  await page.getByLabel("First name").fill("River");
  await expect(page.getByLabel("Email address")).toHaveCount(0);
  await expect(app.button("Continue with Google")).toHaveCount(0);
  const request = page.waitForRequest("**/auth/clerk");
  await app.button("Create account").click();
  expect((await request).postDataJSON()).toMatchObject({
    intent: "register",
    invitation,
  });
  await expect(
    page.getByRole("heading", { name: "Create your organization" }),
  ).toBeVisible();
});

for (const width of [320, 390, 1440])
  test("user menu in the top right at " + width, async ({ app, page }) => {
    await page.setViewportSize({ width, height: 720 });
    app.identity.email = "river@example.test";
    await app.open("/tokens");
    const trigger = app.button("User menu");
    await expect(trigger).toBeVisible();
    await expect(
      page.getByRole("banner").getByRole("button", { name: "User menu" }),
    ).toBeVisible();
    await expect(app.button("Sign out")).toHaveCount(0);
    const box = await trigger.boundingBox();
    expect(width - box.x - box.width).toBeLessThan(32);
    expect(box.width).toBe(box.height);
    await trigger.focus();
    await page.keyboard.press("Enter");
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await expect(
      page.getByText("river@example.test", { exact: true }),
    ).toBeInViewport();
    const profile = page.getByRole("link", { name: "Profile", exact: true });
    await expect(profile).toHaveAttribute("href", app.root + "/profile");
    await expect(app.button("Sign out")).toBeInViewport({ ratio: 1 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(width);
    if (process.env.BROWSER_ARTIFACTS)
      await page.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/menu-" + width + ".png",
      });
    await page.keyboard.press("ArrowDown");
    await expect(profile).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(app.button("Sign out")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await expect(profile).toHaveCount(0);
    await trigger.click();
    await page.mouse.click(width / 2, 680);
    await expect(trigger).toHaveAttribute("aria-expanded", "false");
  });
test("billing can sign out without a profile link", async ({ app, page }) => {
  app.setRole("billing");
  await app.account("workspaces");
  await expect(app.button("User menu")).toBeVisible();
  await app.button("User menu").click();
  await expect(
    page.getByRole("link", { name: "Profile", exact: true }),
  ).toHaveCount(0);
  await expect(app.button("Sign out")).toBeVisible();
});

test("user menu uses the provider avatar and falls back if unavailable", async ({
  app,
  page,
}) => {
  const url = "https://img.clerk.com/avatar";
  app.identity.avatar_url = url;
  app.identity.name = "Alex River";
  await page.route(url, (route) =>
    route.fulfill({
      contentType: "image/svg+xml",
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle cx="16" cy="16" r="16" fill="teal"/></svg>',
    }),
  );
  await app.open("/tokens");
  const trigger = app.button("User menu");
  const image = trigger.locator("img");
  await expect(image).toHaveJSProperty("naturalWidth", 32);
  await expect(trigger).toHaveText("");
  await page.route(url, (route) => route.abort());
  await page.reload();
  await expect(trigger).toHaveText("AR");
  await trigger.click();
  await expect(app.button("Sign out")).toBeVisible();
});

for (const width of [320, 1440]) {
  test(
    "workspace navigation groups related tools at " + width,
    async ({ app, page }) => {
      await page.setViewportSize({ width, height: 720 });
      await app.open("/tokens");
      if (width === 320) await app.button("Open menu").click();
      const nav = page.getByRole("navigation", {
        name: "Workspace",
        exact: true,
      });
      await expect(nav).toBeVisible();
      if (process.env.BROWSER_ARTIFACTS)
        await page.screenshot({
          path: process.env.BROWSER_ARTIFACTS + "/sidebar-" + width + ".png",
        });
      for (const [name, items] of Object.entries({
        Workspace: ["Overview", "Playground", "Logs", "Jobs"],
        Gateway: ["Provider accounts", "Models", "Aliases", "Caching"],
        "Access & spend": ["API tokens", "Budgets"],
      })) {
        const group = nav.getByRole("group", { name, exact: true });
        await expect(group.getByRole("link")).toHaveText(items);
        for (const link of await group.getByRole("link").all())
          await expect(link).toBeInViewport({ ratio: 1 });
      }
      await expect(nav.locator('a[aria-current="page"]')).toHaveText(
        "API tokens",
      );
      await nav.getByRole("link", { name: "Budgets" }).click();
      await expect(page).toHaveURL(/\/budgets$/);
      await expect(page.getByRole("dialog")).toHaveCount(0);
    },
  );
}
test("billing navigation shows only available groups", async ({
  app,
  page,
}) => {
  app.setRole("billing");
  await app.account("workspaces");
  const nav = page.getByRole("navigation", {
    name: "Organization",
    exact: true,
  });
  await expect(
    nav.getByRole("group", { name: "Organization" }).getByRole("link"),
  ).toHaveText(["Workspaces", "Members"]);
  await expect(
    nav.getByRole("group", { name: "Monitoring" }).getByRole("link"),
  ).toHaveText(["Activity", "Budgets"]);
  await expect(nav.getByRole("group")).toHaveCount(2);
});
