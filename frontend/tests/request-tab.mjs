export const organization = "b".repeat(32);
export const owner = "a".repeat(32);

export function tab(t, respond) {
  const initial = {
    location: globalThis.location,
    window: globalThis.window,
    sessionStorage: globalThis.sessionStorage,
  };
  const saved = new Map();
  globalThis.sessionStorage = {
    getItem: (key) => saved.get(key) ?? null,
    setItem: (key, value) => saved.set(key, value),
    removeItem: (key) => saved.delete(key),
  };
  const redirects = [];
  globalThis.location = {
    origin: "https://gateway.test",
    pathname: "/o/" + organization + "/w/" + owner + "/jobs",
    search: "",
    replace: (target) => redirects.push(target),
  };
  globalThis.window = globalThis;
  t.mock.method(globalThis, "fetch", respond);
  t.after(() => Object.assign(globalThis, initial));
  return redirects;
}
