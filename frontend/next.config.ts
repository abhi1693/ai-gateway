import type { NextConfig } from "next";
const config: NextConfig = {
  output: "export",
  productionBrowserSourceMaps: process.env.BROWSER_COVERAGE === "1",
  poweredByHeader: false,
  devIndicators: false,
};
export default config;
