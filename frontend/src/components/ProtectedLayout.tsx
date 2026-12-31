import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, Outlet, useLocation } from "react-router-dom";
import { ACCOUNT_PENDING_EVENT, api, type AuthMe } from "@/lib/api";
import { AssistantActivityProvider } from "@/context/AssistantActivityContext";
import { bindChatSession, type ChatSession } from "@/lib/chatSession";
import { hasSession, hasVerifiedSession } from "@/lib/auth";
import { useChatShell } from "@/hooks/useChatShell";
import PendingApprovalPage from "@/pages/PendingApprovalPage";
import { AssistantBackgroundChatBanner } from "./AssistantBackgroundChatBanner";
import { Nav } from "./Nav";
import { RouteBoundary } from "./RouteBoundary";

type AuthState = "loading" | "authenticated" | "unauthenticated";

export function ProtectedLayout() {
  const { pathname } = useLocation();
  const chatLayout = pathname === "/assistant";
  const adminLayout = pathname.startsWith("/admin");
  useChatShell(chatLayout);
  const [authState, setAuthState] = useState<AuthState>("loading");
  const [approval, setApproval] = useState<"unknown" | "pending" | "approved">("unknown");
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);

  const [session, setSession] = useState<ChatSession | null>(null);
  const latest = useRef<AbortController | null>(null);

  const refreshMe = useCallback(async (manual = false) => {
    if (!hasVerifiedSession()) return;
    if (!manual && latest.current && !latest.current.signal.aborted) return;
    latest.current?.abort();
    const request = new AbortController();
    latest.current = request;
    if (manual) setChecking(true);
    try {
      const me = await api<AuthMe>("/v1/auth/me", { signal: request.signal });
      if (request.signal.aborted || !hasVerifiedSession()) return;
      setSession(bindChatSession(me.id));
      setApproval(me.is_approved ? "approved" : "pending");
      setApprovalError(null);
    } catch {
      if (request.signal.aborted || !hasVerifiedSession()) return;
      setApproval((prev) => (prev === "approved" ? "approved" : "pending"));
      setApprovalError("Nie udało się sprawdzić statusu konta. Spróbuj ponownie.");
    } finally {
      if (latest.current === request) latest.current = null;
      if (!request.signal.aborted) setChecking(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    hasSession()
      .then((signedIn) => {
        if (!cancelled) setAuthState(signedIn ? "authenticated" : "unauthenticated");
      })
      .catch(() => {
        if (!cancelled) setAuthState("unauthenticated");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (authState !== "authenticated") {
      setApproval("unknown");
      setApprovalError(null);
      return;
    }
    void refreshMe(false);
    const poll = window.setInterval(() => {
      void refreshMe(false);
    }, 15_000);
    const onPending = () => setApproval("pending");
    window.addEventListener(ACCOUNT_PENDING_EVENT, onPending);
    return () => {
      latest.current?.abort();
      window.clearInterval(poll);
      window.removeEventListener(ACCOUNT_PENDING_EVENT, onPending);
    };
  }, [authState, refreshMe]);

  if (authState === "loading" || (authState === "authenticated" && approval === "unknown")) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-paper-50 text-sm text-ink-600 dark:bg-ink-950 dark:text-paper-400">
        Ładowanie sesji…
      </div>
    );
  }

  if (authState === "unauthenticated") {
    return <Navigate to="/login" replace />;
  }

  if (approval === "pending" || !session) {
    return <PendingApprovalPage checking={checking} error={approvalError} onCheckStatus={() => void refreshMe(true)} />;
  }

  return (
    <AssistantActivityProvider key={session.ownerId}>
      {chatLayout ? (
        <div className="chat-app-shell flex min-h-0 flex-col overflow-hidden bg-paper-50 dark:bg-ink-950">
          <Nav />
          <div className="flex min-h-0 flex-1 flex-col">
            <RouteBoundary key={pathname}>
              <Outlet context={session} />
            </RouteBoundary>
          </div>
        </div>
      ) : (
        <>
          <AssistantBackgroundChatBanner />
          <Nav />
          <main
            className={`mx-auto w-full px-3 py-6 sm:px-4 sm:py-8 ${
              adminLayout ? "max-w-7xl" : "max-w-5xl"
            }`}
          >
            <RouteBoundary key={pathname}>
              <Outlet context={session} />
            </RouteBoundary>
          </main>
        </>
      )}
    </AssistantActivityProvider>
  );
}
