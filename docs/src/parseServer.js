module.exports = function parseServer(value) {
  try {
    if (!/^https?:\/\/[^/\s?#@\\]+(?:\/v1)?\/?$/i.test(value)) return null;
    const url = new URL(value);
    // The origin is also used verbatim in shell commands.
    if (!/^https?:\/\/[a-z0-9.:[\]_-]+$/i.test(url.origin)) return null;
    return url.origin;
  } catch {
    return null;
  }
};
