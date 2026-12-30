const path = require("node:path");
const { parseArgs } = require("node:util");
const express = require("express");
const compression = require("compression");
const { baseUrl } = require("../docusaurus.config");

const { values } = parseArgs({
  options: {
    host: { type: "string", default: "localhost" },
    port: { type: "string", default: "3000" },
    "no-open": { type: "boolean" },
  },
});
const root = path.resolve(__dirname, "../build");
const app = express();
app.disable("x-powered-by");
app.use(compression());
app.get("/", (_, res) => res.redirect(baseUrl));
for (const name of ["robots.txt", "llms.txt", "llms-full.txt"]) {
  app.get("/" + name, (_, res) => res.sendFile(name, { root }));
}
app.get("/.well-known/ai-catalog.json", (_, res) =>
  res.sendFile("ai-catalog.json", { root }),
);
app.use(
  baseUrl + "assets",
  express.static(path.join(root, "assets"), { maxAge: "1y", immutable: true }),
);
app.use(baseUrl, express.static(root));
const server = app.listen(Number(values.port), values.host, () => {
  console.log(
    "Serving AI Gateway docs at http://" +
      values.host +
      ":" +
      values.port +
      baseUrl,
  );
});

process.once("SIGTERM", () => server.close());
