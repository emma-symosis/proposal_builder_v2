'use client';

// Toasts: every failure message in the app is shown here, in the bottom-right corner.
// - Failures (red) stay until closed, so nobody misses one; warnings (amber) fade after 12 s.
// - Each toast has an id; the same id is shown once per browser tab (a run's problems are
//   re-read every few seconds while it runs, and must not pop up again each time).

import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react';

export type ToastKind = 'error' | 'warning';

interface ToastItem {
  id: string;
  kind: ToastKind;
  title: string;
  text: string;
}

interface ShowOptions {
  id?: string;
  title?: string;
  // Show again even if this id was already shown (e.g. a "show the message again" button).
  force?: boolean;
}

interface ToastApi {
  error: (text: string, options?: ShowOptions) => void;
  warning: (text: string, options?: ShowOptions) => void;
  // Lets an id be shown again later (e.g. once a failing request works again).
  forget: (id: string) => void;
}

const SEEN_KEY = 'toasts-seen';
const WARNING_MS = 12_000;
const MAX_VISIBLE = 5;

function loadSeen(): Set<string> {
  try {
    return new Set(JSON.parse(sessionStorage.getItem(SEEN_KEY) || '[]') as string[]);
  } catch {
    return new Set();
  }
}

function saveSeen(seen: Set<string>) {
  try {
    sessionStorage.setItem(SEEN_KEY, JSON.stringify(Array.from(seen).slice(-300)));
  } catch {
    /* private window or storage blocked: toasts still work, they may just repeat after a reload */
  }
}

const ToastContext = createContext<ToastApi | null>(null);

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const seen = useRef<Set<string> | null>(null);
  const counter = useRef(0);

  const close = useCallback((id: string) => setItems((xs) => xs.filter((x) => x.id !== id)), []);

  const show = useCallback(
    (kind: ToastKind, text: string, options: ShowOptions = {}) => {
      if (seen.current === null) seen.current = loadSeen();
      const id = options.id ?? `toast-${Date.now()}-${++counter.current}`;
      if (options.id && seen.current.has(id) && !options.force) return;
      seen.current.add(id);
      saveSeen(seen.current);
      const title = options.title ?? (kind === 'error' ? 'Something went wrong' : 'Heads up');
      setItems((xs) => [...xs.filter((x) => x.id !== id), { id, kind, title, text }].slice(-MAX_VISIBLE));
      if (kind === 'warning') setTimeout(() => close(id), WARNING_MS);
    },
    [close],
  );

  const api = useMemo<ToastApi>(
    () => ({
      error: (text, options) => show('error', text, options),
      warning: (text, options) => show('warning', text, options),
      forget: (id) => {
        if (seen.current === null) seen.current = loadSeen();
        if (seen.current.delete(id)) saveSeen(seen.current);
      },
    }),
    [show],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="fixed z-50 bottom-4 right-4 left-4 sm:left-auto sm:w-[26rem] flex flex-col gap-2 pointer-events-none">
        {items.map((t) => (
          <div
            key={t.id}
            role={t.kind === 'error' ? 'alert' : 'status'}
            aria-live={t.kind === 'error' ? 'assertive' : 'polite'}
            className={`pointer-events-auto rounded-xl border shadow-lg p-4 pr-10 relative text-sm ${
              t.kind === 'error' ? 'bg-red-50 border-red-200 text-red-800' : 'bg-amber-50 border-amber-300 text-amber-900'
            }`}
          >
            <p className="font-semibold">
              {t.kind === 'error' ? '⛔ ' : '⚠ '}
              {t.title}
            </p>
            <p className="mt-1 break-words">{t.text}</p>
            <button
              onClick={() => close(t.id)}
              aria-label="Close"
              className="absolute top-2.5 right-3 text-lg leading-none opacity-60 hover:opacity-100"
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error('useToast must be used inside <ToastProvider>');
  return ctx;
}

export const errorText = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback);
