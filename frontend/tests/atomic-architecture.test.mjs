import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const src = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const ui = join(src, "ui");
const layers = ["atoms", "molecules", "organisms", "templates"];

function modules(folder) {
  return readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const path = join(folder, entry.name);
    if (entry.isDirectory()) return modules(path);
    return /\.[jt]sx?$/.test(entry.name) ? [path] : [];
  });
}

test("shared UI imports only its own or lower atomic layers", () => {
  const violations = [];
  for (const [level, layer] of layers.entries()) {
    for (const file of modules(join(ui, layer))) {
      const source = readFileSync(file, "utf8");
      const imports = source.matchAll(/\b(?:from|import)\s*["']([^"']+)["']/g);
      for (const [, specifier] of imports) {
        const target = specifier.startsWith("@/")
          ? join(src, specifier.slice(2))
          : specifier.startsWith(".")
            ? resolve(dirname(file), specifier)
            : null;
        if (!target) continue;
        const fromSrc = relative(src, target).split(sep);
        if (
          fromSrc[0] === "features" ||
          fromSrc[0] === "components" ||
          fromSrc[0] === "app" ||
          (fromSrc[0] === "lib" && fromSrc[1] === "api")
        ) {
          violations.push(`${relative(src, file)} imports ${specifier}`);
        }
        const fromUi = relative(ui, target).split(sep);
        const dependency = layers.indexOf(fromUi[0]);
        if (dependency > level) {
          violations.push(`${relative(src, file)} imports ${specifier}`);
        }
      }
    }
  }
  assert.deepEqual(violations, []);
});
