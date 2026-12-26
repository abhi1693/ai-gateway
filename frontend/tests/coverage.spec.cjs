const { test, expect } = require("@playwright/test");
const { watchDocumentChanges } = require("./coverage.cjs");

test("browser coverage keeps URL updates in the same sample and captures the old document before it is discarded", async ({
  page,
}) => {
  const session = await page.context().newCDPSession(page);
  await session.send("Profiler.enable");
  await session.send("Profiler.startPreciseCoverage", {
    callCount: true,
    detailed: true,
  });
  const samples = [];
  const stop = await watchDocumentChanges(page, session, async () => {
    const { result } = await session.send("Profiler.takePreciseCoverage");
    const first = result.find(
      (script) => script.url === "https://coverage.invalid/first",
    );
    if (first)
      samples.push(
        first.functions
          .filter((fn) => fn.ranges[0].count > 0)
          .map((fn) => fn.functionName),
      );
  });
  await page.route("https://coverage.invalid/**", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: route.request().url().endsWith("/first")
        ? `<!doctype html>
    <button onclick="update()">Update</button>
    <a href="/next">Continue</a>
    <script>
      function update() {
        history.replaceState(null, "", "?connected");
        finishUpdate();
      }
      function finishUpdate() {document.title="Updated";}
    </script>`
        : "<title>Next</title>",
    }),
  );
  await page.goto("https://coverage.invalid/first");
  await page.getByRole("button", { name: "Update" }).click();
  await expect(page).toHaveTitle("Updated");
  await page.getByRole("link", { name: "Continue" }).click();
  await expect(page).toHaveTitle("Next");
  await stop();
  await session.detach();
  expect(samples).toEqual([expect.arrayContaining(["update", "finishUpdate"])]);
});
