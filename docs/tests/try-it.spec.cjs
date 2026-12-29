const { test, expect } = require("@playwright/test");
const origin = "https://gateway.example.org:9443";
async function open(page, path = "") {
  await page.goto("./api-reference/" + path);
  await page.getByRole("button", { name: /^Server:/ }).click();
  await page.getByLabel("Custom server URL").fill(origin);
  await page.getByRole("button", { name: "Apply" }).click();
  await page.getByRole("button", { name: "Try it" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(origin + "/v1/");
  await dialog.getByLabel("API token", { exact: true }).fill("test-credential");
  return dialog;
}
const send = (dialog) =>
  dialog.getByRole("button", { name: "Send request" }).click();
test("overview reuses the token until explicitly cleared", async ({ page }) => {
  const requests = [];
  await page.route(origin + "/**", (route) => {
    requests.push(route.request());
    return route.fulfill({
      json: { object: "list", data: [{ id: "embed-small" }] },
    });
  });
  const dialog = await open(page);
  expect(requests).toHaveLength(0);
  await dialog.getByRole("button", { name: "purpose: chat" }).click();
  await dialog.getByRole("menuitemradio", { name: "embedding" }).click();
  expect(requests).toHaveLength(0);
  await send(dialog);
  await expect(dialog).toContainText("embed-small");
  await expect(dialog).toContainText("200");
  expect(requests).toHaveLength(1);
  expect(requests[0].url()).toBe(origin + "/v1/models?purpose=embedding");
  expect(requests[0].headers().authorization).toBe("Bearer test-credential");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", { name: "Try it" })).toBeFocused();
  await page.getByRole("button", { name: "Try it" }).click();
  const token = dialog.getByLabel("API token", { exact: true });
  await expect(token).toHaveValue("test-credential");
  await send(dialog);
  await expect(dialog).toContainText("embed-small");
  expect(requests[1].headers().authorization).toBe("Bearer test-credential");
  await dialog.getByRole("button", { name: "Clear token" }).click();
  await expect(token).toHaveValue("");
  await page.reload();
  await page.getByRole("button", { name: "Try it" }).click();
  await expect(dialog.getByLabel("API token", { exact: true })).toHaveValue("");
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage])),
  ).not.toContain("test-credential");
});
test("edit JSON before sending and inspect a gateway error on mobile", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  const calls = [];
  await page.route(origin + "/**", (route) => {
    calls.push(route.request().postDataJSON());
    return route.fulfill({
      status: 401,
      json: { error: { code: "invalid_api_key" } },
    });
  });
  const dialog = await open(page, "chat/create-chat-completion/");
  const body = dialog.getByLabel("Request body");
  await expect(body).toHaveValue(/research/);
  await body.fill("{");
  await send(dialog);
  await expect(dialog.getByRole("alert")).toContainText("JSON");
  expect(calls).toHaveLength(0);
  const data = {
    model: "custom",
    messages: [{ role: "user", content: "Hello" }],
  };
  await body.fill(JSON.stringify(data));
  await send(dialog);
  await expect(dialog).toContainText("401");
  await expect(dialog).toContainText("invalid_api_key");
  expect(calls).toEqual([data]);
  expect(await dialog.evaluate((d) => d.scrollWidth <= d.clientWidth)).toBe(
    true,
  );
});
test("delete requires confirmation and keeps path values in their segment", async ({
  page,
}) => {
  const calls = [];
  await page.route(origin + "/**", (route) => {
    calls.push([route.request().method(), route.request().url()]);
    return route.fulfill({ json: { deleted: true } });
  });
  const dialog = await open(page, "files/delete-input-file/");
  await dialog.getByLabel("file_id").fill("file-123?x=y");
  await send(dialog);
  expect(calls).toHaveLength(0);
  await dialog.getByRole("checkbox").check();
  await send(dialog);
  await expect(dialog).toContainText("deleted");
  expect(calls).toEqual([["DELETE", origin + "/v1/files/file-123%3Fx%3Dy"]]);
});
test("file upload uses multipart and returns a download", async ({ page }) => {
  let upload;
  await page.route(origin + "/**", (route) => {
    upload = route.request().postDataBuffer().toString();
    return route.fulfill({ json: { text: "hello" } });
  });
  const dialog = await open(page, "audio/transcribe-audio/");
  await dialog.getByLabel("model").fill("voice");
  await dialog.getByLabel("file", { exact: true }).setInputFiles({
    name: "speech.wav",
    mimeType: "audio/wav",
    buffer: Buffer.from("sample"),
  });
  await send(dialog);
  await expect(dialog).toContainText("hello");
  expect(upload).toContain('filename="speech.wav"');
  expect(upload).toContain("voice");
  await page.route(origin + "/v1/audio/speech", (route) =>
    route.fulfill({ contentType: "audio/mpeg", body: "mp3" }),
  );
  await page.goto("./api-reference/audio/generate-speech/");
  await page.getByRole("button", { name: "Try it" }).click();
  await dialog.getByLabel("API token", { exact: true }).fill("test");
  await dialog
    .getByLabel("Request body")
    .fill('{"model":"voice","voice":"alloy","input":"Hello"}');
  await send(dialog);
  await expect(dialog.getByRole("link", { name: /Download/ })).toBeVisible();
});
test("network failure can be retried and a long request stopped", async ({
  page,
}) => {
  await page.route(origin + "/**", (route) => route.abort());
  const dialog = await open(page, "models/list-models/");
  await send(dialog);
  await expect(dialog.getByRole("alert")).toContainText("server");
  await page.route(origin + "/**", () => {});
  await send(dialog);
  await dialog.getByRole("button", { name: "Stop" }).click();
  await expect(
    dialog.getByRole("button", { name: "Send request" }),
  ).toBeEnabled();
});

test("job requests send optional headers and display event streams", async ({
  page,
}) => {
  let key;
  await page.route(origin + "/**", (route) => {
    key = route.request().headers()["idempotency-key"];
    return route.fulfill({ status: 202, json: { id: "example-id" } });
  });
  const dialog = await open(page, "jobs/create-job/");
  await dialog.getByLabel("Idempotency-Key").fill("sample-key");
  await send(dialog);
  await expect(dialog).toContainText("example-id");
  expect(key).toBe("sample-key");
  await page.route(origin + "/v1/jobs/example-id/events", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: 'event: status\ndata: {"status":"succeeded"}\n\n',
    }),
  );
  await page.goto("./api-reference/jobs/watch-job-events/");
  await page.getByRole("button", { name: "Try it" }).click();
  await dialog.getByLabel("API token", { exact: true }).fill("test");
  await dialog.getByLabel("job_id").fill("example-id");
  await send(dialog);
  await expect(dialog.locator("pre")).toContainText("event: status");
  await expect(dialog.locator("pre")).toContainText("succeeded");
});

test("tokens survive navigation and reload only in this tab and for the chosen server", async ({
  page,
  context,
}) => {
  const dialog = await open(page);
  const token = dialog.getByLabel("API token", { exact: true });
  const launch = page.getByRole("button", { name: "Try it" });
  await page.goto("./api-reference/chat/create-chat-completion/");
  await launch.click();
  await expect(token).toHaveValue("test-credential");
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(
    "test-credential",
  );
  const other = await context.newPage();
  await other.goto(page.url());
  await other.getByRole("button", { name: "Try it" }).click();
  await expect(other.getByRole("dialog")).toContainText(origin);
  await expect(other.getByLabel("API token", { exact: true })).toHaveValue("");
  await other.close();

  async function switchServer(url) {
    await dialog.getByRole("button", { name: "Close" }).click();
    await page.getByRole("button", { name: /^Server:/ }).click();
    await page.getByLabel("Custom server URL").fill(url);
    await page.getByRole("button", { name: "Apply" }).click();
    await launch.click();
    await expect(dialog).toContainText(url + "/v1/");
  }
  await switchServer("https://gateway.example.org:9444");
  await expect(token).toHaveValue("");
  await token.fill("different-token");
  await switchServer(origin);
  await expect(token).toHaveValue("test-credential");
  await token.fill("replacement");
  await page.reload();
  await launch.click();
  await expect(token).toHaveValue("replacement");
});
