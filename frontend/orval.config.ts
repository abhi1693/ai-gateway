import { defineConfig } from "orval";
export default defineConfig({
  workspace: {
    input: "./openapi.json",
    output: {
      target: "src/lib/api/generated.ts",
      client: "react-query",
      httpClient: "fetch",
      mode: "single",
      override: {
        fetch: { includeHttpResponseReturnType: false },
        mutator: { path: "src/lib/api/request.ts", name: "request" },
      },
    },
  },
});
