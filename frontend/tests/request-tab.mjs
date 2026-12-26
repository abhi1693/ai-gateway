export const owner = "a".repeat(32);

export function tab(t, respond) {
  const initial = { location: globalThis.location, window: globalThis.window };
  const redirects = [];
  globalThis.location = {
    origin: "https://gateway.test",
    pathname: "/w/" + owner + "/jobs",
    replace: (target) => redirects.push(target),
  };
  globalThis.window = globalThis;
  t.mock.method(globalThis, "fetch", respond);
  t.after(() => Object.assign(globalThis, initial));
  return redirects;
}
