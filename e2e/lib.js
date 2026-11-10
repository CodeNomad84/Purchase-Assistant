// Shared helpers for the real-browser acceptance scripts. Requires Playwright (not a repo
// dependency): set PLAYWRIGHT_MODULE to its install path and CHROMIUM to a Chromium binary.
const { execFileSync } = require("node:child_process");

const pw = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const WEB = process.env.E2E_WEB || "http://localhost:3201";
const API = process.env.E2E_API || "http://localhost:5201";
const IDP = process.env.E2E_IDP || "http://localhost:5200";
const DB = process.env.E2E_DB; // disposable database name printed by the stack launcher
const results = [];

function record(name, ok, detail = "") {
  results.push({ name, ok: !!ok, detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? "  -- " + detail : ""}`);
}

async function check(name, fn) {
  try {
    const out = await fn();
    // convention: return true to pass; any other value is the failure detail
    record(name, out === true, out === true ? "" : String(out));
  } catch (e) {
    record(name, false, String(e.message || e).split("\n")[0]);
  }
}

async function browser() {
  return pw.chromium.launch({ executablePath: process.env.CHROMIUM, args: ["--no-sandbox"] });
}

/** Signs in through the real redirect flow; `email` is chosen on the test IdP page. */
async function signIn(page, email, path = "/") {
  await page.goto(WEB + path);
  await page.waitForURL(/localhost:5200\/authorize/, { timeout: 15000 });
  await page.selectOption("#sub", { label: email });
  await page.click("button[type=submit]");
}

function sql(statement) {
  if (!DB) throw new Error("E2E_DB not set");
  return execFileSync(
    "docker",
    [
      "exec",
      process.env.E2E_DB_CONTAINER || "procurement-dev-db-1",
      "psql",
      "-U",
      process.env.E2E_DB_USER || "procurement",
      "-d",
      DB,
      "-tAc",
      statement,
    ],
    { encoding: "utf8" },
  ).trim();
}

function summary() {
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
  return failed.length === 0 ? 0 : 1;
}

module.exports = { WEB, API, IDP, record, check, browser, signIn, sql, summary, results };
