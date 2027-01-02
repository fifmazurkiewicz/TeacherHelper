// Optional smoke test from frontend/ with Playwright available on NODE_PATH.
// Build in memory, substitute only the auth SDK and intercept every HTTP request.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const esbuild = require("esbuild");
(async () => {
  const output = await esbuild.build({
    entryPoints: ["src/main.tsx"],
    bundle: true,
    write: false,
    loader: { ".css": "empty" },
    outdir: "out",
    define: {
      "import.meta.env": JSON.stringify({ VITE_NEON_AUTH_URL: "https://mock.invalid" }),
      "process.env.NODE_ENV": '"development"',
    },
    plugins: [
      {
        name: "mock",
        setup(b) {
          b.onResolve({ filter: /^@neon\/auth$/ }, () => ({ path: "auth", namespace: "mock" }));
          b.onLoad({ filter: /.*/, namespace: "mock" }, () => ({
            contents:
              'export function createAuthClient(){return {getSession:async()=>({data:window.out?null:{session:{token:"dummy"},user:{id:"sdk"}}}),signOut:async()=>{await new Promise(r=>window.finishLogout=r);window.out=true}}}',
          }));
        },
      },
    ],
  });
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(4500);
  let firstCheck = true,
    delayCheck = false,
    finishMe;
  let release;
  const blocked = new Promise((r) => (release = r));

  page.on("pageerror", (err) => console.error(err.message));
  await page.route("**/*", async (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path === "/assistant")
      return r.fulfill({
        contentType: "text/html",
        body: '<div id="root"></div><script src="/main.js"></script>',
      });
    if (path === "/main.js")
      return r.fulfill({
        contentType: "application/javascript",
        body: output.outputFiles.find((f) => f.path.endsWith(".js")).text,
      });
    if (path.endsWith("/A/messages")) {
      await blocked;
    }
    if (path.endsWith("/auth/me")) {
      if (firstCheck) {
        firstCheck = false;
        // Simulate a 15s poll tick before the initial check completes.
        await page.evaluate(() => window.tick());
        return r.fulfill({ json: { id: "one", is_approved: true, role: "user" } });
      }
      if (delayCheck) {
        delayCheck = false;
        await new Promise((r) => (finishMe = r));
      }
    }
    const json = path.endsWith("/auth/me")
      ? { id: "two", is_approved: true, role: "user" }
      : path.endsWith("/conversations")
        ? [
            { id: "A", title: "Thread A" },
            { id: "B", title: "Thread B" },
          ]
        : path.endsWith("/messages")
          ? [{ role: "assistant", content: path.includes("/B/") ? "Answer B" : "Answer A" }]
          : { acknowledged: true, llm_cost_month_usd: 0, effective_llm_monthly_cost_limit_usd: null };
    return r.fulfill({ json });
  });
  try {
    await page.addInitScript(() => {
      const timer = window.setInterval;
      window.setInterval = (cb, ms) => {
        if (ms === 15000) {
          window.tick = cb;
          return 0;
        }
        return timer(cb, ms);
      };
      if (!sessionStorage.seed) {
        sessionStorage.seed = "1";
        sessionStorage["teacher-helper:assistant-ui"] = JSON.stringify({
          ownerId: "one",
          draft: "private draft",
          conversationId: "A",
        });
      }
    });
    await page.goto("http://127.0.0.1/assistant");
    await page.getByTitle("Thread B").waitFor();

    assert.equal(await page.locator("textarea").inputValue(), "private draft");
    await page.getByTitle("Thread B").click();
    await page.getByText("Answer B").waitFor();
    release();
    await page.getByText("Answer B").waitFor();
    assert.equal(await page.getByText("Answer A").count(), 0);
    // Change the verified account without a page reload.
    await page.evaluate(() => window.tick());
    await page.waitForFunction(() => document.querySelector("textarea")?.value === "");
    await page.getByTitle("Thread B").waitFor();
    assert.equal(await page.locator("textarea").inputValue(), "");
    await page.getByTitle("Thread B").click();
    await page.getByText("Answer B").waitFor();
    await page.locator("textarea").fill("second draft");
    delayCheck = true;
    const check = page.waitForRequest("**/auth/me");
    await page.evaluate(() => window.tick());
    await check;
    await page.getByText("Wyloguj").first().click();
    await page.waitForFunction(() => window.finishLogout !== undefined);
    const settled = page.waitForResponse("**/auth/me");
    finishMe();
    await settled;
    await page.evaluate(
      () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))),
    );
    assert.equal(await page.evaluate(() => sessionStorage.getItem("teacher-helper:assistant-ui")), null);
    await page.evaluate(() => window.finishLogout());
    await page.waitForURL("**/login");
    assert.equal(await page.evaluate(() => sessionStorage.getItem("teacher-helper:assistant-ui")), null);
    console.log("PASS browser restoration, A->B, account change and logout");
  } finally {
    release();
    await browser.close();
  }
})();
