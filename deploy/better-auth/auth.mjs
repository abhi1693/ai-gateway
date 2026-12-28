import { betterAuth } from "better-auth";
import { getMigrations } from "better-auth/db/migration";
import { jwt } from "better-auth/plugins";
import { oauthProvider } from "@better-auth/oauth-provider";
import { dash, sentinel } from "@better-auth/infra";

export async function createAuth({
  db,
  issuer,
  secret,
  clientId,
  origin,
  additionalOrigins = [],
  apiKey,
  identifyUrl,
}) {
  const url = new URL(issuer);
  const redirectUris = [origin, ...additionalOrigins].map((value) => {
    const url = new URL(value);
    if (url.origin !== value || !["https:", "http:"].includes(url.protocol))
      throw new Error("Invalid gateway origin");
    return value + "/auth/callback";
  });
  const config = {
    appName: "AI Gateway",
    database: db,
    advanced: {
      ipAddress: { ipAddressHeaders: ["x-gateway-client-ip"] },
      database: { joins: true },
    },
    disabledPaths: ["/token"],
    onAPIError: { errorURL: url.origin + "/auth/error" },
    baseURL: url.origin,
    basePath: url.pathname,
    secret,
    emailAndPassword: { enabled: true },
    plugins: [
      jwt({ disableSettingJwtHeader: true, jwt: { issuer } }),
      oauthProvider({
        // Restrict the native client's variable loopback ports and local LAN exception.
        validateRedirectUri: (uri, registered) =>
          registered.includes(uri) && redirectUris.includes(uri),
        allowInsecureRedirectUri: (uri) =>
          redirectUris.includes(uri.href) &&
          /^(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(
            uri.hostname,
          ) &&
          /^\d+\.\d+\.\d+\.\d+$/.test(uri.hostname),
        loginPage: url.origin + "/login",
        signup: { page: url.origin + "/register" },
        consentPage: url.origin + "/consent",
        scopes: ["openid", "profile", "email"],
        advertisedMetadata: {
          token_endpoint_auth_methods_supported: [
            "client_secret_basic",
            "client_secret_post",
            "none",
          ],
        },
      }),
      ...(apiKey ? [dash({ apiKey })] : []),
      ...(apiKey && identifyUrl ? [sentinel({ apiKey })] : []),
    ],
  };
  await (await getMigrations(config)).runMigrations();
  const auth = betterAuth(config);
  const { adapter } = await auth.$context;
  const client = await adapter.findOne({
    model: "oauthClient",
    where: [{ field: "clientId", value: clientId }],
  });
  if (!client) {
    await adapter.create({
      model: "oauthClient",
      data: {
        clientId,
        name: "AI Gateway",
        redirectUris,
        applicationType: "native",
        tokenEndpointAuthMethod: "none",
        requirePKCE: true,
        enableEndSession: true,
        skipConsent: true,
        public: true,
        grantTypes: ["authorization_code"],
        responseTypes: ["code"],
        scopes: ["openid", "profile", "email"],
        createdAt: new Date(),
        updatedAt: new Date(),
      },
    });
  } else if (
    !client.enableEndSession ||
    JSON.stringify(client.redirectUris) !== JSON.stringify(redirectUris)
  ) {
    await adapter.update({
      model: "oauthClient",
      where: [{ field: "clientId", value: clientId }],
      update: { enableEndSession: true, redirectUris, updatedAt: new Date() },
    });
  }
  return auth;
}

export async function sessionSubject(auth, sid) {
  const { adapter } = await auth.$context;
  const session = await adapter.findOne({
    model: "session",
    where: [{ field: "id", value: sid }],
    join: { user: true },
  });
  if (!session || !(new Date(session.expiresAt) > new Date())) return null;
  return session.user?.id ?? null;
}
