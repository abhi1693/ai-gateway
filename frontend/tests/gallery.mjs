// Compile the actual controls into a standalone review file outside the Next export.
import { build } from "esbuild";
import { mkdtemp, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { tmpdir } from "node:os";
const result = await build({
  entryPoints: ["tests/gallery.tsx"],
  bundle: true,
  loader: { ".svg": "dataurl" },
  write: false,
  outdir: "gallery",
  minify: true,
  jsx: "automatic",
  define: { "process.env.NODE_ENV": '"production"' },
});
const asset = (ext) =>
  result.outputFiles.find((f) => f.path.endsWith(ext)).text;
const directory = await mkdtemp(resolve(tmpdir(), "ai-gateway-gallery-"));
const path = resolve(directory, "controls.html");
const script = asset(".js").replaceAll("</script", String.raw`<\/script`);
await writeFile(
  path,
  `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>AI Gateway · Shared controls</title><style>${asset(".css")}</style><body><div id="root"></div><script>${script}</script></body></html>`,
);
console.log(path);
