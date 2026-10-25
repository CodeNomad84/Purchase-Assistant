// A2.1 regression in a real browser: client-side routing, no refetch on language change,
// organization settings never block navigation.
const { WEB, API, check, browser, signIn, summary } = require("./lib");

(async () => {
  const b = await browser();
  const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  await signIn(page, "maria.keller@demo.example", "/catalog");
  await page.getByTestId("identity").waitFor({ timeout: 20000 });

  const calls = [];
  page.on("request", (r) => r.url().startsWith(API) && calls.push(r.url().replace(API, "")));
  const documents = [];
  page.on("request", (r) => r.isNavigationRequest() && r.frame() === page.mainFrame() && documents.push(r.url()));
  const n = (frag) => calls.filter((u) => u.includes(frag)).length;

  const setOrgLanguage = (language) =>
    page.evaluate(
      async ([api, lang]) => {
        const s = await (await fetch(api + "/api/v1/auth/session", { credentials: "include" })).json();
        const cur = await (await fetch(api + "/api/v1/organization/settings", { credentials: "include" })).json();
        const body = { expected_version: cur.version, settings: { ...cur.settings, language: lang } };
        const r = await fetch(api + "/api/v1/organization/settings", {
          method: "PUT",
          credentials: "include",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": s.csrf_token },
          body: JSON.stringify(body),
        });
        return r.status;
      },
      [API, language],
    );

  await check("sidebar navigation is client-side (no document loads)", async () => {
    documents.length = 0;
    for (const name of [/Upload/, /Product catalog/, /Organization settings/, /Dashboard/]) {
      await page.getByRole("link", { name }).first().click();
      await page.waitForLoadState("networkidle");
    }
    return documents.length === 0 || JSON.stringify(documents);
  });

  await check("each navigation fetches its own data once (no settings refetch on sidebar clicks)", async () => {
    calls.length = 0;
    await page.getByRole("link", { name: /Product catalog/ }).first().click();
    await page.getByRole("heading", { name: "Product catalog" }).waitFor();
    await page.waitForLoadState("networkidle");
    await page.getByRole("link", { name: /Upload/ }).first().click();
    await page.getByRole("heading", { name: "Upload & import" }).waitFor();
    await page.waitForLoadState("networkidle");
    return (n("/organization/settings") === 0 && n("/api/v1/products?") === 1 && n("/api/v1/imports") === 1) || JSON.stringify(calls);
  });

  // Persian organization: the case that used to double-fetch
  await check("org language set to Persian", async () => (await setOrgLanguage("fa")) === 200 || "put failed");
  await check("fresh catalog load in a Persian organization fetches /products once", async () => {
    calls.length = 0;
    await page.goto(WEB + "/catalog");
    await page.waitForFunction(() => document.documentElement.dir === "rtl");
    await page.waitForLoadState("networkidle");
    return n("/api/v1/products?") === 1 || JSON.stringify(calls);
  });
  await check("fresh upload page load in a Persian organization fetches /imports once", async () => {
    calls.length = 0;
    await page.goto(WEB + "/upload");
    await page.waitForLoadState("networkidle");
    return n("/api/v1/imports") === 1 || JSON.stringify(calls);
  });
  await check("switching the language triggers no catalog refetch", async () => {
    await page.goto(WEB + "/catalog");
    await page.waitForLoadState("networkidle");
    calls.length = 0;
    await page.locator("header select").last().selectOption("en");
    await page.waitForFunction(() => document.documentElement.dir === "ltr");
    await page.locator("header select").last().selectOption("fa");
    await page.waitForFunction(() => document.documentElement.dir === "rtl");
    await page.waitForLoadState("networkidle");
    return n("/api/v1/products?") === 0 || JSON.stringify(calls);
  });
  await page.locator("header select").last().selectOption("");
  await check("org language restored to English", async () => (await setOrgLanguage("en")) === 200 || "put failed");

  await check("a slow organization-settings response does not block page content", async () => {
    await page.route("**/api/v1/organization/settings", async (route) => {
      await new Promise((r) => setTimeout(r, 4000));
      await route.continue();
    });
    const t0 = Date.now();
    await page.goto(WEB + "/catalog");
    await page.getByText(/Nitrile|Hex bolt|Control cable/).first().waitFor({ timeout: 3500 });
    const ms = Date.now() - t0;
    await page.unroute("**/api/v1/organization/settings");
    return ms < 3500 || `content took ${ms} ms`;
  });
  await b.close();
  process.exit(summary());
})();
