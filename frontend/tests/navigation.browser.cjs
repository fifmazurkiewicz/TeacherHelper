// Optional smoke test from frontend/ with Playwright available on NODE_PATH (same setup as chat.browser.cjs).
// Lazy routes, chunk load failure, and library previews (audit C6, C7); every request is mocked.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const esbuild = require("esbuild");

const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhWmMIQAAAABJRU5ErkJggg==",
  "base64",
);

(async () => {
  const output = await esbuild.build({
    entryPoints: ["src/main.tsx"],
    bundle: true,
    splitting: true,
    format: "esm",
    entryNames: "[name]",
    write: false,
    loader: { ".css": "empty" },
    outdir: "/out",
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
  const scripts = new Map(
    output.outputFiles.filter((f) => f.path.endsWith(".js")).map((f) => ["/" + f.path.split("/").pop(), f.text]),
  );
  const requested = [];
  const asked = (name) => requested.some((p) => p.startsWith(`/${name}-`));
  let thumbnailStatus = 200;
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  page.setDefaultTimeout(4500);
  await page.route("**/*", async (r) => {
    const path = new URL(r.request().url()).pathname;
    requested.push(path);
    if (scripts.has(path)) {
      if (path.startsWith("/ProfilePage-")) return r.abort();
      return r.fulfill({ contentType: "application/javascript", body: scripts.get(path) });
    }
    if (["/materials", "/assistant"].includes(path))
      return r.fulfill({ contentType: "text/html", body: '<div id="root"></div><script type="module" src="/main.js"></script>' });
    if (path.endsWith("/thumbnail"))
      return thumbnailStatus === 200 ? r.fulfill({ contentType: "image/png", body: PNG }) : r.fulfill({ status: thumbnailStatus, json: {} });
    if (path.endsWith("/download")) return r.fulfill({ contentType: "image/png", body: PNG });
    let json = { acknowledged: true, llm_cost_month_usd: 0, effective_llm_monthly_cost_limit_usd: null };
    if (path.endsWith("/auth/me")) json = { id: "one", is_approved: true, role: "user" };
    else if (path.endsWith("/v1/files"))
      json = [{ id: "f1", name: "foto.png", mime_type: "image/png", category: "other", size_bytes: 9, project_id: null }];
    else if (path.endsWith("/projects") || path.endsWith("/conversations")) json = [];
    return r.fulfill({ json });
  });
  const downloads = () => requested.filter((p) => p.endsWith("/download")).length;
  const openLooseFiles = () => page.getByRole("button", { name: /Inne pliki/ }).click();
  try {
    await page.goto("http://127.0.0.1/materials");
    await openLooseFiles();
    await page.locator('img[src^="blob:"]').waitFor();
    assert.ok(asked("MaterialsPage"));
    assert.ok(!asked("AssistantPage") && !asked("ProfilePage"));
    assert.equal(downloads(), 0);

    await page.getByRole("button", { name: "Powiększ obraz: foto.png" }).click();
    await page.getByRole("dialog", { name: "Powiększony podgląd: foto.png" }).waitFor();
    assert.equal(downloads(), 1);
    await page.keyboard.press("Escape");
    await page.getByRole("dialog").waitFor({ state: "detached" });

    await page.locator('a[href="/profile"]').first().click();
    await page.getByRole("alert").filter({ hasText: "Nie udało się wczytać strony" }).waitFor();
    await page.getByRole("button", { name: "Odśwież stronę" }).waitFor();
    // The menu survives the failed page and leads to a working one.
    await page.locator('a[href="/assistant"]').first().click();
    await page.locator("textarea").waitFor();
    assert.ok(asked("AssistantPage"));
    assert.equal(await page.getByRole("alert").count(), 0);

    // Backend without the preview route yet: icon instead of a picture, original still opens.
    thumbnailStatus = 404;
    await page.goto("http://127.0.0.1/materials");
    await openLooseFiles();
    await page.getByRole("button", { name: "Powiększ obraz: foto.png" }).click();
    await page.getByRole("dialog").waitFor();
    console.log("PASS browser lazy routes, chunk failure and file previews");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
