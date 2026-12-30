module.exports = {
  presets: [require.resolve("@docusaurus/babel/preset")],
  plugins: process.env.DOCS_COVERAGE
    ? [["istanbul", { include: ["src/**/*.js", "src/**/*.jsx"] }]]
    : [],
};
