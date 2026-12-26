const { test, expect } = require("./screen.cjs");
const {
  approval,
  authorization,
  challenge,
  connected,
  waiting,
  error,
  oauthAccount,
} = require("./app-data.ts");

const connections = "/providers/connections";
const start = (provider) =>
  connections + "/add?provider=" + provider + "&method=oauth";
const login = "**/api/workspace/subscriptions/openai/login";
const poll = "**/api/workspace/device-logins/device-1";
const code = (page) => page.getByLabel("Authorization code", { exact: true });

async function beginDevice(page, app, provider = "openai") {
  const grok = provider === "xai";
  await page.clock.install();
  await page.route(grok ? "**/api/workspace/xai/xai/login" : login, (route) => {
    expect(route.request().headers()["x-csrf-token"]).toBe(app.data.csrf_token);
    expect(route.request().postDataJSON().revision).toBe(app.data.revision);
    return route.fulfill({ json: challenge });
  });
  await app.open(start(provider));
  await app
    .button(grok ? "Continue with Grok" : "Continue with ChatGPT")
    .click();
  await expect(page.getByText(challenge.code, { exact: true })).toBeVisible();
  await expect(
    page.getByRole("link", { name: grok ? "Open xAI" : "Open OpenAI" }),
  ).toHaveAttribute("href", challenge.verification_url);
}

test("device login retries a temporary failure and connects to the scoped account", async ({
  page,
  app,
}) => {
  await beginDevice(page, app);
  let checks = 0;
  await page.route(poll, (route) => {
    checks++;
    expect(route.request().method()).toBe("POST");
    if (checks === 1)
      return route.fulfill({
        status: 503,
        json: error("Temporarily unavailable"),
      });
    if (checks === 2) return route.fulfill({ json: waiting });
    app.data.subscriptions.push("openai");
    return route.fulfill({ json: connected });
  });
  await page.clock.fastForward(3000);
  await expect(app.error("Temporarily unavailable")).toBeVisible();
  await app.button("Check again").click();
  await page.clock.fastForward(3000);
  await expect.poll(() => checks).toBe(2);
  await expect(app.button("Cancel")).toBeEnabled();
  await app.snapshot();
  await page.clock.fastForward(3100);
  await expect(page).toHaveURL(/\/providers\/connections\/codex-openai$/);
  await expect(
    page.getByText("Provider connected.", { exact: true }),
  ).toBeVisible();
});

test("cancelling Grok leaves the draft editable and stops polling", async ({
  page,
  app,
}) => {
  await beginDevice(page, app, "xai");
  let calls = 0;
  await page.route("**/api/workspace/xai/device/device-1", (route) => {
    calls++;
    expect(route.request().method()).toBe("DELETE");
    return route.fulfill({ status: 204 });
  });
  await expect(page.getByText(/expires in 15 minutes/)).toHaveCount(0);
  await app.button("Cancel").click();
  await expect(app.button("Continue with Grok")).toBeEnabled();
  await page.clock.fastForward(5000);
  expect(calls).toBe(1);
});

test("OpenRouter invalid codes clear the input without losing the approval", async ({
  page,
  app,
}) => {
  await page.route("**/api/workspace/openrouter/openrouter/login", (route) =>
    route.fulfill({ json: approval }),
  );
  await app.open(start("openrouter"));
  await app.button("Continue with OpenRouter").click();
  await expect(code(page)).toHaveAttribute("type", "password");
  await page.route("**/api/workspace/openrouter/complete", (route) => {
    const body = route.request().postDataJSON();
    expect(body.attempt).toBe(approval.attempt);
    if (body.code === "wrong")
      return route.fulfill({ status: 422, json: error("Rejected") });
    expect(body.code).toBe("sample");
    app.data.providers.openrouter = oauthAccount("openrouter");
    return route.fulfill({ json: connected });
  });
  await code(page).fill("wrong");
  await app.button("Connect account").click();
  await expect(page.getByText(/Paste only the one-time/)).toBeVisible();
  await expect(code(page)).toHaveValue("");
  await app.snapshot();
  await code(page).fill(" sample ");
  await app.button("Connect account").click();
  await expect(page).toHaveURL(/\/connections\/provider-openrouter$/);
  await expect(
    page.getByText("Provider connected.", { exact: true }),
  ).toBeVisible();
});

test("expired device codes return to the form with the same preferences", async ({
  page,
  app,
}) => {
  const { choose } = require("./combobox.cjs");
  await page.clock.install();
  await app.open(start("openai"));
  const name = page.getByLabel("Account name", { exact: true });
  const begin = app.button("Continue with ChatGPT");
  await name.fill("codex");
  await expect(page.getByText(/name codex is reserved/)).toBeVisible();
  await name.fill("personal");
  await expect(page.getByText(/name is already in use/)).toBeVisible();
  await name.fill("team");
  await choose(
    page.getByRole("combobox", { name: "Recovery policy" }),
    "custom",
  );
  await choose(
    page.getByRole("combobox", { name: "Pause requests to" }),
    "connection",
  );
  await page.getByLabel("Initial cooldown (seconds)").fill("400");
  await begin.click();
  await expect(page.getByLabel("Maximum cooldown (seconds)")).toBeFocused();
  await page.getByLabel("Maximum cooldown (seconds)").fill("800");
  await page.route("**/subscriptions/team/login", (route) => {
    expect(route.request().postDataJSON().circuit_breaker).toEqual({
      scope: "connection",
      failure_threshold: 3,
      cooldown_seconds: 400,
      max_cooldown_seconds: 800,
      recovery_probes: 1,
      slow_call_ms: null,
    });
    return route.fulfill({ json: challenge });
  });
  await page.route(poll, (route) =>
    route.fulfill({ status: 409, json: error("Login expired") }),
  );
  await begin.click();
  await expect(page.getByText(/expires in 15 minutes/)).toBeVisible();
  await page.clock.fastForward(2600);
  await expect(app.error("Login expired")).toBeVisible();
  await expect(name).toHaveValue("team");
  await expect(page.getByLabel("Maximum cooldown (seconds)")).toHaveValue(
    "800",
  );
});

test("a network interruption pauses polling and a failed cancellation can be retried", async ({
  page,
  app,
}) => {
  await beginDevice(page, app);
  await page.route(poll, (route) => route.abort(), { times: 1 });
  await page.clock.fastForward(3000);
  await expect(app.error("Connection interrupted")).toBeVisible();
  const cancel = app.button("Cancel");
  await page.route(
    poll,
    (route) => route.fulfill({ status: 503, json: error("Service busy") }),
    { times: 1 },
  );
  await cancel.click();
  await expect(app.error("Could not cancel")).toBeVisible();
  await page.route(poll, (route) =>
    route.fulfill({ status: 404, json: error("Expired") }),
  );
  await app.snapshot();
  await Promise.all([page.waitForEvent("load"), cancel.click()]);
  await expect(app.button("Continue with ChatGPT")).toBeEnabled();
});

test("a provider outage or rejected request leaves start available", async ({
  page,
  app,
}) => {
  await app.open(start("openai"));
  const button = app.button("Continue with ChatGPT");
  await page.route(login, (route) => route.abort(), { times: 1 });
  await button.click();
  await expect(app.error("Could not reach AI Gateway")).toBeVisible();
  await page.route(login, (route) =>
    route.fulfill({ status: 429, json: error("Too many attempts") }),
  );
  await button.click();
  await expect(app.error("Too many attempts")).toBeVisible();
  await expect(button).toBeEnabled();
});

test("Grok polls its own endpoint and returns to sign-in on session expiry", async ({
  page,
  app,
}) => {
  await beginDevice(page, app, "xai");
  await page.route("**/xai/device/device-1", (route) =>
    route.fulfill({ status: 401, json: error("Login required") }),
  );
  await app.snapshot();
  await page.clock.fastForward(3000);
  await expect(page).toHaveURL("https://router.invalid/");
});

test("the Google project can only be changed when the account name is saved", async ({
  page,
  app,
}) => {
  app.data.providers.cloud = oauthAccount("gemini");
  await app.open(connections + "/provider-cloud/edit");
  const begin = app.button("Continue with Google");
  await begin.click();
  await expect(
    page.getByText("Enter the Google Cloud project ID to reauthorize."),
  ).toBeVisible();
  const name = page.getByLabel("Account name", { exact: true });
  const project = page.getByLabel("Google Cloud project ID");
  await name.fill("new-cloud");
  await expect(project).toBeDisabled();
  await expect(begin).toBeDisabled();
  await name.fill("cloud");
  await project.fill("cloud-123");
  await page.route("**/gemini/cloud/login", (route) => {
    const { project, preferences } = route.request().postDataJSON();
    expect(project).toBe("cloud-123");
    expect(preferences.revision).toBe(7);
    return route.fulfill({ json: authorization });
  });
  await page.route(authorization.url, (route) =>
    route.fulfill({ body: "Authorization", contentType: "text/html" }),
  );
  await app.snapshot();
  await begin.click();
  await expect(page).toHaveURL(authorization.url);
});

test("a subscription can be renamed without repeating the device sign-in", async ({
  page,
  app,
}) => {
  const { choose } = require("./combobox.cjs");
  await app.open(connections + "/codex-personal/edit");
  await page.getByLabel("Account name", { exact: true }).fill("office");
  await choose(page.getByRole("combobox", { name: "Recovery policy" }), "off");
  await page.route("**/api/workspace/connections/personal", (route) => {
    expect(route.request().method()).toBe("PATCH");
    expect(route.request().postDataJSON()).toMatchObject({
      revision: 7,
      name: "office",
      subscription: true,
      circuit_breaker: { enabled: false },
    });
    app.data.subscriptions = ["office"];
    return route.fulfill({ json: { revision: 8 } });
  });
  await app.snapshot();
  await app.button("Save changes").click();
  await expect(page).toHaveURL(/\/connections\/codex-office$/);
  await expect(
    page.getByText("Provider account renamed.", { exact: true }),
  ).toBeVisible();
});

test("reconnecting a subscription uses the saved routing name", async ({
  page,
  app,
}) => {
  await page.clock.install();
  await page.route("**/subscriptions/personal/login", (route) =>
    route.fulfill({ json: challenge }),
  );
  await page.route(poll, (route) => route.fulfill({ json: connected }));
  await app.open(connections + "/codex-personal/edit");
  await app.button("Continue with ChatGPT").click();
  await expect(page.getByText(challenge.code, { exact: true })).toBeVisible();
  await app.snapshot();
  await page.clock.fastForward(3000);
  await expect(page).toHaveURL(/\/connections\/codex-personal$/);
  await expect(
    page.getByText("Provider reconnected.", { exact: true }),
  ).toBeVisible();
});

test("OpenRouter cancellations return to the draft with video and circuit preferences intact", async ({
  page,
  app,
}) => {
  app.data.providers.studio = oauthAccount("openrouter");
  app.data.features.studio = { circuit_breaker: { enabled: false } };
  await app.open(connections + "/provider-studio/edit");
  const video = page.getByRole("checkbox", {
    name: "Enable text-to-video models",
  });
  await video.uncheck();
  await page.route("**/openrouter/studio/login", (route) => {
    expect(route.request().postDataJSON()).toMatchObject({
      video_generation: false,
      circuit_breaker: { enabled: false },
    });
    return route.fulfill({ json: approval });
  });
  for (const status of [204, 404]) {
    await app.button("Continue with OpenRouter").click();
    await expect(code(page)).toBeVisible();
    await page.route(
      "**/openrouter/cancel",
      (route) => {
        expect(route.request().postDataJSON()).toEqual({
          attempt: approval.attempt,
        });
        return route.fulfill({ status });
      },
      { times: 1 },
    );
    await app.button("Cancel").click();
    await expect(video).not.toBeChecked();
    await expect(video).toBeVisible();
  }
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0);
});

test("a failed OpenRouter approval closes without preserving a rejected code", async ({
  page,
  app,
}) => {
  await app.open(start("openrouter"));
  await page.route("**/openrouter/openrouter/login", (route) =>
    route.fulfill({ json: approval }),
  );
  const begin = app.button("Continue with OpenRouter");
  for (const status of [409, 0]) {
    await begin.click();
    await expect(code(page)).toHaveValue("");
    await code(page).fill("once");
    await page.route(
      "**/openrouter/complete",
      (route) =>
        status
          ? route.fulfill({ status, json: error("Attempt expired") })
          : route.abort(),
      { times: 1 },
    );
    await app.button("Connect account").click();
    await expect(
      app.error(status ? "Attempt expired" : "Connection interrupted"),
    ).toBeVisible();
    await expect(code(page)).toHaveCount(0);
  }
});

test("OpenRouter can redirect directly to the approval page without a paste step", async ({
  page,
  app,
}) => {
  await page.route("**/openrouter/openrouter/login", (route) =>
    route.fulfill({ json: authorization }),
  );
  await page.route(authorization.url, (route) =>
    route.fulfill({ body: "Approve", contentType: "text/html" }),
  );
  await app.open(start("openrouter"));
  await app.snapshot();
  await app.button("Continue with OpenRouter").click();
  await expect(page).toHaveURL(authorization.url);
});

test("an expired OpenRouter session returns to sign-in", async ({
  app,
  page,
}) => {
  await page.route("**/openrouter/openrouter/login", (route) =>
    route.fulfill({ json: approval }),
  );
  await page.route("**/openrouter/complete", (route) =>
    route.fulfill({ status: 401, json: error("Sign in again") }),
  );
  await app.open(start("openrouter"));
  await app.button("Continue with OpenRouter").click();
  await code(page).fill("expired");
  await app.button("Connect account").click();
  await expect(page).toHaveURL("https://router.invalid/");
  await expect(code(page)).toHaveCount(0);
});

test("OpenRouter reconnection submits the one-time code only once", async ({
  app,
  page,
}) => {
  app.data.providers.studio = oauthAccount("openrouter");
  await page.route("**/openrouter/studio/login", (route) =>
    route.fulfill({ json: approval }),
  );
  const pending = Promise.withResolvers();
  let completions = 0;
  await page.route("**/openrouter/complete", async (route) => {
    completions++;
    expect(route.request().postDataJSON()).toEqual({
      attempt: approval.attempt,
      code: "single",
    });
    await pending.promise;
    await route.fulfill({ json: connected });
  });
  await app.open(connections + "/provider-studio/edit");
  await app.button("Continue with OpenRouter").click();
  await code(page).fill("single");
  await app.button("Connect account").click();
  try {
    await expect(app.button("Connecting…")).toBeDisabled();
    await expect(app.button("Cancel")).toBeDisabled();
    await expect(code(page)).toHaveValue("");
    await code(page).evaluate((input) => input.form.requestSubmit());
    await expect(code(page)).toBeDisabled();
    await app.snapshot();
  } finally {
    pending.resolve();
  }
  await expect(page).toHaveURL(/\/connections\/provider-studio$/);
  await expect(
    page.getByText("Provider reconnected.", { exact: true }),
  ).toBeVisible();
  expect(completions).toBe(1);
});

for (const reconnect of [false, true]) {
  const name = reconnect ? "studio" : "openrouter";
  test(
    "interrupted navigation after approval preserves one confirmation for " +
      name,
    async ({ app, page }) => {
      if (reconnect) app.data.providers[name] = oauthAccount("openrouter");
      const detail = connections + "/provider-" + name;
      await page.route("**/openrouter/" + name + "/login", (route) =>
        route.fulfill({ json: approval }),
      );
      await page.route("**/openrouter/complete", (route) => {
        app.data.providers[name] = oauthAccount("openrouter");
        return route.fulfill({ json: connected });
      });
      await app.open(reconnect ? detail + "/edit" : start(name));
      await app.button("Continue with OpenRouter").click();
      await code(page).fill("once");
      // A 204 navigation leaves the submitting document in place.
      await page.route(
        "**" + detail,
        (route) => route.fulfill({ status: 204 }),
        { times: 1 },
      );
      const interrupted = page.waitForResponse(
        (response) =>
          response.url().endsWith(detail) && response.status() === 204,
      );
      await app.button("Connect account").click();
      await interrupted;
      await expect(code(page)).toHaveValue("");
      await expect(code(page)).toBeEnabled();
      await app.snapshot();
      await app.open(detail);
      const message = page.getByText(
        reconnect ? "Provider reconnected." : "Provider connected.",
        { exact: true },
      );
      await expect(message).toBeVisible();
      await page.reload();
      await expect(message).toHaveCount(0);
    },
  );
}

test("a blocked session redirect clears the submitted code and releases the form", async ({
  app,
  page,
}) => {
  await app.open(start("openrouter"));
  await page.route("**/openrouter/openrouter/login", (route) =>
    route.fulfill({ json: approval }),
  );
  await page.route("**/openrouter/complete", (route) =>
    route.fulfill({ status: 401, json: error("Sign in again") }),
  );
  await page.route("https://router.invalid/", (route) =>
    route.fulfill({ status: 204 }),
  );
  await app.button("Continue with OpenRouter").click();
  await code(page).fill("expired");
  const redirect = page.waitForRequest("https://router.invalid/");
  await app.button("Connect account").click();
  expect((await redirect).isNavigationRequest()).toBe(true);
  await expect(code(page)).toHaveValue("");
  await expect(app.button("Connect account")).toBeEnabled();
  await expect(app.error("Sign in again")).toHaveCount(0);
});

test("account suggestions skip names occupied by subscriptions, API accounts and managed providers", async ({
  app,
  page,
}) => {
  app.data.subscriptions.push("openai");
  app.data.providers["openai-2"] = oauthAccount("gemini");
  app.data.managed_accounts = ["openai-3"];
  await app.open(start("openai"));
  await expect(page.getByLabel("Account name", { exact: true })).toHaveValue(
    "openai-4",
  );
});
