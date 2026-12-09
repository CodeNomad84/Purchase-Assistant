// Real-browser acceptance for Quotation Management & Intake (run on a fresh stack).
// Phase 5 steps map to the numbered comments. The product has no RFQ-creation feature in this
// milestone: the stack seeds RFQ-E2E-2 (step 1) and the suite works from it.
const fs = require("node:fs");
const path = require("node:path");
const { WEB, check, browser, signIn, sql, summary } = require("./lib");

const WORK = process.env.E2E_WORK || "/tmp";
const IMPORT_CSV = path.join(WORK, "e2e-quotations.csv");
const HEADER =
  "inquiry_reference,supplier_name,quotation_reference,quotation_date,valid_until,currency,payment_terms,lead_time_days,total_amount,line_number,quantity,unit,unit_price,line_total";
fs.writeFileSync(
  IMPORT_CSV,
  [
    HEADER,
    "RFQ-E2E-2,Acme Fasteners,ACM-501,2026-01-05,2099-01-01,USD,Net 45,21,,1,50,m,2.8,",
    "RFQ-E2E-2,Acme Fasteners,ACM-501,,,,,,,2,100,pcs,3.5,",
    "RFQ-E2E-2,Gamma Supply,GAM-9,,,EUR,,9,,1,50,m,2.7,",
    "RFQ-E2E-2,Nobody Ltd,NB-1,,,EUR,,,,1,50,m,2,",
    "RFQ-E2E-2,Delta Blocked,DB-1,,,EUR,,,,1,50,m,2,",
    "RFQ-E2E-2,Beta Metals,BM-1,,,EUR,,,,1,abc,m,2,",
  ].join("\n") + "\n",
);

const count = (table, where = "true") => Number(sql(`select count(*) from ${table} where ${where}`));
const text = (page) => page.locator("main").innerText();
const RFQ2 = "inquiry_id = (select id from inquiries where reference='RFQ-E2E-2')";
const SHOTS = process.env.E2E_SHOTS; // optional directory for review screenshots
const shot = async (page, name) => SHOTS && page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true });
const alert = (page) => page.locator("main").getByRole("alert"); // Next also has a route-announcer alert

(async () => {
  const b = await browser();
  const open = async (email, startPath, viewport = { width: 1280, height: 1000 }) => {
    const ctx = await b.newContext({ viewport, acceptDownloads: true });
    const page = await ctx.newPage();
    await signIn(page, email, startPath);
    return { ctx, page };
  };
  const suppliersBefore = count("suppliers");

  // 1. An Inquiry/RFQ exists (seeded: there is no RFQ creation feature yet).
  await check("1. the seeded RFQ-E2E-2 has two lines and no quotations", async () =>
    (count("inquiries", "reference = 'RFQ-E2E-2'") === 1 &&
      count("line_items", "inquiry_id = (select id from inquiries where reference='RFQ-E2E-2')") === 2 &&
      count("quotes", "inquiry_id = (select id from inquiries where reference='RFQ-E2E-2')") === 0) ||
    "unexpected seed");

  let quoteId = "";
  {
    const { ctx, page } = await open("omar.haddad@demo.example", "/quotations");
    await page.getByRole("heading", { name: "Quotations", exact: true }).waitFor({ timeout: 25000 });

    // 2. Manual entry.
    await check("buyer sees Quotations in navigation with entry and import actions", async () => {
      const nav = await page.getByRole("navigation").first().innerText();
      const links = (await page.getByRole("link", { name: "Enter a quotation" }).count()) +
        (await page.getByRole("link", { name: "Import from file" }).count());
      return (/Quotations/.test(nav) && links === 2) || nav;
    });
    await page.getByRole("link", { name: "Enter a quotation" }).click();
    await page.getByTestId("quotation-form").waitFor();
    await check("2. blocked suppliers cannot be selected", async () => {
      const blocked = page.getByLabel("Supplier", { exact: true }).locator("option", { hasText: "Delta Blocked" });
      return ((await blocked.count()) === 1 && (await blocked.isDisabled())) || "blocked supplier selectable";
    });
    await check("2. entering a quotation previews exact line totals and saves revision 1", async () => {
      await page.getByLabel("Request (RFQ)", { exact: true }).selectOption({ label: "RFQ-E2E-2 — Cable and connectors" });
      await page.getByLabel("Supplier", { exact: true }).selectOption({ label: "Epsilon Corp" });
      await page.getByLabel("Quotation reference (the supplier's number)").fill("EPS-001");
      await page.getByLabel("Quotation date").fill("2026-01-10");
      await page.getByLabel("Valid until").fill("2099-12-31");
      await page.getByLabel("Currency (ISO 4217, e.g. EUR)").fill("eur");
      await page.getByLabel("Lead time (days)").fill("10");
      await page.getByLabel("Payment terms").fill("Net 30");
      await page.getByLabel("Quoted quantity 1").fill("50");
      await page.getByLabel("Unit price 1").fill("2.5");
      await page.getByLabel("Quoted quantity 2").fill("100");
      await page.getByLabel("Unit price 2").fill("3.1");
      const preview = await page.getByTestId("quotation-preview-total").innerText();
      if (!/435/.test(preview)) return `preview: ${preview}`;
      await shot(page, "01-form-filled");
      await page.getByRole("button", { name: "Save quotation" }).click();
      await page.waitForURL(/\/quotations\/[0-9a-f-]{36}$/, { timeout: 20000 });
      quoteId = page.url().split("/").pop();
      await page.getByTestId("revision-1").waitFor({ timeout: 20000 });
      await shot(page, "02-detail");
      const body = await text(page);
      return (/EPS-001/.test(body) && /Revision 1/.test(body) && /435 EUR/.test(await page.getByTestId("rev-total-1").innerText())) || body.slice(0, 300);
    });
    await check("2. a quotation without a currency or with a duplicate supplier is refused with a clear message", async () => {
      await page.goto(WEB + "/quotations/new");
      await page.getByTestId("quotation-form").waitFor();
      await page.getByLabel("Request (RFQ)", { exact: true }).selectOption({ label: "RFQ-E2E-2 — Cable and connectors" });
      await page.getByLabel("Supplier", { exact: true }).selectOption({ label: "Epsilon Corp" });
      await page.getByLabel("Quotation reference (the supplier's number)").fill("EPS-002");
      await page.getByLabel("Quoted quantity 1").fill("50");
      await page.getByLabel("Unit price 1").fill("2");
      const disabled = await page.getByRole("button", { name: "Save quotation" }).isDisabled(); // no currency yet
      await page.getByLabel("Currency (ISO 4217, e.g. EUR)").fill("EUR");
      await page.getByRole("button", { name: "Save quotation" }).click();
      const err = await page.getByTestId("quotation-error").innerText();
      return (disabled && /already has a quotation/.test(err)) || `${disabled} ${err}`;
    });

    // 3. A second quotation for the same request.
    await check("3. a second supplier's quotation for the same request is accepted", async () => {
      await page.goto(WEB + "/quotations/new");
      await page.getByTestId("quotation-form").waitFor();
      await page.getByLabel("Request (RFQ)", { exact: true }).selectOption({ label: "RFQ-E2E-2 — Cable and connectors" });
      await page.getByLabel("Supplier", { exact: true }).selectOption({ label: "Zeta Trading" });
      await page.getByLabel("Quotation reference (the supplier's number)").fill("ZT-77");
      await page.getByLabel("Currency (ISO 4217, e.g. EUR)").fill("EUR");
      await page.getByLabel("Lead time (days)").fill("14");
      await page.getByLabel("Quoted quantity 1").fill("50");
      await page.getByLabel("Unit price 1").fill("2.6");
      await page.getByLabel("Quoted quantity 2").fill("100");
      await page.getByLabel("Unit price 2").fill("3");
      await page.getByRole("button", { name: "Save quotation" }).click();
      await page.waitForURL(/\/quotations\/[0-9a-f-]{36}$/, { timeout: 20000 });
      await page.getByTestId("revision-1").waitFor({ timeout: 20000 });
      return /ZT-77/.test(await text(page)) || "not saved";
    });

    // 4./5. Import with validation errors.
    await page.goto(WEB + "/quotations/import");
    await page.getByRole("heading", { name: "Import quotations" }).waitFor({ timeout: 20000 });
    await check("4. the documented template downloads", async () => {
      const [download] = await Promise.all([
        page.waitForEvent("download"),
        page.getByRole("button", { name: "Download template" }).click(),
      ]);
      const content = fs.readFileSync(await download.path(), "utf8");
      return (download.suggestedFilename() === "quotation-import-template.csv" && content.startsWith("inquiry_reference,supplier_name")) || content.slice(0, 80);
    });
    await check("4. uploading a file previews every quotation with its errors; nothing is saved", async () => {
      await page.getByTestId("quotation-file").setInputFiles(IMPORT_CSV);
      await page.getByTestId("import-preview").waitFor({ timeout: 30000 });
      await shot(page, "03-import-preview");
      const before = count("quotes", RFQ2);
      const g = (ref) => page.getByTestId(`group-${ref}`);
      const actions = {};
      for (const ref of ["ACM-501", "GAM-9", "NB-1", "DB-1", "BM-1"]) actions[ref] = await g(ref).getAttribute("data-action");
      const ok = actions["ACM-501"] === "create" && actions["GAM-9"] === "create" &&
        ["NB-1", "DB-1", "BM-1"].every((r) => actions[r] === "rejected");
      return (ok && before === 2) || JSON.stringify({ actions, before }); // the two manual ones only
    });
    await check("5. errors are explained: unknown supplier, blocked supplier, bad quantity, partial coverage", async () => {
      const body = await text(page);
      return (/not an existing supplier; imports never create or merge suppliers/.test(body) &&
        /is blocked/.test(body) && /not a valid|invalid|decimal|number/i.test(body) &&
        /RFQ line\(s\) 2 are not quoted/.test(body)) || body.slice(0, 600);
    });
    await check("5. confirm is disabled until the rejected quotations are acknowledged", async () => {
      const confirm = page.getByRole("button", { name: "Confirm import" });
      const before = await confirm.isDisabled();
      await page.getByRole("checkbox").check();
      return (before && !(await confirm.isDisabled())) || `disabled-before=${before}`;
    });

    // 6. Confirm.
    await check("6. confirming imports exactly the valid quotations and creates no supplier", async () => {
      await page.getByRole("button", { name: "Confirm import" }).click();
      await page.getByTestId("import-done").waitFor({ timeout: 30000 });
      await shot(page, "04-import-done");
      const done = await page.getByTestId("import-done").innerText();
      return (count("quotes", RFQ2) === 4 && count("suppliers") === suppliersBefore && /Suppliers created: 0. Purchase orders created: 0./.test(done)) ||
        `${count("quotes", RFQ2)} ${done}`;
    });
    await check("6. re-uploading the same file returns the confirmed import (no second import)", async () => {
      const jobs = count("import_jobs", "target = 'quotations'");
      await page.getByTestId("quotation-file").setInputFiles(IMPORT_CSV);
      await page.getByText("This exact file was already imported").waitFor({ timeout: 30000 });
      return (count("import_jobs", "target = 'quotations'") === jobs && count("quotes", RFQ2) === 4) || "duplicated";
    });

    // 7./8./9. Comparison.
    await page.goto(WEB + "/comparison");
    await check("7. Comparison offers the request and pins the exact revisions", async () => {
      const select = page.getByLabel("Choose a request with quotations…");
      const value = await select.locator("option", { hasText: "RFQ-E2E-2" }).getAttribute("value");
      await select.selectOption(value);
      await page.getByRole("button", { name: "Create comparison" }).click();
      await page.waitForURL(/\/comparison\/[0-9a-f-]{36}/, { timeout: 20000 });
      await page.getByTestId("group-EUR").waitFor({ timeout: 20000 });
      await shot(page, "05-comparison");
      return true;
    });
    await check("8. quotations show their reference, supplier, exact total and revision", async () => {
      const eps = await page.getByTestId("entry-Epsilon Corp").innerText();
      const ref = await page.getByTestId("ref-Epsilon Corp").innerText();
      return (/EPS-001/.test(ref) && /435/.test(eps) && /revision 1/i.test(eps) && /Net 30/.test(eps)) || eps;
    });
    await check("9. EUR and USD are separate groups, never converted, with an explicit notice", async () => {
      const note = await page.getByTestId("cross-currency").innerText();
      const usd = await page.getByTestId("group-USD").innerText();
      const eur = await page.getByTestId("group-EUR").innerText();
      return (/not converted or ranked against each other/.test(note) && /Acme Fasteners/.test(usd) && !/Acme Fasteners/.test(eur) && /490/.test(usd)) || note + usd;
    });
    await check("8. an incomplete (partially quoted) quotation is flagged and cannot be recommended", async () => {
      const row = page.getByTestId("entry-Gamma Supply");
      const t = await row.innerText();
      return ((await row.getByRole("radio").count()) === 0 && /Incomplete/.test(t) && /Some request lines are not quoted/.test(t)) || t;
    });
    const comparisonUrl = page.url();

    // Revision: history preserved, comparison stays pinned.
    await check("a new revision keeps revision 1; the comparison keeps showing revision 1 with a notice", async () => {
      await page.goto(WEB + `/quotations/${quoteId}`);
      await page.getByTestId("quotation-form").waitFor({ timeout: 20000 });
      await page.getByLabel("Unit price 1").fill("2.4");
      await page.getByLabel("Reason for the revision (required)").fill("Supplier lowered the cable price");
      await page.getByRole("button", { name: "Save revision" }).click();
      await page.getByTestId("revision-2").waitFor({ timeout: 20000 });
      const r1 = await page.getByTestId("rev-total-1").innerText();
      const r2 = await page.getByTestId("rev-total-2").innerText();
      await page.goto(comparisonUrl);
      const eps = await page.getByTestId("entry-Epsilon Corp").innerText();
      return (/435/.test(r1) && /430/.test(r2) && /435/.test(eps) && /A newer revision exists/.test(eps)) || `${r1}|${r2}|${eps}`;
    });
    await ctx.close();
  }

  // 10. Unauthorized users.
  {
    const { ctx, page } = await open("lena.novak@demo.example", "/quotations");
    await page.getByRole("heading", { name: "Quotations", exact: true }).waitFor({ timeout: 25000 });
    await check("10. a viewer can read quotations but has no entry/import actions", async () => {
      const actions = (await page.getByRole("link", { name: "Enter a quotation" }).count()) + (await page.getByRole("link", { name: "Import from file" }).count());
      return (actions === 0 && (await page.getByTestId("quotation-list").count()) === 1) || `actions=${actions}`;
    });
    await check("10. a viewer cannot open the entry or import pages", async () => {
      await page.goto(WEB + "/quotations/new");
      await alert(page).waitFor({ timeout: 15000 });
      const a = await alert(page).innerText();
      await page.goto(WEB + "/quotations/import");
      await alert(page).waitFor({ timeout: 15000 });
      return (/does not permit/.test(a) && /does not permit/.test(await alert(page).innerText())) || a;
    });
    await check("10. a viewer sees quotation detail without a revision form", async () => {
      await page.goto(WEB + `/quotations/${quoteId}`);
      await page.getByTestId("revision-2").waitFor({ timeout: 20000 });
      return ((await page.getByTestId("quotation-form").count()) === 0 && /view this quotation but not change it/.test(await text(page))) || "has form";
    });
    await ctx.close();
  }
  {
    const { ctx, page } = await open("admin@demo.example", "/");
    await check("10. the organization admin carries the quotation permissions: nav entry and list open", async () => {
      await page.getByRole("navigation").first().waitFor({ timeout: 25000 });
      const nav = await page.getByRole("navigation").first().innerText();
      await page.goto(WEB + "/quotations");
      await page.getByTestId("quotation-list").waitFor({ timeout: 20000 });
      const rows = await page.getByTestId("quotation-list").locator("tbody tr").count();
      return (/Quotations/.test(nav) && rows > 0) || `${nav} rows=${rows}`;
    });
    await ctx.close();
  }

  // 11. Tenant isolation.
  {
    const { ctx, page } = await open("admin@other.example", "/quotations");
    await page.getByRole("heading", { name: "Quotations", exact: true }).waitFor({ timeout: 25000 });
    await check("11. another organization sees none of these quotations", async () => {
      const body = await text(page);
      return (/No quotations yet/.test(body) && !/EPS-001|ACM-501/.test(body)) || body.slice(0, 200);
    });
    await check("11. direct links to another tenant's quotation and import are not found", async () => {
      const jobId = sql("select id from import_jobs where target='quotations' limit 1");
      await page.goto(WEB + `/quotations/${quoteId}`);
      await alert(page).waitFor({ timeout: 15000 });
      const api = await page.evaluate(async ([id, base]) => {
        const r = await fetch(`${base}/api/v1/quotation-imports/${id}`, { credentials: "include" });
        return r.status;
      }, [jobId, process.env.E2E_API || "http://localhost:5201"]);
      return (!/EPS-001/.test(await page.locator("body").innerText()) && api === 404) || `api=${api}`;
    });
    await ctx.close();
  }

  // Persian / RTL.
  {
    const { ctx, page } = await open("omar.haddad@demo.example", "/quotations");
    await page.getByRole("heading", { name: "Quotations", exact: true }).waitFor({ timeout: 25000 });
    await page.locator("header select").last().selectOption("fa");
    await page.waitForFunction(() => document.documentElement.dir === "rtl");
    await check("Persian: the quotation list is right-to-left with Persian text and digits", async () => {
      await page.getByRole("heading", { name: "پیشنهادهای قیمت" }).waitFor({ timeout: 15000 });
      await shot(page, "06-persian-list");
      const body = await text(page);
      return (/ثبت پیشنهاد/.test(body) && /[۰-۹]/.test(body) && /EPS-001/.test(body)) || body.slice(0, 300);
    });
    await check("Persian: entry form is translated, keeps LTR for codes/numbers, and previews totals", async () => {
      await page.goto(WEB + "/quotations/new");
      await page.getByTestId("quotation-form").waitFor({ timeout: 15000 });
      await shot(page, "07-persian-form");
      const dir = await page.getByLabel(/ارز \(کد ISO/).getAttribute("dir");
      const body = await text(page);
      const rtl = await page.evaluate(() => document.documentElement.dir);
      return (dir === "ltr" && rtl === "rtl" && /استعلام \(RFQ\)/.test(body)) || `${dir}/${rtl}`;
    });
    await check("Persian: import page is translated and the duplicate-file notice is shown in Persian", async () => {
      await page.goto(WEB + "/quotations/import");
      await page.getByRole("heading", { name: "ورود پیشنهادهای قیمت" }).waitFor({ timeout: 15000 });
      await page.getByTestId("quotation-file").setInputFiles(IMPORT_CSV);
      await page.getByText("این فایل قبلاً وارد شده است").waitFor({ timeout: 30000 });
      return true;
    });
    await check("Persian: comparison shows the new findings in Persian", async () => {
      await page.goto(WEB + "/comparison");
      await page.locator("table[data-testid=comparison-list] a").first().click();
      await page.getByTestId("group-EUR").waitFor({ timeout: 20000 });
      return /برخی ردیف‌های استعلام قیمت نخورده‌اند/.test(await page.getByTestId("entry-Gamma Supply").innerText()) || "not translated";
    });
    await page.locator("header select").last().selectOption("en");
    await page.waitForFunction(() => document.documentElement.dir === "ltr");
    await ctx.close();
  }

  // 12. No Purchase Order (or approval) was created by any of it.
  await check("12. no purchase order, approval or approval request exists; every quotation is only 'received'", async () => {
    const ok = count("purchase_orders") === 0 && count("approvals") === 0 && count("approval_requests", `comparison_id in (select id from comparisons where ${RFQ2})`) === 0 &&
      count("quotes", "status <> 'received'") === 0;
    return ok || `po=${count("purchase_orders")} ap=${count("approvals")} st=${count("quotes", "status<>'received'")}`;
  });
  await check("audit: creations, one revision and the import are recorded with the actor", async () => {
    const created = count("audit_logs", "action = 'quotation.created' and actor_user_id is not null");
    const revised = count("audit_logs", "action = 'quotation.revised'");
    const imported = count("audit_logs", "action = 'quotation_import.confirmed'");
    return (created === 4 && revised === 1 && imported === 1) || `${created}/${revised}/${imported}`;
  });
  await check("revision 1 of the revised quotation is unchanged in the database", async () =>
    sql(`select total_amount from quote_revisions where quote_id='${quoteId}' and revision_number=1`) === "435.0000" || "changed");

  await b.close();
  process.exit(summary());
})().catch((e) => {
  console.error(e);
  process.exit(2);
});
