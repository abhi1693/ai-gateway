// Verify the exported documents and their server render coverage together.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const report = fs.readFileSync(process.argv[2], "utf8");
const pages = fs
  .readdirSync(path.join(root, "src/app"), { recursive: true })
  .filter((file) => /(^|\/)page\.tsx$/.test(file));

assert(pages.includes("page.tsx"), "Missing sign-in route");
for (const page of pages) {
  const route = path.dirname(page).replace("[id]", "record");
  const document = route === "." ? "index" : route;
  const html = fs.readFileSync(
    path.join(root, "out", document + ".html"),
    "utf8",
  );
  assert.match(html, /<html lang="en"/, document);
  assert.match(html, /<title>AI Gateway<\/title>/, document);
}
for (const route of ["layout.tsx", "page.tsx", "jobs/[id]/page.tsx"]) {
  const source = "SF:frontend/src/app/" + route + "\n";
  const record = report
    .split("end_of_record")
    .find((part) => part.includes(source));
  assert(record, "Missing server render coverage for " + route);
  assert.match(record, /^DA:\d+,[1-9]/m, route);
}
console.log(
  "Verified",
  pages.length,
  "static routes and server rendering coverage",
);
