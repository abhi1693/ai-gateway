import { imageSummary } from "../src/lib/image-features.ts";
import { quotaLabel } from "../src/lib/quota.ts";
import { fieldText, numericText } from "../src/lib/field-value.ts";
import assert from "node:assert/strict";
import test from "node:test";
import {
  tidy,
  quotaWindow,
  usageSummary,
} from "../src/features/costs/budgets/amount.ts";
import { captionSource } from "../src/ui/captions.ts";
import { withoutTrailingSlashes } from "../src/features/providers/endpoint.ts";
import { compareIdentifiers } from "../src/lib/compare.ts";
import { modelKey } from "../src/lib/model-link.ts";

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

test("quota windows select the largest whole unit", () => {
  for (const [minutes, label] of [
    [1, "1 minute"],
    [90, "90 minutes"],
    [60, "1 hour"],
    [120, "2 hours"],
    [1440, "1 day"],
    [2880, "2 days"],
  ])
    assert.equal(quotaWindow(minutes), label);
});

test("usage meters preserve small overages and avoid reporting rounded 100% as a limit", () => {
  assert.equal(usageSummary(0, 100, false).tone, "normal");
  assert.equal(usageSummary(80, 100, false).tone, "warning");
  assert.equal(usageSummary(90, 100, false).tone, "high");
  assert.equal(usageSummary(99.99, 100, false).status, "<100% used");
  assert.equal(usageSummary(100, 100, false).status, "At limit");
  assert.equal(usageSummary(100.01, 100, false).status, "<0.1% over");
  assert.equal(usageSummary(105, 100, false).status, "5% over");
  assert.deepEqual(usageSummary(110, 100, true), {
    tone: "limit",
    percent: 110,
    status: "At limit",
  });
  assert.equal(usageSummary(50, 100, true).status, "");
});

test("form fields keep text but never send a missing field or file as text", () => {
  const data = new FormData();
  data.append("name", "  abc  ");
  data.append("name", new File(["x"], "file.txt"));
  assert.equal(fieldText(data.get("name")), "  abc  ");
  assert.equal(fieldText(data.getAll("name")[1]), "");
  assert.equal(fieldText(data.get("absent")), "");
  assert.equal(fieldText(data.getAll("absent")[0]), "");
  assert.equal(fieldText("null"), "null");
});
test("saved numeric options retain zero and reject malformed structured data", () => {
  assert.equal(numericText(0), "0");
  assert.equal(numericText("0.20"), "0.20");
  assert.equal(numericText(-1), "-1");
  for (const value of [
    null,
    undefined,
    {},
    ["1"],
    true,
    Number.NaN,
    Number.POSITIVE_INFINITY,
  ])
    assert.equal(numericText(value), "");
});

test("image summaries honor disabled editing, required references and preservation", () => {
  assert.equal(imageSummary({ image_generation: false }), "Blocked");
  assert.equal(imageSummary({}), "Generate · Edit · References · Masks");
  assert.equal(
    imageSummary({ image_min_inputs: null, image_mask: false }),
    "Generate · Edit · References",
  );
  assert.equal(
    imageSummary({
      image_min_inputs: 1,
      image_editing: false,
      image_references: false,
      image_preserve_unmasked: true,
    }),
    "Input image required · Pixel protection",
  );
});

test("quota limits keep provider labels and distinguish daily, weekly and rolling windows", () => {
  for (const [label, minutes, expected] of [
    ["codex", 10080, "Weekly limit"],
    ["codex", 1440, "Daily limit"],
    ["codex", 300, "5-hour limit"],
    ["images", 45, "images · 45-minute limit"],
    ["daily", null, "daily"],
    ["codex", null, "codex"],
  ])
    assert.equal(quotaLabel({ label, minutes }), expected);
});
