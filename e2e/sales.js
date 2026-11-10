// Real-browser acceptance for the sales layer (M4): customer -> sales request -> quotation ->
// immutable revision -> READY -> send (separate permission) -> acceptance/close, plus the PDF and
// Word downloads, including a Persian right-to-left quotation. The numbers map to the M4 acceptance
// list in docs/milestone-sales-layer-report.md. Run it against a fresh disposable stack:
//   python -m tests.support.e2e_stack --work /tmp/e2e
//   PLAYWRIGHT_MODULE=… CHROMIUM=… E2E_DB=<db from READY> node e2e/sales.js
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { WEB, check, browser, signIn, sql, summary } = require("./lib");

const WORK = process.env.E2E_WORK || "/tmp";
const SHOTS = process.env.E2E_SHOTS;
const shot = async (page, name) =>
  SHOTS && page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true });
const count = (table, where = "true") => Number(sql(`select count(*) from ${table} where ${where}`));
const text = (page) => page.locator("main").innerText();
const iso = (offsetDays) => new Date(Date.now() + offsetDays * 86400000).toISOString().slice(0, 10);
const statusOf = (page, testid) => page.getByTestId(testid).first().getAttribute("data-status");
const waitStatus = (page, testid, value) =>
  page.waitForFunction(
    ([t, v]) => document.querySelector(`[data-testid="${t}"]`)?.getAttribute("data-status") === v,
    [testid, value],
    { timeout: 20000 },
  );
const quoteIdOf = (url) => url.split("/").pop();
const revisionTotals = (id) =>
  sql(
    `select string_agg(total_amount::text, ',' order by revision_number)
       from customer_quote_revisions where customer_quote_id = '${id}'`,
  ) || "";

/** Reads one entry of a .docx (a zip) so the OOXML can be asserted, not just the container. */
function docxXml(file) {
  try {
    return execFileSync("unzip", ["-p", file, "word/document.xml"], {
      encoding: "utf8",
      maxBuffer: 32 * 1024 * 1024,
    });
  } catch {
    return "";
  }
}

/** Saves one ExportMenu download and returns its filename and bytes. */
async function download(page, testid, prefix = "") {
  await page.getByTestId("quote-export").locator("summary").click();
  const [event] = await Promise.all([
    page.waitForEvent("download"),
    page.getByTestId(testid).click(),
  ]);
  const file = path.join(WORK, `${prefix}${event.suggestedFilename()}`);
  await event.saveAs(file);
  return { name: event.suggestedFilename(), file, bytes: fs.readFileSync(file) };
}

(async () => {
  const b = await browser();
  const open = async (email, startPath) => {
    const ctx = await b.newContext({ viewport: { width: 1360, height: 1100 }, acceptDownloads: true });
    const page = await ctx.newPage();
    page.on("dialog", (d) => void d.accept());
    await signIn(page, email, startPath);
    return { ctx, page };
  };
  const stamp = Date.now().toString().slice(-6);
  const CUSTOMER = `E2E Sales ${stamp}`;
  let requestPath = "";
  let quotePath = "";
  let reference = "";

  // 1. navigation and the seeded sales demo data ------------------------------------------------
  const maria = await open("maria.keller@demo.example", "/sales/requests");
  {
    const { page } = maria;
    await page.getByRole("heading", { name: "Sales requests", exact: true }).waitFor({ timeout: 25000 });
    await page
      .getByRole("navigation")
      .first()
      .getByRole("link", { name: "Customers", exact: true })
      .waitFor({ timeout: 20000 });
    await check("1. an authorized user sees Sales/Customers and the seeded sales data", async () => {
      const nav = await page.getByRole("navigation").first().innerText();
      const list = await page.getByTestId("sales-request-list").innerText();
      const status = await page
        .getByTestId("sales-request-SR-2026-0201")
        .getByTestId("sales-request-status")
        .getAttribute("data-status");
      return (
        (/Sales/.test(nav) &&
          /Customers/.test(nav) &&
          /SR-2026-0201/.test(list) &&
          /Pump overhaul kits/.test(list) &&
          /Northgate Facilities Ltd/.test(list) &&
          status === "open") ||
        `${status} | ${list.slice(0, 300)}`
      );
    });
    await shot(page, "01-sales-list");

    // 2. customer record ------------------------------------------------------------------------
    await page.goto(WEB + "/customers");
    await page.getByRole("heading", { name: "Customers", exact: true }).waitFor();
    await page.getByRole("button", { name: "New customer" }).click();
    const form = page.getByTestId("customer-form");
    await form.getByLabel("Customer name").fill(CUSTOMER);
    await form.getByLabel("Contact name").fill("E2E Contact");
    await form.getByLabel("Email", { exact: true }).fill("sales.e2e@example.test");
    await form.getByLabel("Country code (ISO 3166-1 alpha-2)").fill("DE");
    await form.getByLabel("Preferred currency (optional)").fill("EUR");
    await page.getByRole("button", { name: "Save customer" }).click();
    await page.getByTestId(`customer-${CUSTOMER}`).waitFor({ timeout: 15000 });
    await check("2. a customer is created once and stored as a contact record only", async () => {
      const row = await page.getByTestId(`customer-${CUSTOMER}`).innerText();
      return (
        (/E2E Contact/.test(row) &&
          /DE/.test(row) &&
          /EUR/.test(row) &&
          count("customers", `name = '${CUSTOMER}'`) === 1) ||
        row
      );
    });
    await shot(page, "02-customer");

    // 3. sales request --------------------------------------------------------------------------
    await page.goto(WEB + "/sales/requests");
    await page.getByRole("button", { name: "New request" }).click();
    const rform = page.getByTestId("sales-request-form");
    await rform.getByLabel("Customer").selectOption({ label: CUSTOMER });
    await rform.getByLabel("Title", { exact: true }).fill("Workshop spares");
    await rform.getByLabel("Description / notes").fill("E2E: quotation for workshop spare parts.");
    await rform.getByLabel("Currency (optional)").fill("EUR");
    await page.getByRole("button", { name: "Create request" }).click();
    await page.waitForURL(/\/sales\/requests\/[0-9a-f-]{36}$/, { timeout: 20000 });
    requestPath = new URL(page.url()).pathname;
    reference = (await page.getByRole("heading", { level: 1 }).innerText()).split("—")[0].trim();
    await check("3. a draft request gets its own reference, the chosen customer and no quotation", async () => {
      const body = await text(page);
      return (
        (/^SR-\d{4}-\d{4}$/.test(reference) &&
          (await statusOf(page, "sales-request-status")) === "draft" &&
          /Workshop spares/.test(body) &&
          body.includes(CUSTOMER) &&
          /No quotations yet/.test(body) &&
          count("sales_requests", `reference = '${reference}'`) === 1 &&
          count(
            "customer_quotes",
            `sales_request_id = (select id from sales_requests where reference = '${reference}')`,
          ) === 0) ||
        `${reference} | ${body.slice(0, 300)}`
      );
    });

    // 4. submit: nothing leaves the building yet -------------------------------------------------
    await page.getByRole("button", { name: "Submit", exact: true }).click();
    await page.getByRole("button", { name: "Confirm" }).click();
    await waitStatus(page, "sales-request-status", "open");
    await check("4. submitting opens the request and is audited, with nothing sent to the customer", async () => {
      const body = await text(page);
      return (
        (/Ready for quotations\. Nothing has been sent to the customer yet/.test(body) &&
          count("sales_requests", `reference = '${reference}' and status = 'open'`) === 1 &&
          count(
            "audit_logs",
            `action = 'sales.status_changed' and entity_id = (select id from sales_requests where reference = '${reference}')`,
          ) === 1) ||
        body.slice(0, 300)
      );
    });

    // 5. quotation with server-recomputed totals -------------------------------------------------
    await page.getByRole("button", { name: "New quotation" }).click();
    const qform = page.getByTestId("customer-quote-form");
    await qform.getByLabel("Valid until").fill(iso(30));
    await qform.getByLabel("Description 1").fill("Widget A");
    await qform.getByLabel("Quantity 1").fill("10");
    await qform.getByLabel("Unit 1").fill("pcs");
    await qform.getByLabel("Unit price 1").fill("2.5");
    await qform.getByRole("button", { name: "Add line" }).click();
    await qform.getByLabel("Description 2").fill("Widget B");
    await qform.getByLabel("Quantity 2").fill("3");
    await qform.getByLabel("Unit 2").fill("pcs");
    await qform.getByLabel("Unit price 2").fill("7");
    await qform.getByLabel("Terms").fill("Payment 30 days net.");
    const preview = await page.getByTestId("customer-quote-preview-total").innerText();
    await shot(page, "03-quote-form");
    await page.getByRole("button", { name: "Create quotation" }).click();
    await page.waitForURL(/\/customer-quotes\/[0-9a-f-]{36}$/, { timeout: 20000 });
    quotePath = new URL(page.url()).pathname;
    await check("5. the quotation stores a first revision and the server owns the totals", async () => {
      const total = await page.getByTestId("quote-revision-total-1").innerText();
      return (
        (/46/.test(preview) &&
          (await statusOf(page, "customer-quote-status")) === "draft" &&
          /46/.test(total) &&
          revisionTotals(quoteIdOf(quotePath)) === "46.0000" &&
          count("customer_quotes", `id = '${quoteIdOf(quotePath)}' and status = 'draft'`) === 1 &&
          count("customer_quotes", `id = '${quoteIdOf(quotePath)}' and reference is null`) === 1) ||
        `${preview} | ${total} | ${revisionTotals(quoteIdOf(quotePath))}`
      );
    });

    // 6. an expired validity date is refused by the server ---------------------------------------
    await page.getByRole("button", { name: "Add revision" }).click();
    const reviseForm = page.getByTestId("customer-quote-form");
    await reviseForm.getByLabel("Valid until").fill(iso(-1));
    await page.getByRole("button", { name: "Save revision" }).click();
    await page.getByTestId("customer-quote-form-error").waitFor({ timeout: 15000 });
    await check("6. a validity date in the past is refused and no revision is written", async () => {
      const error = await page.getByTestId("customer-quote-form-error").innerText();
      return (
        (/past/i.test(error) &&
          count("customer_quote_revisions", `customer_quote_id = '${quoteIdOf(quotePath)}'`) === 1) ||
        error
      );
    });

    // 7. revisions are appended, earlier ones stay unchanged --------------------------------------
    await reviseForm.getByLabel("Valid until").fill(iso(60));
    await reviseForm.getByLabel("Quantity 2").fill("5");
    await page.getByRole("button", { name: "Save revision" }).click();
    await page.getByTestId("quote-revision-2").waitFor({ timeout: 15000 });
    await check("7. a revision is appended; revision 1 and its total stay untouched", async () => {
      const first = await page.getByTestId("quote-revision-total-1").innerText();
      const second = await page.getByTestId("quote-revision-total-2").innerText();
      const body = await text(page);
      return (
        (/46/.test(first) &&
          /60/.test(second) &&
          /Revision added/.test(body) &&
          revisionTotals(quoteIdOf(quotePath)) === "46.0000,60.0000" &&
          count("customer_quotes", `id = '${quoteIdOf(quotePath)}' and version = 2`) === 1) ||
        `${first} | ${second} | ${revisionTotals(quoteIdOf(quotePath))}`
      );
    });
    await shot(page, "04-quote-revisions");

    // 8. viewers read and download, but change nothing --------------------------------------------
    const lena = await open("lena.novak@demo.example", quotePath);
    {
      const { page: viewer } = lena;
      await viewer.getByTestId("customer-quote-status").waitFor({ timeout: 25000 });
      await check("8. a viewer reads the quotation but gets no ready/revise controls", async () => {
        const notes = viewer.getByRole("note").filter({ hasText: "not change it" });
        return (
          ((await notes.count()) === 1 &&
            (await viewer.getByRole("button", { name: "Mark ready" }).count()) === 0 &&
            (await viewer.getByRole("button", { name: "Add revision" }).count()) === 0) ||
          (await text(viewer)).slice(0, 300)
        );
      });
      await check("8. a viewer can still download the documents", async () => {
        const file = await download(viewer, "quote-export-pdf");
        return (
          (file.name.endsWith(".pdf") && file.bytes.subarray(0, 4).toString() === "%PDF") || file.name
        );
      });
    }
    await lena.ctx.close();


    // 9. READY is a separate step; only customer_quote.send may send ------------------------------
    const omar = await open("omar.haddad@demo.example", quotePath);
    {
      const { page: buyer } = omar;
      await buyer.getByTestId("customer-quote-status").waitFor({ timeout: 25000 });
      await buyer.getByRole("button", { name: "Mark ready" }).click();
      await waitStatus(buyer, "customer-quote-status", "ready");
      await check("9. a buyer marks the quotation ready and the status is stored", async () =>
        (count("customer_quotes", `id = '${quoteIdOf(quotePath)}' and status = 'ready'`) === 1 &&
          /ready to send/.test(await text(buyer))) ||
        (await text(buyer)).slice(0, 300));
      await buyer.goto(WEB + requestPath);
      await buyer.getByTestId("sales-request-actions").waitFor();
      await check("9. the buyer may prepare but not send: no send action, request still open", async () =>
        ((await buyer.getByRole("button", { name: "Send to customer" }).count()) === 0 &&
          count("sales_requests", `reference = '${reference}' and status = 'open'`) === 1) ||
        (await text(buyer)).slice(0, 300));
    }
    await omar.ctx.close();

    // 10. a manager with customer_quote.send records the send; exports stay available -------------
    await page.goto(WEB + requestPath);
    await page.getByRole("button", { name: "Send to customer" }).click();
    await page.getByRole("button", { name: "Confirm" }).click();
    await waitStatus(page, "sales-request-status", "sent");
    await check("10. sending needs the separate permission and marks request and quotation sent", async () =>
      (count("sales_requests", `reference = '${reference}' and status = 'sent'`) === 1 &&
        count("customer_quotes", `id = '${quoteIdOf(quotePath)}' and status = 'sent'`) === 1 &&
        /Accept or reject records the customer's answer/.test(await text(page))) ||
      (await text(page)).slice(0, 300));

    await page.goto(WEB + quotePath);
    const pdfFile = await download(page, "quote-export-pdf");
    const docxFile = await download(page, "quote-export-docx");
    const docxBody = docxXml(docxFile.file);
    await check("10. PDF and Word are rendered from the same quotation and named after it", async () =>
      (pdfFile.bytes.subarray(0, 4).toString() === "%PDF" &&
        pdfFile.name.endsWith(".pdf") &&
        docxFile.bytes.subarray(0, 2).toString() === "PK" &&
        docxFile.name.endsWith(".docx") &&
        /Widget A/.test(docxBody) &&
        /Payment 30 days net\./.test(docxBody) &&
        /60/.test(docxBody)) ||
      `${pdfFile.name} | ${docxFile.name} | ${docxBody.length}`);

    // 11. acceptance and closing are explicit, audited actions ------------------------------------
    await page.goto(WEB + requestPath);
    await page.getByRole("button", { name: "Record acceptance" }).click();
    await page.getByRole("button", { name: "Confirm" }).click();
    await waitStatus(page, "sales-request-status", "accepted");
    const accepted =
      count("customer_quotes", `id = '${quoteIdOf(quotePath)}' and status = 'accepted'`) === 1 &&
      count("sales_requests", `reference = '${reference}' and status = 'accepted'`) === 1;
    await page.getByRole("button", { name: "Close request" }).click();
    await page.getByRole("button", { name: "Confirm" }).click();
    await waitStatus(page, "sales-request-status", "closed");
    await check("11. acceptance marks the sent quotation accepted, then the request can be closed", async () =>
      (accepted &&
        count("sales_requests", `reference = '${reference}' and status = 'closed'`) === 1 &&
        (await page.getByRole("button", { name: "Edit draft" }).count()) === 0 &&
        (await page.getByTestId("sales-request-actions").count()) === 0) ||
      (await text(page)).slice(0, 300));

    // 12. Persian right-to-left documents ---------------------------------------------------------
    const faId = sql("select id from customer_quotes where reference = 'CQ-2026-0303'");
    await page.goto(`${WEB}/customer-quotes/${faId}`);
    await page.getByTestId("customer-quote-status").waitFor({ timeout: 25000 });
    await check("12. the Persian seeded quotation shows its RTL text in the browser", async () => {
      const body = await text(page);
      return (
        (/کیت آب‌بندی هیدرولیک/.test(body) &&
          /المنت فیلتر/.test(body) &&
          /پرداخت ۳۰ روز/.test(body) &&
          (await statusOf(page, "customer-quote-status")) === "sent") ||
        body.slice(0, 300)
      );
    });
    await shot(page, "05-persian-quote");
    const faPdf = await download(page, "quote-export-pdf", "fa-");
    await check("12. the Persian PDF embeds the bundled Arabic-script font", async () =>
      (faPdf.bytes.subarray(0, 4).toString() === "%PDF" &&
        faPdf.bytes.toString("latin1").includes("Vazirmatn") &&
        faPdf.bytes.length > 2000) ||
      `${faPdf.name} ${faPdf.bytes.length} bytes`);
    const faDocx = await download(page, "quote-export-docx", "fa-");
    const faXml = docxXml(faDocx.file);
    await check("12. the Persian Word file marks paragraphs and runs right-to-left", async () =>
      (/w:bidi/.test(faXml) && /w:rtl/.test(faXml) && /کیت آب‌بندی/.test(faXml)) ||
      `${faDocx.name}: ${faXml.slice(0, 300)}`);

    // 13. nothing is readable without a session ---------------------------------------------------
    const anonymous = await b.newContext();
    const nobody = await anonymous.newPage();
    await nobody.goto(`${WEB}${quotePath}`);
    const redirected = await nobody
      .waitForURL(/localhost:5200\/authorize/, { timeout: 15000 })
      .then(() => true)
      .catch(() => false);
    await check("13. an unauthenticated visitor is sent to sign in, never shown the quotation", async () =>
      (redirected && (await nobody.getByTestId("quote-revision-1").count()) === 0) || nobody.url());
    await anonymous.close();
  }

  await maria.ctx.close();
  await b.close();
  process.exitCode = summary();
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

