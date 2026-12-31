/** Stronicowanie i przyrost historii czatu. Scalanie po ``id`` działa też ze starszym API, które zwraca całość. */
export const MESSAGE_PAGE = 50;
export const CONVERSATION_PAGE = 30;

type Row = { id?: string };

export function lastSavedId(messages: Row[]): string | undefined {
  for (let i = messages.length - 1; i >= 0; i--) if (messages[i].id) return messages[i].id;
  return undefined;
}

/** Dokleja przyrost; lokalne dymki bez ``id`` zastępują ich zapisane odpowiedniki. */
export function appendRows<T extends Row>(current: T[], rows: T[]): T[] {
  const incoming = new Set(rows.map((r) => r.id));
  return [...current.filter((m) => m.id && !incoming.has(m.id)), ...rows];
}

export function prependRows<T extends Row>(current: T[], rows: T[]): T[] {
  const known = new Set(current.map((m) => m.id));
  return [...rows.filter((r) => !known.has(r.id)), ...current];
}

/** Wszystko po kursorze; kończy, gdy serwer przestaje dawać nowe wiersze. */
export async function collectAfter<T extends Row>(
  fetchPage: (after: string) => Promise<T[]>,
  after: string,
): Promise<T[]> {
  const seen = new Map<string, T>();
  let cursor = after;
  while (true) {
    const page = await fetchPage(cursor);
    const fresh = page.filter((r) => r.id && !seen.has(r.id));
    for (const r of fresh) seen.set(r.id!, r);
    if (page.length !== MESSAGE_PAGE || !fresh.length) return [...seen.values()];
    cursor = page[page.length - 1].id!;
  }
}

/** Odświeżona pierwsza strona rozmów nie gubi dalszych, już wczytanych. */
export function refreshFirstPage<T extends { id: string; updated_at: string }>(current: T[], page: T[]): T[] {
  if (page.length !== CONVERSATION_PAGE) return page;
  const inPage = new Set(page.map((c) => c.id));
  const oldest = Date.parse(page[page.length - 1].updated_at);
  return [...page, ...current.filter((c) => !inPage.has(c.id) && Date.parse(c.updated_at) <= oldest)];
}
