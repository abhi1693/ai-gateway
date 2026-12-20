const { choose: pickOption } = require("./combobox.cjs");
// Run via scripts/test-postgres.sh --browser after building the static export.
const { chromium } = require("playwright");
const checkPageSpacing = require("./page-spacing.cjs");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

function file(name, url) {
  const [prefix, data] = url.split(",");
  return {
    name,
    mimeType: prefix.slice(5, -7),
    buffer: Buffer.from(data, "base64"),
  };
}

async function run({
  origin,
  workspace,
  cookies,
  model,
  source,
  logo,
  style,
  mask,
  animated,
  animatedWebp,
  result,
}) {
  const site = origin + "/w/" + workspace;
  const browser = await chromium.launch({ headless: true, channel: "chrome" });
  const context = await browser.newContext({
    viewport: { width: 1366, height: 900 },
  });
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  await context.addCookies(
    Object.entries(cookies).map(([name, value]) => ({
      name,
      value,
      url: origin,
      httpOnly: true,
      sameSite: "Lax",
    })),
  );
  const p = await context.newPage();
  p.setDefaultTimeout(10000);
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  const get = (role, name) => p.getByRole(role, { name, exact: true });
  const button = (name) => get("button", name);
  const select = (name, value) => pickOption(get("combobox", name), value);
  const upload = (input, files) =>
    p.getByLabel("Choose " + input, { exact: true }).setInputFiles(files);
  const preview = (name) => get("img", name + " preview");
  const capture = async (name, width) => {
    await p.setViewportSize({ width, height: 900 });
    await p.evaluate(() => document.fonts.ready);
    await checkPageSpacing(p, name);
    await p.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
    assert(
      await p.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
    );
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/" + name + ".png",
        fullPage: true,
      });
  };
  try {
    await p.goto(site + "/routes/art");
    await p.getByLabel("Simulate image output").check();
    await p.getByLabel("Edit a source image").check();
    await p.getByLabel("Use an edit mask").check();
    const protect = get("checkbox", "Keep unmasked pixels unchanged");
    assert(await protect.isDisabled());
    await p.getByLabel("Reference images", { exact: true }).fill("2");
    await select("Image size", "1536x864");
    await select("Image quality", "low");
    await protect.check();
    await button("Simulate").click();
    const waitForTarget = async (name) => {
      const target = get("combobox", "Target");
      await p
        .locator(
          ".pg-model .combo-input[data-value=" + JSON.stringify(name) + "]",
        )
        .waitFor();
      assert.equal(await target.inputValue(), name);
    };
    const open = get("link", "Create image with this route");
    await open.waitFor();
    await capture("simulation", 1366);
    await open.click();
    await get("button", "Add source image").waitFor();
    await waitForTarget("route/art");
    assert.equal(
      await get("combobox", "Output format").getAttribute("data-value"),
      "image",
    );
    assert.equal(
      await get("combobox", "Image size").getAttribute("data-value"),
      "1536x864",
    );
    assert.equal(
      await get("combobox", "Image quality").getAttribute("data-value"),
      "low",
    );
    await get("textbox", "Prompt").fill("Replace the badge with reference 1.");
    await p
      .getByText(/Source image · 2 references · PNG mask · Pixel protection/)
      .waitFor();
    assert(await button("Send message").isDisabled());
    const poster = file("poster.png", source),
      logofile = file("logo.webp", logo),
      palette = file("palette.jpg", style);
    const alpha = file("mask.png", mask);
    for (const animation of [
      file("moving.png", animated),
      file("moving.webp", animatedWebp),
    ]) {
      await upload("source image", animation);
      await p.getByText(/Animated images are unsupported/).waitFor();
      assert(await button("Send message").isDisabled());
      await button("Keep current selection").click();
    }
    await upload("source image", logofile);
    await preview("Source image").waitFor();
    assert(await button("Add edit mask").isDisabled());
    await upload("source image", poster);
    await p.getByText("poster.png", { exact: true }).waitFor();
    await button("Preview source image").click();
    await get("dialog", "Source image").waitFor();
    await button("Close preview").click();
    await get("dialog", "Source image").waitFor({ state: "hidden" });
    await upload("reference images", [palette, logofile, palette]);
    await preview("Reference 3").waitFor();
    await button("Remove reference 2").click();
    await preview("Reference 3").waitFor({ state: "detached" });
    await upload("reference 1", logofile);
    await p.getByText("logo.webp", { exact: true }).waitFor();
    assert.equal(await preview("Reference 1").getAttribute("src"), logo);
    assert.equal(await preview("Reference 2").getAttribute("src"), style);
    await upload("edit mask", poster);
    await p.getByRole("alert").filter({ hasText: "transparent" }).waitFor();
    assert(await button("Send message").isDisabled());
    await upload("edit mask", alpha);
    await preview("Edit mask").waitFor();
    assert(await protect.isChecked());
    assert(await button("Send message").isEnabled());
    await protect.uncheck();
    await select("Image size", "1024x1024");
    await protect.check();
    assert(await get("combobox", "Image size").isDisabled());
    assert.equal(
      await get("combobox", "Image size").getAttribute("data-value"),
      "1536x864",
    );
    await protect.uncheck();
    assert.equal(
      await get("combobox", "Image size").getAttribute("data-value"),
      "1024x1024",
    );
    await button("Remove edit mask").click();
    assert(await button("Send message").isDisabled());
    await button("Use different inputs").click();
    assert(await button("Send message").isEnabled());
    await upload("edit mask", alpha);
    await preview("Edit mask").waitFor();
    await upload("edit mask", file("replacement.png", mask));
    await p.getByText("replacement.png", { exact: true }).waitFor();
    await upload("reference images", [poster, poster, poster]);
    await p.getByText(/Use up to 6 files/).waitFor();
    await button("Keep current selection").click();
    await upload("reference 1", {
      name: "broken.png",
      mimeType: "image/png",
      buffer: Buffer.from("broken"),
    });
    await p.getByText(/does not match/).waitFor();
    assert.equal(await preview("Reference 1").getAttribute("src"), logo);
    await button("Keep current selection").click();
    await button("Remove source image and mask").click();
    assert.equal(await preview("Reference 1").getAttribute("src"), logo);
    await upload("source image", poster);
    await preview("Source image").waitFor();
    await upload("edit mask", alpha);
    await preview("Edit mask").waitFor();
    await select("Target", "route/plain");
    await p.getByText(/cannot use a mask/).waitFor();
    assert(await button("Send message").isDisabled());
    await select("Target", "route/art");
    await select("Image size", "1536x864");
    await select("Image quality", "low");
    await protect.check();
    await capture("edit", 1366);
    await capture("edit-mobile", 360);
    await capture("edit-small", 320);
    await button("Send message").click();
    await p.waitForURL(/\/playground\?chat=[a-f0-9]{32}$/);
    const image = get("img", "Generated image 1");
    await image.waitFor();
    await p.getByText("Unmasked pixels preserved").waitFor();
    for (const file of ["poster.png", "logo.webp", "palette.jpg", "mask.png"])
      await p.getByText(file).first().waitFor();
    assert.equal(
      await image.getAttribute("src"),
      "data:image/png;base64," + result,
    );
    const [download] = await Promise.all([
      p.waitForEvent("download"),
      get("link", "Download PNG").click(),
    ]);
    assert(
      readFileSync(await download.path()).equals(Buffer.from(result, "base64")),
    );
    await capture("edited-result", 1366);
    await capture("edited-result-phone", 360);
    await button("Edit image").click();
    await preview("Source image").waitFor();
    assert.equal(
      await preview("Source image").getAttribute("src"),
      "data:image/png;base64," + result,
    );
    assert.equal(await get("textbox", "Prompt").inputValue(), "");
    await waitForTarget("route/art");
    assert(await button("Send message").isDisabled());
    await upload("reference images", [logofile, palette]);
    await preview("Reference 2").waitFor();
    await get("textbox", "Prompt").fill("Refine the badge.");
    assert(await button("Send message").isEnabled());
    assert(!p.url().includes("data:"));
    await p.setViewportSize({ width: 1366, height: 900 });
    for (const [action, id] of [
      ["Create image", "provider/one/" + model],
      ["Create image with pool", "pool/studio/" + model],
    ]) {
      await p.goto(site + "/models?provider=one");
      await get("link", model).click();
      await get("link", action).waitFor();
      await p
        .getByText(/Pixel protection/)
        .first()
        .waitFor();
      if (id.startsWith("provider/")) await capture("model", 1366);
      await get("link", action).click();
      await button("Add reference images").waitFor();
      await waitForTarget(id);
    }
    // Only accounts in this workspace may satisfy the mask and image filters.
    await p.goto(site + "/models");
    await select("Availability", "workspace");
    await select("Model task", "image");
    await button("Filters").click();
    await select("Capability", "mask");
    await p.getByText("2 enabled", { exact: true }).waitFor();
    await get("heading", "1 model").waitFor();
    await capture("catalog-enabled", 1366);
    await get("link", "GPT Image 2.5 Flare").click();
    const listing = p.locator(".catalog-listed");
    await listing.getByRole("link", { name: "one", exact: true }).waitFor();
    await listing.getByRole("link", { name: "two", exact: true }).waitFor();
    await capture("catalog-accounts", 1366);
    const one = listing.locator("div").filter({ has: get("link", "one") });
    await one.getByRole("link", { name: "Open Playground" }).click();
    await button("Add reference images").waitFor();
    await waitForTarget("provider/one/" + model);
    assert.equal(
      await get("combobox", "Output format").getAttribute("data-value"),
      "image",
    );
    assert(await button("Send message").isDisabled());
    await p.goto(site + "/models?provider=one");
    await get("link", model).click();
    await get("link", "Model specifications").click();
    await get("heading", "GPT Image 2.5 Flare").waitFor();
    await listing.getByRole("link", { name: "two", exact: true }).click();
    await get("heading", model).waitFor();
    assert.equal(await get("link", "Model specifications").count(), 1);
    for (const [path, scope] of [
      ["/providers/connections/provider-one", "provider/one"],
      ["/pools/studio", "pool/studio"],
    ]) {
      await p.goto(site + path);
      await get("link", "Open Playground").waitFor();
      await capture(scope.split("/")[0], 1366);
      await get("link", "Open Playground").click();
      await p.getByText("Models from " + scope, { exact: true }).waitFor();
      await select("Output format", "image");
      await get("combobox", "Target").click();
      const choices = get("listbox", "Target options").getByRole("option");
      await get("option", scope + "/" + model).waitFor();
      assert.deepEqual(await choices.allTextContents(), [scope + "/" + model]);
      await get("option", scope + "/" + model).click();
      await button("Add reference images").waitFor();
      await upload("source image", poster);
      await preview("Source image").waitFor();
      await button("Show all targets").click();
      await preview("Source image").waitFor();
      assert(await button("Send message").isDisabled());
    }
    await p.goto(
      site + "/playground?imageTarget=provider%2Fnetwork%2Fvendor%2Fphoto",
    );
    await select("Image aspect ratio", "16:9");
    await get("textbox", "Prompt").fill("Edit this poster.");
    await upload("source image", poster);
    await preview("Source image").waitFor();
    assert.equal(await button("Add edit mask").count(), 0);
    await p.getByText("Masks are unavailable for this target.").waitFor();
    await upload("reference images", [palette, logofile, poster]);
    await p.getByText(/Too many images for this target/).waitFor();
    assert(await button("Send message").isDisabled());
    await button("Remove reference 3").click();
    await p.getByText(/3 \/ 3 files/).waitFor();
    assert(await button("Send message").isEnabled());
    assert(await button("Add reference images").isDisabled());
    await capture("ratio", 360);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, (await p.locator("body").innerText()).slice(-1300));
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/failure.png",
        fullPage: true,
      });
    throw error;
  } finally {
    await browser.close();
  }
}

run(JSON.parse(readFileSync(0, "utf8"))).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
