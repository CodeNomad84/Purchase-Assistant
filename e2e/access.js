// Capability/route-guard acceptance in a real browser. Run against the disposable stack only.
// Verifies that shared catalog/import/search surfaces survive capability switches, module routes
// show the correct "module unavailable" message, permission guards avoid doomed data requests,
// and transient /me failures do not block allowed pages.
const { WEB, API, check, browser, signIn, summary } = require("./lib");

const nav = (page) => page.getByRole("navigation", { name: "Primary" });

async function linkVisible(page, name, visible = true) {
  await nav(page)
    .getByRole("link", { name, exact: true })
    .first()
    .waitFor({ state: visible ? "visible" : "hidden", timeout: 15000 });
  return true;
}

async function putSettings(page, patch) {
  return page.evaluate(
    async ([api, patch]) => {
      const session = await (
        await fetch(api + "/api/v1/auth/session", { credentials: "include" })
      ).json();
      const current = await (
        await fetch(api + "/api/v1/organization/settings", { credentials: "include" })
      ).json();
      const settings = {
        ...current.settings,
        ...patch,
        business_capabilities: {
          ...current.settings.business_capabilities,
          ...(patch.business_capabilities || {}),
        },
      };
      const response = await fetch(api + "/api/v1/organization/settings", {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": session.csrf_token },
        body: JSON.stringify({ expected_version: current.version, settings }),
      });
      return response.status;
    },
    [API, patch],
  );
}

async function setCapabilityThroughUi(page, label, enabled) {
  const checkbox = page.getByRole("checkbox", { name: label, exact: true });
  await checkbox.waitFor({ timeout: 15000 });
  if ((await checkbox.isChecked()) !== enabled) await checkbox.click();
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) => r.url().endsWith("/api/v1/organization/settings") && r.request().method() === "PUT",
    ),
    page.getByRole("button", { name: "Save settings" }).click(),
  ]);
  await page.getByText(/Settings saved\./).waitFor({ timeout: 15000 });
  return response.status();
}

async function apiStatuses(page) {
  return page.evaluate(async (api) => {
    const calls = {
      rfqs: "/api/v1/rfqs",
      imports: "/api/v1/imports",
      searches: "/api/v1/searches",
      customers: "/api/v1/customers",
      products: "/api/v1/products?limit=1",
    };
    const out = {};
    for (const [name, path] of Object.entries(calls)) {
      const response = await fetch(api + path, { credentials: "include" });
      out[name] = response.status;
      if (name === "rfqs" || name === "customers") {
        out[`${name}Code`] = (await response.json())?.error?.code;
      }
    }
    return out;
  }, API);
}

(async () => {
  const b = await browser();

  // ------------------------------------------------------------------------------- viewer RBAC
  {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    const calls = [];
    const responses = [];
    const writes = [];
    page.on("request", (request) => {
      if (!request.url().startsWith(API)) return;
      calls.push(request.url().replace(API, ""));
      if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) {
        writes.push(`${request.method()} ${request.url().replace(API, "")}`);
      }
    });
    page.on("response", (response) => {
      if (response.url().startsWith(API)) {
        responses.push([response.status(), response.url().replace(API, "")]);
      }
    });
    await signIn(page, "lena.novak@demo.example", "/");
    await page.getByTestId("identity").waitFor({ timeout: 20000 });

    await check("viewer nav hides Upload, Review and Members but keeps shared surfaces", async () => {
      const visible = [
        ["Dashboard", true],
        ["Product catalog", true],
        ["Supplier discovery", true],
        ["Search history", true],
        ["Organization settings", true],
        ["Upload & import", false],
        ["Review & approval", false],
        ["Members & roles", false],
      ];
      for (const [name, expected] of visible) await linkVisible(page, name, expected);
      return true;
    });

    await check("viewer direct /upload is blocked with no content and no data write", async () => {
      calls.length = 0;
      responses.length = 0;
      writes.length = 0;
      await page.goto(WEB + "/upload");
      await page.getByTestId("permission-denied").waitFor({ timeout: 15000 });
      // During a full page load the guard fails open until /me settles, so the page may issue one
      // read. It must be refused, must never render, and no unsafe method may be attempted.
      const importResponses = responses.filter(([, url]) => url.startsWith("/api/v1/imports"));
      const refused = importResponses.every(([status]) => status === 403);
      const noWrite = writes.length === 0;
      const noPage = (await page.getByRole("heading", { name: "Upload & import" }).count()) === 0;
      return noWrite && refused && noPage || JSON.stringify({ importResponses, writes });
    });

    await check("viewer direct manage routes are guarded", async () => {
      for (const path of ["/rfqs/new", "/quotations/import", "/admin/members"]) {
        await page.goto(WEB + path);
        await page.getByTestId("permission-denied").waitFor({ timeout: 15000 });
        const text = await page.locator("main").innerText();
        if (!/do not have access/i.test(text)) return `${path} -> ${text.slice(0, 160)}`;
      }
      return true;
    });

    await check("viewer direct catalog and search-history pages still load", async () => {
      await page.goto(WEB + "/catalog");
      await page.getByRole("heading", { name: "Product catalog" }).waitFor({ timeout: 15000 });
      await page.goto(WEB + "/history");
      await page.getByRole("heading", { name: "Search history" }).waitFor({ timeout: 15000 });
      return true;
    });
    await ctx.close();
  }


  // --------------------------------------------------------------- capability switches (live)
  {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    await signIn(page, "maria.keller@demo.example", "/settings");
    await page.getByRole("heading", { name: "Organization settings" }).waitFor({ timeout: 20000 });

    await check("saving Procurement off updates navigation immediately", async () => {
      const status = await setCapabilityThroughUi(page, "Procurement", false);
      for (const name of ["Requests", "Quotations", "Comparison", "Review & approval"]) {
        await linkVisible(page, name, false);
      }
      for (const name of ["Upload & import", "Product catalog", "Supplier discovery", "Search history"]) {
        await linkVisible(page, name, true);
      }
      return status === 200 || String(status);
    });

    await check("a procurement module URL shows module-unavailable, not permission-denied", async () => {
      await page.goto(WEB + "/rfqs");
      await page.getByTestId("capability-disabled").waitFor({ timeout: 15000 });
      const text = await page.locator("main").innerText();
      return (
        (/not enabled for your organization/i.test(text) &&
          (await page.getByTestId("permission-denied").count()) === 0) ||
        text.slice(0, 160)
      );
    });

    await check("with Procurement off, shared catalog/import/search endpoints stay 200", async () => {
      const status = await apiStatuses(page);
      return (
        (status.rfqs === 403 &&
          status.rfqsCode === "CAPABILITY_DISABLED" &&
          status.products === 200 &&
          status.imports === 200 &&
          status.searches === 200) ||
        JSON.stringify(status)
      );
    });

    await check("with Procurement off, catalog and upload pages still render", async () => {
      await page.goto(WEB + "/catalog");
      await page.getByRole("heading", { name: "Product catalog" }).waitFor({ timeout: 15000 });
      await page.getByText(/Nitrile|Hex bolt|Control cable/).first().waitFor({ timeout: 15000 });
      await page.goto(WEB + "/upload");
      await page.getByRole("heading", { name: "Upload & import" }).waitFor({ timeout: 15000 });
      return true;
    });

    await check("Persian RTL renders the module-unavailable message", async () => {
      const status = await putSettings(page, { language: "fa" });
      if (status !== 200) return `PUT ${status}`;
      await page.goto(WEB + "/rfqs");
      await page.waitForFunction(() => document.documentElement.dir === "rtl");
      await page.getByTestId("capability-disabled").waitFor({ timeout: 15000 });
      const text = await page.locator("main").innerText();
      const dir = await page.evaluate(() => document.documentElement.dir);
      return dir === "rtl" && /این بخش برای سازمان شما فعال نیست/.test(text);
    });

    await check("restoring English and Procurement shows the module again", async () => {
      const status = await putSettings(page, {
        language: "en",
        business_capabilities: { procurement_enabled: true },
      });
      if (status !== 200) return `PUT ${status}`;
      await page.goto(WEB + "/settings");
      await page.getByRole("heading", { name: "Organization settings" }).waitFor({ timeout: 15000 });
      await linkVisible(page, "Requests", true);
      return (await page.evaluate(() => document.documentElement.dir)) === "ltr";
    });

    await check("Sales off hides customers/sales, blocks their URLs, keeps catalog 200", async () => {
      const status = await putSettings(page, {
        business_capabilities: { sales_enabled: false },
      });
      if (status !== 200) return `PUT ${status}`;
      await page.reload();
      await page.getByRole("heading", { name: "Organization settings" }).waitFor({ timeout: 15000 });
      await linkVisible(page, "Customers", false);
      await linkVisible(page, "Sales", false);
      await linkVisible(page, "Product catalog", true);
      await linkVisible(page, "Requests", true);

      await page.goto(WEB + "/customer-quotes/example");
      await page.getByTestId("capability-disabled").waitFor({ timeout: 15000 });
      const backend = await apiStatuses(page);
      return (
        (backend.customers === 403 &&
          backend.customersCode === "CAPABILITY_DISABLED" &&
          backend.products === 200) ||
        JSON.stringify(backend)
      );
    });

    await check("restore both capabilities and English for later suites", async () => {
      const status = await putSettings(page, {
        language: "en",
        business_capabilities: { sales_enabled: true, procurement_enabled: true },
      });
      await page.goto(WEB + "/catalog");
      await page.getByRole("heading", { name: "Product catalog" }).waitFor({ timeout: 15000 });
      await linkVisible(page, "Customers", true);
      await linkVisible(page, "Requests", true);
      return status === 200 || String(status);
    });
    await ctx.close();
  }

  // ------------------------------------------------- transient /me delay and failure (fail open)
  {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    await page.route("**/api/v1/me", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 6000));
      await route.continue();
    });
    await signIn(page, "maria.keller@demo.example", "/rfqs");
    const started = Date.now();
    await page.waitForURL(WEB + "/rfqs", { timeout: 20000 });
    await check("a slow /me does not block an allowed page", async () => {
      await page.getByRole("heading", { name: "Requests", exact: true }).waitFor({ timeout: 5000 });
      const elapsed = Date.now() - started;
      return elapsed < 5500 || `page took ${elapsed} ms`;
    });
    await ctx.close();
  }
  {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    await page.route("**/api/v1/me", (route) =>
      route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: { code: "INTERNAL_ERROR", message: "test failure" } }),
      }),
    );
    await signIn(page, "maria.keller@demo.example", "/rfqs");
    await page.getByRole("heading", { name: "Requests", exact: true }).waitFor({ timeout: 20000 });
    await check("a failed /me neither blocks the page nor hides allowed navigation", async () => {
      await linkVisible(page, "Requests", true);
      const denied = await page.getByTestId("permission-denied").count();
      const dir = await page.evaluate(() => document.documentElement.dir);
      return denied === 0 && dir === "ltr";
    });
    await check("a failed /me still lets a shared page load", async () => {
      await page.goto(WEB + "/catalog");
      await page.getByRole("heading", { name: "Product catalog" }).waitFor({ timeout: 15000 });
      return (await page.getByTestId("permission-denied").count()) === 0;
    });
    await ctx.close();
  }

  // ------------------------------------------------------- organization switch refreshes rights
  {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    await signIn(page, "multi@demo.example", "/catalog");
    await page.getByRole("heading", { name: "Choose an organization" }).waitFor({ timeout: 20000 });
    await page.getByRole("button", { name: "Other Corp" }).click();
    await page.getByTestId("active-org").filter({ hasText: "Other Corp" }).waitFor({ timeout: 20000 });

    await check("switching to the manager organization loads manager navigation", async () => {
      await page.getByRole("heading", { name: "Product catalog" }).waitFor({ timeout: 15000 });
      await linkVisible(page, "Upload & import", true);
      await linkVisible(page, "Requests", true);
      return true;
    });

    await page.getByLabel("Switch organization").selectOption({
      label: "Northwind Industrial Supply (DEMO)",
    });
    await page
      .getByTestId("active-org")
      .filter({ hasText: "Northwind" })
      .waitFor({ timeout: 20000 });

    await check("switching back drops the previous organization's permissions", async () => {
      await linkVisible(page, "Requests", true);
      await linkVisible(page, "Upload & import", false);
      return (await page.getByTestId("permission-denied").count()) === 0;
    });
    await ctx.close();
  }

  await b.close();
  process.exit(summary());
})();

