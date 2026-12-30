const { themes } = require("prism-react-renderer");

const parseServer = require("./src/parseServer");
const gatewayUrl = parseServer(process.env.DOCS_GATEWAY_URL);
if (!gatewayUrl) {
  throw new Error("Set DOCS_GATEWAY_URL to an HTTP or HTTPS gateway origin, e.g. http://localhost:4501");
}

require("./src/openapi/generate")();

const repository = "https://github.com/abhi1693/ai-gateway";

/** @type {import('@docusaurus/types').Config} */
module.exports = {
  title: "AI Gateway",
  customFields: { gatewayUrl },
  url: process.env.DOCS_URL || "https://docs.wardnai.dev",
  baseUrl: "/ai-gateway/",
  favicon: "wardn-ai.svg",
  headTags: process.env.NODE_ENV === "production" ? [
    {
      tagName: "script",
      attributes: {
        async: true,
        src: "https://www.googletagmanager.com/gtm.js?id=GTM-MK5W8C29",
      },
    },
    {
      tagName: "script",
      attributes: {},
      innerHTML: `window.dataLayer = window.dataLayer || [];
function gtag(){dataLayer.push(arguments);}
gtag('js', new Date());`,
    },
  ] : [],
  onBrokenLinks: "throw",
  onBrokenAnchors: "throw",
  markdown: {
    format: "detect",
    hooks: { onBrokenMarkdownLinks: "throw" },
  },
  presets: [
    [
      "classic",
      {
        blog: false,
        sitemap: { ignorePatterns: ["/ai-gateway/search"] },
        docs: {
          path: "content",
          routeBasePath: "/",
          sidebarPath: "./sidebars.js",
        },
        theme: { customCss: "./src/css/custom.css" },
      },
    ],
  ],
  themes: [
    [
      "@easyops-cn/docusaurus-search-local",
      {
        indexBlog: false,
        docsRouteBasePath: "/",
      },
    ],
  ],
  themeConfig: {
    colorMode: { respectPrefersColorScheme: true },
    navbar: {
      title: "AI Gateway",
      logo: { alt: "", src: "wardn-ai.svg" },
      items: [
        {
          type: "docSidebar",
          sidebarId: "documentation",
          label: "Documentation",
          className: "nav-docs",
          position: "left",
        },
        {
          type: "docSidebar",
          sidebarId: "providers",
          label: "Providers",
          className: "nav-providers",
          position: "left",
        },
        {
          type: "docSidebar",
          sidebarId: "apiReference",
          label: "API Reference",
          className: "nav-api-reference",
          position: "left",
        },
        {
          type: "docSidebar",
          sidebarId: "compare",
          label: "Compare",
          className: "nav-compare",
          position: "left",
        },
        { type: "custom-server", position: "right" },
        { type: "search", position: "right" },
        {
          href: repository,
          label: "GitHub",
          "aria-label": "GitHub",
          className: "nav-github",
          position: "right",
        },
      ],
    },
    prism: {
      theme: themes.github,
      darkTheme: themes.dracula,
      additionalLanguages: ["bash", "python", "toml", "php", "go", "java", "ruby"],
    },
  },
};
