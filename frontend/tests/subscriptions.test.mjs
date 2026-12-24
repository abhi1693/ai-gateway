import assert from "node:assert/strict";
import test from "node:test";
import {
  pollFailure,
  reconnectHint,
  signInDetails,
} from "../src/components/providers/subscriptions.ts";

test("provider instructions match the connection destination and sign-in flow", () => {
  for (const [id, brand, prefix, authorization, setup] of [
    [
      "openrouter",
      "OpenRouter",
      "provider-",
      /credit limit/,
      /Revoke unused keys/,
    ],
    [
      "gemini",
      "Google",
      "provider-",
      /Google Cloud project/,
      /Generative Language API/,
    ],
    ["xai", "Grok", "provider-", /Grok Build/, /only on xAI/],
    ["openai", "ChatGPT", "codex-", /Codex/, /device code authorization/],
  ]) {
    const info = signInDetails(id);
    assert.equal(info.brand, brand);
    assert.equal(info.prefix, prefix);
    assert.match(info.authorization, authorization);
    assert.match(info.setup, setup);
  }
  assert.deepEqual(signInDetails("constructor"), signInDetails("openai"));
});
test("pending name changes take precedence over provider-specific reauthorization", () => {
  assert.match(reconnectHint(true, true), /Save the new name/);
  assert.match(reconnectHint(false, true), /Cloud project/);
  assert.match(reconnectHint(false, false), /renew your authorization/);
});
test("expired attempts are discarded while transient sign-in failures remain retryable", () => {
  assert.equal(pollFailure(401), "sign-in");
  for (const status of [400, 404, 409])
    assert.equal(pollFailure(status), "restart");
  for (const status of [undefined, 429, 502, 503])
    assert.equal(pollFailure(status), "pause");
});
