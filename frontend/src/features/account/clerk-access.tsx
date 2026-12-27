"use client";

import { useEffect, useState } from "react";
import { ArrowRight, ChevronDown, ChevronUp } from "lucide-react";
import { createClerkSession } from "@/lib/api/generated";
import { replacePage } from "@/lib/navigation";
import { Button, Form, Image, Input, Label, Link } from "@/ui/atoms";
import {
  type GatewayClerk,
  type Challenge,
  clerkActions,
  fieldNames,
  fields,
  hosted,
  loadClerk,
  message,
} from "./clerk-sdk";

const visibleProviders = 6;

type Props = { register: boolean; invitation?: string };

function AccessForm({
  clerk,
  register,
  invitation,
}: Readonly<Props & { clerk: GatewayClerk }>) {
  const [expanded, setExpanded] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [challenge, setChallenge] = useState<Challenge>();
  const [identifier, setIdentifier] = useState("");
  const query = invitation
    ? "?invitation=" + encodeURIComponent(invitation)
    : "";
  const login = "/" + query,
    signup = "/register" + query;
  const current = register ? signup : login;
  const callback = location.origin + current + (query ? "&" : "?");
  const complete = callback + "complete=1";
  const params = new URLSearchParams(location.search);
  const unknown = params.get("registration") === "required";
  const settings = clerk.__internal_environment?.userSettings;
  const client = clerk.client;
  async function run(action: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function finish() {
    const token = await clerk.session?.getToken({ skipCache: true });
    if (!token) throw new Error();
    const { redirect } = await createClerkSession({
      token,
      invitation,
      intent: register || unknown ? "register" : "login",
    });
    replacePage(redirect);
  }
  const fallback = () => hosted(clerk, register, complete);
  const unsupported =
    !client ||
    !settings?.attributes ||
    !settings.enabledFirstFactorIdentifiers ||
    (register &&
      (settings.signUp.mode !== "public" ||
        settings.signUp.legal_consent_enabled));
  useEffect(() => {
    if (params.has("oauth")) {
      void run(() =>
        clerk.handleRedirectCallback({
          signInUrl: login,
          signUpUrl: signup,
          signInForceRedirectUrl: complete,
          signUpForceRedirectUrl: complete,
          continueSignUpUrl: signup + (query ? "&" : "?") + "continueSignup=1",
        }),
      );
    } else if (params.has("complete") && clerk.session) void run(finish);
    else if (!clerk.session && unsupported) void run(async () => fallback());
  }, []);
  if (clerk.session)
    return (
      <div className="clerk-resume">
        <h1>{unknown ? "Create your account" : "Continue to AI Gateway"}</h1>
        <p>
          {unknown
            ? "This identity has no AI Gateway account yet."
            : clerk.session.user?.primaryEmailAddress?.emailAddress ||
              clerk.session.user?.fullName}
        </p>
        {error && <p role="alert">{error}</p>}
        <Button
          variant="primary"
          disabled={busy}
          onClick={() => void run(finish)}
        >
          {busy
            ? "Signing in…"
            : unknown || register
              ? "Create account"
              : "Continue"}
        </Button>
        <Button
          disabled={busy}
          onClick={() => void run(() => clerk.signOut({ redirectUrl: login }))}
        >
          Use another account
        </Button>
      </div>
    );
  if (unsupported)
    return (
      <div className="clerk-resume">
        <Button
          variant="primary"
          onClick={() => void run(async () => fallback())}
        >
          Continue with Clerk
        </Button>
        {error && <p role="alert">{error}</p>}
      </div>
    );
  const { signIn, signUp } = client;
  const { attributes } = settings;
  const social = settings.socialProviderStrategies.filter(
    (strategy) =>
      settings.social[strategy]?.enabled &&
      (register || settings.social[strategy].authenticatable),
  );
  const compact = social.length > 2;
  const providers = expanded ? social : social.slice(0, visibleProviders);
  const ids = fieldNames.filter((name) =>
    settings.enabledFirstFactorIdentifiers.includes(name),
  );
  const password = attributes.password?.enabled;
  // Clerk retains incomplete attempts across visits. Only resume one when
  // the OAuth callback explicitly requests additional details.
  const continuation =
    register &&
    params.get("continueSignup") === "1" &&
    signUp?.status === "missing_requirements" &&
    signUp.missingFields.length > 0;
  const details = fieldNames.filter((name) =>
    continuation
      ? signUp.missingFields.includes(name)
      : attributes[name]?.enabled,
  );
  const canCode = ids.some((name) =>
    attributes[name]?.first_factors?.some(
      (factor) => factor === "email_code" || factor === "phone_code",
    ),
  );
  const local = register
    ? details.length > 0
    : ids.length > 0 && (password || canCode);
  async function activate(session: string | null) {
    if (!session) return fallback();
    await clerk.setActive({ session });
    await finish();
  }
  const { create, loginWith, sendLoginCode, sendSignUpCode } = clerkActions({
    client,
    attributes,
    details,
    continuation,
    identifier,
    challenge,
    setChallenge,
    activate,
    fallback,
  });
  const title = challenge
    ? "Enter verification code"
    : register
      ? "Create your account"
      : "Sign in to AI Gateway";
  const action = challenge
    ? "Verify code"
    : register
      ? "Create account"
      : password
        ? "Sign in"
        : "Send code";
  return (
    <Form
      aria-labelledby="access-title"
      onSubmit={(data) =>
        void run(() => (register ? create(data) : loginWith(data)))
      }
    >
      <h1 id="access-title">{title}</h1>
      {invitation && <p>Use your invited email address to join the team.</p>}
      {challenge ? (
        <>
          <p>
            Enter the code sent to your{" "}
            {challenge === "email_code" ? "email" : "phone"}.
          </p>
          <Label>
            Verification code
            <Input
              autoFocus
              required
              name="code"
              inputMode="numeric"
              autoComplete="one-time-code"
            />
          </Label>
          <Button
            disabled={busy}
            onClick={() =>
              void run(() =>
                register
                  ? sendSignUpCode(challenge)
                  : sendLoginCode(identifier.trim()),
              )
            }
          >
            Resend code
          </Button>
        </>
      ) : (
        <>
          {!continuation && social.length > 0 && (
            <div className="social-options">
              <div
                id="social-providers"
                className={compact ? "provider-grid" : "provider-list"}
              >
                {providers.map((strategy) => {
                  const { name, logo_url } = settings.social[strategy];
                  return (
                    <Button
                      key={strategy}
                      aria-label={`Continue with ${name}`}
                      disabled={busy}
                      onClick={() =>
                        void run(() =>
                          (register ? signUp : signIn).authenticateWithRedirect(
                            {
                              strategy,
                              redirectUrl: callback + "oauth=1",
                              redirectUrlComplete: complete,
                            },
                          ),
                        )
                      }
                    >
                      {logo_url && (
                        <Image src={logo_url} alt="" width={20} height={20} />
                      )}
                      <span>{compact ? name : `Continue with ${name}`}</span>
                    </Button>
                  );
                })}
              </div>
              {social.length > visibleProviders && (
                <Button
                  className="provider-toggle"
                  aria-controls="social-providers"
                  aria-expanded={expanded}
                  onClick={() => setExpanded(!expanded)}
                >
                  {expanded ? (
                    <>
                      Fewer sign-in options <ChevronUp size={16} aria-hidden />
                    </>
                  ) : (
                    <>
                      More sign-in options <ChevronDown size={16} aria-hidden />
                    </>
                  )}
                </Button>
              )}
            </div>
          )}
          {!continuation && social.length > 0 && local && (
            <div className="auth-divider">or</div>
          )}
          {register ? (
            <div className="clerk-fields">
              {details.map((key) => {
                const [label, name, type, autoComplete] = fields[key];
                return (
                  <Label
                    key={name}
                    className={
                      key === "first_name" || key === "last_name"
                        ? "name-field"
                        : ""
                    }
                  >
                    {label}
                    <Input
                      name={name}
                      type={type}
                      autoComplete={autoComplete}
                      required={continuation || attributes[key].required}
                    />
                  </Label>
                );
              })}
            </div>
          ) : (
            local && (
              <>
                <Label>
                  {ids.map((key) => fields[key][0]).join(" or ")}
                  <Input
                    name="identifier"
                    type={ids.length === 1 ? fields[ids[0]][2] : "text"}
                    required
                    autoComplete="username"
                    value={identifier}
                    onChange={(e) => setIdentifier(e.target.value)}
                  />
                </Label>
                {password && (
                  <Label>
                    Password
                    <Input
                      name="password"
                      type="password"
                      required
                      autoComplete="current-password"
                    />
                  </Label>
                )}
              </>
            )
          )}
        </>
      )}
      {register && <div id="clerk-captcha" />}
      {error && <p role="alert">{error}</p>}
      {(local || challenge) && (
        <Button type="submit" variant="primary" disabled={busy}>
          {busy ? "Please wait…" : action}
          <ArrowRight aria-hidden />
        </Button>
      )}
      {!local && !social.length && !challenge && (
        <Button
          variant="primary"
          onClick={() => void run(async () => fallback())}
        >
          Continue with Clerk
        </Button>
      )}
      {!register && !challenge && password && canCode && (
        <Button
          variant="quiet"
          disabled={busy}
          onClick={(event) => {
            const input =
              event.currentTarget.form?.querySelector<HTMLInputElement>(
                'input[name="identifier"]',
              );
            if (input?.reportValidity())
              void run(() => sendLoginCode(identifier.trim()));
          }}
        >
          Sign in with a code
        </Button>
      )}
      <p className="auth-switch">
        {challenge ? (
          <Link href={current}>Start over</Link>
        ) : register ? (
          <>
            Already have an account? <Link href={login}>Sign in</Link>
          </>
        ) : (
          <>
            New here? <Link href={signup}>Create account</Link>
          </>
        )}
      </p>
    </Form>
  );
}

export default function ClerkAccess({
  publishableKey,
  ...props
}: Readonly<Props & { publishableKey: string }>) {
  const [clerk, setClerk] = useState<GatewayClerk>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    const timer = setTimeout(() => {
      setFailed(true);
      active = false;
    }, 15000);
    loadClerk(publishableKey)
      .then(
        (sdk) => {
          if (active) setClerk(sdk);
        },
        () => {
          if (active) setFailed(true);
        },
      )
      .finally(() => clearTimeout(timer));
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [publishableKey]);
  if (failed)
    return (
      <div role="alert">
        Could not load sign-in.{" "}
        <Button onClick={() => location.reload()}>Try again</Button>
      </div>
    );
  return clerk ? <AccessForm clerk={clerk} {...props} /> : null;
}
