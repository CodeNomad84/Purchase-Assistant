// Real-browser acceptance for RFQ creation and lifecycle: RFQ -> quotations -> comparison ->
// recommendation -> approval, run on a fresh disposable stack. Numbers map to the milestone's
// Phase 4 list. Reject/changes-requested paths are covered by the backend integration tests.
const fs = require("node:fs");
const path = require("node:path");
const { WEB, API, check, browser, signIn, sql, summary } = require("./lib");

const WORK = process.env.E2E_WORK || "/tmp";
const SHOTS = process.env.E2E_SHOTS;
const shot = async (page, name) => SHOTS && page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true });
const count = (table, where = "true") => Number(sql(`select count(*) from ${table} where ${where}`));
const text = (page) => page.locator("main").innerText();
const alertOf = (page) => page.locator("main").getByRole("alert");
const status = (page) => page.getByTestId("rfq-status").first().getAttribute("data-status");

(async () => {
  const b = await browser();
  const open = async (email, startPath, viewport = { width: 1280, height: 1000 }) => {
    const ctx = await b.newContext({ viewport, acceptDownloads: true });
    const page = await ctx.newPage();
    page.on("dialog", (d) => void d.accept()); // the approve action asks for confirmation
    await signIn(page, email, startPath);
    return { ctx, page };
  };
  let rfqUrl = "";
  let reference = "";
  let draft2Url = "";

  // 1./2. requester creates an RFQ with several items --------------------------------------------
  const req = await open("requester@demo.example", "/rfqs");
  {
    const { page } = req;
    await page.getByRole("heading", { name: "Requests", exact: true }).waitFor({ timeout: 25000 });
    await check("1. an authorized requester sees Requests in the navigation and can start a new one", async () => {
      await page.getByRole("navigation").first().getByRole("link", { name: "Requests" }).waitFor({ timeout: 15000 });
      const nav = await page.getByRole("navigation").first().innerText();
      return (/Requests/.test(nav) && (await page.getByRole("link", { name: "New request" }).count()) === 1) || nav;
    });
    await page.getByRole("link", { name: "New request" }).click();
    await page.getByTestId("rfq-form").waitFor();
    await check("2. quantities are validated before saving (zero and >6 decimals refused)", async () => {
      await page.getByLabel("Title", { exact: true }).fill("Workshop supplies Q4");
      await page.getByLabel("Item description 1").fill("Hex bolt M10x50");
      await page.getByLabel("Quantity 1").fill("0");
      await page.getByLabel("Unit 1").fill("pcs");
      await page.getByRole("button", { name: "Save draft" }).click();
      const first = await page.getByTestId("rfq-error").innerText();
      await page.getByLabel("Quantity 1").fill("1.1234567");
      await page.getByRole("button", { name: "Save draft" }).click();
      const second = await page.getByTestId("rfq-error").innerText();
      return (/greater than zero/.test(first) && /greater than zero/.test(second) && count("inquiries", "title = 'Workshop supplies Q4'") === 0) || first;
    });
    await check("2. create an RFQ with multiple items, specifications and a description", async () => {
      await page.getByLabel("Description / notes").fill("Quarterly restock for the workshop");
      await page.getByLabel("Required specification 1").fill("A2-70 stainless, DIN 933");
      await page.getByLabel("Quantity 1").fill("100");
      await page.getByRole("button", { name: "Add item" }).click();
      await page.getByLabel("Item description 2").fill("Cable 3x1.5");
      await page.getByLabel("Quantity 2").fill("50");
      await page.getByLabel("Unit 2").fill("m");
      await shot(page, "01-rfq-form");
      await page.getByRole("button", { name: "Save draft" }).click();
      await page.waitForURL(/\/rfqs\/[0-9a-f-]{36}$/, { timeout: 20000 });
      await page.getByTestId("rfq-lines").waitFor();
      rfqUrl = page.url();
      reference = (await page.getByRole("heading", { level: 1 }).innerText()).split("—")[0].trim();
      const lines = await page.getByTestId("rfq-lines").innerText();
      return ((await status(page)) === "draft" && /^RFQ-\d{4}-\d{4}$/.test(reference) && /Hex bolt/.test(lines) && /Cable/.test(lines) && /DIN 933/.test(lines)) || `${reference} ${lines}`;
    });
    await check("2. the draft records the requester and has no quotations, suppliers or purchase orders", async () =>
      /Requester: REQUESTER/i.test(await text(page)) && count("quotes", `inquiry_id = (select id from inquiries where reference='${reference}')`) === 0 && count("purchase_orders") === 0);

    // 3. edit the draft
    await check("3. edit the draft: title and a quantity change, version increments", async () => {
      await page.getByRole("link", { name: "Edit draft" }).click();
      await page.getByTestId("rfq-form").waitFor();
      await page.getByLabel("Title", { exact: true }).fill("Workshop supplies Q4 (revised)");
      await page.getByLabel("Quantity 2").fill("60");
      await page.getByRole("button", { name: "Save draft" }).click();
      await page.waitForURL(/\/rfqs\/[0-9a-f-]{36}$/, { timeout: 20000 });
      await page.getByTestId("rfq-lines").waitFor();
      const body = await text(page);
      return (/revised/.test(body) && /Version 2/.test(body) && /60 m/.test(await page.getByTestId("rfq-lines").innerText())) || body.slice(0, 300);
    });
    await check("3. the edit is in the lifecycle history with the actor", async () => {
      const h = await page.getByTestId("rfq-history").innerText();
      return (/Draft created/.test(h) && /Draft edited/.test(h) && /REQUESTER/i.test(h)) || h;
    });
  }

  // 4. draft rules seen by procurement staff
  const buyer = await open("omar.haddad@demo.example", "/quotations/new");
  {
    const { page } = buyer;
    await page.getByTestId("quotation-form").waitFor({ timeout: 25000 });
    await check("4. a draft takes no quotations: it is not offered in the quotation form", async () => {
      const opts = await page.locator("#quotation-request option").allInnerTexts();
      return !opts.some((o) => o.includes(reference)) || opts.join("|");
    });
  }

  // second draft: ownership, cancel, concurrency
  {
    const { page } = req;
    await page.goto(WEB + "/rfqs/new");
    await page.getByTestId("rfq-form").waitFor();
    await page.getByLabel("Title", { exact: true }).fill("Spare filters (draft 2)");
    await page.getByLabel("Item description 1").fill("Oil filter");
    await page.getByLabel("Quantity 1").fill("4");
    await page.getByLabel("Unit 1").fill("pcs");
    await page.getByRole("button", { name: "Save draft" }).click();
    await page.waitForURL(/\/rfqs\/[0-9a-f-]{36}$/, { timeout: 20000 });
    draft2Url = page.url();
  }
  await check("3. concurrent editors: the second save is refused with a clear message and no lost update", async () => {
    const a = await open("requester@demo.example", draft2Url.replace(WEB, "") + "/edit");
    const c = await open("requester@demo.example", draft2Url.replace(WEB, "") + "/edit");
    await a.page.getByTestId("rfq-form").waitFor({ timeout: 25000 });
    await c.page.getByTestId("rfq-form").waitFor({ timeout: 25000 });
    await a.page.getByLabel("Title", { exact: true }).fill("Spare filters (A)");
    await a.page.getByRole("button", { name: "Save draft" }).click();
    await a.page.waitForURL(/\/rfqs\/[0-9a-f-]{36}$/, { timeout: 20000 });
    await c.page.getByLabel("Title", { exact: true }).fill("Spare filters (C)");
    await c.page.getByRole("button", { name: "Save draft" }).click();
    await c.page.getByTestId("rfq-conflict").waitFor({ timeout: 15000 });
    const title = sql("select title from inquiries where title like 'Spare filters%'");
    await a.ctx.close();
    await c.ctx.close();
    return title === "Spare filters (A)" || title;
  });
  {
    const other = await open("requester2@demo.example", draft2Url.replace(WEB, ""));
    await check("12. another requester can read a draft but has no edit/submit/cancel controls", async () => {
      await other.page.getByTestId("rfq-lines").waitFor({ timeout: 25000 });
      const actions = await other.page.getByTestId("rfq-actions").count();
      await other.page.goto(draft2Url + "/edit");
      await alertOf(other.page).waitFor({ timeout: 15000 });
      return (actions === 0 && /view this request but not change it/.test(await text(other.page))) || `actions=${actions}`;
    });
    await other.ctx.close();
  }
  await check("3. a draft can be cancelled, but only with a reason", async () => {
    const { page } = req;
    await page.goto(draft2Url);
    await page.getByTestId("rfq-lines").waitFor({ timeout: 20000 });
    await page.getByRole("button", { name: "Cancel request" }).click();
    await page.getByRole("button", { name: "Confirm cancellation" }).click();
    const refused = await page.getByTestId("rfq-error").innerText();
    await page.getByLabel("Reason").fill("Raised by mistake");
    await page.getByRole("button", { name: "Confirm cancellation" }).click();
    await page.getByTestId("rfq-status").and(page.locator("[data-status=cancelled]")).waitFor({ timeout: 15000 });
    return (/reason is required/i.test(refused) && (await page.getByTestId("rfq-actions").count()) === 0) || refused;
  });

  // 4. submit
  {
    const { page } = req;
    await page.goto(rfqUrl);
    await page.getByTestId("rfq-lines").waitFor({ timeout: 20000 });
    await check("4. submit the RFQ for quotation; the items freeze", async () => {
      await page.getByRole("button", { name: "Submit for quotation" }).click();
      await page.getByTestId("rfq-status").and(page.locator("[data-status=open]")).waitFor({ timeout: 15000 });
      await shot(page, "02-rfq-open");
      return ((await page.getByRole("link", { name: "Edit draft" }).count()) === 0 && /Collecting quotations/.test(await text(page))) || "still editable";
    });
    await check("4. a submitted RFQ cannot be edited even by direct URL", async () => {
      await page.goto(rfqUrl + "/edit");
      await alertOf(page).waitFor({ timeout: 15000 });
      return ((await page.getByTestId("rfq-form").count()) === 0 && /not change it/.test(await text(page))) || (await text(page));
    });
  }

  // 5. quotations from several suppliers (manual), reached from the RFQ page
  {
    const { page } = buyer;
    await page.goto(rfqUrl);
    await page.getByTestId("rfq-linked").waitFor({ timeout: 25000 });
    await check("5. the RFQ page links to quotation entry with the request preselected", async () => {
      await page.getByRole("link", { name: "Enter a quotation" }).click();
      await page.getByTestId("quotation-form").waitFor({ timeout: 20000 });
      const selected = await page.locator("#quotation-request").inputValue();
      return (page.url().includes("?inquiry=") && selected.length === 36) || selected;
    });
    const enter = async (supplier, ref, currency, p1, p2, extra) => {
      await page.goto(rfqUrl);
      await page.getByRole("link", { name: "Enter a quotation" }).click();
      await page.getByTestId("quotation-form").waitFor({ timeout: 20000 });
      await page.getByLabel("Supplier", { exact: true }).selectOption({ label: supplier });
      await page.getByLabel("Quotation reference (the supplier's number)").fill(ref);
      await page.getByLabel("Currency (ISO 4217, e.g. EUR)").fill(currency);
      if (extra) {
        await page.getByLabel("Lead time (days)").fill("10");
        await page.getByLabel("Payment terms").fill("Net 30");
        await page.getByLabel("Valid until").fill("2099-12-31");
      }
      await page.getByLabel("Quoted quantity 1").fill("100");
      await page.getByLabel("Unit price 1").fill(p1);
      await page.getByLabel("Quoted quantity 2").fill("60");
      await page.getByLabel("Unit price 2").fill(p2);
      await page.getByRole("button", { name: "Save quotation" }).click();
      await page.waitForURL(/\/quotations\/[0-9a-f-]{36}$/, { timeout: 20000 });
      await page.getByTestId("revision-1").waitFor({ timeout: 20000 });
    };
    await check("5. quotations from two suppliers in two currencies are entered", async () => {
      await enter("Epsilon Corp", "EPS-900", "EUR", "0.5", "1.5", true);
      await enter("Zeta Trading", "ZT-900", "USD", "0.6", "1.4", false); // no lead time / terms
      return count("quotes", `inquiry_id = (select id from inquiries where reference='${reference}')`) === 2;
    });
  }

  // 6. import a quotation file addressed to this RFQ
  {
    const { page } = buyer;
    const HEADER = "inquiry_reference,supplier_name,quotation_reference,quotation_date,valid_until,currency,payment_terms,lead_time_days,total_amount,line_number,quantity,unit,unit_price,line_total";
    const file = path.join(WORK, "e2e-lifecycle-quotes.csv");
    fs.writeFileSync(file, [
      HEADER,
      `${reference},Acme Fasteners,ACM-900,,2099-01-01,EUR,Net 45,12,,1,100,pcs,0.45,`,
      `${reference},Acme Fasteners,ACM-900,,,,,,,2,60,m,1.6,`,
      `${reference},Beta Metals,BM-900,,,EUR,,,,1,100,pcs,0.1,`,
      `${reference},Nobody Ltd,NB-900,,,EUR,,,,1,100,pcs,0.1,`,
    ].join("\n") + "\n");
    await page.goto(rfqUrl);
    await page.getByRole("link", { name: "Import quotations" }).click();
    await page.getByRole("heading", { name: "Import quotations" }).waitFor({ timeout: 20000 });
    await check("6. the import preview shows errors and review-required cases; nothing is saved yet", async () => {
      await page.getByTestId("quotation-file").setInputFiles(file);
      await page.getByTestId("import-preview").waitFor({ timeout: 30000 });
      await shot(page, "03-import-preview");
      const body = await text(page);
      return (/not an existing supplier; imports never create or merge suppliers/.test(body) && /RFQ line\(s\) 2 are not quoted/.test(body) &&
        (await page.getByTestId("group-ACM-900").getAttribute("data-action")) === "create" && count("quotes", `quotation_reference in ('ACM-900','BM-900')`) === 0) || body.slice(0, 500);
    });
    await check("6. confirming imports the valid quotations, creates no supplier", async () => {
      const suppliers = count("suppliers");
      await page.getByRole("checkbox").check();
      await page.getByRole("button", { name: "Confirm import" }).click();
      await page.getByTestId("import-done").waitFor({ timeout: 30000 });
      return (count("quotes", `quotation_reference in ('ACM-900','BM-900')`) === 2 && count("suppliers") === suppliers) || "wrong counts";
    });
  }

  // 7./8./9. compare, recommend, submit
  {
    const { page } = buyer;
    await page.goto(rfqUrl);
    await page.getByTestId("rfq-linked").waitFor({ timeout: 25000 });
    await check("7. the RFQ page lists all four quotations", async () => {
      const t = await page.getByTestId("rfq-linked").innerText();
      return (/Epsilon Corp/.test(t) && /Zeta Trading/.test(t) && /Acme Fasteners/.test(t) && /Beta Metals/.test(t)) || t.slice(0, 400);
    });
    await check("7. start a comparison from the RFQ page; the request moves to evaluation", async () => {
      await page.getByRole("button", { name: "Start a comparison" }).click();
      await page.waitForURL(/\/comparison\/[0-9a-f-]{36}/, { timeout: 20000 });
      await page.getByTestId("group-EUR").waitFor({ timeout: 20000 });
      await shot(page, "04-comparison");
      return sql(`select status from inquiries where reference='${reference}'`) === "evaluation";
    });
    await check("7. currencies are separate groups; incomplete and missing data are flagged, nothing invented", async () => {
      const eur = await page.getByTestId("group-EUR").innerText();
      const usd = await page.getByTestId("group-USD").innerText();
      const beta = page.getByTestId("entry-Beta Metals");
      const zeta = await page.getByTestId("entry-Zeta Trading").innerText();
      const betaText = await beta.innerText();
      return (!/Zeta/.test(eur) && /Zeta/.test(usd) && /not converted or ranked against each other/.test(await page.getByTestId("cross-currency").innerText()) &&
        /Some request lines are not quoted/.test(betaText) && (await beta.getByRole("radio").count()) === 0 && /Not provided/.test(zeta) && /EPS-900/.test(await page.getByTestId("ref-Epsilon Corp").innerText())) || betaText + zeta;
    });
    await check("8. recommend the best complete EUR quotation", async () => {
      await page.getByLabel(/Select a quotation: Epsilon Corp/).check();
      await page.getByLabel("Rationale (required)").fill("Lowest complete EUR total, terms and lead time stated");
      await page.getByRole("button", { name: "Record recommendation" }).click();
      await page.getByTestId("recommendation").waitFor({ timeout: 20000 });
      return /Epsilon Corp/.test(await page.getByTestId("recommendation").innerText());
    });
    await check("9. submit for approval; the request is approval pending and quotations are frozen", async () => {
      await page.getByRole("button", { name: "Submit for review" }).click();
      await page.waitForURL(/\/review\/[0-9a-f-]{36}/, { timeout: 20000 });
      await page.getByTestId("what").waitFor({ timeout: 20000 });
      await page.goto(rfqUrl);
      await page.getByTestId("rfq-linked").waitFor({ timeout: 20000 });
      return (sql(`select status from inquiries where reference='${reference}'`) === "approval_pending" &&
        (await page.getByRole("link", { name: "Enter a quotation" }).count()) === 0 && (await page.getByRole("link", { name: "Open approval" }).count()) === 1) || "not frozen";
    });
    await buyer.ctx.close();
  }

  // 10. reviewer decides
  {
    const { page, ctx } = await open("pm@demo.example", "/review");
    await page.getByTestId("pending-table").waitFor({ timeout: 25000 });
    await check("10. the reviewer approves the recommendation", async () => {
      await page.getByTestId("pending-table").getByRole("row", { name: new RegExp(reference) }).getByRole("link", { name: "Open" }).click();
      await page.getByTestId("what").waitFor({ timeout: 20000 });
      await page.getByRole("button", { name: "Approve" }).click();
      await page.getByText("Decision recorded.").waitFor({ timeout: 20000 });
      return /Completed/.test(await text(page));
    });
    await check("10. the review page links back to the request", async () => {
      const href = await page.getByRole("link", { name: reference }).getAttribute("href");
      return /\/rfqs\/[0-9a-f-]{36}$/.test(href) || href;
    });
    await ctx.close();
  }

  // 11. final state and history
  {
    const { page } = req;
    await page.goto(rfqUrl);
    await page.getByTestId("rfq-history").waitFor({ timeout: 25000 });
    await check("11. the request is Approved and no purchase order exists", async () =>
      ((await status(page)) === "approved" && /does not|No purchase order/i.test(await page.getByTestId("rfq-status-help").innerText()) && count("purchase_orders") === 0) || (await status(page)));
    await check("11. the history lists every transition in order, each with its actor", async () => {
      const to = await page.getByTestId("rfq-event").evaluateAll((els) => els.map((e) => e.getAttribute("data-to")));
      const hist = await page.getByTestId("rfq-history").innerText();
      await shot(page, "05-rfq-approved");
      return (JSON.stringify(to.filter(Boolean)) === JSON.stringify(["open", "evaluation", "approval_pending", "approved"]) && /by PM/.test(hist) && /by OMAR/i.test(hist)) || `${to} ${hist}`;
    });
    await check("11. the audit log holds the same transitions (append-only)", async () => {
      const rows = sql(`select string_agg(details->>'to', ',' order by created_at) from audit_logs where action='rfq.status_changed' and entity_id=(select id from inquiries where reference='${reference}')`);
      let blocked = false;
      try { sql(`update audit_logs set action='x' where action='rfq.status_changed'`); } catch { blocked = true; }
      return (rows === "open,evaluation,approval_pending,approved" && blocked) || `${rows} blocked=${blocked}`;
    });
    await check("11. a closed approved request is terminal; its approval and comparison are unchanged", async () => {
      await page.getByRole("button", { name: "Close request" }).waitFor({ timeout: 10000 });
      await page.getByRole("button", { name: "Close request" }).click();
      await page.getByLabel("Reason").fill("Ordered outside the system");
      await page.getByRole("button", { name: "Confirm closing" }).click();
      await page.getByTestId("rfq-status").and(page.locator("[data-status=closed]")).waitFor({ timeout: 15000 });
      const approvalStatus = sql(`select status from approval_requests`);
      return approvalStatus === "approved" && (await page.getByTestId("rfq-actions").count()) === 0;
    });
  }

  // list, search, filter
  {
    const { page } = req;
    await page.goto(WEB + "/rfqs");
    await page.getByTestId("rfq-list").waitFor({ timeout: 25000 });
    await check("list: search by title and filter by status", async () => {
      await page.getByRole("searchbox").fill("workshop supplies");
      await page.waitForFunction(() => document.querySelectorAll("[data-testid=rfq-list] tbody tr").length === 1, null, { timeout: 10000 });
      const rows = await page.getByTestId("rfq-list").locator("tbody tr").count();
      await page.getByRole("searchbox").fill("");
      await page.getByLabel("Status").selectOption("cancelled");
      await page.getByText("Spare filters").first().waitFor({ timeout: 10000 });
      const cancelled = await page.getByTestId("rfq-list").innerText();
      return (rows === 1 && /Cancelled/.test(cancelled) && !cancelled.includes(reference)) || `${rows} ${cancelled.slice(0, 200)}`;
    });
  }

  // 12. unauthorized and cross-tenant
  {
    const v = await open("lena.novak@demo.example", "/rfqs");
    await v.page.getByTestId("rfq-list").waitFor({ timeout: 25000 });
    await check("12. a viewer can read requests but cannot create, and sees no actions", async () => {
      const create = await v.page.getByRole("link", { name: "New request" }).count();
      await v.page.goto(rfqUrl);
      await v.page.getByTestId("rfq-lines").waitFor({ timeout: 20000 });
      const actions = await v.page.getByTestId("rfq-actions").count();
      await v.page.goto(WEB + "/rfqs/new");
      await alertOf(v.page).waitFor({ timeout: 15000 });
      return (create === 0 && actions === 0 && /does not permit/.test(await text(v.page))) || `${create} ${actions}`;
    });
    await check("12. the API refuses a viewer's write even when the UI is bypassed", async () => {
      const status = await v.page.evaluate(async ([api, id]) => {
        const r = await fetch(`${api}/api/v1/rfqs/${id}/cancel`, { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_version: 1, reason: "x" }) });
        return r.status;
      }, [API, rfqUrl.split("/").pop()]);
      return [401, 403].includes(status) || status;
    });
    await v.ctx.close();
    const a = await open("admin@demo.example", "/");
    await check("12. the organization admin carries the request permissions: nav entry and list open", async () => {
      await a.page.getByRole("navigation").first().waitFor({ timeout: 25000 });
      const nav = await a.page.getByRole("navigation").first().innerText();
      await a.page.goto(WEB + "/rfqs");
      await a.page.getByTestId("rfq-list").waitFor({ timeout: 20000 });
      const rows = await a.page.getByTestId("rfq-list").locator("tbody tr").count();
      return (/Requests/.test(nav) && rows > 0) || `${nav} rows=${rows}`;
    });
    await a.ctx.close();
    const o = await open("admin@other.example", "/rfqs");
    await check("12. another organization sees none of these requests and cannot open them", async () => {
      await o.page.getByRole("heading", { name: "Requests", exact: true }).waitFor({ timeout: 25000 });
      await o.page.getByText(/No requests match/).waitFor({ timeout: 15000 });
      const list = await text(o.page);
      await o.page.goto(rfqUrl);
      await alertOf(o.page).waitFor({ timeout: 15000 });
      return !list.includes(reference) && !(await o.page.locator("body").innerText()).includes(reference);
    });
    await o.ctx.close();
  }

  // Persian / RTL, small screen
  {
    const { page } = req;
    await page.goto(rfqUrl);
    await page.getByTestId("rfq-history").waitFor({ timeout: 25000 });
    await page.getByLabel(/Language/).selectOption("fa");
    await page.waitForFunction(() => document.documentElement.dir === "rtl");
    await check("Persian: the RFQ detail page is right-to-left and translated, status and history included", async () => {
      await page.getByRole("heading", { name: "اقلام درخواستی" }).waitFor({ timeout: 15000 });
      const body = await text(page);
      await shot(page, "06-persian-detail");
      return (/بسته‌شده/.test(body) && /چرخهٔ حیات|تاریخچه/.test(body) && /[۰-۹]/.test(body) && /پیش‌نویس ایجاد شد/.test(body)) || body.slice(0, 300);
    });
    await check("Persian: list and form are translated and keep codes LTR", async () => {
      await page.goto(WEB + "/rfqs/new");
      await page.getByTestId("rfq-form").waitFor({ timeout: 15000 });
      await shot(page, "07-persian-form");
      const dir = await page.getByLabel(/^تعداد 1$/).getAttribute("dir");
      const body = await text(page);
      return (dir === "ltr" && /افزودن قلم/.test(body) && /مشخصات فنی الزامی/.test(body)) || `${dir}`;
    });
    await page.goto(WEB + "/rfqs");
    await check("Persian: the list is translated", async () => {
      await page.getByRole("heading", { name: "درخواست‌ها", exact: true }).waitFor({ timeout: 15000 });
      await page.getByRole("link", { name: "درخواست جدید" }).waitFor({ timeout: 15000 });
      return true;
    });
    await page.getByLabel(/زبان/).selectOption("en");
    await page.waitForFunction(() => document.documentElement.dir === "ltr");
    await check("390px: no horizontal overflow on the RFQ detail and list pages", async () => {
      await page.setViewportSize({ width: 390, height: 800 });
      await page.goto(rfqUrl);
      await page.getByTestId("rfq-history").waitFor({ timeout: 20000 });
      const detail = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      await page.goto(WEB + "/rfqs");
      await page.getByTestId("rfq-list").waitFor({ timeout: 20000 });
      const list = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      return !detail && !list || `detail=${detail} list=${list}`;
    });
  }

  await check("no purchase order, no supplier created by the workflow, quotations never auto-accepted", async () =>
    count("purchase_orders") === 0 && count("suppliers", "name = 'Nobody Ltd'") === 0 && count("quotes", "status <> 'received'") === 0);

  await b.close();
  process.exit(summary());
})().catch((e) => {
  console.error(e);
  process.exit(2);
});
