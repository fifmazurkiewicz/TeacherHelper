import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { bindChatSession, endChatSession } from "../src/lib/chatSession.ts";
import { createThreadReader } from "../src/lib/threadReader.ts";
import {
  appendRows,
  collectAfter,
  CONVERSATION_PAGE,
  lastSavedId,
  MESSAGE_PAGE,
  prependRows,
  refreshFirstPage,
} from "../src/lib/history.ts";

const key = "teacher-helper:assistant-ui";
const state = {
  draft: "private",
  attached: [{ id: "file", name: "private.pdf", mime_type: "application/pdf" }],
  conversationId: "A",
  activeJob: { jobId: "job", conversationId: "A", userPreview: "secret", label: "busy" },
};

beforeEach(() => {
  const values = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => values.get(k) ?? null,
    setItem: (k, v) => values.set(k, v),
    removeItem: (k) => values.delete(k),
  };
  endChatSession();
});

test("restore and update only the owner's draft without losing the job", () => {
  sessionStorage.setItem(key, JSON.stringify({ ownerId: "one", ...state }));
  const account = bindChatSession("one");
  assert.deepEqual(account.read(), state);
  account.patch({ draft: "edited" });
  assert.deepEqual(JSON.parse(sessionStorage.getItem(key)), { ownerId: "one", ...state, draft: "edited" });
});

test("discard foreign, legacy and corrupt records before entering chat", () => {
  for (const raw of [JSON.stringify({ ...state, ownerId: "other" }), JSON.stringify(state), "{", "null"]) {
    endChatSession();
    sessionStorage.setItem(key, raw);
    const account = bindChatSession("one");
    assert.equal(sessionStorage.getItem(key), null);
    assert.equal(account.read(), null);
  }
});

test("switch accounts while old job completes", () => {
  const old = bindChatSession("one");
  old.patch(state);
  const next = bindChatSession("two");
  assert.equal(sessionStorage.getItem(key), null);
  next.patch({ draft: "new" });
  old.patch(state);
  assert.deepEqual(next.read(), { draft: "new", attached: [], conversationId: null, activeJob: null });
});

test("logout retires pending writes even after signing back in", () => {
  const old = bindChatSession("one");
  old.patch(state);
  endChatSession();
  assert.equal(sessionStorage.getItem(key), null);
  const next = bindChatSession("one");
  old.patch(state);
  assert.equal(next.read(), null);
});

test("storage denied still allows a clean session", () => {
  sessionStorage.getItem = sessionStorage.setItem = sessionStorage.removeItem = () => { throw Error("denied"); };
  const account = bindChatSession("one");
  account.patch(state);
  assert.equal(account.read(), null);
  endChatSession();
});

function history() {
  const requests = [];
  const events = [];
  const reader = createThreadReader(
    (id, { signal }) => new Promise((resolve, reject) => requests.push({ id, signal, resolve, reject })),
    (rows) => events.push(rows),
    () => events.push("error"),
    (loading) => events.push(loading),
  );
  return { reader, requests, events };
}

test("late restored history cannot replace the selected conversation", async () => {
  const { reader, requests, events } = history();
  const restore = reader.open("A");
  const selected = reader.open("B");
  assert.equal(requests[0].signal.aborted, true);
  requests[1].resolve("B messages");
  await selected;
  requests[0].resolve("A messages");
  await restore;
  assert.deepEqual(events, [true, true, "B messages", false]);
});

test("obsolete error cannot end loading on a repeated selection, current error can", async () => {
  const { reader, requests, events } = history();
  const first = reader.open("A");
  const second = reader.open("A");
  requests[0].reject(Error("late"));
  await first;
  assert.deepEqual(events, [true, true]);
  requests[1].reject(Error("network"));
  await second;
  assert.deepEqual(events, [true, true, "error", false]);
});

test("unmount cancels restoration without publishing stale state", async () => {
  const { reader, requests, events } = history();
  const restore = reader.open("A");
  reader.cancel();
  assert.equal(requests[0].signal.aborted, true);
  requests[0].resolve("private");
  await restore;
  assert.deepEqual(events, [true]);
});

const row = (id) => ({ id });
const rows = (from, count) => Array.from({ length: count }, (_, i) => row(`m${from + i}`));

test("an increment replaces the optimistic bubble, also when an older API returns the whole thread", () => {
  const shown = [row("a"), row("b"), { text: "optimistic" }];
  assert.deepEqual(appendRows(shown, [row("c"), row("d")]), [row("a"), row("b"), row("c"), row("d")]);
  assert.deepEqual(appendRows(shown, [row("a"), row("b"), row("c")]), [row("a"), row("b"), row("c")]);
  assert.equal(lastSavedId(shown), "b");
  assert.deepEqual(prependRows([row("b")], [row("a"), row("b")]), [row("a"), row("b")]);
});

test("catching up follows full pages and stops when nothing new arrives", async () => {
  const cursors = [];
  const pages = [rows(0, MESSAGE_PAGE), rows(MESSAGE_PAGE, 1)];
  const all = await collectAfter(async (after) => (cursors.push(after), pages.shift()), "start");
  assert.equal(all.length, MESSAGE_PAGE + 1);
  assert.deepEqual(cursors, ["start", `m${MESSAGE_PAGE - 1}`]);

  let calls = 0; // an API that ignores the cursor
  const same = await collectAfter(async () => (calls++, rows(0, MESSAGE_PAGE)), "start");
  assert.equal(same.length, MESSAGE_PAGE);
  assert.equal(calls, 2);
});

test("refreshing the first page keeps older loaded conversations and drops stale entries", () => {
  const conv = (id, minute) => ({ id, updated_at: new Date(Date.UTC(2026, 0, 1, 0, minute)).toISOString() });
  const page = Array.from({ length: CONVERSATION_PAGE }, (_, i) => conv(`n${i}`, 100 - i));
  const refreshed = refreshFirstPage([conv("gone", 99), conv("n0", 1), conv("old", 2)], page);
  assert.deepEqual(refreshed.map((c) => c.id), [...page.map((c) => c.id), "old"]);
  assert.deepEqual(refreshFirstPage(refreshed, page.slice(0, 2)), page.slice(0, 2));
});
