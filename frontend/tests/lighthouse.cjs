const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const reports = path.join(root, ".lighthouseci");
const destination = process.env.LIGHTHOUSE_REPORT_DIR
  ? path.resolve(process.env.LIGHTHOUSE_REPORT_DIR)
  : path.join(root, "diagnostics", "lighthouse");
const cli = path.join(root, "node_modules", ".bin", "lhci");
const args = process.argv.slice(2);
const categoryArgs = args.filter(
  (arg) => arg.startsWith("--categories=") || arg.startsWith("--category="),
);
if (
  categoryArgs.length > 1 ||
  args.some((arg) => arg.startsWith("--") && !categoryArgs.includes(arg))
) {
  throw new Error(
    "Use at most one --categories=performance,accessibility option",
  );
}
const requestedCategories = categoryArgs[0]?.split("=", 2)[1];
const categories =
  requestedCategories && requestedCategories !== "all"
    ? requestedCategories.split(",")
    : [];
if (categories.some((category) => !/^[a-z][a-z0-9-]*$/.test(category))) {
  throw new Error("Invalid Lighthouse category ID");
}
const supplied = args.filter((arg) => !categoryArgs.includes(arg));
const targets = supplied.length
  ? supplied.map((target) => new URL(target).href)
  : ["overview", "playground"].map(
      (page) =>
        `${process.env.LIGHTHOUSE_ORIGIN}/o/${process.env.LIGHTHOUSE_ORGANIZATION}/w/${process.env.LIGHTHOUSE_WORKSPACE}/${page}`,
    );
for (const target of targets) {
  if (!["http:", "https:"].includes(new URL(target).protocol)) {
    throw new Error(`Unsupported Lighthouse URL: ${target}`);
  }
}
const environment = {
  ...process.env,
  LIGHTHOUSE_URLS: JSON.stringify(targets),
  LIGHTHOUSE_CATEGORIES: JSON.stringify(categories),
};
if (supplied.length) {
  delete environment.LIGHTHOUSE_COOKIE;
  delete environment.LIGHTHOUSE_COOKIE_NAME;
  delete environment.LIGHTHOUSE_ORIGIN;
  delete environment.LIGHTHOUSE_ORGANIZATION;
  delete environment.LIGHTHOUSE_WORKSPACE;
} else if (!environment.LIGHTHOUSE_COOKIE || !environment.LIGHTHOUSE_ORIGIN) {
  throw new Error("CI Lighthouse needs an authenticated local test session");
}

function run(args, device) {
  const result = spawnSync(cli, args, {
    cwd: root,
    env: { ...environment, LIGHTHOUSE_DEVICE: device },
    stdio: "inherit",
    timeout: 240000,
  });
  if (result.error) throw result.error;
  if (result.status !== 0)
    throw new Error(`Lighthouse CI ${args[0]} failed: ${result.status}`);
}

function verifyReports() {
  const files = fs
    .readdirSync(reports)
    .filter((name) => /^lhr-.*\.json$/.test(name));
  const seen = new Map();
  const requiredCategories = categories.length
    ? categories
    : [
        "performance",
        "accessibility",
        "best-practices",
        "seo",
        "agentic-browsing",
      ];
  for (const file of files) {
    const report = JSON.parse(
      fs.readFileSync(path.join(reports, file), "utf8"),
    );
    if (!targets.includes(report.requestedUrl)) {
      throw new Error(
        `Unexpected Lighthouse report URL: ${report.requestedUrl}`,
      );
    }
    if (
      environment.LIGHTHOUSE_COOKIE &&
      report.finalUrl !== report.requestedUrl
    ) {
      throw new Error(`Authenticated page redirected: ${report.finalUrl}`);
    }
    if (
      !report.categories ||
      !Object.keys(report.categories).length ||
      requiredCategories.some((category) => !report.categories[category])
    ) {
      throw new Error(`Missing requested Lighthouse categories in ${file}`);
    }
    seen.set(report.requestedUrl, (seen.get(report.requestedUrl) || 0) + 1);
    console.log(
      `${report.finalUrl}: ${Object.entries(report.categories)
        .map(([name, result]) => `${name} ${result.score}`)
        .join(", ")}`,
    );
  }
  for (const target of targets) {
    if (seen.get(target) !== 3) {
      throw new Error(
        `Expected three reports for ${target}, got ${seen.get(target) || 0}`,
      );
    }
  }
}

for (const device of ["mobile", "desktop"]) {
  try {
    run(["collect", "--config=lighthouserc.cjs"], device);
    verifyReports();
    if (!supplied.length) run(["assert", "--config=lighthouserc.cjs"], device);
  } finally {
    if (fs.existsSync(reports)) {
      const output = path.join(destination, device);
      fs.rmSync(output, { recursive: true, force: true });
      fs.mkdirSync(output, { recursive: true });
      fs.cpSync(reports, output, { recursive: true });
    }
  }
}
