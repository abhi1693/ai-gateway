const { token } = require("./app-data.ts");
const { capabilities, target, targetName } = require("./playground-data.ts");
const base = "**/api/workspace/playground";
const path = "/playground";
const ready = path + "?target=" + encodeURIComponent(targetName);
const prompt = (page) =>
  page.getByRole("textbox", { name: "Prompt", exact: true });
async function prepare({ app, page }) {
  app.data.tokens = [token()];
  await page.route(base + "/targets?*", (route) =>
    route.fulfill({ json: [target] }),
  );
  await page.route(base + "/capabilities?*", (route) =>
    route.fulfill({ json: capabilities() }),
  );
}

module.exports = { prepare, base, prompt, ready, path };
