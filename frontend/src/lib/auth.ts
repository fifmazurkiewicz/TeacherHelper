import { endChatSession } from "./chatSession";
import { createAuthClient } from "@neon/auth";

const authUrl = import.meta.env.VITE_NEON_AUTH_URL?.trim();

export const isAuthConfigured = Boolean(authUrl);

// Neon Auth (Managed Better Auth): logowanie wyłącznie przez Google.
export const authClient = authUrl ? createAuthClient(authUrl) : null;

// Do not send an old composer draft with credentials from another tab's new login.
let signedInUserId: string | undefined;

export function hasVerifiedSession(): boolean {
  return Boolean(signedInUserId);
}

/** JWT sesji (EdDSA, ~15 min) do nagłówka Authorization; SDK odświeża i cache'uje go sam. */
export async function getAccessToken(): Promise<string | null> {
  if (!authClient) return null;
  const { data, error } = await authClient.getSession();
  if (signedInUserId && data?.user.id !== signedInUserId) {
    if (data?.user || !error) {
      endChatSession();
      window.location.reload();
    }
    throw new Error("Sesja konta uległa zmianie");
  }
  return data?.session?.token ?? null;
}

export async function hasSession(): Promise<boolean> {
  if (!authClient) return false;
  const { data, error } = await authClient.getSession();
  if (error) throw new Error("Nie udało się sprawdzić sesji");
  signedInUserId = data?.session ? data.user.id : undefined;
  if (!signedInUserId) endChatSession();
  return hasVerifiedSession();
}

export async function signInWithGoogle(): Promise<void> {
  if (!authClient) throw new Error("Logowanie jest niedostępne: brak VITE_NEON_AUTH_URL");
  const { error } = await authClient.signIn.social({
    provider: "google",
    callbackURL: `${window.location.origin}/assistant`,
    errorCallbackURL: `${window.location.origin}/login`,
  });
  if (error) throw new Error(error.message || "Błąd logowania Google");
}

export async function signOut(): Promise<void> {
  signedInUserId = undefined;
  endChatSession();
  if (!authClient) return;
  await authClient.signOut();
}
