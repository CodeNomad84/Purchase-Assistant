// Real-browser acceptance of the upload/catalog/settings workflow behind real authentication.
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { WEB, check, browser, signIn, sql, summary } = require("./lib");

const ROOT = path.resolve(__dirname, "..");
const CSV = path.join(ROOT, "demo_data/intl_demo_catalog.csv");
const XLSX = path.join(ROOT, "demo_data/intl_demo_catalog.xlsx");
const WORK = process.env.E2E_WORK || "/tmp";
const CLAMAV = process.env.E2E_CLAMAV_CONTAINER; // docker container name of the real clamd, if any
const EICAR = path.join(WORK, "eicar.csv");
fs.writeFileSync(EICAR, "X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*");

const count = (table) => Number(sql(`select count(*) from ${table}`));
const upload = async (page, file) => {
  await page.locator("input[type=file]").setInputFiles(file);
};

(async () => {
  const b = await browser();
  const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  await signIn(page, "maria.keller@demo.example", "/upload");
  await page.getByRole("heading", { name: "Upload & import" }).waitFor({ timeout: 20000 });

  await check("English / LTR is the default", async () => {
    const [dir, lang] = await page.evaluate(() => [document.documentElement.dir, document.documentElement.lang]);
    return (dir === "ltr" && lang === "en") || `${dir}/${lang}`;
  });

  const suppliersBefore = count("suppliers");
  const productsBefore = count("products");

  await check("CSV upload shows a validated preview (accepted/review/rejected rows)", async () => {
    await upload(page, CSV);
    await page.getByText("Import summary").waitFor({ timeout: 30000 });
    const text = await page.locator("main").innerText();
    return (/Rejected/.test(text) && /New product/.test(text) && /Malware scan: clean/.test(text)) || text.slice(0, 300);
  });
  await check("confirm needs the acknowledgement of rejected rows", async () => {
    const confirm = page.getByRole("button", { name: "Confirm import" });
    const before = await confirm.isDisabled();
    await page.getByRole("checkbox").check();
    return (before && !(await confirm.isDisabled())) || `disabled-before=${before}`;
  });
  await check("confirm imports products and creates NO supplier", async () => {
    await page.getByRole("button", { name: "Confirm import" }).click();
    await page.getByText("Import complete").waitFor({ timeout: 30000 });
    return (count("suppliers") === suppliersBefore && count("products") > productsBefore) || `${count("suppliers")} vs ${suppliersBefore}`;
  });
  await check("re-uploading the identical file is detected as an already-confirmed import", async () => {
    await page.getByRole("button", { name: "Upload another file" }).click();
    await upload(page, CSV);
    await page.getByText(/already|duplicate|previously/i).first().waitFor({ timeout: 30000 });
    return true;
  });
  await check("XLSX upload previews, and Cancel leaves the catalog unchanged", async () => {
    const before = count("products");
    await page.goto(WEB + "/upload");
    await page.getByRole("heading", { name: "Upload & import" }).waitFor();
    await upload(page, XLSX);
    await page.getByText("Import summary").waitFor({ timeout: 30000 });
    await page.getByRole("button", { name: "Cancel import" }).click();
    await page.getByText(/cancelled/i).first().waitFor({ timeout: 15000 });
    return count("products") === before || "products changed";
  });
  await check("catalog search finds imported products", async () => {
    await page.goto(WEB + "/catalog");
    await page.getByRole("searchbox").or(page.locator("input[type=search], input[type=text]")).first().fill("gloves");
    await page.getByText(/Nitrile gloves/).first().waitFor({ timeout: 15000 });
    return true;
  });

  await check("language switch to Persian gives RTL, and back to English gives LTR", async () => {
    await page.locator("header select").last().selectOption("fa");
    await page.waitForFunction(() => document.documentElement.dir === "rtl");
    const rtl = await page.evaluate(() => document.documentElement.lang);
    await page.locator("header select").last().selectOption("en");
    await page.waitForFunction(() => document.documentElement.dir === "ltr");
    return rtl === "fa" || rtl;
  });
  await check("organization settings: the Iran profile makes Persian/RTL the organization default", async () => {
    await page.locator("header select").last().selectOption(""); // follow the organization
    await page.goto(WEB + "/settings");
    await page.getByRole("button", { name: "Apply profile defaults to the form" }).waitFor({ timeout: 15000 });
    await page.locator("form select").first().selectOption("iran");
    await page.getByRole("button", { name: "Apply profile defaults to the form" }).click();
    await page.getByRole("button", { name: "Save settings" }).click();
    await page.getByText("Settings saved.").waitFor({ timeout: 15000 });
    await page.waitForFunction(() => document.documentElement.dir === "rtl", null, { timeout: 15000 });
    return true;
  });
  await check("restoring the International profile returns to English/LTR", async () => {
    await page.locator("header select").last().selectOption("en"); // personal choice to read the form
    await page.locator("form select").first().selectOption("international");
    await page.getByRole("button", { name: "Apply profile defaults to the form" }).click();
    await page.getByRole("button", { name: "Save settings" }).click();
    await page.getByText("Settings saved.").waitFor({ timeout: 15000 });
    await page.locator("header select").last().selectOption("");
    await page.waitForFunction(() => document.documentElement.dir === "ltr", null, { timeout: 15000 });
    return true;
  });

  // malware scanning failures surface as safe errors and store nothing
  await page.goto(WEB + "/upload");
  const docsBefore = count("source_documents");
  await check("infected upload is rejected with a safe message and nothing is stored", async () => {
    await upload(page, EICAR);
    await page.getByText(/may contain malware/i).first().waitFor({ timeout: 30000 });
    const text = await page.locator("main").innerText();
    return (count("source_documents") === docsBefore && !/EICAR|clam/i.test(text)) || text.slice(0, 200);
  });
  if (CLAMAV) {
    await check("upload is refused (fail closed) while the scanner is down", async () => {
      execFileSync("docker", ["stop", CLAMAV]);
      try {
        await page.goto(WEB + "/upload");
        await page.getByRole("heading", { name: "Upload & import" }).waitFor();
        await upload(page, CSV.replace("intl_demo_catalog", "intl_demo_catalog"));
        await page.getByText(/could not be scanned/i).first().waitFor({ timeout: 30000 });
        return count("source_documents") === docsBefore || "document stored while scanner down";
      } finally {
        execFileSync("docker", ["start", CLAMAV]);
      }
    });
  }
  await ctx.close();

  // viewer: read-only
  {
    const c = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const p = await c.newPage();
    await signIn(p, "lena.novak@demo.example", "/upload");
    await p.getByRole("heading", { name: "Upload & import" }).waitFor({ timeout: 20000 });
    await check("viewer cannot upload (server refuses; role message shown)", async () => {
      await p.locator("input[type=file]").setInputFiles(CSV);
      await p.getByText("Your role does not permit this action.").waitFor({ timeout: 20000 });
      return true;
    });
    await c.close();
  }
  // tenant isolation
  {
    const c = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const p = await c.newPage();
    await signIn(p, "admin@other.example", "/catalog");
    await p.getByTestId("active-org").waitFor({ timeout: 20000 });
    await check("second tenant sees none of the first tenant's catalog or imports", async () => {
      await p.waitForLoadState("networkidle");
      const cat = await p.locator("main").innerText();
      await p.goto(WEB + "/upload");
      await p.getByRole("heading", { name: "Upload & import" }).waitFor();
      await p.waitForLoadState("networkidle");
      const up = await p.locator("main").innerText();
      return (!/Nitrile|Hex bolt/.test(cat) && /No imports yet/.test(up)) || (cat + up).slice(0, 200);
    });
    await c.close();
  }
  await b.close();
  process.exit(summary());
})();
