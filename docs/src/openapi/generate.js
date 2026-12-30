const { randomUUID } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "../../content/operations");
const contract = path.resolve(__dirname, "../../static/inference.openapi.json");

const slug = (name) => name.toLowerCase().replaceAll(" ", "-");

function publish(dest, content) {
  try {
    if (fs.readFileSync(dest, "utf8") === content) return;
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  const temp = dest + "." + randomUUID();
  fs.writeFileSync(temp, content, { flag: "wx" });
  try {
    fs.renameSync(temp, dest);
  } finally {
    fs.rmSync(temp, { force: true });
  }
}

function generate() {
  const spec = JSON.parse(fs.readFileSync(contract, "utf8"));

  const files = new Map();
  const groups = Object.fromEntries(spec.tags.map(({ name }) => [name, []]));
  for (const [route, methods] of Object.entries(spec.paths)) {
    if (!route.startsWith("/v1/"))
      throw new Error("Unexpected inference path " + route);
    for (const [verb, operation] of Object.entries(methods)) {
      const id = operation.operationId;
      if (!/^[a-z][a-zA-Z0-9]*$/.test(id ?? "") || files.has(id + ".mdx"))
        throw new Error(
          "Missing, invalid or duplicate OpenAPI operationId for " + route,
        );
      const {
        summary: title,
        description,
        tags: [group],
      } = operation;
      const method = verb.toUpperCase();
      const url = "/api-reference/" + slug(group) + "/" + slug(title) + "/";
      groups[group].push({ id, method, route, url, title });
      const front = {
        title,
        slug: url,
        description: description || method + " " + route,
        sidebar_label: title,
        sidebar_class_name: "operation-" + method,
        hide_table_of_contents: true,
        hide_title: true,
      };
      files.set(
        id + ".mdx",
        [
          "---",
          ...Object.entries(front).map(
            ([k, v]) => k + ": " + JSON.stringify(v),
          ),
          "---",
          'import Operation from "@site/src/openapi/Operation";',
          'import data from "./' + id + '.json";',
          "",
          "<Operation data={data} />",
          "",
        ].join("\n"),
      );
      files.set(
        id + ".json",
        JSON.stringify({ ...operation, description, method, route, title }),
      );
    }
  }

  files.set("groups.json", JSON.stringify(groups));
  fs.mkdirSync(root, { recursive: true });
  for (const [name, content] of files) {
    publish(path.join(root, name), content);
  }
  // Remove operations dropped from the export on the next build.
  for (const name of fs.readdirSync(root)) {
    if (!files.has(name) && /^[a-zA-Z0-9]+\.(mdx|json)$/.test(name))
      fs.unlinkSync(path.join(root, name));
  }
}

module.exports = generate;
