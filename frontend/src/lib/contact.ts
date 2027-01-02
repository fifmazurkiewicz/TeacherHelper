/** Publiczny adres kontaktowy (ustawiany w Vercel: VITE_CONTACT_EMAIL). Brak = bez linku mailto. */
export const CONTACT_EMAIL: string | undefined = (import.meta.env.VITE_CONTACT_EMAIL as string | undefined)?.trim() || undefined;
