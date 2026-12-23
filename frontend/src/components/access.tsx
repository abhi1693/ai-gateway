"use client";
import { notifyError } from "@/components/notifications";
import { Link, Button } from "@/ui/atoms";
import { useEffect, useState } from "react";
import { ArrowRight } from "lucide-react";
import { useGetBrowserAccounts, useRegisterAccount } from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { ChooseAccount } from "./account/sign-ins/choose-account";
import { useSessionChanges } from "./account/sign-ins/browser-session";
import { Brand } from "./brand";

export function Access() {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  useSessionChanges();
  const account = useGetBrowserAccounts();
  const register = useRegisterAccount();
  useEffect(() => {
    if (new URLSearchParams(location.search).get("registration") === "required")
      setMessage("No account found. Choose Create account to get started.");
    if (account.data?.active_account) location.replace("/account/workspaces");
    const e = account.error;
    if (e && !(e instanceof ApiError && e.status === 401))
      notifyError("Sign-in is temporarily unavailable.");
  }, [account.data, account.error]);
  async function begin() {
    setBusy(true);
    try {
      const { redirect } = await register.mutateAsync();
      location.assign(redirect);
    } catch {
      setBusy(false);
      notifyError("Registration could not start. Please try again.");
    }
  }
  return (
    <main className="access">
      <section className="poster">
        <Brand />
        <div className="art" aria-hidden>
          <svg viewBox="0 0 480 260" fill="none">
            <defs>
              <pattern
                id="dots"
                width="15"
                height="15"
                patternUnits="userSpaceOnUse"
              >
                <circle cx="1" cy="1" r="1" fill="#546577" />
              </pattern>
            </defs>
            <rect width="480" height="260" fill="url(#dots)" />
            {[45, 130, 215].map((y) => (
              <g key={y}>
                <path
                  d={`M45 ${y} C160 ${y} 130 130 240 130 S320 ${y} 435 ${y}`}
                  stroke="var(--sky)"
                  strokeWidth="2"
                />
                <circle
                  cx="45"
                  cy={y}
                  r="9"
                  fill="var(--ink)"
                  stroke="var(--sky)"
                  strokeWidth="3"
                />
                <circle cx="435" cy={y} r="9" fill="var(--sky)" />
              </g>
            ))}
            <rect
              x="205"
              y="95"
              width="70"
              height="70"
              rx="19"
              fill="var(--sky)"
              transform="rotate(45 240 130)"
            />
            <path
              d="M220 130h40m-14-14 14 14-14 14"
              stroke="var(--ink)"
              strokeWidth="5"
              strokeLinejoin="round"
            />
          </svg>
        </div>
        <div>
          <h2>One gateway for your AI providers.</h2>
          <p>
            Connect endpoints, choose the models your apps can use and issue a
            token for each app.
          </p>
        </div>
      </section>
      <section className="auth">
        <div>
          {account.data && !account.data.active_account ? (
            <ChooseAccount session={account.data} />
          ) : (
            <>
              <h1>Welcome to AI Gateway</h1>
              <p>Sign in to your account or create one.</p>
              <p role="alert">{message}</p>
              <Link variant="primary" href="/auth/login">
                Sign in <ArrowRight />
              </Link>
              <Button type="button" disabled={busy} onClick={begin}>
                {busy ? "Opening registration…" : "Create account"}
              </Button>
            </>
          )}
        </div>
      </section>
    </main>
  );
}
