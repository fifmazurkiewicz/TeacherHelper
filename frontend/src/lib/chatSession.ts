/** Zapobiega utracie treści z pola „Napisz wiadomość…” przy nawigacji (np. Asystent → Materiały). */
const ASSISTANT_UI_STORAGE_KEY = "teacher-helper:assistant-ui";

export type ChatAttachment = { id: string; name: string; mime_type: string };

export type PersistedActiveJob = {
  jobId: string;
  label: string;
  userPreview: string;
  conversationId: string;
};

type PersistedAssistantUi = {
  draft: string;
  conversationId: string | null;
  attached: ChatAttachment[];
  activeJob?: PersistedActiveJob | null;
};

function normalizePersistedAttachments(raw: unknown): ChatAttachment[] {
  if (!Array.isArray(raw)) return [];
  const out: ChatAttachment[] = [];
  for (const x of raw) {
    if (typeof x === "string" && x) {
      out.push({ id: x, name: "Załącznik", mime_type: "" });
      continue;
    }
    if (x && typeof x === "object" && "id" in x && typeof (x as ChatAttachment).id === "string") {
      const o = x as ChatAttachment;
      out.push({
        id: o.id,
        name: typeof o.name === "string" ? o.name : "Plik",
        mime_type: typeof o.mime_type === "string" ? o.mime_type : "",
      });
    }
  }
  return out;
}

// A retired session cannot write back after logout, even if the same user returns.
let current: ChatSession | null = null;

function clearRecord() {
  try {
    sessionStorage.removeItem(ASSISTANT_UI_STORAGE_KEY);
  } catch {
    // Storage may be disabled.
  }
}

export function endChatSession() {
  current = null;
  clearRecord();
}

export type ChatSession = {
  ownerId: string;
  read: () => PersistedAssistantUi | null;
  patch: (patch: Partial<PersistedAssistantUi>) => void;
};

export function bindChatSession(ownerId: string): ChatSession {
  if (!ownerId || typeof ownerId !== "string") {
    endChatSession();
    throw new Error("Brak identyfikatora konta");
  }
  if (current?.ownerId === ownerId) return current;
  if (current) endChatSession();

  function read(): PersistedAssistantUi | null {
    if (current !== session) return null;
    try {
      const raw = sessionStorage.getItem(ASSISTANT_UI_STORAGE_KEY);
      if (raw === null) return null;
      const p = JSON.parse(raw);
      if (p?.ownerId !== ownerId) {
        clearRecord();
        return null;
      }
      const job = p.activeJob;
      return {
        draft: typeof p.draft === "string" ? p.draft : "",
        conversationId: typeof p.conversationId === "string" ? p.conversationId : null,
        attached: normalizePersistedAttachments(p.attached),
        activeJob: job && typeof job.jobId === "string" && typeof job.conversationId === "string" &&
          typeof job.label === "string" && typeof job.userPreview === "string" ? job : null,
      };
    } catch {
      clearRecord();
      return null;
    }
  }

  function patch(changes: Partial<PersistedAssistantUi>) {
    if (current !== session) return;
    const next = { draft: "", conversationId: null, attached: [], ...read(), ...changes, ownerId };
    try {
      sessionStorage.setItem(ASSISTANT_UI_STORAGE_KEY, JSON.stringify(next));
    } catch {
      // Quota or private mode.
    }
  }

  const session: ChatSession = { ownerId, read, patch };
  current = session;
  read(); // Discard foreign or legacy data even outside the assistant route.
  return session;
}
