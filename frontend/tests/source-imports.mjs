import { registerHooks } from "node:module";

// Resolve the app's extensionless TypeScript imports without bundling or
// substituting the modules whose behavior and coverage these tests exercise.
const source = new URL("../src/", import.meta.url);
export function resolveSourceImports() {
  return registerHooks({
    resolve(specifier, context, next) {
      if (context.parentURL?.startsWith(source.href)) {
        if (specifier.startsWith("@/"))
          return next(
            new URL(specifier.slice(2) + ".ts", source).href,
            context,
          );
        if (specifier.startsWith("./") || specifier.startsWith("../"))
          return next(specifier + ".ts", context);
      }
      return next(specifier, context);
    },
  });
}
