import { ErrorBoundary } from "@sentry/react";
import { Suspense, type ReactNode } from "react";

const failed = (
  <div role="alert" className="space-y-3 p-6 text-center text-sm">
    <p>Nie udało się wczytać strony. Sprawdź połączenie i odśwież.</p>
    <button
      type="button"
      onClick={() => window.location.reload()}
      className="min-h-11 rounded-xl bg-accent px-4 text-sm font-semibold text-white hover:bg-accent-dim"
    >
      Odśwież stronę
    </button>
  </div>
);

const loading = (
  <p role="status" className="p-6 text-center text-sm text-ink-600 dark:text-paper-400">
    Wczytywanie strony…
  </p>
);

/** Granica dla tras ładowanych leniwie; po błędzie chunka (np. po wdrożeniu) potrzebne jest przeładowanie. */
export function RouteBoundary({ children }: { children: ReactNode }) {
  return (
    <ErrorBoundary fallback={failed}>
      <Suspense fallback={loading}>{children}</Suspense>
    </ErrorBoundary>
  );
}
