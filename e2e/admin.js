// Real-browser acceptance for organization and platform administration (run on a fresh stack).
const { WEB, check, browser, signIn, sql, summary } = require("./lib");

(async () => {
  const b = await browser();
  const open = async (viewport = { width: 1280, height: 900 }) => {
    const ctx = await b.newContext({ viewport });
    const page = await ctx.newPage();
    page.on("dialog", (d) => void d.accept());
    return { ctx, page };
  };
  const row = (page, email) => page.getByTestId(`member-${email}`);

  // --- organization administrator -------------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "admin@demo.example", "/");
    await page.getByTestId("identity").waitFor({ timeout: 15000 });
    await check("org admin sees the Members & roles entry", async () => {
      await page.getByRole("link", { name: "Members & roles" }).first().waitFor({ timeout: 15000 });
      return true;
    });
    await check("org admin sees no Platform administration entry", async () =>
      (await page.getByRole("link", { name: "Platform administration" }).count()) === 0);
    await page.getByRole("link", { name: "Members & roles" }).first().click();
    await check("members table lists seeded members with roles", async () => {
      await row(page, "maria.keller@demo.example").waitFor({ timeout: 15000 });
      return (await row(page, "maria.keller@demo.example").innerText()).includes("category_manager");
    });
    await check("the predefined role catalogue (11 roles) is shown", async () => {
      const text = await page.locator("main").innerText();
      return ["Organization Admin", "CEO / Executive Approver", "Procurement Manager", "Buyer / Purchaser",
        "Department Requester", "Finance / Budget Approver", "Shipping / Logistics",
        "Quality / Technical Reviewer", "Legal / Compliance", "Supplier Manager", "Auditor / Read-only"]
        .every((n) => text.includes(n)) || text.slice(0, 200);
    });
    await check("own row offers no deactivate / role changes (no self-escalation)", async () => {
      const mine = row(page, "admin@demo.example");
      return ((await mine.getByRole("button", { name: "Deactivate" }).count()) === 0 &&
        (await mine.getByLabel(/^Add role/).count()) === 0) || (await mine.innerText());
    });
    await check("invite a member with an initial role", async () => {
      await page.getByLabel("Email").fill("newhire@demo.example");
      await page.getByLabel("Display name").fill("New Hire");
      await page.getByLabel("Job title").last().fill("Junior Buyer");
      await page.getByLabel("Buyer / Purchaser").check();
      await page.getByRole("button", { name: "Add member" }).click();
      await row(page, "newhire@demo.example").waitFor({ timeout: 15000 });
      const t = await row(page, "newhire@demo.example").innerText();
      return (t.includes("Buyer / Purchaser") && t.includes("Junior Buyer") && t.includes("Not signed in yet")) || t;
    });
    await check("duplicate invitation shows a clear error", async () => {
      await page.getByLabel("Email").fill("newhire@demo.example");
      await page.getByLabel("Display name").fill("Dup");
      await page.getByRole("button", { name: "Add member" }).click();
      await page.getByTestId("admin-error").waitFor({ timeout: 15000 });
      return /already a member/i.test(await page.getByTestId("admin-error").innerText());
    });
    await check("assign a second role, then revoke the first (independent)", async () => {
      const r = row(page, "newhire@demo.example");
      await r.getByLabel(/^Add role/).selectOption({ label: "Finance / Budget Approver" });
      await r.getByRole("button", { name: "Assign" }).click();
      await r.locator("ul li", { hasText: "Finance / Budget Approver" }).waitFor({ timeout: 15000 });
      await r.getByRole("button", { name: /Revoke role: Buyer/ }).click();
      await r.locator("ul li", { hasText: "Buyer / Purchaser" }).waitFor({ state: "detached", timeout: 15000 });
      const t = await r.innerText();
      return (t.includes("Finance / Budget Approver") && t.includes("Active")) || t;
    });
    await check("audit rows were written for the administration actions", async () => {
      const n = sql("select count(*) from audit_logs where action like 'organization.%'");
      return Number(n) >= 3 || n;
    });
    await check("deactivate keeps the role and marks the member deactivated", async () => {
      const r = row(page, "newhire@demo.example");
      await r.getByRole("button", { name: "Deactivate" }).click();
      await page.waitForFunction(() => document.querySelector('[data-testid="member-newhire@demo.example"]')?.textContent?.includes("Deactivated"), null, { timeout: 15000 });
      return (await r.innerText()).includes("Finance / Budget Approver");
    });
    await check("reactivate restores the member", async () => {
      const r = row(page, "newhire@demo.example");
      await r.getByRole("button", { name: "Reactivate" }).click();
      await page.waitForFunction(() => /Active/.test(document.querySelector('[data-testid="member-newhire@demo.example"]')?.textContent ?? ""), null, { timeout: 15000 });
      return true;
    });
    await check("the last Organization Admin is protected by the server (API error surfaced)", async () => {
      // Another admin is not available, so give a helper member admin rights via DB is not allowed;
      // instead assert the server rule through the API using the browser session.
      const res = await page.evaluate(async (api) => {
        const s = await (await fetch(api + "/api/v1/auth/session", { credentials: "include" })).json();
        const members = await (await fetch(api + "/api/v1/organization/members", { credentials: "include" })).json();
        const me = members.find((m) => m.email === "admin@demo.example");
        const r = await fetch(`${api}/api/v1/organization/members/${me.user_id}/deactivate`, {
          method: "POST", credentials: "include", headers: { "X-CSRF-Token": s.csrf_token } });
        return [r.status, (await r.json()).error.code];
      }, process.env.E2E_API || "http://localhost:5201");
      return (res[0] === 403 && res[1] === "PRIVILEGE_ESCALATION") || JSON.stringify(res);
    });
    await check("Persian: RTL layout, translated page, no horizontal overflow", async () => {
      await page.getByLabel(/Language/).selectOption("fa");
      await page.getByRole("heading", { name: "اعضا و نقش‌ها" }).waitFor({ timeout: 15000 });
      const dir = await page.evaluate(() => document.documentElement.dir);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      return (dir === "rtl" && !overflow) || `dir=${dir} overflow=${overflow}`;
    });
    await page.getByLabel(/زبان/).selectOption("en");
    await check("English: LTR again", async () =>
      (await page.evaluate(() => document.documentElement.dir)) === "ltr");
    await check("platform area is closed to an org admin (direct URL)", async () => {
      await page.goto(WEB + "/admin/platform");
      await page.getByTestId("platform-error").or(page.getByRole("alert")).first().waitFor({ timeout: 15000 });
      return !(await page.locator("main").innerText()).includes("Provision an organization");
    });
    await ctx.close();
  }

  // --- mobile layout ------------------------------------------------------------------------------
  {
    const { ctx, page } = await open({ width: 390, height: 800 });
    await signIn(page, "admin@demo.example", "/admin/members");
    await row(page, "maria.keller@demo.example").waitFor({ timeout: 15000 });
    await check("390px: no page-level horizontal overflow", async () =>
      !(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1)));
    await ctx.close();
  }

  // --- members without administration permission ----------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "maria.keller@demo.example", "/");
    await page.getByTestId("identity").waitFor({ timeout: 15000 });
    await check("a non-admin has no Members entry", async () =>
      (await page.getByRole("link", { name: "Members & roles" }).count()) === 0);
    await check("a non-admin opening the URL gets a no-access note, not data", async () => {
      await page.goto(WEB + "/admin/members");
      await page.getByText("You do not have permission to view members.").waitFor({ timeout: 15000 });
      return (await page.getByTestId("members-table").count()) === 0;
    });
    await ctx.close();
  }

  // --- platform administrator ---------------------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "platform@ops.example", "/catalog");
    await check("platform admin (no organization) lands on platform administration", async () => {
      await page.getByRole("heading", { name: "Platform administration" }).first().waitFor({ timeout: 20000 });
      return page.url().endsWith("/admin/platform") || page.url();
    });
    await check("only the platform entry is offered; tenant data is not reachable", async () => {
      const links = await page.getByRole("navigation").first().innerText();
      return (!/Product catalog|Upload|Dashboard/.test(links)) || links;
    });
    await check("organizations are listed with metadata only", async () => {
      await page.getByTestId("org-demo-northwind").waitFor({ timeout: 15000 });
      return (await page.getByTestId("org-other-corp").count()) === 1;
    });
    await check("provision an organization with an explicit first administrator", async () => {
      await page.getByLabel("Organization name").fill("Browser Co");
      await page.getByLabel(/^Identifier/).fill("browser-co");
      await page.getByLabel("First administrator email").fill("stranger@nowhere.example");
      await page.getByLabel("First administrator name").fill("Stran Ger");
      await page.getByRole("button", { name: "Provision organization" }).click();
      await page.getByTestId("org-browser-co").waitFor({ timeout: 15000 });
      const t = await page.getByTestId("org-browser-co").innerText();
      return /Active/.test(t) || t;
    });
    await check("platform audit trail recorded the provisioning", async () =>
      Number(sql("select count(*) from platform_audit_events where action = 'platform.organization.provisioned'")) === 1);
    await ctx.close();
  }
  {
    const { ctx, page } = await open();
    await signIn(page, "stranger@nowhere.example", "/");
    await check("the named first administrator can now sign in and administer", async () => {
      await page.getByTestId("identity").waitFor({ timeout: 15000 });
      await page.getByRole("link", { name: "Members & roles" }).first().click();
      await row(page, "stranger@nowhere.example").waitFor({ timeout: 15000 });
      return (await row(page, "stranger@nowhere.example").innerText()).includes("Organization Admin");
    });
    await ctx.close();
  }
  {
    const { ctx, page } = await open();
    await signIn(page, "platform@ops.example", "/admin/platform");
    await page.getByTestId("org-browser-co").waitFor({ timeout: 20000 });
    await check("suspend an organization", async () => {
      await page.getByTestId("org-browser-co").getByRole("button", { name: "Suspend" }).click();
      await page.waitForFunction(() => document.querySelector('[data-testid="org-browser-co"]')?.textContent?.includes("Suspended"), null, { timeout: 15000 });
      return true;
    });
    await ctx.close();
  }
  {
    const { ctx, page } = await open();
    await signIn(page, "stranger@nowhere.example", "/");
    await check("members of a suspended organization are refused", async () => {
      await page.getByTestId("auth-error").waitFor({ timeout: 15000 });
      return /not authorized/i.test(await page.getByTestId("auth-error").innerText());
    });
    await ctx.close();
  }

  await b.close();
  process.exit(summary());
})().catch((e) => {
  console.error(e);
  process.exit(2);
});
