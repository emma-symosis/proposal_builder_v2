'use client';

import { useState } from 'react';
import { OWNER_LABELS } from '@/lib/api';
import type { QualifyMemo } from '@/lib/types';
import { AccordionCard, Card, Spinner, primaryBtn } from './ui';
import { errorText, useToast } from './Toast';

const TILE = {
  go: { bg: 'bg-green-700', label: 'GO' },
  hold: { bg: 'bg-amber-600', label: 'HOLD' },
  no_go: { bg: 'bg-red-700', label: 'NO-GO' },
};
const ICON = { met: '✅', no_proof: '⚠️', not_met: '❌' };

/** Step 3 gate: the memo, then the person's decision. */
export function BidDecision({ memo, onDecide }: { memo: QualifyMemo; onDecide: (decision: 'go' | 'hold' | 'no_go', notes: string) => Promise<void> }) {
  const [notes, setNotes] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmNoGo, setConfirmNoGo] = useState(false);
  const toast = useToast();
  const tile = TILE[memo.recommendation];

  async function decide(d: 'go' | 'hold' | 'no_go') {
    setBusy(d);
    try {
      await onDecide(d, notes);
    } catch (e) {
      toast.error(errorText(e, 'Something went wrong'));
      setBusy(null);
    }
  }

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold text-[#1A1A2E] mb-1">Should we bid?</h2>
        <p className="text-gray-500 text-sm">
          Each pass/fail must-have was checked against the company library. The recommendation follows a fixed rule: any
          &ldquo;not met&rdquo; is No-Go, and any &ldquo;no proof&rdquo; is Hold. Nothing has been written yet.
        </p>
      </div>

      <div className="grid md:grid-cols-3 gap-4">
        <div className={`rounded-xl p-6 text-white ${tile.bg}`}>
          <p className="text-xs font-bold uppercase tracking-widest opacity-80 mb-1">Recommendation</p>
          <p className="text-5xl font-bold">{tile.label}</p>
        </div>
        <div className="md:col-span-2 bg-white border border-gray-200 rounded-xl p-5">
          <p className="text-xs font-bold text-gray-400 uppercase tracking-wide mb-2">Why</p>
          <ul className="space-y-1.5 text-sm text-gray-700">
            {memo.reasons.map((r) => <li key={r} className="flex gap-2"><span className="text-[#1B3A6B] font-bold">→</span>{r}</li>)}
          </ul>
        </div>
      </div>

      <div className="bg-white border border-gray-200 rounded-xl overflow-hidden">
        <div className="px-5 py-3 bg-gray-50 border-b border-gray-100">
          <p className="text-xs font-bold text-gray-500 uppercase tracking-wide">Must-haves checked</p>
        </div>
        <div className="divide-y divide-gray-100">
          {memo.checks.map((c) => (
            <div key={c.entry_id} className={`flex gap-3 px-5 py-3 ${c.status === 'not_met' ? 'bg-red-50' : c.status === 'no_proof' ? 'bg-amber-50' : ''}`}>
              <span className="shrink-0 mt-0.5 text-base">{ICON[c.status]}</span>
              <div className="min-w-0">
                <p className={`text-sm font-semibold ${c.status === 'not_met' ? 'text-red-700' : c.status === 'no_proof' ? 'text-amber-700' : 'text-gray-700'}`}>
                  {c.requirement}
                </p>
                <p className="text-xs text-gray-600 mt-0.5">{c.explanation}</p>
                <p className="text-xs text-gray-400 italic mt-0.5">RFP: &ldquo;{c.quote}&rdquo;</p>
                {c.evidence.length > 0 && (
                  <details className="mt-1">
                    <summary className="text-xs text-[#1B3A6B] cursor-pointer">Evidence ({c.evidence.length})</summary>
                    <ul className="mt-1 space-y-1 text-xs text-gray-600">{c.evidence.map((e) => <li key={e}>• {e}</li>)}</ul>
                  </details>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>

      {memo.risks.length > 0 && (
        <Card title="Other risks">
          <ul className="space-y-1.5 text-sm text-gray-700">{memo.risks.map((r) => <li key={r}>⚠ {r}</li>)}</ul>
        </Card>
      )}

      <AccordionCard title="Details required from the team" count={memo.human_inputs.length}>
        <p className="text-xs text-gray-500 mb-3">Information the AI can&rsquo;t supply, each with who provides it and by when.</p>
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-gray-400 uppercase"><th className="pb-2">Item</th><th className="pb-2">Owner</th><th className="pb-2">Due</th></tr></thead>
          <tbody className="divide-y divide-gray-100">
            {memo.human_inputs.map((h, i) => (
              <tr key={i}><td className="py-2 pr-3 text-gray-800">{h.item}<span className="block text-xs text-gray-400">{h.why}</span></td>
                <td className="py-2 pr-3 text-gray-600">{OWNER_LABELS[h.owner_role] ?? h.owner_role}</td>
                <td className="py-2 text-gray-600 whitespace-nowrap">{h.due || '—'}</td></tr>
            ))}
          </tbody>
        </table>
      </AccordionCard>

      <div className="bg-white border border-gray-200 rounded-xl p-5 space-y-4">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Notes on the decision (saved with it)</label>
          <textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={2}
            className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-[#1B3A6B] focus:border-transparent resize-none" />
        </div>
        <div className="flex flex-wrap gap-3">
          <button onClick={() => decide('go')} disabled={!!busy} className={primaryBtn}>
            {busy === 'go' ? <><Spinner /> Planning…</> : '✓ Go — plan the proposal →'}
          </button>
          <button onClick={() => decide('hold')} disabled={!!busy}
            className="px-5 py-2.5 rounded-lg border-2 border-amber-500 text-amber-700 text-sm font-semibold hover:bg-amber-50 disabled:opacity-40">
            ⏸ Hold
          </button>
          {confirmNoGo ? (
            <button onClick={() => decide('no_go')} disabled={!!busy}
              className="px-5 py-2.5 rounded-lg bg-red-700 text-white text-sm font-semibold hover:bg-red-800 disabled:opacity-40">
              Confirm No-Go — stop this run
            </button>
          ) : (
            <button onClick={() => setConfirmNoGo(true)} disabled={!!busy}
              className="px-5 py-2.5 rounded-lg border-2 border-red-300 text-red-700 text-sm font-semibold hover:bg-red-50 disabled:opacity-40">
              ✕ No-Go
            </button>
          )}
        </div>
        <p className="text-xs text-gray-400">Hold and No-Go stop the run here. Nothing is spent on writing.</p>
      </div>
    </div>
  );
}
