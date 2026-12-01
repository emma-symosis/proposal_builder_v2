'use client';

import { useState } from 'react';
import type { Plan, PlanReview, Requirement } from '@/lib/types';
import { Pill, type PillColor } from './ui';

const ORIGIN: Record<string, { label: string; color: PillColor; help: string }> = {
  rfp: { label: 'RFP', color: 'blue', help: 'Required by the RFP, with its heading' },
  house: { label: 'house', color: 'purple', help: 'From our usual proposal structure' },
  added: { label: 'added', color: 'gray', help: 'Added to split up or group RFP items' },
  expanded: { label: 'per person/project', color: 'green', help: 'One per chosen person or project' },
};
const HOW: Record<string, string> = { write: 'AI writes', toc: 'Word builds', matrix: 'code builds', pointer: 'points to another section' };

/** The proposal's outline: where each section came from, what it answers, and what the reviewer changed. */
export function OutlineView({ plan, review, requirements, collapsible = false }: {
  plan: Plan;
  review: PlanReview | null;
  requirements: Requirement[];
  collapsible?: boolean;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const reqs = new Map(requirements.map((r) => [r.id, r]));
  const byKey = new Map(plan.sections.map((s) => [s.key, s]));
  const counts = plan.sections.reduce<Record<string, number>>((a, s) => ({ ...a, [s.origin]: (a[s.origin] ?? 0) + 1 }), {});

  const body = (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-3 text-xs text-gray-500">
        {Object.entries(ORIGIN).filter(([k]) => counts[k]).map(([k, o]) => (
          <span key={k} className="flex items-center gap-1.5" title={o.help}><Pill color={o.color}>{o.label}</Pill>{counts[k]} · {o.help.toLowerCase()}</span>
        ))}
      </div>

      {review && review.changes.length > 0 && (
        <div className="p-3 bg-blue-50 border border-blue-100 rounded-lg text-sm">
          <p className="text-xs font-bold text-[#1B3A6B] uppercase tracking-wide mb-1.5">Changed by the reviewer</p>
          <ul className="space-y-1 text-gray-700">{review.changes.map((c) => <li key={c}>→ {c}</li>)}</ul>
          {review.refused.length > 0 && (
            <details className="mt-2">
              <summary className="text-xs text-gray-500 cursor-pointer">Not applied, by code&rsquo;s rules ({review.refused.length})</summary>
              <ul className="mt-1 space-y-0.5 text-xs text-gray-500">{review.refused.map((r) => <li key={r}>• {r}</li>)}</ul>
            </details>
          )}
        </div>
      )}

      <div className="max-h-[32rem] overflow-y-auto border border-gray-100 rounded-lg px-3">
      <table className="w-full text-sm">
        <thead className="sticky top-0 bg-white shadow-[0_1px_0_#f3f4f6]">
          <tr className="text-left text-xs text-gray-400 uppercase">
            <th className="pt-2 pb-2 w-20">#</th><th className="pb-2">Section</th><th className="pb-2">From</th>
            <th className="pb-2">How</th><th className="pb-2 text-right">Words</th><th className="pb-2 text-right">Answers</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">
          {plan.sections.map((s) => {
            const o = ORIGIN[s.origin] ?? ORIGIN.added;
            const target = s.points_to ? byKey.get(s.points_to) : undefined;
            const expanded = open === s.key;
            const answers = s.requirement_ids.filter((id) => reqs.has(id));
            return (
              <tr key={s.key} className="align-top">
                <td className="py-2 text-gray-400 tabular-nums">{s.number}</td>
                <td className="py-2 text-gray-800" style={{ paddingLeft: `${(s.level - 1) * 1.25}rem` }}>
                  <span className={s.level === 1 ? 'font-medium' : ''}>{s.heading}</span>
                  {s.rfp_ref && <span className="text-xs text-gray-400"> · RFP {s.rfp_ref}</span>}
                  {s.write_last && <span className="text-xs text-gray-400"> (written last)</span>}
                  {s.purpose && <p className="text-xs text-gray-500 mt-0.5">{s.purpose}</p>}
                  {expanded && answers.length > 0 && (
                    <ul className="mt-1.5 space-y-1 text-xs text-gray-600">
                      {answers.map((id) => (
                        <li key={id}><span className="font-mono text-gray-400">{id}</span> {reqs.get(id)!.summary}</li>
                      ))}
                    </ul>
                  )}
                </td>
                <td className="py-2"><Pill color={o.color}>{o.label}</Pill></td>
                <td className="py-2 text-gray-500 text-xs">
                  {s.mode === 'pointer' && target ? `points to ${target.number} ${target.heading}` : HOW[s.mode] ?? s.mode}
                </td>
                <td className="py-2 text-right tabular-nums">{s.mode === 'write' ? s.budget_words.toLocaleString() : '—'}</td>
                <td className="py-2 text-right">
                  {answers.length > 0 ? (
                    <button onClick={() => setOpen(expanded ? null : s.key)} className="text-xs text-[#1B3A6B] hover:underline tabular-nums">
                      {answers.length} {expanded ? '▴' : '▾'}
                    </button>
                  ) : <span className="text-gray-300">—</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      </div>
    </div>
  );

  if (!collapsible) return body;
  return (
    <details className="bg-white border border-gray-200 rounded-xl overflow-hidden">
      <summary className="px-5 py-3 bg-gray-50 border-b border-gray-100 cursor-pointer flex items-center justify-between">
        <span className="text-xs font-bold text-gray-500 uppercase tracking-wide">The proposal&rsquo;s outline</span>
        <span className="text-xs text-gray-400">{plan.sections.length} sections</span>
      </summary>
      <div className="p-5">{body}</div>
    </details>
  );
}
