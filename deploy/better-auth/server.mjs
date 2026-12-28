import { createServer } from "node:http";
import { chmodSync, readFileSync, rmSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { toNodeHandler } from "better-auth/node";
import { verifyOAuthQueryParams } from "@better-auth/oauth-provider";
import { createAuth, sessionSubject } from "./auth.mjs";

const {
  BETTER_AUTH_IDENTIFY_URL: identifyUrl,
  BETTER_AUTH_API_KEY: apiKey,
  BETTER_AUTH_SECRET: secret,
  BETTER_AUTH_URL: issuer,
  OIDC_CLIENT_ID: clientId,
  OIDC_ORIGIN: origin,
} = process.env;
if (!secret || secret.length < 32 || !clientId || !origin || !issuer)
  throw new Error("Missing Better Auth configuration");
const url = new URL(issuer);
if (url.protocol !== "https:" || url.origin + "/api/auth" !== issuer)
  throw new Error(
    "Set OIDC_ISSUER to the public HTTPS URL ending in /api/auth",
  );
if (
  identifyUrl &&
  (!apiKey ||
    !/^https:\/\/kv\.better-auth\.com\/api\/v1\/projects\/[a-zA-Z0-9_-]+$/.test(
      identifyUrl,
    ))
)
  throw new Error("Invalid Sentinel configuration");
const additionalOrigins = JSON.parse(
  process.env.OIDC_ADDITIONAL_ORIGINS || "[]",
);
const auth = await createAuth({
  db: new DatabaseSync("/data/auth.sqlite"),
  issuer,
  secret,
  clientId,
  origin,
  additionalOrigins,
  apiKey,
  identifyUrl,
});
const handler = toNodeHandler(auth);
const files = new Map(
  [
    ["/auth.js", "text/javascript"],
    ["/auth.css", "text/css"],
  ].map(([path, type]) => [
    path,
    { type, body: readFileSync("./public" + path) },
  ]),
);
function render(name, gateway) {
  return readFileSync("./public/" + name + ".html", "utf8").replace(
    'href="/"',
    'href="' + new URL(gateway).origin + '/"',
  );
}
const pages = new Map(
  [origin, ...additionalOrigins].map((gateway) => [
    gateway + "/auth/callback",
    render("index", gateway).replace(
      'name="identify-url" content=""',
      'name="identify-url" content="' + (identifyUrl || "") + '"',
    ),
  ]),
);
const failure = render("error", origin);
createServer(async (req, res) => {
  try {
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("Referrer-Policy", "no-referrer");
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.setHeader(
      "Content-Security-Policy",
      "default-src 'self'; connect-src 'self' https://kv.better-auth.com; worker-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'",
    );
    const { pathname, search } = new URL(req.url, url.origin);
    if (pathname === "/auth/error" || pathname === "/consent")
      return res
        .writeHead(200, { "Content-Type": "text/html; charset=utf-8" })
        .end(failure);
    if (pathname.startsWith("/api/auth/")) return await handler(req, res);
    const file = files.get(pathname);
    if (file)
      return res.writeHead(200, { "Content-Type": file.type }).end(file.body);
    if (req.method === "GET" && ["/login", "/register"].includes(pathname)) {
      const page = pages.get(new URLSearchParams(search).get("redirect_uri"));
      if (!page || !(await verifyOAuthQueryParams(search.slice(1), secret)))
        return res
          .writeHead(400, { "Content-Type": "text/html; charset=utf-8" })
          .end(failure);
      return res
        .writeHead(200, { "Content-Type": "text/html; charset=utf-8" })
        .end(page);
    }
    res.writeHead(404).end();
  } catch {
    if (!res.headersSent) res.writeHead(500);
    res.end("Authentication unavailable");
  }
}).listen(3000, "0.0.0.0");

// Only the router shares this socket. Never serve session lookups on the public listener.
const socket = "/run/gateway-auth/session.sock";
rmSync(socket, { force: true });
createServer(async (req, res) => {
  res.setHeader("Cache-Control", "no-store");
  const sid = req.headers["x-session-id"];
  if (
    req.method !== "GET" ||
    req.url !== "/session" ||
    typeof sid !== "string" ||
    !sid ||
    sid.length > 255
  )
    return res.writeHead(400).end();
  try {
    const subject = await sessionSubject(auth, sid);
    if (!subject) return res.writeHead(401).end();
    res.writeHead(200, { "Content-Type": "text/plain" }).end(subject);
  } catch {
    res.writeHead(503).end();
  }
}).listen(socket, () => chmodSync(socket, 0o666));
