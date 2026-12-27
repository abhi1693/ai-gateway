"use client";

import dynamic from "next/dynamic";
import { useEffect, useState, type MouseEvent } from "react";
import { ArrowRight } from "lucide-react";
import {
  type AuthRequestIntent,
  useStartAuthentication,
} from "@/lib/api/generated";
import { invitationId } from "@/lib/account-scope";
import { Button, Form, Link } from "@/ui/atoms";
import { notifyError } from "@/ui/feedback";
import { Brand } from "@/ui/molecules/brand";
import routing from "./routing.svg";
import { useSessionChanges } from "./session";

const ClerkAccess = dynamic(() => import("./clerk-access"), {
  ssr: false,
});

function FieldSkeleton() {
  return (
    <div className="skeleton-field">
      <span />
      <span />
    </div>
  );
}

function AuthSkeleton({ register }: Readonly<{ register: boolean }>) {
  return (
    <div
      className="auth-skeleton"
      role="status"
      aria-label={register ? "Loading registration" : "Loading sign-in"}
    >
      <span className="skeleton-title" />
      <span />
      <span className="skeleton-divider" />
      <FieldSkeleton />
      <FieldSkeleton />
      <span />
      {!register && <span />}
      <span className="skeleton-link" />
    </div>
  );
}

function handoffMessage(register: boolean) {
  const params = new URLSearchParams(location.search);
  const action = register ? "Registration" : "Sign-in";
  switch (params.get("auth")) {
    case "cancelled":
      return action + " was cancelled. You can try again.";
    case "failed":
      return action + " could not finish. Please try again.";
    case "expired":
      return "Your sign-in expired. Please try again.";
  }
  return !register && params.get("registration") === "required"
    ? "No account found. Choose Create account to get started."
    : "";
}

export function Access({ register = false }: Readonly<{ register?: boolean }>) {
  const [entry, setEntry] = useState<{
    message: string;
    clerkKey?: string;
    invitation?: string;
  }>();
  const [opening, setOpening] = useState<AuthRequestIntent>();
  useSessionChanges();
  const start = useStartAuthentication();
  const disabled = !entry || !!opening;
  const invitation = entry?.invitation;
  const query = invitation ? "?invitation=" + invitation : "";
  const intent = register ? "register" : "login";

  useEffect(() => {
    // The page server already routes authenticated visitors. Read the public
    // invitation before enabling either action in this static export.
    setEntry({
      message: handoffMessage(register),
      invitation: invitationId(),
      clerkKey: document.querySelector<HTMLMetaElement>(
        'meta[name="clerk-publishable-key"]',
      )?.content,
    });
  }, [register]);

  async function begin(action: AuthRequestIntent) {
    if (disabled) return;
    setOpening(action);
    try {
      const { redirect } = await start.mutateAsync({
        data: { intent: action, invitation },
      });
      const url = new URL(redirect);
      if (url.protocol !== "https:" || url.username || url.password)
        throw new Error("Invalid sign-in destination");
      location.assign(url.href);
    } catch {
      setOpening(undefined);
      notifyError(
        action === "login"
          ? "Sign-in could not start. Please try again."
          : "Registration could not start. Please try again.",
      );
    }
  }

  function createAccount(event: MouseEvent<HTMLAnchorElement>) {
    // A normal click opens the provider directly. Opening the link in a
    // separate tab leads to an explicit submit, never a sign-up on GET.
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
      return;
    event.preventDefault();
    void begin("register");
  }

  const createLabel =
    opening === "register" ? "Opening registration…" : "Create account";
  const signInLabel = opening === "login" ? "Opening sign-in…" : "Sign in";
  return (
    <main className="access">
      <Poster />
      {(!entry || entry.clerkKey) && (
        <section className="auth clerk-auth">
          <AuthSkeleton register={register} />
          {entry?.clerkKey && (
            <ClerkAccess
              publishableKey={entry.clerkKey}
              register={register}
              invitation={invitation}
            />
          )}
        </section>
      )}
      {!entry?.clerkKey && (
        <section className="auth">
          <Form
            aria-labelledby="access-title"
            onSubmit={() => void begin(intent)}
          >
            <h1 id="access-title">
              {register ? "Create your account" : "Sign in to AI Gateway"}
            </h1>
            {invitation && (
              <p>
                Continue with the invited email address to review your
                invitation.
              </p>
            )}
            <p role="alert">{entry?.message}</p>
            <Button type="submit" variant="primary" disabled={disabled}>
              {register ? createLabel : signInLabel} <ArrowRight aria-hidden />
            </Button>
            <p className="auth-switch">
              {register ? (
                <>
                  Already have an account?{" "}
                  <Link href={"/" + query}>Sign in</Link>
                </>
              ) : (
                <>
                  New here?{" "}
                  <Link
                    href={"/register" + query}
                    aria-disabled={disabled}
                    onClick={createAccount}
                  >
                    {createLabel}
                  </Link>
                </>
              )}
            </p>
          </Form>
        </section>
      )}
    </main>
  );
}

function Poster() {
  return (
    <section className="poster">
      <link
        rel="preload"
        as="image"
        href={routing.src}
        media="(width > 900px) and (height > 520px)"
        fetchPriority="high"
      />
      <Brand />
      <h2>
        Switch models without <span>changing your app.</span>
      </h2>
      <div className="art" aria-hidden />
    </section>
  );
}
