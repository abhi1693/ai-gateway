const { existsSync } = require("node:fs");

const origin = process.env.LIGHTHOUSE_ORIGIN;
const organization = process.env.LIGHTHOUSE_ORGANIZATION;
const workspace = process.env.LIGHTHOUSE_WORKSPACE;
const device = process.env.LIGHTHOUSE_DEVICE;
const categories = JSON.parse(process.env.LIGHTHOUSE_CATEGORIES || "[]");
if (!["mobile", "desktop"].includes(device)) {
  throw new Error("LIGHTHOUSE_DEVICE must be mobile or desktop");
}
if (
  !Array.isArray(categories) ||
  categories.some((category) => typeof category !== "string")
) {
  throw new Error("Invalid Lighthouse category selection");
}
const authenticated = Boolean(process.env.LIGHTHOUSE_COOKIE);
const requiredCategories = [
  "performance",
  "accessibility",
  "best-practices",
  "seo",
  "agentic-browsing",
];
const urls = process.env.LIGHTHOUSE_URLS
  ? JSON.parse(process.env.LIGHTHOUSE_URLS)
  : ["overview", "playground"].map(
      (page) => `${origin}/o/${organization}/w/${workspace}/${page}`,
    );
if (
  !Array.isArray(urls) ||
  !urls.length ||
  urls.some((url) => !/^https?:\/\//.test(url))
) {
  throw new Error("Pass one or more HTTP(S) URLs to Lighthouse");
}
if (
  authenticated &&
  (!origin ||
    !/^[a-f0-9]{32}$/.test(organization || "") ||
    !/^[a-f0-9]{32}$/.test(workspace || ""))
) {
  throw new Error(
    "Authenticated audits require a local origin, organization ID and workspace ID",
  );
}

const chrome = [
  process.env.CHROME_PATH,
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
].find((candidate) => candidate && existsSync(candidate));
if (!chrome) throw new Error("Chrome or Chromium is required for Lighthouse");

module.exports = {
  ci: {
    collect: {
      url: urls.map((address) => new URL(address).href),
      numberOfRuns: 3,
      chromePath: chrome,
      ...(authenticated
        ? {
            puppeteerScript: "./tests/lighthouse-login.cjs",
            puppeteerLaunchOptions: {
              executablePath: chrome,
              headless: true,
              args: ["--no-sandbox", "--disable-dev-shm-usage"],
            },
          }
        : {}),
      settings: {
        ...(device === "desktop" ? { preset: "desktop" } : {}),
        ...(categories.length || authenticated
          ? {
              onlyCategories: categories.length
                ? categories
                : requiredCategories,
            }
          : {}),
        disableStorageReset: true,
        ...(!authenticated
          ? {
              chromeFlags:
                "--headless=new --no-sandbox --disable-dev-shm-usage",
            }
          : {}),
      },
    },
    assert: {
      assertions: authenticated
        ? Object.fromEntries(
            Object.entries({
              "categories:performance": [
                "error",
                { minScore: 0.9, aggregationMethod: "median" },
              ],
              "categories:accessibility": [
                "error",
                { minScore: 1, aggregationMethod: "median" },
              ],
              "categories:best-practices": [
                "error",
                { minScore: 1, aggregationMethod: "median" },
              ],
              "categories:seo": [
                "error",
                { minScore: 1, aggregationMethod: "median" },
              ],
              "categories:agentic-browsing": [
                "error",
                { minScore: 1, aggregationMethod: "median" },
              ],
              "largest-contentful-paint": [
                "error",
                { maxNumericValue: 2500, aggregationMethod: "median" },
              ],
              "cumulative-layout-shift": [
                "error",
                { maxNumericValue: 0.1, aggregationMethod: "median" },
              ],
              "total-blocking-time": [
                "error",
                { maxNumericValue: 300, aggregationMethod: "median" },
              ],
            }).filter(
              ([audit]) =>
                !categories.length ||
                categories.includes(
                  audit.startsWith("categories:")
                    ? audit.slice(11)
                    : "performance",
                ),
            ),
          )
        : {},
    },
  },
};
