module.exports = async function login(browser, context) {
  const origin = process.env.LIGHTHOUSE_ORIGIN;
  const workspace = process.env.LIGHTHOUSE_WORKSPACE;
  const cookieName = process.env.LIGHTHOUSE_COOKIE_NAME;
  const cookieValue = process.env.LIGHTHOUSE_COOKIE;
  const url = new URL(context.url);
  const pageName = url.pathname.split("/").at(-1);
  if (!origin || !cookieName || !cookieValue || url.origin !== origin) {
    throw new Error("Lighthouse requires a local authenticated fixture");
  }
  if (
    url.pathname !==
      `/o/${process.env.LIGHTHOUSE_ORGANIZATION}/w/${workspace}/${pageName}` ||
    !["overview", "playground"].includes(pageName)
  ) {
    throw new Error("Unexpected Lighthouse target");
  }

  const page = await browser.newPage();
  try {
    await page.setCookie({
      name: cookieName,
      value: cookieValue,
      url: origin,
      httpOnly: true,
    });
    await page.goto(context.url, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(
      (name) =>
        Array.from(document.querySelectorAll("h1, h2")).some(
          (heading) => heading.textContent?.trim() === name,
        ),
      { timeout: 15000 },
      pageName === "overview" ? "Overview" : "Playground",
    );
    if (pageName === "overview") {
      await page.waitForFunction(
        () =>
          Array.from(document.querySelectorAll("h2")).some(
            (heading) => heading.textContent?.trim() === "Request outcomes",
          ),
        { timeout: 15000 },
      );
    }
  } finally {
    await page.close();
  }
};
