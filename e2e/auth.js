// Real-browser authentication acceptance: login, logout, protected routes, RBAC, tenancy.
const { WEB, API, check, browser, signIn, sql, summary } = require("./lib");

(async () => {
  const b = await browser();
  const newPage = async () => {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 800 } });
    return { ctx, page: await ctx.newPage() };
  };

  // 1-4: anonymous gate, login, cookie hygiene, persistence, logout
  {
    const { ctx, page } = await newPage();
    const apiCalls = [];
    page.on("response", (r) => r.url().startsWith(API + "/api/v1/") && apiCalls.push([r.status(), r.url()]));
    await check("anonymous visit to a protected route is redirected to the IdP", async () => {
      await page.goto(WEB + "/catalog");
      await page.waitForURL(/localhost:5200\/authorize/, { timeout: 15000 });
      return true;
    });
    await check("no protected data was requested before authentication", () =>
      !apiCalls.some(([, u]) => /\/(products|dashboard|imports)/.test(u)) || JSON.stringify(apiCalls));
    await page.selectOption("#sub", { label: "maria.keller@demo.example" });
    await page.click("button[type=submit]");
    await check("login returns to the originally requested page, signed in", async () => {
      await page.waitForURL(WEB + "/catalog", { timeout: 15000 });
      await page.getByRole("heading", { name: /catalog/i }).first().waitFor({ timeout: 15000 });
      return (await page.getByTestId("identity").innerText()).includes("Maria Keller");
    });
    await check("header shows active organization", async () =>
      (await page.getByTestId("active-org").innerText()).includes("Northwind"));
    await check("session cookie is HttpOnly + SameSite=Lax and invisible to scripts", async () => {
      const c = (await ctx.cookies()).find((x) => x.name === "procurement_session");
      const js = await page.evaluate(() => document.cookie);
      return !!c && c.httpOnly && c.sameSite === "Lax" && !js.includes("procurement_session") || JSON.stringify(c);
    });
    await check("no token or credential in localStorage/sessionStorage", async () => {
      const dump = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]));
      return !/token|session|secret|jwt/i.test(dump) || dump;
    });
    await check("session survives a reload", async () => {
      await page.reload();
      await page.getByTestId("identity").waitFor({ timeout: 15000 });
      return true;
    });
    await check("sidebar navigation works while signed in", async () => {
      await page.getByRole("link", { name: /Upload/ }).first().click();
      await page.waitForURL(/\/upload/);
      return true;
    });
    const staleCookie = (await ctx.cookies()).find((x) => x.name === "procurement_session").value;
    await check("logout ends at the signed-out state and revokes the session", async () => {
      await page.getByRole("button", { name: "Sign out" }).click();
      await page.waitForURL(/localhost:5200\/authorize|localhost:3201\/?$/, { timeout: 15000 });
      // after logout the app must send the visitor back to sign-in, never show data
      await page.goto(WEB + "/catalog");
      await page.waitForURL(/localhost:5200\/authorize/, { timeout: 15000 });
      return true;
    });
    await check("the old session cookie no longer works against the API", async () => {
      const r = await fetch(API + "/api/v1/me", { headers: { cookie: `procurement_session=${staleCookie}` } });
      return r.status === 401 || String(r.status);
    });
    await ctx.close();
  }

  // 5: failed authentication shows a safe message
  {
    const { ctx, page } = await newPage();
    await signIn(page, "stranger@nowhere.example", "/");
    await check("unprovisioned identity gets a safe error and no access", async () => {
      await page.getByTestId("auth-error").waitFor({ timeout: 15000 });
      const text = await page.getByTestId("auth-error").innerText();
      const body = await page.locator("body").innerText();
      return (/not authorized/i.test(text) && !/Dashboard|Product catalog/.test(body) && !/sub-|stack|Traceback/i.test(body)) || text;
    });
    await ctx.close();
  }

  // 6: expired session
  {
    const { ctx, page } = await newPage();
    await signIn(page, "omar.haddad@demo.example", "/catalog");
    await page.getByTestId("identity").waitFor({ timeout: 15000 });
    sql("update auth_sessions set idle_expires_at = now() - interval '1 minute'");
    await check("an expired session requires re-authentication (no stale data)", async () => {
      await page.getByRole("link", { name: /Upload/ }).first().click();
      await page.getByTestId("auth-error").waitFor({ timeout: 15000 });
      const text = await page.locator("body").innerText();
      return (/session has ended/i.test(text) && !/Upload & import/.test(await page.locator("main").innerText())) || text.slice(0, 120);
    });
    await ctx.close();
  }

  // 7: RBAC in the UI
  {
    const { ctx, page } = await newPage();
    await signIn(page, "lena.novak@demo.example", "/settings");
    await check("viewer sees settings read-only", async () => {
      await page.getByRole("heading", { name: /organization settings/i }).first().waitFor({ timeout: 15000 });
      const text = await page.locator("main").innerText();
      const save = page.getByRole("button", { name: /save settings/i });
      const saveBlocked = (await save.count()) === 0 || (await save.isDisabled());
      return (/your role does not permit changing them/i.test(text) && saveBlocked) || text.slice(0, 160);
    });
    await check("viewer: API refuses an import upload with 403", async () => {
      const r = await page.evaluate(async (api) => {
        const s = await (await fetch(api + "/api/v1/auth/session", { credentials: "include" })).json();
        const f = new FormData();
        f.append("file", new Blob(["a,b\n1,2\n"], { type: "text/csv" }), "a.csv");
        const res = await fetch(api + "/api/v1/imports", { method: "POST", body: f, credentials: "include", headers: { "X-CSRF-Token": s.csrf_token } });
        return res.status;
      }, API);
      return r === 403 || String(r);
    });
    await check("cross-site style request without CSRF token is refused", async () => {
      const r = await page.evaluate(async (api) => (await fetch(api + "/api/v1/auth/logout", { method: "POST", credentials: "include" })).status, API);
      return r === 403 || String(r);
    });
    await ctx.close();
  }
  {
    const { ctx, page } = await newPage();
    await signIn(page, "maria.keller@demo.example", "/settings");
    await check("category manager can edit organization settings", async () => {
      await page.getByRole("heading", { name: /organization settings/i }).first().waitFor({ timeout: 15000 });
      return (await page.getByRole("button", { name: /save/i }).count()) > 0;
    });
    await ctx.close();
  }

  // 8: multi-organization + tenant isolation
  {
    const { ctx, page } = await newPage();
    await signIn(page, "multi@demo.example", "/catalog");
    await check("multi-organization user must pick an organization first", async () => {
      await page.getByRole("heading", { name: "Choose an organization" }).waitFor({ timeout: 15000 });
      return (await page.locator("body").innerText()).includes("Other Corp");
    });
    await page.getByRole("button", { name: "Other Corp" }).click();
    await check("other tenant sees none of the first tenant's products", async () => {
      await page.getByTestId("active-org").waitFor({ timeout: 15000 });
      await page.waitForLoadState("networkidle");
      const text = await page.locator("main").innerText();
      return (!/Hex bolt|Control cable/.test(text) && (await page.getByTestId("active-org").innerText()).includes("Other Corp")) || text.slice(0, 160);
    });
    await ctx.close();
  }
  await b.close();
  process.exit(summary());
})();
