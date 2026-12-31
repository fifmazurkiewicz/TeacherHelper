export function createThreadReader<T>(
  fetchMessages: (id: string, options: { signal: AbortSignal }) => Promise<T>,
  onSuccess: (rows: T) => void,
  onError: () => void,
  onLoading: (loading: boolean) => void,
) {
  let current: AbortController | null = null;

  function cancel() {
    current?.abort();
    current = null;
  }

  async function open(id: string) {
    cancel();
    // Controller identity distinguishes even two consecutive reads of the same thread.
    const request = new AbortController();
    current = request;
    onLoading(true);
    try {
      const rows = await fetchMessages(id, { signal: request.signal });
      if (current === request) onSuccess(rows);
    } catch {
      if (current === request) onError();
    } finally {
      if (current === request) {
        current = null;
        onLoading(false);
      }
    }
  }

  return { open, cancel };
}
