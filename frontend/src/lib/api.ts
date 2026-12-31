import { getAccessToken, signOut as authSignOut } from "@/lib/auth";
import { CONVERSATION_PAGE, MESSAGE_PAGE } from "@/lib/history";

const API_BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/+$/, "") ?? "/th-api";

export function getApiBase(): string {
  return API_BASE;
}

function buildUrl(path: string): string {
  const p = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE}${p}`;
}

export async function signOut(): Promise<void> {
  await authSignOut();
}

async function resolveAuthToken(): Promise<string | null> {
  return getAccessToken();
}

type ApiInit = {
  method?: string;
  headers?: Record<string, string>;
  json?: unknown;
  signal?: AbortSignal;
};

export class ApiConflictError extends Error {
  jobId?: string;
  conversationId?: string;
  constructor(message: string, jobId?: string, conversationId?: string) {
    super(message);
    this.name = "ApiConflictError";
    this.jobId = jobId;
    this.conversationId = conversationId;
  }
}

export const ACCOUNT_PENDING_EVENT = "th:account-pending-approval";

export class AccountPendingApprovalError extends Error {
  readonly code = "account_pending_approval";
  constructor(message = "Konto oczekuje na akceptację administratora.") {
    super(message);
    this.name = "AccountPendingApprovalError";
  }
}

export type AuthMe = {
  id: string;
  email: string;
  display_name: string | null;
  role: string;
  is_approved: boolean;
  ai_disclosure_version: string | null;
  ai_disclosure_acknowledged_at: string | null;
};

export type MonthlyLlmUsage = {
  llm_cost_month_usd: number;
  effective_llm_monthly_cost_limit_usd: number | null;
  llm_monthly_limit_reached: boolean;
};

export type AiDisclosureStatus = {
  current_version: string;
  acknowledged: boolean;
  acknowledged_at: string | null;
};

function pendingFromResponse(res: Response, bodyText: string): AccountPendingApprovalError | null {
  if (res.status !== 403) return null;
  try {
    const j = JSON.parse(bodyText) as { detail?: unknown };
    const d = j.detail;
    if (d && typeof d === "object" && d !== null) {
      const o = d as { code?: unknown; message?: unknown };
      if (o.code === "account_pending_approval") {
        const message = typeof o.message === "string" ? o.message : "Konto oczekuje na akceptację administratora.";
        return new AccountPendingApprovalError(message);
      }
    }
  } catch {
    /* ignore */
  }
  return null;
}

async function errorText(res: Response): Promise<string> {
  const t = await res.text();
  try {
    const j = JSON.parse(t) as { detail?: unknown };
    const d = j.detail;
    if (typeof d === "string") return d;
    if (d && typeof d === "object" && d !== null) {
      const o = d as { message?: unknown; code?: string };
      if (typeof o.message === "string") return o.message;
    }
  } catch {
    /* ignore */
  }
  return t || res.statusText || `HTTP ${res.status}`;
}

function conflictFromResponse(res: Response, bodyText: string): ApiConflictError | null {
  if (res.status !== 409) return null;
  try {
    const j = JSON.parse(bodyText) as { detail?: unknown };
    const d = j.detail;
    if (d && typeof d === "object" && d !== null) {
      const o = d as { message?: unknown; job_id?: unknown; conversation_id?: unknown };
      const message = typeof o.message === "string" ? o.message : bodyText;
      const jobId = typeof o.job_id === "string" ? o.job_id : undefined;
      const conversationId = typeof o.conversation_id === "string" ? o.conversation_id : undefined;
      return new ApiConflictError(message, jobId, conversationId);
    }
  } catch {
    /* ignore */
  }
  return new ApiConflictError(bodyText);
}

async function authFetch(path: string, init?: RequestInit): Promise<Response> {
  const headers = new Headers(init?.headers);
  const tok = await resolveAuthToken();
  if (tok) headers.set("Authorization", `Bearer ${tok}`);
  return fetch(buildUrl(path), { ...init, headers });
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(resolve, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export async function api<T>(path: string, init?: ApiInit): Promise<T> {
  const headers: Record<string, string> = { ...init?.headers };
  let body: BodyInit | undefined;
  if (init?.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  }
  const res = await authFetch(path, {
    method: init?.method ?? "GET",
    headers,
    body,
    signal: init?.signal,
  });
  if (res.status === 204) return undefined as T;
  if (!res.ok) {
    const raw = await res.clone().text();
    const pending = pendingFromResponse(res, raw);
    if (pending) {
      window.dispatchEvent(new Event(ACCOUNT_PENDING_EVENT));
      throw pending;
    }
    const conflict = conflictFromResponse(res, raw);
    if (conflict) throw conflict;
    throw new Error(await errorText(res));
  }
  const text = await res.text();
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

// --- typy odpowiedzi (zgodne z backendem) ---

export type ChatAcceptedResponse = {
  job_id: string;
  conversation_id: string;
};

export type JobStatusResponse = {
  job_id: string;
  status: string;
  kind: string;
  conversation_id: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
};

export type ConversationActiveJobResponse = {
  job_id: string;
  status: string;
  message_preview: string | null;
};

export async function pollJobUntilDone(
  jobId: string,
  signal?: AbortSignal,
): Promise<Record<string, unknown>> {
  const terminal = new Set(["done", "error"]);
  while (true) {
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
    const status = await api<JobStatusResponse>(`/v1/jobs/${encodeURIComponent(jobId)}`, { signal });
    if (terminal.has(status.status)) {
      if (status.status === "error") {
        throw new Error(status.error ?? "Zadanie zakończone błędem");
      }
      return status.result ?? {};
    }
    await sleep(2000, signal);
  }
}

export type AdminStats = {
  users: number;
  files: number;
  ai_read_audits: number;
};

export async function adminStats(): Promise<AdminStats> {
  return api<AdminStats>("/v1/admin/stats");
}

export type PendingProjectAction = {
  confirmation_token: string;
  expires_in_seconds: number;
  summary: string;
  name: string | null;
  description: string | null;
  project_id: string | null;
  project_name: string | null;
};

export type ApiConversation = {
  id: string;
  title: string;
  project_id: string | null;
  created_at: string;
  updated_at: string;
};

export type ApiChatMessage = {
  id: string;
  role: string;
  content: string;
  created_at: string;
  extra: Record<string, unknown> | null;
};

export type ProjectResponse = {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
};

export type ApiFile = {
  id: string;
  name: string;
  category: string;
  mime_type: string;
  version: number;
  size_bytes: number;
  project_id: string | null;
  topic_id: string | null;
  created_at: string;
};

export type ProjectDeleteImpact = {
  resource: string;
  project_id: string;
  name: string;
  files_attached_count: number;
  message: string;
};

export type FileDeleteImpact = {
  resource: string;
  file_id: string;
  name: string;
  size_bytes: number;
  indexed_chunks: number;
  message: string;
};

type PrepareResult = {
  confirmation_token: string;
  expires_in_seconds: number;
  header_name: string;
  summary: string;
};

function parseContentDispositionFilename(cd: string | null): string | null {
  if (!cd) return null;
  const mStar = /filename\*\s*=\s*[^']*''([^;]+)/i.exec(cd);
  if (mStar) {
    try {
      return decodeURIComponent(mStar[1].trim().replace(/^"|"$/g, ""));
    } catch {
      return mStar[1].trim();
    }
  }
  const m = /filename\s*=\s*("?)([^";\n]+)\1/i.exec(cd);
  return m ? m[2].trim() : null;
}

async function blobResult(res: Response): Promise<{ blob: Blob; filename: string }> {
  if (!res.ok) throw new Error(await errorText(res));
  const name = parseContentDispositionFilename(res.headers.get("Content-Disposition")) ?? "download";
  return { blob: await res.blob(), filename: name };
}

export async function downloadMyData(): Promise<{ blob: Blob; filename: string }> {
  const res = await authFetch("/v1/privacy/export", { method: "GET" });
  return blobResult(res);
}

export async function deleteMyAccount(confirmation: string): Promise<void> {
  await api<undefined>("/v1/privacy/account", { method: "DELETE", json: { confirmation } });
}

export async function deleteAllConversations(): Promise<void> {
  await api<undefined>("/v1/privacy/conversations", {
    method: "DELETE",
    json: { confirmation: "USUŃ ROZMOWY" },
  });
}

export async function deleteAllMaterials(): Promise<void> {
  await api<undefined>("/v1/privacy/materials", {
    method: "DELETE",
    json: { confirmation: "USUŃ MATERIAŁY" },
  });
}

export async function getAiDisclosure(): Promise<AiDisclosureStatus> {
  return api<AiDisclosureStatus>("/v1/privacy/ai-disclosure");
}

export async function acknowledgeAiDisclosure(): Promise<AiDisclosureStatus> {
  return api<AiDisclosureStatus>("/v1/privacy/ai-disclosure", { method: "POST" });
}

export async function downloadFileBlob(fileId: string, opts?: { signal?: AbortSignal }): Promise<{
  blob: Blob;
  filename: string;
}> {
  const res = await authFetch(`/v1/files/${encodeURIComponent(fileId)}/download`, {
    method: "GET",
    signal: opts?.signal,
  });
  return blobResult(res);
}

export async function downloadFileThumbnail(fileId: string, opts?: { signal?: AbortSignal }): Promise<Blob> {
  const res = await authFetch(`/v1/files/${encodeURIComponent(fileId)}/thumbnail`, {
    method: "GET",
    signal: opts?.signal,
  });
  return (await blobResult(res)).blob;
}

export async function downloadProjectArchive(projectId: string): Promise<{ blob: Blob; filename: string }> {
  const res = await authFetch(`/v1/projects/${encodeURIComponent(projectId)}/download-archive`, { method: "GET" });
  return blobResult(res);
}

export async function exportFile(
  fileId: string,
  format: "pdf" | "docx" | "txt",
): Promise<{ blob: Blob; filename: string }> {
  const res = await authFetch(
    `/v1/files/${encodeURIComponent(fileId)}/export?${new URLSearchParams({ target_format: format })}`,
    { method: "POST" },
  );
  return blobResult(res);
}

export async function listConversations(before?: ApiConversation): Promise<ApiConversation[]> {
  const query = new URLSearchParams({ limit: String(CONVERSATION_PAGE) });
  if (before) {
    query.set("before_updated_at", before.updated_at);
    query.set("before_id", before.id);
  }
  return api<ApiConversation[]>(`/v1/conversations?${query}`);
}

export async function createConversation(body: { title?: string | null }): Promise<ApiConversation> {
  return api<ApiConversation>("/v1/conversations", { method: "POST", json: body ?? {} });
}

export async function deleteConversation(id: string): Promise<void> {
  await api<undefined>(`/v1/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function patchConversation(
  id: string,
  body: { title?: string; project_id?: string | null },
): Promise<ApiConversation> {
  return api<ApiConversation>(`/v1/conversations/${encodeURIComponent(id)}`, { method: "PATCH", json: body });
}

export async function listConversationMessages(
  conversationId: string,
  options: { signal?: AbortSignal; after?: string; before?: string } = {},
): Promise<ApiChatMessage[]> {
  const query = new URLSearchParams({ limit: String(MESSAGE_PAGE) });
  if (options.after) query.set("after", options.after);
  if (options.before) query.set("before", options.before);
  return api<ApiChatMessage[]>(`/v1/conversations/${encodeURIComponent(conversationId)}/messages?${query}`, {
    signal: options.signal,
  });
}

export async function getConversationActiveJob(
  conversationId: string,
  opts?: { signal?: AbortSignal },
): Promise<ConversationActiveJobResponse | null> {
  return api<ConversationActiveJobResponse | null>(
    `/v1/conversations/${encodeURIComponent(conversationId)}/active-job`,
    { signal: opts?.signal },
  );
}

export async function ensureConversationFolder(conversationId: string): Promise<ApiConversation> {
  return api<ApiConversation>(`/v1/conversations/${encodeURIComponent(conversationId)}/ensure-folder`, {
    method: "POST",
  });
}

export async function getProject(projectId: string): Promise<ProjectResponse> {
  return api<ProjectResponse>(`/v1/projects/${encodeURIComponent(projectId)}`);
}

export async function projectDeleteImpact(projectId: string): Promise<ProjectDeleteImpact> {
  return api<ProjectDeleteImpact>(`/v1/projects/${encodeURIComponent(projectId)}/delete-impact`);
}

export async function prepareProjectDelete(projectId: string): Promise<PrepareResult> {
  return api<PrepareResult>(`/v1/projects/${encodeURIComponent(projectId)}/prepare-delete`, { method: "POST" });
}

export async function prepareProjectCreate(body: { name: string; description: string | null }): Promise<PrepareResult> {
  return api<PrepareResult>("/v1/projects/prepare-create", { method: "POST", json: body });
}

export async function createProjectConfirmed(confirmationToken: string): Promise<ProjectResponse> {
  return api<ProjectResponse>("/v1/projects", {
    method: "POST",
    headers: { "X-Resource-Confirmation": confirmationToken },
  });
}

export async function deleteProjectConfirmed(projectId: string, confirmationToken: string): Promise<void> {
  await api<undefined>(`/v1/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
    headers: { "X-Resource-Confirmation": confirmationToken },
  });
}

export async function fileDeleteImpact(fileId: string): Promise<FileDeleteImpact> {
  return api<FileDeleteImpact>(`/v1/files/${encodeURIComponent(fileId)}/delete-impact`);
}

export async function prepareFileDelete(fileId: string): Promise<PrepareResult> {
  return api<PrepareResult>(`/v1/files/${encodeURIComponent(fileId)}/prepare-delete`, { method: "POST" });
}

export async function prepareFileReindex(fileId: string): Promise<PrepareResult> {
  return api<PrepareResult>(`/v1/files/${encodeURIComponent(fileId)}/prepare-reindex`, { method: "POST" });
}

export async function prepareVocalSeparation(fileId: string): Promise<PrepareResult> {
  return api<PrepareResult>(`/v1/music/kie/files/${encodeURIComponent(fileId)}/prepare-vocal-separation`, { method: "POST" });
}

export async function separateVocalsConfirmed(fileId: string, confirmationToken: string): Promise<{ task_id: string; status: string }> {
  return api<{ task_id: string; status: string }>(`/v1/music/kie/files/${encodeURIComponent(fileId)}/separate-vocals`, {
    method: "POST",
    headers: { "X-Resource-Confirmation": confirmationToken },
  });
}

export async function deleteFileConfirmed(fileId: string, confirmationToken: string): Promise<void> {
  await api<undefined>(`/v1/files/${encodeURIComponent(fileId)}`, {
    method: "DELETE",
    headers: { "X-Resource-Confirmation": confirmationToken },
  });
}

export async function reindexFileConfirmed(fileId: string, confirmationToken: string): Promise<ApiFile> {
  return api<ApiFile>(`/v1/files/${encodeURIComponent(fileId)}/reindex`, {
    method: "POST",
    headers: { "X-Resource-Confirmation": confirmationToken },
  });
}

export async function moveFilesToProject(fileIds: string[], projectId: string | null): Promise<ApiFile[]> {
  return api<ApiFile[]>("/v1/files/move", {
    method: "POST",
    json: { file_ids: fileIds, project_id: projectId },
  });
}

export async function uploadFile(
  file: File,
  opts: { projectId?: string; category?: string; topicId?: string },
): Promise<ApiFile> {
  const fd = new FormData();
  fd.append("file", file);
  if (opts.projectId) fd.append("project_id", opts.projectId);
  if (opts.topicId) fd.append("topic_id", opts.topicId);
  if (opts.category) fd.append("category", opts.category);
  const res = await authFetch("/v1/files", { method: "POST", body: fd });
  if (!res.ok) throw new Error(await errorText(res));
  return (await res.json()) as ApiFile;
}

export function uploadUserFile(file: File, projectId: string): Promise<ApiFile> {
  return uploadFile(file, { projectId });
}

export async function transcribeVoice(blob: Blob, filename: string): Promise<{ text: string }> {
  const fd = new FormData();
  fd.append("file", blob, filename);
  const res = await authFetch("/v1/voice/transcribe", { method: "POST", body: fd });
  if (!res.ok) throw new Error(await errorText(res));
  return (await res.json()) as { text: string };
}
