// Small building blocks, styled exactly like v1's (navy #1B3A6B, white rounded cards,
// small bold uppercase labels, coloured status pills).

import { daysUntil } from '@/lib/api';

export function Spinner({ className = 'w-4 h-4' }: { className?: string }) {
  return (
    <svg className={`${className} animate-spin`} fill="none" viewBox="0 0 24 24">
      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8z" />
    </svg>
  );
}

export function Card({ title, right, children, className = '' }: { title?: string; right?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <div className={`bg-white border border-gray-200 rounded-xl overflow-hidden ${className}`}>
      {title && (
        <div className="px-5 py-3 bg-gray-50 border-b border-gray-100 flex items-center justify-between gap-3">
          <p className="text-xs font-bold text-gray-500 uppercase tracking-wide">{title}</p>
          {right}
        </div>
      )}
      <div className="p-5">{children}</div>
    </div>
  );
}

/** A card that opens and closes, with a count next to its title. */
export function AccordionCard({ title, count, defaultOpen = false, children }: {
  title: string;
  count?: number;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  return (
    <details open={defaultOpen} className="group bg-white border border-gray-200 rounded-xl overflow-hidden">
      <summary className="px-5 py-3 bg-gray-50 border-b border-gray-100 cursor-pointer flex items-center justify-between gap-3 list-none hover:bg-gray-100">
        <span className="flex items-center gap-2">
          <span className="text-gray-400 text-xs transition group-open:rotate-90">▶</span>
          <span className="text-xs font-bold text-gray-500 uppercase tracking-wide">{title}</span>
        </span>
        {count !== undefined && <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-gray-200 text-gray-600">{count}</span>}
      </summary>
      <div className="p-5">{children}</div>
    </details>
  );
}

export function Label({ children }: { children: React.ReactNode }) {
  return <p className="text-xs font-bold text-gray-400 uppercase tracking-wide mb-2">{children}</p>;
}

const PILL = {
  green: 'bg-green-100 text-green-700',
  amber: 'bg-amber-100 text-amber-700',
  red: 'bg-red-100 text-red-700',
  blue: 'bg-blue-100 text-[#1B3A6B]',
  gray: 'bg-gray-100 text-gray-600',
  purple: 'bg-purple-100 text-purple-700',
};
export type PillColor = keyof typeof PILL;

export function Pill({ color = 'gray', children }: { color?: PillColor; children: React.ReactNode }) {
  return <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ${PILL[color]}`}>{children}</span>;
}

export function TestDataBanner() {
  return (
    <div className="mb-6 p-3 bg-amber-50 border border-amber-300 rounded-lg text-amber-800 text-sm">
      <span className="font-bold">TEST OUTPUT.</span> The company library is the fictional test library, so people, projects and
      figures in this proposal are not real. Don&rsquo;t send it to a client.
    </div>
  );
}

/** Same idea as v1's deadline badge: red when close, amber within two weeks. */
export function DeadlineBadge({ deadline, dark = false }: { deadline: string; dark?: boolean }) {
  if (!deadline) return null;
  const days = daysUntil(deadline);
  const tone =
    days === null ? (dark ? 'bg-white/15 text-blue-100' : 'bg-gray-100 text-gray-600')
    : days < 0 ? 'bg-gray-500 text-white'
    : days <= 5 ? 'bg-red-600 text-white'
    : days <= 14 ? 'bg-amber-500 text-white'
    : dark ? 'bg-white/15 text-blue-100' : 'bg-blue-100 text-[#1B3A6B]';
  const when = days === null ? deadline : days < 0 ? 'Deadline passed' : days === 0 ? 'Due today' : `Due in ${days} day${days === 1 ? '' : 's'}`;
  return (
    <span className={`px-2 py-0.5 rounded-full text-xs font-bold ${tone}`} title={deadline}>
      ⏰ {when}
    </span>
  );
}

/** Renders text with [NEEDS: …] markers highlighted, as in the Word file. */
export function WithNeeds({ text }: { text: string }) {
  const parts = text.split(/(\[NEEDS:[^\]]*\])/g);
  return (
    <>
      {parts.map((p, i) =>
        p.startsWith('[NEEDS:') ? (
          <span key={i} className="needs">{p}</span>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </>
  );
}

export const primaryBtn =
  'px-6 py-2.5 rounded-lg bg-[#1B3A6B] text-white text-sm font-bold hover:bg-blue-900 disabled:opacity-40 disabled:cursor-not-allowed flex items-center gap-2';
export const secondaryBtn = 'px-5 py-2 rounded-lg border border-gray-300 text-gray-600 text-sm hover:bg-gray-50 disabled:opacity-40';
export const smallBtn = 'px-3 py-1.5 rounded-lg border border-gray-300 text-gray-700 text-xs font-medium hover:bg-gray-50 flex items-center gap-1.5';
