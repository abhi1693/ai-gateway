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
from UserInfo when the provider advertises it.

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
email qualifies for invitations. Gateway sign-out also attempts to revoke the Clerk session. Revocation
outside Gateway is checked at sign-in and does not immediately invalidate an existing Gateway session.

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
  and expiry. When UserInfo is used, its subject must match the signed ID token.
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
