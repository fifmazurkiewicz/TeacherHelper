// Optional smoke test from frontend/ with Playwright available on NODE_PATH (same setup as chat.browser.cjs).
// Paging, incremental fetch after a turn and "only the new turn is sent"; every request is mocked.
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
              'export function createAuthClient(){return {getSession:async()=>({data:{session:{token:"dummy"},user:{id:"sdk"}}})}}',
          }));
        },
      },
    ],
  });
  const thread = Array.from({ length: 70 }, (_, i) => ({
    id: `m${i}`,
    role: i % 2 ? "assistant" : "user",
    content: `message ${i}.`,
  }));
  const chats = Array.from({ length: 33 }, (_, i) => ({
    id: i ? `c${i}` : "A",
    title: `Thread ${i}`,
    updated_at: new Date(Date.UTC(2026, 0, 1, 0, 40 - i)).toISOString(),
  }));
  const reads = [];
  let posted;
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(4500);
  page.on("pageerror", (err) => console.error(err.message));
  await page.route("**/*", async (r) => {
    const url = new URL(r.request().url());
    const path = url.pathname;
    const q = url.searchParams;
    if (path === "/assistant")
      return r.fulfill({ contentType: "text/html", body: '<div id="root"></div><script src="/main.js"></script>' });
    if (path === "/main.js")
      return r.fulfill({
        contentType: "application/javascript",
        body: output.outputFiles.find((f) => f.path.endsWith(".js")).text,
      });
    let json = { acknowledged: true, llm_cost_month_usd: 0, effective_llm_monthly_cost_limit_usd: null };
    if (path.endsWith("/auth/me")) json = { id: "one", is_approved: true, role: "user" };
    else if (path.endsWith("/conversations")) {
      const from = q.has("before_id") ? chats.findIndex((c) => c.id === q.get("before_id")) + 1 : 0;
      json = chats.slice(from, from + Number(q.get("limit")));
    } else if (path.endsWith("/messages")) {
      reads.push(url.search);
      const limit = Number(q.get("limit"));
      const after = q.get("after");
      const before = q.get("before");
      const at = (id) => thread.findIndex((m) => m.id === id);
      json = after
        ? thread.slice(at(after) + 1, at(after) + 1 + limit)
        : thread.slice(0, before ? at(before) : thread.length).slice(-limit);
    } else if (path.endsWith("/v1/chat")) {
      posted = r.request().postDataJSON();
      thread.push({ id: "u-new", role: "user", content: posted.message });
      thread.push({ id: "a-new", role: "assistant", content: "fresh answer." });
      json = { job_id: "job", conversation_id: "A" };
    } else if (path.endsWith("/jobs/job")) {
      json = { status: "done", result: { reply: "fresh answer.", conversation_id: "A" } };
    }
    return r.fulfill({ json });
  });
  try {
    await page.addInitScript(() => {
      sessionStorage["teacher-helper:assistant-ui"] = JSON.stringify({ ownerId: "one", conversationId: "A" });
    });
    await page.goto("http://127.0.0.1/assistant");
    await page.getByText("message 69.").waitFor();
    assert.equal(await page.locator("pre").count(), 50);
    await page.getByRole("button", { name: "Wczytaj starsze wiadomości" }).click();
    await page.getByText("message 0.").waitFor();
    assert.equal(await page.locator("pre").count(), 70);
    assert.equal(await page.getByRole("button", { name: "Wczytaj starsze wiadomości" }).count(), 0);

    await page.getByRole("button", { name: "Więcej rozmów" }).click();
    await page.getByTitle("Thread 32").waitFor();
    assert.equal(await page.getByRole("button", { name: "Więcej rozmów" }).count(), 0);

    await page.locator("textarea").fill("new question");
    await page.locator("textarea").press("Enter");
    await page.getByText("fresh answer.").waitFor();
    assert.deepEqual(posted, { message: "new question", conversation_id: "A" });
    assert.equal(reads.at(-1), "?limit=50&after=m69");
    assert.equal(await page.locator("pre").count(), 72);
    assert.equal(await page.getByText("new question").count(), 1);
    // The refreshed first page does not drop the older conversations.
    await page.getByTitle("Thread 32").waitFor();
    console.log("PASS browser paging, increment and new-turn-only request");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
