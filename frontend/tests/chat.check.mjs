import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { bindChatSession, endChatSession } from "../src/lib/chatSession.ts";
import { createThreadReader } from "../src/lib/threadReader.ts";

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
