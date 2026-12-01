'use client';

import { useState } from 'react';
import type { MapResult } from '@/lib/types';
import { Card, Pill, Spinner, primaryBtn } from './ui';
import { errorText, useToast } from './Toast';

/** Step 2 gate: what the RFP asks for, as read and checked, for a person to confirm before anything else runs. */
export function RequirementsApproval({ result, onApprove }: { result: MapResult; onApprove: (notes: string) => Promise<void> }) {
  const [notes, setNotes] = useState('');
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  const m = result.map;
  const review = result.review;
  const changes = result.review_changes;
  const missedWork = (review?.work ?? []).filter((w) => !w.requirement_id);

  async function approve() {
    setBusy(true);
    try {
      await onApprove(notes);
    } catch (e) {
      toast.error(errorText(e, 'Something went wrong'));
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold text-[#1A1A2E] mb-1">Check what the RFP asks for</h2>
        <p className="text-gray-500 text-sm">
          The AI read the whole RFP and listed the requirements, the deadline and how the proposal will be scored. A second
          AI then checked that list against the RFP, and the list was redone once with its corrections. Everything after this
          is built from the list below, so check it before continuing.
        </p>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <Tile label="Deadline" value={m.rules.deadline || 'Not found'} warn={!m.rules.deadline} />
        <Tile label="Requirements" value={`${m.requirements.length}`} sub={`${m.requirements.filter((r) => r.mandatory).length} must-haves`} />
        <Tile label="Scoring criteria" value={`${m.evaluation.length}`} warn={m.evaluation.length === 0} />
        <Tile label="Pass/fail must-haves" value={`${m.entry_requirements.length}`} />
      </div>

      {review && (
        <Card title="Second reader's check" right={result.rewritten ? <Pill color="blue">list redone once</Pill> : <Pill color="green">no changes needed</Pill>}>
          <div className="space-y-3 text-sm">
            <p className="text-gray-800">{review.verdict}</p>
            {result.rewritten && changes && (
              <p className="text-gray-600">
                Requirements {changes.requirements[0]} → {changes.requirements[1]} · {changes.added.length} added ·{' '}
                {changes.removed.length} removed · {changes.relabelled.length} relabelled
                {changes.deadline[0] !== changes.deadline[1] && <> · deadline changed from {changes.deadline[0] || 'none'}</>}
              </p>
            )}
            {review.issues.length > 0 && (
              <details>
                <summary className="text-xs text-[#1B3A6B] cursor-pointer">What it found ({review.issues.length})</summary>
                <ul className="mt-2 space-y-1.5 text-xs text-gray-600">
                  {review.issues.map((i, n) => (
                    <li key={n}><Pill>{i.kind.replace(/_/g, ' ')}</Pill> {i.problem}</li>
                  ))}
                </ul>
              </details>
            )}
            {missedWork.length > 0 && (
              <div className="p-3 bg-amber-50 border border-amber-200 rounded-lg text-amber-800 text-xs">
                Before the redo, these parts of the work had no requirement: {missedWork.map((w) => w.what).join('; ')}.
                Check they appear in the list below.
              </div>
            )}
          </div>
        </Card>
      )}

      <div className="bg-white border border-gray-200 rounded-xl p-5 space-y-4">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Anything wrong or missing? (saved with the approval)</label>
          <textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={2}
            className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-[#1B3A6B] focus:border-transparent resize-none" />
        </div>
        <button onClick={approve} disabled={busy} className={primaryBtn}>
          {busy ? <><Spinner /> Checking the bid…</> : '✓ Requirements look right — continue →'}
        </button>
        <p className="text-xs text-gray-400">Next: each pass/fail must-have is checked against the company library for the bid decision.</p>
      </div>
    </div>
  );
}

function Tile({ label, value, sub, warn = false }: { label: string; value: string; sub?: string; warn?: boolean }) {
  return (
    <div className={`rounded-xl p-4 border ${warn ? 'bg-amber-50 border-amber-200' : 'bg-white border-gray-200'}`}>
      <p className="text-xs font-bold text-gray-400 uppercase tracking-wide">{label}</p>
      <p className={`mt-1 font-semibold ${warn ? 'text-amber-800' : 'text-[#1A1A2E]'}`}>{value}</p>
      {sub && <p className="text-xs text-gray-400">{sub}</p>}
    </div>
  );
}
