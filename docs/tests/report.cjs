const fs = require("node:fs");
const path = require("node:path");
const { createCoverageMap } = require("istanbul-lib-coverage");
const { createContext } = require("istanbul-lib-report");
const reports = require("istanbul-reports");

const coverageMap = createCoverageMap({});
const projectRoot = path.resolve(__dirname, "../..");
const input = path.join(projectRoot, "artifacts/docs-playwright");
for (const file of fs.globSync("*/browser.json", { cwd: input })) {
  coverageMap.merge(
    JSON.parse(fs.readFileSync(path.join(input, file), "utf8")),
  );
}
if (!coverageMap.files().length) throw new Error("No docs coverage collected");
coverageMap.merge(
  JSON.parse(
    fs.readFileSync(
      path.join(projectRoot, "artifacts/docs-node/coverage-final.json"),
      "utf8",
    ),
  ),
);
const context = createContext({
  dir: path.join(projectRoot, "reports"),
  coverageMap,
});
reports.create("text").execute(context);
reports.create("lcovonly", { projectRoot, file: "docs.info" }).execute(context);
