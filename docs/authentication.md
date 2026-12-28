# Browser sign-in

Choose one identity provider for the installation. AI Gateway uses the same provider for sign-in and
registration across all organizations. Workspace API tokens and model provider credentials are separate.

## Configure the gateway

For Gateway forms with Clerk, follow [Clerk](#clerk) below. For hosted OIDC sign-in, follow these steps.

1. Register an OpenID Connect client for the authorization code flow with PKCE S256. Allow the
   `openid`, `profile` and `email` scopes.
2. Register the exact callback URL. For local development this is `http://localhost:4501/auth/callback`.
   For a public site, use the browser's HTTPS origin followed by `/auth/callback`.
3. Copy the provider's exact HTTPS issuer and client ID to `.env`. For example, a public ZITADEL
   client on the local gateway needs just these settings.

   ```dotenv
   AUTH_PROVIDER=zitadel
   OIDC_ISSUER=https://login.example.org
   OIDC_CLIENT_ID=your-client-id
   ```

4. For a confidential client, also set `OIDC_CLIENT_SECRET` on the server. The gateway prefers
   `client_secret_basic` and uses `client_secret_post` when that is the available method. For a public
   client leave the secret empty and enable `none` at the issuer. Incompatible advertised methods stop
   sign-in before the redirect.
5. Restart `docker compose up --build --watch` after changing `.env` or Compose. Use the same configuration
   across router replicas.

| Optional setting | When to use it |
| --- | --- |
| `OIDC_ORIGIN` | Change the default `http://localhost:4501` to the gateway origin, for example `https://gateway.example.org`. Omit the path and trailing slash. |
| `OIDC_ADDITIONAL_ORIGINS` | Allow more browser origins, for example `["https://gateway.internal.example.org"]`. Register a callback for each one. |
| `OIDC_EXTRA_SCOPES` | Request additional provider scopes as a JSON array on both sign-in and registration. |

The default adapter is `zitadel`. Unknown names and lists of providers are rejected at startup.
Leaving both the Clerk keys and OIDC client settings empty disables browser authentication.
For hosted sign-in, the gateway reads `{issuer}/.well-known/openid-configuration` on each attempt and again at callback.
Use HTTPS endpoints on the issuer's host and port, without embedded credentials, query strings or fragments.
Both the browser and router must be able to reach the provider.

## Provider setup

### ZITADEL

Set `AUTH_PROVIDER=zitadel`. Use your instance URL as the issuer. Enable self-registration in the
[login settings](https://zitadel.com/docs/reference/api/settings/zitadel.settings.v2.SettingsService.GetLoginSettings)
if new users should be able to create an identity. **Create account** requests
[the registration screen](https://zitadel.com/docs/guides/integrate/onboarding/end-users) with
`prompt=create` when supported, including instances that omit their prompt list from discovery.
If the advertised list excludes `create`, the provider's shared sign-in screen opens instead.

To route login to a particular ZITADEL organization, set
`OIDC_EXTRA_SCOPES=["urn:zitadel:iam:org:id:<organization-id>"]`. Membership in an AI Gateway
organization is managed separately. The gateway reads [profile claims](https://zitadel.com/docs/apis/openidoauth/claims)
from UserInfo and rechecks the grant on each authenticated request. When discovery omits
UserInfo, the adapter uses the issuer's `/oidc/v1/userinfo` endpoint. ZITADEL requires an
[active user in an active organization](https://github.com/zitadel/zitadel/blob/main/internal/query/userinfo_by_id.sql).

### Clerk

For in-app sign-in and registration set `AUTH_PROVIDER=clerk`, `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`
and `CLERK_SECRET_KEY` in the router environment. Use keys from the same instance. Leave the OIDC issuer,
client ID and client secret empty. Set `OIDC_ORIGIN` to the browser origin. Recreate the router after
changing keys. Only the publishable key appears in the sign-in and registration pages.

Gateway renders the form and submits credentials and verification codes directly to Clerk through its
JavaScript SDK. It reads the instance settings when the page loads. Reload after changing dashboard
settings. The SDK's internal environment resource supplies the field policy, so check the form against
your instance after SDK upgrades. Social sign-in opens the selected provider. Unsupported requirements,
including legal consent, use the instance's hosted pages. Keep these pages enabled for fallback.

The router verifies the session token using the instance JWKS, checks the issuer, time limits and browser
origin, then checks the session and primary email through Clerk's backend API. Only a verified primary
email qualifies for invitations. Gateway sign-out also attempts to revoke the Clerk session. On each authenticated
request, the router checks the original session ID and the associated user through Clerk's backend
API. A revoked, expired or missing session, deleted user, ban or lock ends gateway access.
Allow for up to two Clerk API requests per authenticated browser request. Use this mode when
you need to track individual Clerk sessions.

To use hosted OIDC instead, leave both Clerk keys empty, set `AUTH_PROVIDER=clerk` and
[create an OAuth application](https://clerk.com/docs/guides/configure/auth-strategies/oauth/single-sign-on)
in Clerk with OpenID Connect enabled. Use the issuer from the instance's Frontend API discovery document
and the OAuth application's client ID and secret. Keep the instance's backend API key out of these settings.

Clerk's [authorization endpoint](https://github.com/clerk/openapi-specs/blob/main/fapi/2026-11-18.yml#L260-L304)
supports a shared login screen. Enable sign-up there for new users. When discovery omits UserInfo, the
adapter uses `/oauth/userinfo` on the issuer.

### Better Auth

Set `AUTH_PROVIDER=better-auth`. Configure the [OAuth Provider](https://better-auth.com/docs/plugins/oauth-provider)
and JWT plugins in your Better Auth service. Include the base path in `OIDC_ISSUER` when it is part of
the [published issuer](https://better-auth.com/docs/plugins/oauth-provider/openid-connect), for example
`https://identity.example.org/api/auth`. Enable signed ID tokens, JWKS and UserInfo.
Use a named HTTPS host for the gateway when registering a web client. A local development hostname can
resolve to loopback.

Configure the provider's [sign-in and consent pages](https://better-auth.com/docs/plugins/oauth-provider/sign-in-flow).
Set `signup.page` to offer a dedicated registration screen. Preserve the signed `oauth_query` through each
step. If registration returns to the sign-up step, continue the authorization with `created: true`
and the current signed query. Register the client with PKCE required. For a manually registered public
client, include `none` alongside the supported confidential methods in
`advertisedMetadata.token_endpoint_auth_methods_supported`.

#### Local Better Auth with Compose and an HTTPS tunnel

Use this optional overlay for local development with a tunnel that preserves the host header
and appends the real client address to `X-Forwarded-For`. Only run a trusted tunnel on the host.
The tunnel exposes the Better Auth service, including public email and password registration.
Use a dedicated development project and synthetic credentials. Disable tunnel request inspection
and body logging when handling credentials.

The router checks each authenticated browser request against the exact Better Auth session over
a private Unix socket. Deleting the user or revoking that session invalidates gateway access on
the next request. A lookup outage returns HTTP 503 and preserves the session for retry. Restart
Compose Watch after enabling the overlay. This check only applies to the bundled provider and
does not revoke independent workspace API tokens.

1. Forward the HTTPS tunnel to `http://localhost:4501`. Use a stable hostname. The issuer is
   part of the gateway identity and a different hostname creates a separate identity namespace.
2. In the ignored `.env` file, clear the Clerk keys and `OIDC_CLIENT_SECRET`.
   Set the following values. Generate `BETTER_AUTH_SECRET` once with `openssl rand -hex 32` and
   store it securely. Use the actual HTTPS host of the tunnel.

   ```dotenv
   COMPOSE_FILE=compose.yaml:compose.better-auth.yaml
   AUTH_PROVIDER=better-auth
   OIDC_ISSUER=https://your-tunnel.example/api/auth
   OIDC_CLIENT_ID=ai-gateway-local
   OIDC_ORIGIN=http://localhost:4501
   OIDC_ADDITIONAL_ORIGINS=["http://127.0.0.1:4501"]
   BETTER_AUTH_SECRET=replace-with-random-secret
   ```

3. Dashboard and Sentinel are optional. Set `BETTER_AUTH_API_KEY` for Dashboard. To enable Sentinel,
   also set `BETTER_AUTH_IDENTIFY_URL` to the project's public Identify URL from Better Auth.
   Only this URL reaches the browser. These services can send authentication events, IP addresses
   and device information to Better Auth. Leave both unset to keep the provider independent.
4. Start or restart `docker compose up --build --watch`. Open `http://localhost:4501` to sign in.
   The proxy routes the tunnel hostname to the provider. Its `/api/auth/ok` endpoint should
   return HTTP 200. Use the full issuer URL in Dashboard. The registered public client requires
   PKCE and returns to `/auth/callback` on the exact gateway origin where sign-in started.
   For LAN testing, publish the LAN port on `auth-proxy`, set `LAN_IP` and append the exact
   origin including port to `OIDC_ADDITIONAL_ORIGINS`. Restart the router and Better Auth together
   after changes. HTTP on a private network exposes session traffic to interception. Use it only
   for development on a trusted network and use HTTPS for deployments. The local provider has no mail
   transport, so new addresses are unverified and cannot accept email-bound invitations.

The provider stores credentials, sessions and signing keys in its own SQLite volume
(`better-auth-data`). Protect that volume and the provider secret when backing up the gateway.
The overlay uses a single process and in-memory rate limits. For a production installation use
a separately managed issuer, explicit trusted proxy addresses, shared rate limits across replicas,
and verified email delivery. To run the provider tests use `npm ci --prefix deploy/better-auth`
followed by `npm --prefix deploy/better-auth test` with Node 24 or newer.

## What users see

The gateway opens on **Sign in**, with **Create account** below it. In Clerk SDK mode, the link opens
the Gateway registration form. Hosted OIDC adapters open the configured provider for authentication.
Provider policy changes require no frontend rebuild.

Sign-in alone never registers a gateway account. If you already have a provider identity, choose
**Create account** on your first visit and authenticate with it. Then name your organization
or [join an existing team](../README.md#personal-accounts-and-teams). Invitations by email
require a matching verified address. A cancelled attempt can be retried from the same form.

## Session and identity checks

* The five-minute OIDC login attempt stores the selected action, origin and optional public invitation ID
  server-side. The callback consumes it once. The router checks state, nonce, signature, issuer, audience
  and expiry. The UserInfo subject must match the signed ID token.
* For hosted OIDC, the gateway encrypts the access token and UserInfo URL with
  `CREDENTIAL_ENCRYPTION_KEY` and binds them to the browser session. Each authenticated browser
  request rechecks UserInfo. The gateway ends the session on HTTP 401 or 403, a changed subject,
  or a blocked account reported by the provider. A grant that expires requires a fresh sign-in.
  Hosted OAuth grants can outlive provider browser sessions. For immediate logout, the provider
  must reject the associated grant or report the account status through UserInfo.
* A provider timeout, rate limit or outage denies access with HTTP 503 without deleting the
  browser session. Sign-out remains available. Revocation takes effect on the next authenticated
  request and does not cancel running requests or revoke workspace API tokens.
* ZITADEL and Better Auth receive `max_age=0` and must return a signed `auth_time` from the current
  attempt. Keep clocks synchronized. Clerk OIDC receives `prompt=login` and the gateway checks `auth_time`
  when available. With only `iat`, it can verify that the nonce-bound token was newly issued, but
  cannot independently establish when the person last authenticated.
* The issuer and subject together identify a user. Switching issuers does not move memberships or
  match accounts by email. Signing out ends the gateway session across open tabs on that origin.
  The identity provider controls its own session.

## Add a hosted provider

Implement provider-specific behavior in [identity/adapters.py](../backend/identity/adapters.py) by
subclassing [HostedOIDC](../backend/identity/oidc.py). Register the adapter under one name in `ADAPTERS`.
Keep PKCE, token verification, browser sessions and organization authorization shared. Add the name to
the setup guide and `.env.example`. Cover discovery changes, login, registration, invalid tokens and
invitation handling in [the adapter tests](../backend/tests/test_login_adapters.py).
