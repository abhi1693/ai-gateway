import assert from "node:assert/strict";
import test from "node:test";
import { tidy } from "../src/components/costs/budgets/amount.ts";
import { captionSource } from "../src/components/playground/captions.ts";
import { withoutTrailingSlashes } from "../src/components/providers/endpoint.ts";
import { compareIdentifiers } from "../src/lib/compare.ts";
import { modelKey } from "../src/components/model-link.ts";

test("budget amounts keep precision and integer zeros", () => {
  assert.equal(tidy("1000.0000"), "1000");
  assert.equal(tidy("0.0000010200"), "0.00000102");
  assert.equal(tidy("1000"), "1000");
  assert.equal(tidy("1.2e-10"), "1.2e-10");
  assert.equal(tidy("0."), "0");
});

test("captions escape markup and preserve one cue across hour boundaries", () => {
  const url = captionSource("  <voice> & 🗣\n\nnext --> line ", 3661.0001);
  const [type, data] = url.split(",");
  assert.equal(type, "data:text/vtt;charset=utf-8");
  assert.equal(
    decodeURIComponent(data),
    "WEBVTT\n\n00:00:00.000 --> 01:01:01.001\n&lt;voice&gt; &amp; 🗣 next --&gt; line\n\n",
  );
});

test("provider URL normalization preserves internal separators", () => {
  assert.equal(
    withoutTrailingSlashes("https://host/a//b///"),
    "https://host/a//b",
  );
  assert.equal(withoutTrailingSlashes("https://host"), "https://host");
  assert.equal(withoutTrailingSlashes("/".repeat(10000)), "");
});

test("identifiers sort consistently without locale or numeric collation", () => {
  assert.deepEqual(["a", "2", "10", "A", "a"].sort(compareIdentifiers), [
    "10",
    "2",
    "A",
    "a",
    "a",
  ]);
  assert.equal(compareIdentifiers("same", "same"), 0);
});

test("model links round-trip Unicode and slashes in one URL segment", () => {
  const pair = ["provider", "vendor/模型-🌍"];
  const key = modelKey(...pair);
  assert.match(key, /^[\w-]+$/);
  assert.deepEqual(JSON.parse(Buffer.from(key, "base64url").toString()), pair);
});
