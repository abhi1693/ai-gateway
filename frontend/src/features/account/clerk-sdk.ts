import { clerkJSScriptUrl } from "@clerk/shared/loadClerkJsScript";
import type { BrowserClerk, UserSettingsResource } from "@clerk/shared/types";

export type GatewayClerk = BrowserClerk & {
  // Clerk exposes the instance's field policy only on its environment resource.
  __internal_environment?: {
    userSettings?: UserSettingsResource;
    displayConfig?: { signInUrl?: string; signUpUrl?: string };
  };
};

declare global {
  interface Window {
    Clerk?: GatewayClerk;
  }
}

export async function loadClerk(publishableKey: string) {
  if (!window.Clerk) {
    await new Promise<void>((resolve, reject) => {
      const script = document.createElement("script");
      script.src = clerkJSScriptUrl({ publishableKey });
      script.dataset.clerkPublishableKey = publishableKey;
      script.crossOrigin = "anonymous";
      script.onload = () => resolve();
      script.onerror = () => reject(new Error("Could not load Clerk"));
      document.head.append(script);
    });
  }
  const clerk = window.Clerk;
  if (!clerk) throw new Error();
  await clerk.load({ telemetry: false });
  if (!clerk.client) throw new Error();
  return clerk;
}

export function message(error: unknown) {
  if (
    error &&
    typeof error === "object" &&
    "errors" in error &&
    Array.isArray(error.errors)
  ) {
    const detail = error.errors[0]?.longMessage || error.errors[0]?.message;
    if (typeof detail === "string") return detail;
  }
  return "Could not complete this step. Please try again.";
}

export const fields = {
  first_name: ["First name", "firstName", "text", "given-name"],
  last_name: ["Last name", "lastName", "text", "family-name"],
  username: ["Username", "username", "text", "username"],
  email_address: ["Email address", "emailAddress", "email", "email"],
  phone_number: ["Phone number", "phoneNumber", "tel", "tel"],
  password: ["Password", "password", "password", "new-password"],
} as const;
export type Field = keyof typeof fields;
export const fieldNames = Object.keys(fields).filter((key): key is Field =>
  Object.hasOwn(fields, key),
);

export function hosted(
  clerk: GatewayClerk,
  register: boolean,
  complete: string,
) {
  const config = clerk.__internal_environment?.displayConfig;
  const url = register ? config?.signUpUrl : config?.signInUrl;
  if (!url) throw new Error();
  const destination = new URL(url);
  if (
    destination.protocol !== "https:" ||
    destination.origin === location.origin
  )
    throw new Error();
  destination.searchParams.set("redirect_url", complete);
  location.assign(destination);
}

export type Challenge = "email_code" | "phone_code";
type Actions = {
  client: NonNullable<BrowserClerk["client"]>;
  attributes: UserSettingsResource["attributes"];
  details: Field[];
  continuation: boolean;
  identifier: string;
  challenge?: Challenge;
  setChallenge: (challenge: Challenge) => void;
  activate: (session: string | null) => Promise<void>;
  fallback: () => void;
};

export function clerkActions({
  client,
  attributes,
  details,
  continuation,
  identifier,
  challenge,
  setChallenge,
  activate,
  fallback,
}: Actions) {
  const { signIn, signUp } = client;
  async function sendSignUpCode(method: Challenge) {
    if (method === "email_code")
      await signUp.prepareEmailAddressVerification({ strategy: method });
    else await signUp.preparePhoneNumberVerification({ strategy: method });
    setChallenge(method);
  }
  async function create(data: FormData) {
    const values = Object.fromEntries(
      details
        .map((name) => fields[name][1])
        .map((key) => [key, data.get(key)])
        .filter(([, value]) => value),
    );
    const code = String(data.get("code") || "").trim();
    async function submit() {
      if (challenge === "email_code")
        return signUp.attemptEmailAddressVerification({ code });
      if (challenge === "phone_code")
        return signUp.attemptPhoneNumberVerification({ code });
      return continuation ? signUp.update(values) : signUp.create(values);
    }
    const result = await submit();
    if (result.status === "complete") return activate(result.createdSessionId);
    if (result.missingFields.length) return fallback();
    if (
      result.unverifiedFields.includes("email_address") &&
      attributes.email_address.verifications.includes("email_code")
    )
      return sendSignUpCode("email_code");
    if (
      result.unverifiedFields.includes("phone_number") &&
      attributes.phone_number.verifications.includes("phone_code")
    )
      return sendSignUpCode("phone_code");
    fallback();
  }
  async function sendLoginCode(address: string) {
    const attempt = await signIn.create({ identifier: address });
    const factor = attempt.supportedFirstFactors?.find(
      (f) => f.strategy === "email_code" || f.strategy === "phone_code",
    );
    if (!factor) return fallback();
    if (factor.strategy === "email_code")
      await attempt.prepareFirstFactor({
        strategy: factor.strategy,
        emailAddressId: factor.emailAddressId,
      });
    else
      await attempt.prepareFirstFactor({
        strategy: factor.strategy,
        phoneNumberId: factor.phoneNumberId,
      });
    setChallenge(factor.strategy);
  }
  async function loginWith(data: FormData) {
    if (!challenge && !attributes.password?.enabled)
      return sendLoginCode(identifier.trim());
    const result = challenge
      ? await signIn.attemptFirstFactor({
          strategy: challenge,
          code: String(data.get("code")).trim(),
        })
      : await signIn.create({
          identifier: identifier.trim(),
          password: String(data.get("password")),
        });
    if (result.status === "complete") return activate(result.createdSessionId);
    fallback();
  }

  return { create, loginWith, sendLoginCode, sendSignUpCode };
}
