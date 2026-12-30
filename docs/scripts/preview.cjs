const fs = require("node:fs");
const path = require("node:path");
const express = require("express");
const compression = require("compression");

module.exports = function createPreview(root, baseUrl) {
  const app = express();
  app.disable("x-powered-by");
  app.use(compression());
  app.get("/", (_, res) => res.redirect(baseUrl));
  // The discovery files describe a single build and change together.
  for (const name of [
    "robots.txt",
    "llms.txt",
    "llms-full.txt",
    "ai-catalog.json",
  ]) {
    const text = fs.readFileSync(path.join(root, name), "utf8");
    const prefix = name.endsWith(".json") ? "/.well-known/" : "/";
    app.get([prefix + name, baseUrl + name], (_, res) => {
      res.type(path.extname(name)).send(text);
    });
  }
  app.use(
    baseUrl + "assets",
    express.static(path.join(root, "assets"), {
      maxAge: "1y",
      immutable: true,
    }),
  );
  app.use(baseUrl, express.static(root));
  return app;
};
