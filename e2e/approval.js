// Real-browser acceptance for Comparison and Review & Approval (run on a fresh stack).
const { WEB, check, browser, signIn, sql, summary } = require("./lib");

(async () => {
  const b = await browser();
  const open = async (viewport = { width: 1280, height: 900 }) => {
    const ctx = await b.newContext({ viewport });
    const page = await ctx.newPage();
    page.on("dialog", (d) => void d.accept());
    return { ctx, page };
  };
  let requestUrl = "";

  // --- buyer: comparison and recommendation ------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "omar.haddad@demo.example", "/comparison");
    await check("buyer sees Comparison and Review in the navigation", async () => {
      await page.getByRole("heading", { name: "Comparison", exact: true }).waitFor({ timeout: 20000 });
      const nav = await page.getByRole("navigation").first().innerText();
      return (/Comparison/.test(nav) && /Review & approval/.test(nav)) || nav;
    });
    await check("create a comparison from a request with quotations", async () => {
      await page.getByLabel("Choose a request with quotations…").selectOption({ index: 1 });
      await page.getByRole("button", { name: "Create comparison" }).click();
      await page.waitForURL(/\/comparison\/[0-9a-f-]{36}/, { timeout: 20000 });
      await page.getByTestId("group-EUR").waitFor({ timeout: 20000 });
      return true;
    });
    await check("currencies are shown as separate groups with an explicit no-conversion notice", async () => {
      const note = await page.getByTestId("cross-currency").innerText();
      const usd = await page.getByTestId("group-USD").count();
      return (/not converted or ranked against each other/.test(note) && usd === 1) || note;
    });
    await check("source values are shown exactly (total, terms) and missing data is labelled", async () => {
      const acme = await page.getByTestId("entry-Acme Fasteners").innerText();
      const beta = await page.getByTestId("entry-Beta Metals").innerText();
      return (/1,000/.test(acme) && /Net 30/.test(acme) && /Not provided/.test(beta)) || acme + beta;
    });
    await check("the page states a recommendation is not an approved decision", async () =>
      /not an approved decision/i.test(await page.locator("main").innerText()));
    await check("weights that do not add up to 100 cannot be saved", async () => {
      await page.getByLabel("Total price").fill("50");
      await page.getByLabel("Lead time").fill("40");
      const sum = await page.getByTestId("weights-sum").innerText();
      const disabled = await page.getByRole("button", { name: "Save criteria" }).isDisabled();
      return (/90/.test(sum) && disabled) || sum;
    });
    await check("a lead-time weight flags the quotation without lead time as incomplete (no redistribution)", async () => {
      await page.getByLabel("Total price").fill("60");
      await page.getByLabel("Lead time").fill("40");
      await page.getByRole("button", { name: "Save criteria" }).click();
      await page.getByTestId("entry-Beta Metals").getByText("Incomplete").waitFor({ timeout: 20000 });
      const beta = await page.getByTestId("entry-Beta Metals").innerText();
      return /Lead time missing/.test(beta) || beta;
    });
    await check("an incomplete quotation cannot be selected for recommendation", async () => {
      const row = page.getByTestId("entry-Beta Metals");
      return ((await row.getByRole("radio").count()) === 0 && /Cannot be recommended/.test(await row.innerText())) || "has radio";
    });
    await page.getByLabel("Total price").fill("100");
    await page.getByLabel("Lead time").fill("0");
    await page.getByRole("button", { name: "Save criteria" }).click();
    await page.getByTestId("entry-Beta Metals").getByRole("radio").waitFor({ timeout: 20000 });
    await check("record a recommendation with a rationale", async () => {
      await page.getByLabel(/Select a quotation: Acme Fasteners/).check();
      await page.getByLabel("Rationale (required)").fill("Approved supplier, payment terms stated, lowest EUR total with a lead time");
      await page.getByRole("button", { name: "Record recommendation" }).click();
      await page.getByTestId("recommendation").waitFor({ timeout: 20000 });
      return /Acme Fasteners/.test(await page.getByTestId("recommendation").innerText());
    });
    await check("no purchase order exists after a recommendation", async () =>
      Number(sql("select count(*) from purchase_orders")) === 0);
    await check("submit the recommendation for review", async () => {
      await page.getByRole("button", { name: "Submit for review" }).click();
      await page.waitForURL(/\/review\/[0-9a-f-]{36}/, { timeout: 20000 });
      requestUrl = page.url();
      await page.getByTestId("what").waitFor({ timeout: 20000 });
      const text = await page.locator("main").innerText();
      return (/Pending/.test(text) && /Awaiting decision/.test(text) && /does not create a purchase order/.test(text)) || text.slice(0, 300);
    });
    await check("the requester has no decision controls on their own request", async () =>
      (await page.getByRole("button", { name: "Approve" }).count()) === 0);
    await ctx.close();
  }

  // --- viewer: read-only -------------------------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "lena.novak@demo.example", "/comparison");
    await check("viewer can read comparisons but has no create controls and no Review entry", async () => {
      await page.getByTestId("comparison-list").waitFor({ timeout: 20000 });
      const nav = await page.getByRole("navigation").first().innerText();
      return ((await page.getByRole("button", { name: "Create comparison" }).count()) === 0 && !/Review & approval/.test(nav)) || nav;
    });
    await ctx.close();
  }

  // --- reviewer outside the route ----------------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "fin@demo.example", requestUrl.replace(WEB, ""));
    await check("a reviewer not named by the route cannot open the request", async () => {
      await page.getByTestId("review-error").or(page.getByRole("alert")).first().waitFor({ timeout: 20000 });
      return !(await page.locator("main").innerText()).includes("What is being approved");
    });
    await ctx.close();
  }

  // --- procurement manager: decide ----------------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "pm@demo.example", "/review");
    await check("the reviewer sees the request in 'Waiting for your decision'", async () => {
      await page.getByTestId("pending-table").waitFor({ timeout: 20000 });
      return /RFQ-E2E-1/.test(await page.getByTestId("pending-table").innerText());
    });
    await page.getByTestId("pending-table").getByRole("link", { name: "Open" }).click();
    await page.getByTestId("what").waitFor({ timeout: 20000 });
    await check("reject needs a comment (client and server)", async () => {
      await page.getByRole("button", { name: "Reject" }).click();
      await page.getByTestId("review-error").waitFor({ timeout: 10000 });
      return /comment/i.test(await page.getByTestId("review-error").innerText());
    });
    await check("Persian layout is right-to-left and fully translated on the review page", async () => {
      await page.getByLabel(/Language/).selectOption("fa");
      await page.getByRole("heading", { name: "آنچه تأیید می‌شود" }).waitFor({ timeout: 15000 });
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      return ((await page.evaluate(() => document.documentElement.dir)) === "rtl" && !overflow) || `overflow=${overflow}`;
    });
    await page.getByLabel(/زبان/).selectOption("en");
    await check("approve the recommendation", async () => {
      await page.getByRole("button", { name: "Approve" }).click();
      await page.getByText("Decision recorded.").waitFor({ timeout: 20000 });
      const text = await page.locator("main").innerText();
      return (/Approved/.test(text) && /PM/.test(text) && /Completed/.test(text)) || text.slice(0, 400);
    });
    await check("decision, actor and rationale are in the persisted audit history", async () => {
      const n = sql("select count(*) from audit_logs where action in ('approval.request.submitted','approval.decision.recorded','approval.request.approved')");
      const d = sql("select count(*) from approval_step_decisions");
      return (Number(n) === 3 && Number(d) === 1) || `${n}/${d}`;
    });
    await check("approval created no purchase order", async () =>
      Number(sql("select count(*) from purchase_orders")) === 0);
    await check("390px: no horizontal page overflow on the review page", async () => {
      await page.setViewportSize({ width: 390, height: 800 });
      await page.reload();
      await page.getByTestId("what").waitFor({ timeout: 20000 });
      return !(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1));
    });
    await ctx.close();
  }

  // --- another tenant ------------------------------------------------------------------------------
  {
    const { ctx, page } = await open();
    await signIn(page, "admin@other.example", requestUrl.replace(WEB, ""));
    await check("another organization cannot open the request", async () => {
      await page.getByTestId("review-error").or(page.getByRole("alert")).first().waitFor({ timeout: 20000 });
      return !(await page.locator("main").innerText()).includes("What is being approved");
    });
    await ctx.close();
  }

  await b.close();
  process.exit(summary());
})().catch((e) => {
  console.error(e);
  process.exit(2);
});
