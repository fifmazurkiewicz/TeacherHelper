import { useCallback, useEffect, useRef, useState } from "react";
import { createThreadReader } from "@/lib/threadReader";
import {
  appendRows,
  collectAfter,
  CONVERSATION_PAGE,
  lastSavedId,
  MESSAGE_PAGE,
  prependRows,
  refreshFirstPage,
} from "@/lib/history";
import type { ChatSession, ChatAttachment, PersistedActiveJob } from "@/lib/chatSession";
import { Link, useOutletContext } from "react-router-dom";
import {
  api,
  acknowledgeAiDisclosure,
  ApiConflictError,
  createConversation,
  createProjectConfirmed,
  deleteConversation,
  deleteProjectConfirmed,
  downloadFileBlob,
  ensureConversationFolder,
  getConversationActiveJob,
  getAiDisclosure,
  listConversationMessages,
  listConversations,
  patchConversation,
  pollJobUntilDone,
  transcribeVoice,
  uploadUserFile,
  type ApiChatMessage,
  type ApiConversation,
  type ChatAcceptedResponse,
  type PendingProjectAction,
} from "@/lib/api";
import {
  useAssistantActivity,
  type AssistantChatResponse,
} from "@/context/AssistantActivityContext";
import { ChatAttachmentPreviews, hasPreviewableAttachments } from "@/components/ChatAttachmentPreviews";

function DownloadGlyph({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" aria-hidden>
      <path
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M12 3v9m0 0l-4-4m4 4l4-4M5 20h14"
      />
    </svg>
  );
}

function coerceMessageExtra(raw: unknown): Record<string, unknown> | undefined {
  if (raw == null) return undefined;
  if (typeof raw === "object" && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw === "string") {
    try {
      const p = JSON.parse(raw) as unknown;
      if (p && typeof p === "object" && !Array.isArray(p)) return p as Record<string, unknown>;
    } catch {
      return undefined;
    }
  }
  return undefined;
}

/** Skróty plików zapisanych w turze — z ``extra`` wiadomości z API (odporna na kształt pól). */
function attachmentsFromMessageExtra(
  extra: Record<string, unknown> | null | undefined,
): ChatAttachment[] | undefined {
  if (!extra) return undefined;
  const raw = extra["created_files"];
  if (!Array.isArray(raw) || raw.length === 0) return undefined;
  const out: ChatAttachment[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const o = item as Record<string, unknown>;
    const id = o["id"] != null ? String(o["id"]) : "";
    const name = typeof o["name"] === "string" ? o["name"] : "";
    const mime_type = typeof o["mime_type"] === "string" ? o["mime_type"] : "";
    if (!id || !name) continue;
    out.push({ id, name, mime_type });
  }
  return out.length ? out : undefined;
}

function normalizeResponseAttachments(
  files: AssistantChatResponse["created_files"],
): ChatAttachment[] | undefined {
  if (!files?.length) return undefined;
  const out: ChatAttachment[] = [];
  for (const f of files) {
    const id = f.id != null ? String(f.id) : "";
    const name = f.name ?? "";
    if (!id || !name) continue;
    out.push({ id, name, mime_type: f.mime_type ?? "" });
  }
  return out.length ? out : undefined;
}

/** Gdy z GET /messages brak ``created_files``, a POST /v1/chat je zwrócił — dociągnij przyciski „Pobierz”. */
function mergeLastAssistantAttachments(
  messages: ChatMessage[],
  attachments: ChatAttachment[] | undefined,
): ChatMessage[] {
  if (!attachments?.length) return messages;
  let lastAi = -1;
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === "assistant") {
      lastAi = i;
      break;
    }
  }
  if (lastAi < 0) return messages;
  const existing = messages[lastAi].attachments;
  if (existing && existing.length > 0) return messages;
  return messages.map((m, i) => (i === lastAi ? { ...m, attachments } : m));
}

type ChatMessage = {
  id?: string;
  role: "user" | "assistant";
  text: string;
  attachments?: ChatAttachment[];
};

/** Po kliknięciu „Potwierdź utworzenie projektu” — bez tego orchestrator nie dostaje drugiej tury i nie generuje plików. */
const MSG_AFTER_PROJECT_CREATE_CONFIRM =
  "Potwierdzam utworzenie folderu. Katalog jest już powiązany z tą rozmową — kontynuuj i wygeneruj oraz zapisz w bibliotece wszystkie uzgodnione materiały (bez ponownego pytania o folder).";

const SIDEBAR_WIDTH_STORAGE_KEY = "teacher-helper:assistant-sidebar-w";
const SIDEBAR_WIDTH_DEFAULT = 260;
const SIDEBAR_WIDTH_MIN = 168;
const SIDEBAR_WIDTH_MAX = 520;

const HISTORY_COLLAPSED_KEY = "teacher-helper:assistant-history-collapsed";

function readInitialHistoryCollapsed(): boolean {
  // Na telefonach zawsze zaczynamy z zwiniętą historią (nadpisuje zapis z sesji z szerszego ekranu).
  if (typeof window !== "undefined" && window.matchMedia?.("(max-width: 639px)").matches) {
    return true;
  }
  if (typeof sessionStorage === "undefined") return false;
  try {
    const v = sessionStorage.getItem(HISTORY_COLLAPSED_KEY);
    if (v === "1" || v === "true") return true;
    if (v === "0" || v === "false") return false;
  } catch {
    /* ignore */
  }
  return false;
}

function readInitialSidebarWidth(): number {
  if (typeof sessionStorage === "undefined") return SIDEBAR_WIDTH_DEFAULT;
  try {
    const v = sessionStorage.getItem(SIDEBAR_WIDTH_STORAGE_KEY);
    const n = v ? parseInt(v, 10) : NaN;
    if (Number.isFinite(n) && n >= SIDEBAR_WIDTH_MIN && n <= SIDEBAR_WIDTH_MAX) return n;
  } catch {
    /* ignore */
  }
  return SIDEBAR_WIDTH_DEFAULT;
}

const CHAT_ATTACH_MAX = 10;
const CHAT_UPLOAD_MAX_BYTES = 50 * 1024 * 1024;

const CHAT_FILE_INPUT_ACCEPT =
  ".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain";

function validateChatUploadFile(file: File): string | null {
  const n = file.name.toLowerCase();
  const mime = (file.type || "").toLowerCase();
  const okExt = n.endsWith(".pdf") || n.endsWith(".docx") || n.endsWith(".txt");
  const okMime =
    mime === "application/pdf" ||
    mime === "application/vnd.openxmlformats-officedocument.wordprocessingml.document" ||
    mime === "text/plain";
  if (!okExt && !okMime) {
    return "Dozwolone typy: PDF, DOCX, TXT.";
  }
  if (file.size > CHAT_UPLOAD_MAX_BYTES) {
    return "Maks. rozmiar pliku: 50 MB.";
  }
  return null;
}

function preferredRecordingMime(): string {
  if (typeof MediaRecorder === "undefined") return "";
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
  ];
  for (const t of candidates) {
    if (MediaRecorder.isTypeSupported(t)) return t;
  }
  return "";
}

function extensionForAudioBlob(blob: Blob): string {
  const t = (blob.type || "").toLowerCase();
  if (t.includes("webm")) return "webm";
  if (t.includes("mp4") || t.includes("m4a")) return "m4a";
  if (t.includes("ogg")) return "ogg";
  return "webm";
}

function mapStoredMessages(rows: ApiChatMessage[]): ChatMessage[] {
  return rows
    .filter((m) => m.role === "user" || m.role === "assistant")
    .map((m) => ({
      id: m.id,
      role: m.role as "user" | "assistant",
      text: m.content,
      attachments: attachmentsFromMessageExtra(coerceMessageExtra(m.extra)),
    }));
}

/** Krótki opis tego, co prawdopodobnie robi backend — użytkownik widzi to podczas oczekiwania. */
function assistantBusyLabel(userText: string): string {
  const t = userText.toLowerCase();
  if (
    /piosenk|muzyk|nut|suno|chór|refren|melod/.test(t) ||
    (t.includes("piosen") && !t.includes("scenariusz"))
  ) {
    return "Tworzę materiał muzyczny…";
  }
  if (/scenariusz|przedstaw|dramat|teatr|widowisk|dialog/.test(t)) {
    return "Przygotowuję scenariusz…";
  }
  if (/grafik|plakat|ilustracj|obraz|rysun|dall|poster/.test(t)) {
    return "Generuję grafikę…";
  }
  if (/wideo|film|storyboard|kadr/.test(t)) {
    return "Przygotowuję materiał wideo…";
  }
  if (/wiersz|poezj|haiku|rym/.test(t)) {
    return "Piszę wiersz…";
  }
  if (/prezentac|slajd|ppt|powerpoint/.test(t)) {
    return "Tworzę plan prezentacji…";
  }
  if (/pdf|docx|eksport|eksportuj|pobierz plik/.test(t)) {
    return "Przygotowuję eksport pliku…";
  }
  if (/projekt|folder|paczk|zestaw materiał/.test(t)) {
    return "Przygotowuję propozycję projektu lub materiały…";
  }
  if (/bibliotek|szukaj|znajdź|fragment|w plikach|z moich plik/.test(t)) {
    return "Szukam w Twoich materiałach…";
  }
  if (/wyjaśnij|co to|jak to|dlaczego|podaj|wymień|napisz krótko/.test(t) && t.length < 120) {
    return "Formułuję odpowiedź…";
  }
  return "Asystent przetwarza prośbę…";
}

function Spinner({ className }: { className?: string }) {
  return (
    <span
      role="status"
      aria-label="Ładowanie"
      className={`inline-block size-4 shrink-0 animate-spin rounded-full border-2 border-accent/30 border-t-accent ${className ?? ""}`}
    />
  );
}

function IconPlusChat({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
      <path d="M12 5v14M5 12h14" strokeLinecap="round" />
    </svg>
  );
}

function IconMic({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="currentColor" aria-hidden>
      <path d="M12 14c1.66 0 3-1.34 3-3V5c0-1.66-1.34-3-3-3S9 3.34 9 5v6c0 1.66 1.34 3 3z" />
      <path d="M17 11c0 2.76-2.24 5-5 5s-5-2.24-5-5H5c0 3.53 2.61 6.43 6 6.92V21h2v-3.08c3.39-.49 6-3.39 6-6.92h-2z" />
    </svg>
  );
}

function IconArrowUp({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="currentColor" aria-hidden>
      <path d="M12 4l-8 8h5v8h6v-8h5l-8-8z" />
    </svg>
  );
}

function IconChevronLeft({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
      <path d="M15 6l-6 6 6 6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function IconChevronRight({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
      <path d="M9 6l6 6-6 6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export default function AssistantPage() {
  const mountedRef = useRef(true);
  const {
    pending: chatPending,
    beginAssistantRequest,
    endAssistantRequest,
    abortAssistantRequest,
    getAssistantAbortSignal,
  } = useAssistantActivity();
  const session = useOutletContext<ChatSession>();
  const [saved] = useState(session.read);
  const initialId = saved?.conversationId || saved?.activeJob?.conversationId || null;
  const fileInputRef = useRef<HTMLInputElement>(null);
  const composerTextareaRef = useRef<HTMLTextAreaElement>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const recordChunksRef = useRef<BlobPart[]>([]);
  const recordedMimeRef = useRef<string>("");
  const [conversations, setConversations] = useState<ApiConversation[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(initialId);
  const [chatAttachments, setChatAttachments] = useState<ChatAttachment[]>(saved?.attached ?? []);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [voiceRecording, setVoiceRecording] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [message, setMessage] = useState(saved?.draft ?? "");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const messagesRef = useRef<ChatMessage[]>([]);
  const [loading, setLoading] = useState(false);
  const [hasOlderMessages, setHasOlderMessages] = useState(false);
  const [hasMoreConversations, setHasMoreConversations] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [busyLabel, setBusyLabel] = useState<string | null>(null);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [changingThreads, setChangingThreads] = useState(false);
  const [loadingThread, setLoadingThread] = useState(Boolean(initialId));
  const [error, setError] = useState<string | null>(null);
  const [conversationsError, setConversationsError] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [pendingProjectCreate, setPendingProjectCreate] = useState<PendingProjectAction | null>(null);
  const [pendingProjectDelete, setPendingProjectDelete] = useState<PendingProjectAction | null>(null);
  const [projectConfirmBusy, setProjectConfirmBusy] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(readInitialSidebarWidth);
  const [historyCollapsed, setHistoryCollapsed] = useState(readInitialHistoryCollapsed);
  const [aiDisclosureOpen, setAiDisclosureOpen] = useState(false);
  const [aiDisclosureBusy, setAiDisclosureBusy] = useState(false);
  const sidebarResizeRef = useRef<{
    pointerId: number;
    startX: number;
    startW: number;
  } | null>(null);
  const sidebarWidthCommitRef = useRef(sidebarWidth);
  const resumeAttemptedRef = useRef<string | null>(null);
  const conversationsPagedRef = useRef(false);

  const loadConversations = useCallback(async () => {
    const list = await listConversations();
    setConversations((current) => refreshFirstPage(current, list));
    // Po doczytaniu kolejnych stron odświeżenie pierwszej nie przywraca przycisku.
    if (!conversationsPagedRef.current) setHasMoreConversations(list.length === CONVERSATION_PAGE);
    setConversationsError(null);
  }, []);

  async function loadMoreConversations() {
    const last = conversations[conversations.length - 1];
    if (!last) return;
    setLoadingOlder(true);
    try {
      const page = await listConversations(last);
      conversationsPagedRef.current = true;
      const known = new Set(conversations.map((c) => c.id));
      const fresh = page.filter((c) => !known.has(c.id));
      setConversations((current) => [...current, ...fresh.filter((c) => !current.some((x) => x.id === c.id))]);
      setHasMoreConversations(page.length === CONVERSATION_PAGE && fresh.length > 0);
    } catch {
      setConversationsError("Nie udało się wczytać rozmów");
    } finally {
      setLoadingOlder(false);
    }
  }

  async function loadOlderMessages() {
    const id = conversationId;
    const oldest = messages.find((m) => m.id)?.id;
    if (!id || !oldest) return;
    setLoadingOlder(true);
    try {
      const rows = await listConversationMessages(id, { before: oldest });
      // Wątek przełączony albo wczytany od nowa: ta strona nie przylega już do widoku.
      if (messagesRef.current.find((m) => m.id)?.id !== oldest) return;
      const older = mapStoredMessages(rows);
      const known = new Set(messagesRef.current.map((m) => m.id));
      setMessages((current) => prependRows(current, older));
      setHasOlderMessages(rows.length === MESSAGE_PAGE && older.some((m) => !known.has(m.id)));
    } catch {
      if (messagesRef.current.find((m) => m.id)?.id === oldest) setError("Nie udało się wczytać wiadomości");
    } finally {
      setLoadingOlder(false);
    }
  }

  const stopMediaTracks = useCallback(() => {
    mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
    mediaStreamRef.current = null;
  }, []);

  useEffect(() => {
    return () => {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      }
      stopMediaTracks();
    };
  }, [stopMediaTracks]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);

  useEffect(() => {
    sidebarWidthCommitRef.current = sidebarWidth;
  }, [sidebarWidth]);

  useEffect(() => {
    try {
      sessionStorage.setItem(HISTORY_COLLAPSED_KEY, historyCollapsed ? "1" : "0");
    } catch {
      /* quota / private mode */
    }
  }, [historyCollapsed]);

  useEffect(() => {
    getAiDisclosure()
      .then((status) => setAiDisclosureOpen(!status.acknowledged))
      .catch(() => setError("Nie udało się sprawdzić informacji o AI"));
  }, []);

  async function acceptAiDisclosure() {
    setAiDisclosureBusy(true);
    try {
      await acknowledgeAiDisclosure();
      setAiDisclosureOpen(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Nie udało się zapisać potwierdzenia");
    } finally {
      setAiDisclosureBusy(false);
    }
  }

  useEffect(() => {
    loadConversations().catch(() => setConversationsError("Nie udało się wczytać rozmów"));
  }, [loadConversations]);

  const [reader] = useState(() => createThreadReader(
    listConversationMessages,
    (rows) => {
      setMessages(mapStoredMessages(rows));
      setHasOlderMessages(rows.length === MESSAGE_PAGE);
    },
    () => {
      setError("Nie udało się wczytać wiadomości");
      setMessages([]);
      setHasOlderMessages(false);
    },
    setLoadingThread,
  ));

  useEffect(() => {
    if (initialId) void reader.open(initialId);
    return reader.cancel;
  }, [reader, initialId]);

  useEffect(() => {
    session.patch({ draft: message, conversationId, attached: chatAttachments });
  }, [session, message, conversationId, chatAttachments]);

  function openConversation(id: string) {
    setError(null);
    setChatAttachments([]);
    setPendingProjectCreate(null);
    setPendingProjectDelete(null);
    setConversationId(id);
    setHasOlderMessages(false);
    return reader.open(id);
  }

  async function startNewChat() {
    setError(null);
    setRenamingId(null);
    setChangingThreads(true);
    setLoadingThread(true);
    try {
      const c = await createConversation({});
      setConversationId(c.id);
      setMessages([]);
      setHasOlderMessages(false);
      setChatAttachments([]);
      setConversations((current) => [c, ...current.filter((conversation) => conversation.id !== c.id)]);
      void loadConversations().catch(() => setConversationsError("Nie udało się odświeżyć rozmów"));
    } catch {
      setError("Nie udało się utworzyć rozmowy (POST /v1/conversations)");
      setConversationId(null);
      setMessages([]);
      setChatAttachments([]);
    } finally {
      setChangingThreads(false);
      setLoadingThread(false);
    }
  }

  async function saveRename() {
    const t = renameDraft.trim();
    if (!renamingId || t.length < 1) {
      setError("Tytuł musi mieć co najmniej 1 znak.");
      return;
    }
    setError(null);
    try {
      await patchConversation(renamingId, { title: t });
      setRenamingId(null);
      await loadConversations();
    } catch {
      setError("Nie udało się zapisać tytułu");
    }
  }

  async function removeConversation(id: string, e: React.MouseEvent) {
    e.stopPropagation();
    if (!window.confirm("Usunąć tę rozmowę?")) return;
    setChangingThreads(true);
    try {
      await deleteConversation(id);
      setConversations((current) => current.filter((c) => c.id !== id));
      if (conversationId === id) {
        setConversationId(null);
        setMessages([]);
        setChatAttachments([]);
        setRenamingId(null);
      }
      await loadConversations();
    } catch {
      setError("Nie udało się usunąć rozmowy");
    } finally {
      setChangingThreads(false);
    }
  }

  async function downloadFromChat(fileId: string) {
    setError(null);
    setDownloadingId(fileId);
    try {
      const { blob, filename } = await downloadFileBlob(fileId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Nie udało się pobrać pliku");
    } finally {
      setDownloadingId(null);
    }
  }

  async function applyChatJobResult(res: AssistantChatResponse, signal: AbortSignal) {
    session.patch({ conversationId: res.conversation_id, activeJob: null });
    if (!mountedRef.current) return;
    setConversationId(res.conversation_id);
    try {
      const after = lastSavedId(messagesRef.current);
      const rows = after
        ? await collectAfter(
            (cursor) => listConversationMessages(res.conversation_id, { signal, after: cursor }),
            after,
          )
        : await listConversationMessages(res.conversation_id, { signal });
      if (!mountedRef.current) return;
      if (!rows.length) throw new Error("Brak nowych wiadomości");
      const attachments = normalizeResponseAttachments(res.created_files);
      setMessages((current) =>
        mergeLastAssistantAttachments(appendRows(current, mapStoredMessages(rows)), attachments),
      );
      if (!after) setHasOlderMessages(rows.length === MESSAGE_PAGE);
    } catch {
      const attachments =
        res.created_files && res.created_files.length > 0 ? res.created_files : undefined;
      setMessages((m) => [...m, { role: "assistant", text: res.reply, attachments }]);
    }
    if (res.pending_project_creation) setPendingProjectCreate(res.pending_project_creation);
    if (res.pending_project_deletion) setPendingProjectDelete(res.pending_project_deletion);
    setChatAttachments([]);
    void loadConversations().catch(() => setConversationsError("Nie udało się odświeżyć rozmów"));
  }

  async function resumeChatJob(job: PersistedActiveJob) {
    setError(null);
    setPendingProjectCreate(null);
    setPendingProjectDelete(null);
    setBusyLabel(job.label);
    setLoading(true);
    beginAssistantRequest({
      label: job.label,
      userPreview: job.userPreview,
      conversationId: job.conversationId,
    });
    const signal = getAssistantAbortSignal();
    try {
      const resultPayload = await pollJobUntilDone(job.jobId, signal);
      const res = resultPayload as unknown as AssistantChatResponse;
      await applyChatJobResult(res, signal);
    } catch (e) {
      const aborted =
        (e instanceof DOMException && e.name === "AbortError") ||
        (e instanceof Error && e.name === "AbortError");
      if (!aborted && mountedRef.current) {
        setError(e instanceof Error ? e.message : "Błąd czatu");
      }
    } finally {
      session.patch({ activeJob: null });
      endAssistantRequest();
      if (mountedRef.current) {
        setLoading(false);
        setBusyLabel(null);
      }
    }
  }

  useEffect(() => {
    if (loadingThread || !conversationId) return;
    if (loading || chatPending) return;

    const controller = new AbortController();
    const { signal } = controller;
    (async () => {
      let job: PersistedActiveJob | null = null;
      const persisted = session.read();
      if (persisted?.activeJob?.conversationId === conversationId) {
        job = persisted.activeJob;
      } else {
        const currentMessages = messagesRef.current;
        const last = currentMessages[currentMessages.length - 1];
        if (last?.role !== "user") return;
        try {
          const remote = await getConversationActiveJob(conversationId, { signal });
          if (signal.aborted || !remote) return;
          const preview = remote.message_preview?.trim() || "Asystent przetwarza prośbę…";
          job = {
            jobId: remote.job_id,
            conversationId,
            userPreview: preview,
            label: assistantBusyLabel(preview),
          };
          session.patch({ activeJob: job });
        } catch {
          return;
        }
      }
      if (!job || signal.aborted) return;
      if (resumeAttemptedRef.current === job.jobId) return;
      resumeAttemptedRef.current = job.jobId;
      await resumeChatJob(job);
    })();

    return () => {
      controller.abort();
    };
    // resumeChatJob — stabilna logika w ramach montażu; nie dodajemy do deps (unikamy pętli)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId, loadingThread, loading, chatPending]);

  async function postChatTurn(args: {
    outgoing: string;
    userBubbleText: string;
    attachmentsSnapshot: ChatAttachment[];
    /** Przy błędzie przywróć pole wiadomości i załączniki (tylko zwykłe wysyłanie z kompozytora). */
    onErrorRestore?: { messageDraft: string; attachments: ChatAttachment[] };
  }) {
    setError(null);
    setPendingProjectCreate(null);
    setPendingProjectDelete(null);
    const busy = assistantBusyLabel(args.outgoing);
    setBusyLabel(busy);
    setLoading(true);
    beginAssistantRequest({
      label: busy,
      userPreview: args.userBubbleText,
      conversationId,
    });
    const signal = getAssistantAbortSignal();
    setMessages((m) => [
      ...m,
      {
        role: "user",
        text: args.userBubbleText,
        attachments: args.attachmentsSnapshot.length ? args.attachmentsSnapshot : undefined,
      },
    ]);
    try {
      const body: {
        message: string;
        conversation_id?: string;
        attached_file_ids?: string[];
      } = { message: args.outgoing };
      if (conversationId) body.conversation_id = conversationId;
      const ids = args.attachmentsSnapshot.map((a) => a.id);
      if (ids.length) body.attached_file_ids = ids;
      let accepted: ChatAcceptedResponse;
      try {
        accepted = await api<ChatAcceptedResponse>("/v1/chat", {
          method: "POST",
          json: body,
          signal,
        });
      } catch (postErr) {
        if (postErr instanceof ApiConflictError && postErr.jobId) {
          accepted = {
            job_id: postErr.jobId,
            conversation_id: postErr.conversationId || conversationId || "",
          };
        } else {
          throw postErr;
        }
      }
      session.patch({
        activeJob: {
          jobId: accepted.job_id,
          label: busy,
          userPreview: args.userBubbleText,
          conversationId: accepted.conversation_id,
        },
      });
      const resultPayload = await pollJobUntilDone(accepted.job_id, signal);
      const res = resultPayload as unknown as AssistantChatResponse;
      await applyChatJobResult(res, signal);
    } catch (e) {
      session.patch({ activeJob: null });
      const aborted =
        (e instanceof DOMException && e.name === "AbortError") ||
        (e instanceof Error && e.name === "AbortError");
      if (aborted) {
        if (mountedRef.current) {
          setError(null);
          setMessages((m) => m.slice(0, -1));
          if (args.onErrorRestore) {
            setMessage(args.onErrorRestore.messageDraft);
            setChatAttachments(args.onErrorRestore.attachments);
          }
        }
      } else if (mountedRef.current) {
        setError(e instanceof Error ? e.message : "Błąd czatu");
        setMessages((m) => m.slice(0, -1));
        if (args.onErrorRestore) {
          setMessage(args.onErrorRestore.messageDraft);
          setChatAttachments(args.onErrorRestore.attachments);
        }
      }
    } finally {
      endAssistantRequest();
      if (mountedRef.current) {
        setLoading(false);
        setBusyLabel(null);
      }
    }
  }

  async function send() {
    const trimmed = message.trim();
    const outgoing =
      trimmed || (chatAttachments.length ? "Uwzględnij załączone pliki w odpowiedzi." : "");
    if (!outgoing || loading || loadingThread || uploadBusy || voiceRecording || voiceBusy || chatPending != null)
      return;
    if (!trimmed && !chatAttachments.length) return;

    const snapshot = [...chatAttachments];
    const userBubbleText = trimmed || "Załączone pliki — proszę o uwzględnienie.";
    setMessage("");
    await postChatTurn({
      outgoing,
      userBubbleText,
      attachmentsSnapshot: snapshot,
      onErrorRestore: { messageDraft: trimmed, attachments: snapshot },
    });
  }

  async function addChatFilesFromList(list: FileList | null) {
    if (!list?.length) return;
    if (!conversationId) {
      setError("Utwórz lub wybierz rozmowę, zanim dodasz pliki.");
      return;
    }
    setError(null);
    setUploadBusy(true);
    let count = chatAttachments.length;
    try {
      let projectId: string;
      try {
        const conv = await ensureConversationFolder(conversationId);
        if (!conv.project_id) {
          setError("Nie udało się powiązać katalogu z rozmową.");
          return;
        }
        projectId = conv.project_id;
        setConversations((prev) => prev.map((x) => (x.id === conv.id ? { ...x, ...conv } : x)));
      } catch (e) {
        setError(e instanceof Error ? e.message : "Nie udało się utworzyć katalogu dla tej rozmowy");
        return;
      }
      for (const file of [...list]) {
        const verr = validateChatUploadFile(file);
        if (verr) {
          setError(verr);
          continue;
        }
        if (count >= CHAT_ATTACH_MAX) {
          setError(`Możesz dołączyć maks. ${CHAT_ATTACH_MAX} plików naraz.`);
          break;
        }
        try {
          const row = await uploadUserFile(file, projectId);
          setChatAttachments((prev) => [...prev, { id: row.id, name: row.name, mime_type: row.mime_type }]);
          count += 1;
        } catch (e) {
          setError(e instanceof Error ? e.message : "Nie udało się przesłać pliku");
        }
      }
    } finally {
      setUploadBusy(false);
    }
  }

  async function toggleVoiceInput() {
    if (voiceBusy || loading || loadingThread || uploadBusy || chatPending != null || !conversationId) return;
    if (voiceRecording) {
      mediaRecorderRef.current?.stop();
      return;
    }
    if (typeof MediaRecorder === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setError("Ta przeglądarka nie obsługuje nagrywania z mikrofonu.");
      return;
    }
    setError(null);
    recordChunksRef.current = [];
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      const mime = preferredRecordingMime();
      const mr = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      mediaRecorderRef.current = mr;
      recordedMimeRef.current = mr.mimeType || mime || "audio/webm";
      mr.ondataavailable = (ev) => {
        if (ev.data.size > 0) recordChunksRef.current.push(ev.data);
      };
      mr.onstop = async () => {
        stopMediaTracks();
        setVoiceRecording(false);
        mediaRecorderRef.current = null;
        const blob = new Blob(recordChunksRef.current, { type: recordedMimeRef.current || "audio/webm" });
        recordChunksRef.current = [];
        if (blob.size < 200) {
          setError("Nagranie jest za krótkie.");
          return;
        }
        setVoiceBusy(true);
        try {
          const name = `recording.${extensionForAudioBlob(blob)}`;
          const { text } = await transcribeVoice(blob, name);
          setMessage((prev) => {
            const p = prev.trim();
            const next = p ? `${p} ${text}` : text;
            return next.trim();
          });
          requestAnimationFrame(() => {
            const el = composerTextareaRef.current;
            if (el) {
              el.style.height = "auto";
              el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
            }
          });
        } catch (e) {
          setError(e instanceof Error ? e.message : "Nie udało się przetworzyć nagrania");
        } finally {
          setVoiceBusy(false);
        }
      };
      mr.start();
      setVoiceRecording(true);
    } catch {
      setError("Brak dostępu do mikrofonu — sprawdź uprawnienia w przeglądarce.");
      stopMediaTracks();
    }
  }

  function removeChatAttachment(id: string) {
    setChatAttachments((prev) => prev.filter((a) => a.id !== id));
  }

  function onSidebarResizePointerDown(e: React.PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    e.preventDefault();
    sidebarResizeRef.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startW: sidebarWidth,
    };
    e.currentTarget.setPointerCapture(e.pointerId);
  }

  function onSidebarResizePointerMove(e: React.PointerEvent<HTMLDivElement>) {
    const d = sidebarResizeRef.current;
    if (!d || e.pointerId !== d.pointerId) return;
    const dx = e.clientX - d.startX;
    const next = Math.min(
      SIDEBAR_WIDTH_MAX,
      Math.max(SIDEBAR_WIDTH_MIN, d.startW + dx),
    );
    setSidebarWidth(next);
    sidebarWidthCommitRef.current = next;
  }

  function endSidebarResize(e: React.PointerEvent<HTMLDivElement>) {
    const d = sidebarResizeRef.current;
    if (!d || e.pointerId !== d.pointerId) return;
    sidebarResizeRef.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      /* already released */
    }
    try {
      sessionStorage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, String(sidebarWidthCommitRef.current));
    } catch {
      /* quota / private mode */
    }
  }

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden text-[0.94rem] sm:text-base">
      {aiDisclosureOpen && (
        <div className="fixed inset-0 z-[70] flex items-center justify-center overflow-y-auto bg-ink-950/65 p-4" role="dialog" aria-modal="true" aria-labelledby="ai-disclosure-title">
          <div className="my-auto max-h-[calc(100dvh-2rem)] w-full max-w-lg space-y-4 overflow-y-auto rounded-xl bg-white p-5 dark:bg-ink-900">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-accent">Informacja o AI</p>
              <h2 id="ai-disclosure-title" className="mt-1 text-xl font-semibold">Zanim zaczniesz korzystać z asystenta</h2>
            </div>
            <div className="space-y-2 text-sm leading-relaxed text-ink-700 dark:text-paper-300">
              <p>Rozmawiasz z systemem generatywnej AI. Twoje polecenie, potrzebny kontekst rozmowy i trafne fragmenty wybranych materiałów mogą zostać przesłane do zewnętrznego dostawcy modelu.</p>
              <p>Nie wpisuj prawdziwych nazwisk uczniów, ocen, danych kontaktowych, informacji o niepełnosprawności, zachowaniu ani poufnych danych. Używaj oznaczeń takich jak „Uczeń A”.</p>
              <p>Odpowiedzi mogą być błędne, stronnicze lub nieodpowiednie dla wieku. Nauczyciel musi sprawdzić materiał przed użyciem i nie może opierać istotnych decyzji o uczniu wyłącznie na wyniku AI.</p>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-ink-800/10 pt-4 dark:border-paper-100/10">
              <Link to="/privacy" className="text-sm text-accent underline">Przeczytaj Politykę prywatności</Link>
              <button type="button" disabled={aiDisclosureBusy} onClick={() => void acceptAiDisclosure()} className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
                {aiDisclosureBusy ? "Zapisywanie…" : "Rozumiem, przejdź do asystenta"}
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="flex min-h-0 min-w-0 flex-1 overflow-x-hidden">
        {!historyCollapsed && (
        <>
        <aside
          className="flex min-w-0 shrink-0 flex-col border-r border-ink-800/15 bg-white dark:border-paper-100/10 dark:bg-ink-900"
          style={{ width: sidebarWidth, maxWidth: "100%" }}
        >
          <div className="flex items-center justify-between gap-1 border-b border-ink-800/10 px-2 py-1.5 dark:border-paper-100/10">
            <span className="truncate text-xs font-medium text-ink-500 dark:text-paper-500">Rozmowy</span>
            <button
              type="button"
              onClick={() => setHistoryCollapsed(true)}
              className="inline-flex shrink-0 items-center gap-0.5 rounded-md px-1.5 py-1 text-xs text-ink-600 hover:bg-paper-100 dark:text-paper-400 dark:hover:bg-ink-800"
              title="Zwiń listę rozmów"
              aria-expanded="true"
            >
              <IconChevronLeft className="size-4" />
              <span className="hidden sm:inline">Zwiń</span>
            </button>
          </div>
          <div className="p-1.5 sm:p-2">
            <button
              type="button"
              onClick={() => void startNewChat()}
              disabled={changingThreads || loadingThread || loading || chatPending != null}
              className="w-full rounded-lg border border-ink-800/20 bg-paper-50 py-1.5 text-sm font-medium text-ink-900 hover:bg-paper-100 disabled:opacity-50 sm:py-2 dark:border-paper-100/20 dark:bg-ink-950 dark:text-paper-100 dark:hover:bg-ink-800"
            >
              Nowy czat
            </button>
            {conversationsError && (
              <div className="mt-2 flex items-center justify-between gap-2 text-xs text-red-600 dark:text-red-400" role="alert">
                <span>{conversationsError}</span>
                <button
                  type="button"
                  onClick={() => void loadConversations().catch(() => setConversationsError("Nie udało się wczytać rozmów"))}
                  className="shrink-0 rounded border border-current px-1.5 py-0.5 font-medium hover:bg-red-500/10"
                >
                  Spróbuj ponownie
                </button>
              </div>
            )}
          </div>
          <nav className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-1 pb-2" aria-label="Lista rozmów">
            {conversations.map((c) => (
              <div
                key={c.id}
                className={`group flex items-center gap-0.5 rounded-lg ${
                  conversationId === c.id ? "bg-accent/15" : "hover:bg-paper-100 dark:hover:bg-ink-800"
                }`}
              >
                {renamingId === c.id ? (
                  <div className="flex min-w-0 flex-1 flex-col gap-1 px-1 py-1">
                    <input
                      value={renameDraft}
                      onChange={(e) => setRenameDraft(e.target.value)}
                      className="w-full rounded border border-ink-800/20 bg-white px-2 py-1 text-xs dark:border-paper-100/20 dark:bg-ink-950"
                      autoFocus
                    />
                    <div className="flex gap-1">
                      <button
                        type="button"
                        onClick={() => void saveRename()}
                        className="rounded bg-accent px-2 py-0.5 text-xs text-white"
                      >
                        OK
                      </button>
                      <button
                        type="button"
                        onClick={() => setRenamingId(null)}
                        className="rounded border border-ink-800/20 px-2 py-0.5 text-xs dark:border-paper-100/20"
                      >
                        Anuluj
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => void openConversation(c.id)}
                      disabled={changingThreads || uploadBusy || voiceBusy || voiceRecording || projectConfirmBusy || loading || chatPending != null}
                      className="min-w-0 flex-1 truncate px-2 py-2 text-left text-sm text-ink-800 disabled:opacity-45 dark:text-paper-200"
                      title={c.title}
                    >
                      {c.title}
                    </button>
                    <button
                      type="button"
                      title="Zmień tytuł"
                      onClick={(e) => {
                        e.stopPropagation();
                        setRenamingId(c.id);
                        setRenameDraft(c.title);
                      }}
                      className="shrink-0 rounded p-1 text-ink-400 opacity-100 hover:bg-paper-100 hover:text-accent sm:opacity-0 sm:group-hover:opacity-100 dark:text-paper-500 dark:hover:bg-ink-800"
                    >
                      Edytuj
                    </button>
                    <button
                      type="button"
                      title="Usuń"
                      disabled={changingThreads || loadingThread || loading || chatPending != null}
                      onClick={(e) => void removeConversation(c.id, e)}
                      className="shrink-0 rounded p-1 text-ink-400 opacity-100 hover:bg-red-500/10 hover:text-red-600 sm:opacity-0 sm:group-hover:opacity-100 dark:text-paper-500 dark:hover:text-red-400"
                    >
                      ×
                    </button>
                  </>
                )}
              </div>
            ))}
            {hasMoreConversations && (
              <button
                type="button"
                onClick={() => void loadMoreConversations()}
                disabled={loadingOlder}
                className="min-h-11 w-full rounded-lg text-xs font-medium text-accent hover:bg-paper-100 disabled:opacity-50 dark:hover:bg-ink-800"
              >
                {loadingOlder ? "Wczytywanie…" : "Więcej rozmów"}
              </button>
            )}
          </nav>
        </aside>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-valuenow={Math.round(sidebarWidth)}
          aria-valuemin={SIDEBAR_WIDTH_MIN}
          aria-valuemax={SIDEBAR_WIDTH_MAX}
          aria-label="Szerokość panelu czatów — przeciągnij"
          className="group relative hidden w-2 shrink-0 cursor-col-resize select-none touch-none sm:block"
          onPointerDown={onSidebarResizePointerDown}
          onPointerMove={onSidebarResizePointerMove}
          onPointerUp={endSidebarResize}
          onPointerCancel={endSidebarResize}
        >
          <div className="pointer-events-none absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-ink-800/20 transition-colors group-hover:bg-accent/60 group-active:bg-accent dark:bg-paper-100/12" />
        </div>
        </>
        )}

        <section className="flex min-w-0 flex-1 flex-col overflow-x-hidden bg-paper-50 dark:bg-ink-950">
          {historyCollapsed && (
            <div className="flex shrink-0 items-center border-b border-ink-800/10 px-2 py-1.5 dark:border-paper-100/10">
              <button
                type="button"
                onClick={() => setHistoryCollapsed(false)}
                className="inline-flex items-center gap-0.5 rounded-md px-1.5 py-1 text-xs text-ink-600 hover:bg-paper-100 dark:text-paper-400 dark:hover:bg-ink-800"
                aria-expanded="false"
                title="Pokaż listę rozmów"
              >
                <IconChevronRight className="size-4" />
                <span>Rozmowy</span>
              </button>
            </div>
          )}
          <div className="min-h-0 flex-1 space-y-2 overflow-y-auto overscroll-y-contain p-3 sm:space-y-3 sm:p-4">
            {loadingThread && (
              <p className="text-xs text-ink-500 sm:text-sm">Wczytywanie rozmowy…</p>
            )}
            {!loadingThread && hasOlderMessages && (
              <button
                type="button"
                onClick={() => void loadOlderMessages()}
                disabled={loadingOlder}
                className="mx-auto block min-h-11 rounded-lg px-3 text-xs font-medium text-accent hover:bg-paper-100 disabled:opacity-50 dark:hover:bg-ink-800"
              >
                {loadingOlder ? "Wczytywanie…" : "Wczytaj starsze wiadomości"}
              </button>
            )}
            {!loadingThread && messages.length === 0 && (
              <p className="text-xs text-ink-500 sm:text-sm">
                Zacznij rozmowę. Mogę oprzeć się na Twoich materiałach w bibliotece oraz na plikach PDF, DOCX lub TXT,
                które dołączysz poniżej.
              </p>
            )}
            {!loadingThread &&
              messages.map((msg, i) => {
                const att = msg.attachments;
                const assistantFiles = msg.role === "assistant" && att && att.length > 0;
                const showMediaPreview = Boolean(assistantFiles && att && hasPreviewableAttachments(att));
                return (
                <div
                  key={msg.id ?? `local-${i}`}
                  className={`min-w-0 rounded-xl px-2.5 py-1.5 text-sm sm:px-3 sm:py-2 ${
                    msg.role === "user"
                      ? "ms-2 me-0 bg-accent/12 text-ink-900 sm:ms-8 dark:text-paper-100"
                      : "ms-0 me-2 border border-ink-800/10 bg-white text-ink-900 sm:me-8 dark:border-paper-100/10 dark:bg-ink-900 dark:text-paper-100"
                  }`}
                >
                  <span className="text-[0.65rem] font-semibold uppercase tracking-wide text-ink-500 sm:text-xs dark:text-paper-500">
                    {msg.role === "user" ? "Ty" : "Asystent · Wygenerowane przez AI"}
                  </span>
                  <pre className="mt-1 min-w-0 whitespace-pre-wrap break-words font-sans">{msg.text}</pre>
                  {msg.role === "user" && att && att.length > 0 && (
                    <ul className="mt-2 list-inside list-disc text-xs text-ink-600 dark:text-paper-400">
                      {att.map((a) => (
                        <li key={a.id}>{a.name}</li>
                      ))}
                    </ul>
                  )}
                  {assistantFiles && att && (
                    <div className="mt-3 border-t border-ink-800/10 pt-3 dark:border-paper-100/10">
                      {showMediaPreview && (
                        <ChatAttachmentPreviews
                          attachments={att}
                          onDownloadFile={(id) => void downloadFromChat(id)}
                          downloadingId={downloadingId}
                        />
                      )}
                      <p
                        className={
                          showMediaPreview
                            ? "mb-1 mt-3 text-xs font-medium text-ink-600 dark:text-paper-400"
                            : "mb-2 text-xs font-medium text-ink-600 dark:text-paper-400"
                        }
                      >
                        {showMediaPreview ? "Pobierz oryginalne pliki" : "Pobierz plik"}
                      </p>
                      {showMediaPreview && (
                        <p className="mb-2 text-xs text-ink-500 dark:text-paper-500">
                          W podglądzie powyżej: odtwarzacz i wyraźny przycisk „Pobierz utwór” przy plikach audio. Możesz też pobrać stąd — poniżej. Sekcję podglądu zwiń w nagłówku, żeby zajmowała mniej miejsca.
                        </p>
                      )}
                      <div className="flex flex-wrap gap-2">
                        {att.map((a) => {
                          const isAudioFile =
                            (a.mime_type || "").startsWith("audio/") ||
                            /\.(wav|mp3|m4a|ogg|flac|opus|aac|webm)$/i.test(a.name);
                          return (
                            <button
                              key={a.id}
                              type="button"
                              disabled={downloadingId === a.id}
                              onClick={() => void downloadFromChat(a.id)}
                              title={a.name}
                              className="inline-flex max-w-full items-center gap-2 rounded-lg border border-accent/40 bg-accent/10 px-3 py-2 text-left text-xs font-medium text-accent hover:bg-accent/15 disabled:opacity-50 dark:text-accent-muted"
                            >
                              {downloadingId === a.id ? (
                                "Pobieranie…"
                              ) : isAudioFile ? (
                                <>
                                  <DownloadGlyph className="h-3.5 w-3.5 shrink-0" />
                                  <span className="flex min-w-0 flex-col gap-0.5">
                                    <span>Pobierz utwór</span>
                                    <span
                                      className="max-w-[min(16rem,100%)] truncate text-[0.7rem] font-normal text-ink-700 dark:text-paper-300"
                                    >
                                      {a.name}
                                    </span>
                                  </span>
                                </>
                              ) : (
                                <>
                                  <DownloadGlyph className="h-3.5 w-3.5 shrink-0" />
                                  <span className="max-w-[16rem] truncate">Pobierz: {a.name}</span>
                                </>
                              )}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
                );
              })}
            {!loadingThread && (loading || chatPending != null) && (
              <div
                className="me-2 flex min-w-0 gap-1.5 rounded-xl border border-accent/25 bg-accent/5 px-2.5 py-2.5 text-sm text-ink-800 sm:me-8 sm:gap-3 sm:px-3 sm:py-3 dark:border-accent/30 dark:bg-accent/10 dark:text-paper-100"
                aria-live="polite"
              >
                <Spinner className="mt-0.5 shrink-0" />
                <div className="min-w-0 flex-1">
                  <span className="text-xs font-semibold uppercase tracking-wide text-accent dark:text-accent">
                    Asystent
                  </span>
                  <p className="mt-1 font-medium leading-snug">
                    {chatPending?.label ?? busyLabel ?? "Asystent przetwarza prośbę…"}
                  </p>
                  <p className="mt-1 text-xs text-ink-500 dark:text-paper-400">
                    {chatPending && !loading
                      ? "Nadal czekamy na odpowiedź z serwera — możesz zostać tutaj lub wrócić za chwilę; w „Materiały” też widać pasek postępu."
                      : "To może potrwać ok. minuty przy generowaniu materiałów."}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => abortAssistantRequest()}
                  className="shrink-0 self-start rounded-lg border border-ink-800/20 bg-white px-2.5 py-1.5 text-xs font-medium text-ink-800 hover:bg-paper-100 dark:border-paper-100/20 dark:bg-ink-900 dark:text-paper-100 dark:hover:bg-ink-800"
                >
                  Przerwij
                </button>
              </div>
            )}
          </div>

          {(pendingProjectCreate || pendingProjectDelete) && (
            <div className="shrink-0 space-y-2 border-t border-ink-800/10 px-3 py-2.5 sm:px-4 sm:py-3 dark:border-paper-100/10">
              {pendingProjectCreate && (
                <div
                  className="rounded-xl border border-accent/30 bg-accent/5 px-3 py-3 text-sm text-ink-800 dark:border-accent/40 dark:bg-accent/10 dark:text-paper-100"
                  role="status"
                >
                  <p className="font-medium text-accent dark:text-accent-muted">{pendingProjectCreate.summary}</p>
                  {pendingProjectCreate.description ? (
                    <p className="mt-1 text-xs text-ink-600 dark:text-paper-400">{pendingProjectCreate.description}</p>
                  ) : null}
                  <p className="mt-1 text-xs text-ink-500 dark:text-paper-500">
                    Token ważny ok. {Math.round(pendingProjectCreate.expires_in_seconds / 60)} min — potwierdź tutaj lub
                    w „Moje materiały”.
                  </p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={projectConfirmBusy || loading || chatPending != null || loadingThread}
                      onClick={() => {
                        void (async () => {
                          setError(null);
                          setProjectConfirmBusy(true);
                          try {
                            const proj = await createProjectConfirmed(
                              pendingProjectCreate.confirmation_token,
                            );
                            setPendingProjectCreate(null);
                            if (conversationId) {
                              const conv = await patchConversation(conversationId, {
                                project_id: proj.id,
                              });
                              setConversations((prev) =>
                                prev.map((x) => (x.id === conv.id ? { ...x, ...conv } : x)),
                              );
                              await postChatTurn({
                                outgoing: MSG_AFTER_PROJECT_CREATE_CONFIRM,
                                userBubbleText: MSG_AFTER_PROJECT_CREATE_CONFIRM,
                                attachmentsSnapshot: [],
                              });
                            }
                          } catch (e) {
                            setError(e instanceof Error ? e.message : "Nie udało się utworzyć projektu");
                          } finally {
                            setProjectConfirmBusy(false);
                          }
                        })();
                      }}
                      className="rounded-lg bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-dim disabled:opacity-50"
                    >
                      {projectConfirmBusy ? "…" : "Potwierdź utworzenie projektu"}
                    </button>
                    <button
                      type="button"
                      disabled={projectConfirmBusy}
                      onClick={() => setPendingProjectCreate(null)}
                      className="rounded-lg border border-ink-800/25 px-3 py-1.5 text-xs dark:border-paper-100/20"
                    >
                      Odrzuć
                    </button>
                  </div>
                </div>
              )}
              {pendingProjectDelete && pendingProjectDelete.project_id && (
                <div
                  className="rounded-xl border border-red-500/30 bg-red-500/5 px-3 py-3 text-sm text-ink-800 dark:text-paper-100"
                  role="status"
                >
                  <p className="font-medium text-red-700 dark:text-red-400">{pendingProjectDelete.summary}</p>
                  <p className="mt-1 text-xs text-ink-500 dark:text-paper-500">
                    Token ważny ok. {Math.round(pendingProjectDelete.expires_in_seconds / 60)} min.
                  </p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={projectConfirmBusy}
                      onClick={() => {
                        void (async () => {
                          setError(null);
                          setProjectConfirmBusy(true);
                          try {
                            await deleteProjectConfirmed(
                              pendingProjectDelete.project_id as string,
                              pendingProjectDelete.confirmation_token,
                            );
                            setPendingProjectDelete(null);
                          } catch (e) {
                            setError(e instanceof Error ? e.message : "Nie udało się usunąć projektu");
                          } finally {
                            setProjectConfirmBusy(false);
                          }
                        })();
                      }}
                      className="rounded-lg bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
                    >
                      {projectConfirmBusy ? "…" : "Potwierdź usunięcie projektu"}
                    </button>
                    <button
                      type="button"
                      disabled={projectConfirmBusy}
                      onClick={() => setPendingProjectDelete(null)}
                      className="rounded-lg border border-ink-800/25 px-3 py-1.5 text-xs dark:border-paper-100/20"
                    >
                      Anuluj
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {error && (
            <p className="shrink-0 px-3 text-sm text-red-600 sm:px-4 dark:text-red-400">{error}</p>
          )}

          <div className="shrink-0 border-t border-ink-800/10 bg-paper-50/90 px-2 pb-[max(0.5rem,var(--vvs-bottom,env(safe-area-inset-bottom,0px)))] pt-1.5 sm:px-3 sm:pb-3 sm:pt-2 dark:border-paper-100/10 dark:bg-ink-950/90">
            <input
              ref={fileInputRef}
              type="file"
              accept={CHAT_FILE_INPUT_ACCEPT}
              multiple
              className="hidden"
              onChange={(e) => {
                void addChatFilesFromList(e.target.files);
                e.target.value = "";
              }}
            />
            <div className="mx-auto mb-2 max-w-3xl space-y-2">
              {chatAttachments.length > 0 && (
                <ul className="flex flex-wrap gap-2 text-xs">
                  {chatAttachments.map((a) => (
                    <li
                      key={a.id}
                      className="flex max-w-full items-center gap-1 rounded-full border border-ink-800/20 bg-white px-2 py-1 dark:border-paper-100/15 dark:bg-ink-900"
                    >
                      <span className="truncate" title={a.name}>
                        {a.name}
                      </span>
                      <button
                        type="button"
                        onClick={() => removeChatAttachment(a.id)}
                        disabled={loading || chatPending != null || uploadBusy || voiceRecording || voiceBusy}
                        className="shrink-0 rounded px-1 text-ink-500 hover:bg-red-500/10 hover:text-red-600 disabled:opacity-40 dark:text-paper-400"
                        aria-label={`Usuń ${a.name}`}
                      >
                        ×
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div className="mx-auto max-w-3xl">
              <div className="flex min-h-[52px] items-end gap-0.5 rounded-[26px] border border-ink-800/15 bg-white px-1 py-1 shadow-sm sm:min-h-[52px] sm:rounded-[28px] sm:px-1.5 sm:py-1.5 dark:border-paper-100/12 dark:bg-ink-900">
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={
                    loadingThread || loading || chatPending != null || uploadBusy || !conversationId || voiceRecording || voiceBusy
                  }
                  title={`Załącz plik PDF, DOCX lub TXT (do ${CHAT_ATTACH_MAX}, max 50 MB — folder tej rozmowy w Materiałach).`}
                  aria-label="Załącz plik"
                  className="flex size-11 shrink-0 items-center justify-center rounded-full text-ink-700 hover:bg-paper-100 disabled:opacity-40 sm:size-9 dark:text-paper-200 dark:hover:bg-ink-800"
                >
                  {uploadBusy ? <Spinner className="size-5 sm:size-[18px]" /> : <IconPlusChat className="size-5 sm:size-5" />}
                </button>
                <textarea
                  ref={composerTextareaRef}
                  value={message}
                  onChange={(e) => {
                    setMessage(e.target.value);
                    const el = e.target;
                    el.style.height = "auto";
                    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      void send();
                    }
                  }}
                  rows={1}
                  placeholder="Wiadomość…"
                  disabled={loadingThread || loading || chatPending != null || uploadBusy || voiceRecording || voiceBusy}
                  className="min-h-[44px] max-h-[200px] w-0 min-w-0 flex-1 resize-none border-0 bg-transparent px-0.5 py-2.5 text-base text-ink-900 outline-none ring-0 placeholder:text-ink-400 focus:ring-0 sm:min-h-[40px] sm:px-1 sm:py-2 sm:text-sm dark:text-paper-100 dark:placeholder:text-paper-500"
                />
                <button
                  type="button"
                  onClick={() => void toggleVoiceInput()}
                  disabled={loadingThread || loading || chatPending != null || uploadBusy || !conversationId || voiceBusy}
                  title={
                    voiceRecording
                      ? "Kliknij, by zakończyć nagranie i przetworzyć mowę (xAI / Grok STT)"
                      : "Mów do mikrofonu — kliknij, by zacząć; kliknij ponownie, by wysłać nagranie do transkrypcji"
                  }
                  aria-label={voiceRecording ? "Zatrzymaj nagrywanie" : "Nagraj wiadomość głosową"}
                  className={`flex size-11 shrink-0 items-center justify-center rounded-full disabled:opacity-40 sm:size-9 ${
                    voiceRecording
                      ? "bg-red-500/20 text-red-600 dark:bg-red-500/25 dark:text-red-400"
                      : "text-ink-700 hover:bg-paper-100 dark:text-paper-200 dark:hover:bg-ink-800"
                  }`}
                >
                  {voiceBusy ? <Spinner className="size-5 sm:size-[18px]" /> : <IconMic className="size-5 sm:size-5" />}
                </button>
                <button
                  type="button"
                  onClick={() => void send()}
                  disabled={
                    loading ||
                    chatPending != null ||
                    loadingThread ||
                    uploadBusy ||
                    voiceRecording ||
                    voiceBusy ||
                    (!message.trim() && chatAttachments.length === 0)
                  }
                  title="Wyślij"
                  aria-label="Wyślij wiadomość"
                  className={`mb-0.5 flex size-11 shrink-0 items-center justify-center rounded-full transition-colors disabled:opacity-35 sm:size-9 ${
                    message.trim() || chatAttachments.length > 0
                      ? "bg-accent text-white hover:bg-accent-dim"
                      : "bg-ink-200 text-ink-500 dark:bg-ink-700 dark:text-paper-400"
                  }`}
                >
                  {loading || chatPending != null ? (
                    <Spinner className="size-5 border-2 border-white/40 border-t-white sm:size-[18px]" />
                  ) : (
                    <IconArrowUp className="size-5 sm:size-5" />
                  )}
                </button>
              </div>
              <p className="mx-auto mt-2 max-w-3xl text-center text-[0.65rem] leading-snug text-ink-500 dark:text-paper-500">
                Rozmawiasz z AI. Nie wpisuj danych identyfikujących uczniów ani informacji poufnych — używaj np. „Uczeń A”.
                Wyniki mogą zawierać błędy i wymagają sprawdzenia przez nauczyciela. <Link to="/privacy" className="text-accent underline">Prywatność i dostawcy</Link>.
              </p>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
