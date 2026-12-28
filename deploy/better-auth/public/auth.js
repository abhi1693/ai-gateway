import { createAuthClient } from "better-auth/client";
import { sentinelClient } from "@better-auth/infra/client";

const identifyUrl = document.querySelector('meta[name="identify-url"]').content;
const client = createAuthClient({
  baseURL: location.origin,
  disableDefaultFetchPlugins: true,
  plugins: identifyUrl ? [sentinelClient({ identifyUrl })] : [],
});

const register = location.pathname === "/register";
const form = document.querySelector("form");
const button = form.querySelector("button");
const alert = form.querySelector('[role="alert"]');
const nameField = form.elements.namedItem("name");
const password = form.elements.namedItem("password");
document.title = document.querySelector("h1").textContent = register
  ? "Create your account"
  : "Sign in to AI Gateway";
nameField.parentElement.hidden = !register;
nameField.disabled = !register;
nameField.required = register;
if (register) {
  password.autocomplete = "new-password";
  password.minLength = 8;
  button.textContent = "Create account";
}
form.hidden = false;

async function submit(endpoint, body) {
  const { data: result, error } = await client.$fetch("/" + endpoint, {
    method: "POST",
    body,
  });
  if (error || !result?.url) {
    alert.textContent = error?.message || "Return to AI Gateway and try again.";
    throw new Error();
  }
  return new URL(result.url, location.origin);
}
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  button.disabled = true;
  alert.textContent = "";
  try {
    let next = await submit(register ? "sign-up/email" : "sign-in/email", {
      ...Object.fromEntries(new FormData(form)),
      oauth_query: location.search.slice(1),
    });
    if (
      register &&
      next.origin === location.origin &&
      next.pathname === "/register"
    ) {
      next = await submit("oauth2/continue", {
        created: true,
        oauth_query: next.search.slice(1),
      });
    }
    const gateway = new URL(form.querySelector("a").href);
    if (next.origin !== gateway.origin || next.pathname !== "/auth/callback")
      throw new Error();
    location.replace(next.href);
  } catch {
    alert.textContent ||=
      "Could not continue. Return to AI Gateway and try again.";
    button.disabled = false;
  }
});
