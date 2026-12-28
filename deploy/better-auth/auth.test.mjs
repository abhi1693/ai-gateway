import assert from "node:assert/strict";
import { randomBytes, createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { createAuth, sessionSubject } from "./auth.mjs";

const base = "https://identity.example.test/api/auth";
const redirect = "http://localhost:4501/auth/callback";
const secret = () => randomBytes(32).toString("base64url");

test("Gateway client signs in with PKCE, a fresh ID token and matching UserInfo", async (t) => {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  const options = {
    db,
    issuer: base,
    secret: secret(),
    clientId: "gateway",
    origin: "http://localhost:4501",
  };
  await createAuth(options);
  const auth = await createAuth(options);
  const call = (path, init) => auth.handler(new Request(base + path, init));
  const discovery = await (
    await call("/.well-known/openid-configuration")
  ).json();
  assert.equal(discovery.issuer, base);
  assert.ok(discovery.token_endpoint_auth_methods_supported.includes("none"));
  const email = "gateway@example.test",
    password = secret();
  for (const register of [true, false]) {
    const verifier = secret();
    const query = new URLSearchParams({
      client_id: "gateway",
      redirect_uri: redirect,
      response_type: "code",
      scope: "openid profile email",
      prompt: register ? "create" : "login",
      state: secret(),
      nonce: secret(),
      max_age: "0",
      code_challenge_method: "S256",
      code_challenge: createHash("sha256").update(verifier).digest("base64url"),
    });
    const authorize = await call("/oauth2/authorize?" + query, {
      headers: { accept: "text/html" },
    });
    const url = new URL(authorize.headers.get("location"));
    assert.equal(url.pathname, register ? "/register" : "/login");
    const post = (oauth_query) =>
      call(register ? "/sign-up/email" : "/sign-in/email", {
        method: "POST",
        headers: { "Content-Type": "application/json", origin: url.origin },
        body: JSON.stringify({
          name: "Test user",
          email,
          password,
          oauth_query,
        }),
      });
    const signed = url.search.slice(1);
    assert.equal((await post(signed + "&state=wrong")).ok, false);
    const response = await post(signed);
    const result = await response.json();
    assert.ok(response.ok, result.message);
    let callback = new URL(result.url);
    if (register && callback.pathname === "/register") {
      const continued = await call("/oauth2/continue", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          origin: url.origin,
          cookie: response.headers
            .getSetCookie()
            .map((c) => c.split(";")[0])
            .join("; "),
        },
        body: JSON.stringify({
          created: true,
          oauth_query: callback.search.slice(1),
        }),
      });
      const next = await continued.json();
      assert.ok(continued.ok, next.message);
      callback = new URL(next.url);
    }
    assert.equal(callback.origin + callback.pathname, redirect);
    assert.equal(callback.searchParams.get("state"), query.get("state"));
    const token = await call("/oauth2/token", {
      method: "POST",
      body: new URLSearchParams({
        grant_type: "authorization_code",
        client_id: "gateway",
        code: callback.searchParams.get("code"),
        redirect_uri: redirect,
        code_verifier: verifier,
      }),
    });
    const tokens = await token.json();
    assert.ok(token.ok, tokens.error_description);
    const claims = JSON.parse(
      Buffer.from(tokens.id_token.split(".")[1], "base64url"),
    );
    assert.equal(claims.nonce, query.get("nonce"));
    assert.equal(claims.iss, base);
    assert.ok(claims.auth_time > 0);
    assert.ok(claims.sid);
    assert.equal(await sessionSubject(auth, claims.sid), claims.sub);
    const profile = await (
      await call("/oauth2/userinfo", {
        headers: { Authorization: "Bearer " + tokens.access_token },
      })
    ).json();
    assert.equal(profile.sub, claims.sub);
    assert.equal(profile.email, email);
    assert.equal(profile.email_verified, false);
    if (register)
      db.prepare("DELETE FROM session WHERE id = ?").run(claims.sid);
    else db.prepare("DELETE FROM user WHERE id = ?").run(claims.sub);
    assert.equal(await sessionSubject(auth, claims.sid), null);
  }
});

async function fixture(t) {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  const auth = await createAuth({
    db,
    issuer: base,
    secret: secret(),
    clientId: "gateway",
    origin: "http://localhost:4501",
  });
  const call = (path, init) => auth.handler(new Request(base + path, init));
  return { db, call, auth };
}

test("untrusted OAuth clients land on the app error page", async (t) => {
  const { call } = await fixture(t);
  const result = await call(
    "/oauth2/authorize?client_id=unknown&response_type=code&redirect_uri=https%3A%2F%2Funtrusted.example%2F",
    { headers: { accept: "text/html" } },
  );
  const error = new URL(result.headers.get("location"), base);
  assert.equal(
    error.origin + error.pathname,
    "https://identity.example.test/auth/error",
  );
});

test("the JWT plugin cannot issue standalone tokens", async (t) => {
  const { call } = await fixture(t);
  assert.equal((await call("/token")).status, 404);
});

test("ordinary session reads use one query without returning a JWT header", async (t) => {
  const { call, db } = await fixture(t);
  const signup = await call("/sign-up/email", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      origin: new URL(base).origin,
    },
    body: JSON.stringify({
      email: "person@example.test",
      name: "Test person",
      password: secret(),
    }),
  });
  assert.ok(signup.ok);
  const cookie = signup.headers
    .getSetCookie()
    .map((c) => c.split(";")[0])
    .join("; ");
  const queries = [];
  const prepare = db.prepare.bind(db);
  db.prepare = (sql) => {
    if (/^select/i.test(sql.trim())) queries.push(sql);
    return prepare(sql);
  };
  const result = await call("/get-session", { headers: { cookie } });
  assert.equal((await result.json()).user.email, "person@example.test");
  t.diagnostic("session SELECT count " + queries.length);
  assert.equal(result.headers.has("set-auth-jwt"), false);
  assert.equal(queries.length, 1);
});

test("IP tracking ignores spoofed headers and uses ngrok's final hop", async (t) => {
  const { call } = await fixture(t);
  const result = await call("/sign-up/email", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      origin: new URL(base).origin,
      "x-forwarded-for": "192.0.2.9",
      "cf-connecting-ip": "192.0.2.8",
      "x-gateway-client-ip": "198.51.100.9",
    },
    body: JSON.stringify({
      email: "ip@example.test",
      name: "Test person",
      password: secret(),
    }),
  });
  const cookie = result.headers
    .getSetCookie()
    .map((c) => c.split(";")[0])
    .join("; ");
  const session = await (
    await call("/get-session", { headers: { cookie } })
  ).json();
  assert.equal(session.session.ipAddress, "198.51.100.9");
});

test("an existing gateway client accepts only its current, exact callback URLs", async (t) => {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  const origin = "http://localhost:4501";
  const loopback = "http://127.0.0.1:4501";
  const lan = "http://192.168.1.101:4501";
  const options = {
    db,
    issuer: base,
    secret: secret(),
    clientId: "gateway",
    origin,
  };
  await createAuth(options);
  async function destination(auth, host) {
    const params = new URLSearchParams({
      client_id: "gateway",
      redirect_uri: host + "/auth/callback",
      response_type: "code",
      scope: "openid email profile",
      prompt: "login",
      nonce: secret(),
      state: secret(),
      code_challenge_method: "S256",
      code_challenge: secret(),
    });
    const response = await auth.handler(
      new Request(base + "/oauth2/authorize?" + params, {
        headers: { accept: "text/html" },
      }),
    );
    return new URL(response.headers.get("location"), base).pathname;
  }
  const auth = await createAuth({
    ...options,
    additionalOrigins: [loopback, lan],
  });
  for (const host of [origin, loopback, lan])
    assert.equal(await destination(auth, host), "/login", host);
  for (const host of [
    "http://localhost:9999",
    "http://192.168.1.102:4501",
    "https://fake.example.test",
  ])
    assert.equal(await destination(auth, host), "/auth/error", host);
  const restored = await createAuth(options);
  assert.equal(await destination(restored, lan), "/auth/error");
});
