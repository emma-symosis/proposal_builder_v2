'use client';

import { OWNER_LABELS, fileUrl } from '@/lib/api';
import type { Block, RunStatus, VerifyResult } from '@/lib/types';
import { Pill, WithNeeds, smallBtn } from './ui';

const GRADE = {
  met: { label: 'answered', color: 'green' },
  partly_met: { label: 'partly answered', color: 'amber' },
  not_met: { label: 'not answered', color: 'red' },
  cannot_tell: { label: 'see attachment / can’t verify', color: 'purple' },
  not_graded: { label: 'not checked', color: 'gray' },
} as const;

/** v1's "Proposal ready" screen: downloads on top, QA status, then the preview beside the team's to-do list. */
export function ProposalReady({ run, result }: { run: RunStatus; result: VerifyResult }) {
  const counts = result.grades.reduce<Record<string, number>>((acc, g) => ({ ...acc, [g.grade]: (acc[g.grade] ?? 0) + 1 }), {});
  const failing = result.checks.filter((c) => c.status === 'fail' || c.status === 'warn');
  const byOwner = result.open_items.reduce<Record<string, typeof result.open_items>>((acc, i) => {
    (acc[i.owner_role] ??= []).push(i);
    return acc;
  }, {});
  const needsInText = result.proposal.sections.reduce(
    (n, s) => n + JSON.stringify(s.blocks).split('[NEEDS:').length - 1, 0);

  return (
    <div>
      <div className="flex items-center justify-between mb-5 flex-wrap gap-3">
        <div>
          <h2 className="text-xl font-bold text-[#1A1A2E]">Proposal ready</h2>
          <p className="text-gray-500 text-sm mt-0.5">
            {result.proposal.sections.length} sections · {run.client_name}
            {result.proposal.total_hours > 0 && <> · {result.proposal.total_hours.toLocaleString()} team hours</>}
            {' '}· AI cost ${run.cost_usd.toFixed(2)}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <a href={fileUrl(run.run_id, 'TODO.md')} className={`${smallBtn} border-amber-400 text-amber-800 bg-amber-50 hover:bg-amber-100`}>📋 To-do list</a>
          <a href={fileUrl(run.run_id, 'SCORECARD.md')} className={`${smallBtn} border-emerald-400 text-emerald-800 bg-emerald-50 hover:bg-emerald-100`}>✅ Scorecard</a>
          <a href={fileUrl(run.run_id, 'proposal.md')} className={smallBtn}>📄 Markdown</a>
          <a href={fileUrl(run.run_id, 'REPORT.md')} className={smallBtn}>🔎 Technical report</a>
          <a href={fileUrl(run.run_id, 'proposal.pdf')} className={smallBtn}>⬇ PDF</a>
          <a href={fileUrl(run.run_id, 'proposal.docx')}
            className="px-5 py-1.5 rounded-lg bg-[#1B3A6B] text-white text-xs font-bold hover:bg-blue-900 flex items-center gap-1.5">
            ⬇ Download .docx
          </a>
        </div>
      </div>

      <div className="mb-5 bg-white border border-gray-200 rounded-xl p-4">
        <p className="text-xs font-bold text-gray-500 uppercase tracking-wide mb-2">QA status before you send this</p>
        <div className="flex flex-wrap gap-2 text-xs">
          {Object.entries(GRADE).map(([k, g]) => counts[k] ? <Pill key={k} color={g.color}>{counts[k]} {g.label}</Pill> : null)}
          <Pill color={needsInText ? 'amber' : 'green'}>{needsInText} gap(s) marked [NEEDS] in the text</Pill>
          <Pill color={result.open_items.length ? 'amber' : 'green'}>{result.open_items.length} to-do item(s)</Pill>
          {result.rewritten_sections.length > 0 && <Pill color="blue">rewritten after review: {result.rewritten_sections.join(', ')}</Pill>}
        </div>
        <p className="text-xs text-gray-400 mt-2 italic">
          The requirement grades come from a separate AI reviewer that had to quote its proof. That reflects what was checked; it
          isn&rsquo;t a guarantee of compliance.
        </p>
      </div>

      <div className="grid lg:grid-cols-[minmax(0,1fr)_380px] gap-6 items-start">
        {/* Preview */}
        <div className="bg-white border border-gray-200 rounded-xl p-8 shadow-sm">
          {result.proposal.sections.map((s) => (
            <section key={s.key} className="mb-8">
              <h3 className={`font-bold text-[#1B3A6B] mb-3 ${s.level > 1 ? 'text-base' : 'text-lg border-b border-gray-100 pb-1'}`}>
                {s.number} {s.heading}
              </h3>
              {s.blocks.length === 0 && (
                <p className="text-sm text-gray-400 italic">
                  {/table of contents/i.test(s.heading) ? 'Filled in by Word when the file is opened.' : 'Built in the Word file (requirements checklist).'}
                </p>
              )}
              {s.blocks.map((b, i) => <BlockView key={i} block={b} />)}
            </section>
          ))}
        </div>

        {/* To-do and checks */}
        <div className="space-y-4 lg:sticky lg:top-20">
          <div className="bg-white border border-gray-200 rounded-xl overflow-hidden">
            <div className="px-4 py-3 bg-gray-50 border-b border-gray-100">
              <p className="text-xs font-bold text-gray-500 uppercase tracking-wide">To-do for the team ({result.open_items.length})</p>
            </div>
            <div className="max-h-[480px] overflow-y-auto divide-y divide-gray-100">
              {Object.entries(byOwner).map(([role, items]) => (
                <div key={role} className="px-4 py-3">
                  <p className="text-xs font-bold text-[#1B3A6B] mb-1.5">{OWNER_LABELS[role] ?? role} ({items.length})</p>
                  <ul className="space-y-1.5">
                    {items.map((i, n) => (
                      <li key={n} className="text-xs text-gray-700">
                        {i.needs}
                        <span className="block text-gray-400">{[i.where, i.due && `due ${i.due}`].filter(Boolean).join(' · ')}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
              {result.open_items.length === 0 && <p className="px-4 py-3 text-sm text-gray-400">Nothing open.</p>}
            </div>
          </div>

          {failing.length > 0 && (
            <div className="bg-white border border-gray-200 rounded-xl overflow-hidden">
              <div className="px-4 py-3 bg-gray-50 border-b border-gray-100">
                <p className="text-xs font-bold text-gray-500 uppercase tracking-wide">Checks to look at</p>
              </div>
              <div className="divide-y divide-gray-100">
                {failing.map((c) => (
                  <div key={c.id} className={`px-4 py-2.5 text-xs ${c.status === 'fail' ? 'bg-red-50' : 'bg-amber-50'}`}>
                    <p className={`font-semibold ${c.status === 'fail' ? 'text-red-700' : 'text-amber-700'}`}>
                      {c.status === 'fail' ? '❌' : '⚠️'} {c.label}: {String(c.value)}
                    </p>
                    {c.target && <p className="text-gray-500">Target: {c.target}</p>}
                    {c.details[0] && <p className="text-gray-500 mt-0.5">{c.details[0]}</p>}
                  </div>
                ))}
              </div>
            </div>
          )}

          <details className="bg-white border border-gray-200 rounded-xl overflow-hidden">
            <summary className="px-4 py-3 bg-gray-50 cursor-pointer text-xs font-bold text-gray-500 uppercase tracking-wide">
              Requirements checklist ({result.matrix.length})
            </summary>
            <div className="divide-y divide-gray-100 max-h-96 overflow-y-auto">
              {result.matrix.map((m) => (
                <div key={m.requirement_id} className="px-4 py-2 text-xs">
                  <p className="text-gray-800">{m.rfp_ref && <span className="text-gray-400 mr-1">{m.rfp_ref}</span>}{m.requirement}</p>
                  <p className="text-gray-500">{m.location} · <span className="font-semibold">{m.status}</span></p>
                </div>
              ))}
            </div>
          </details>
        </div>
      </div>
    </div>
  );
}

function BlockView({ block: b }: { block: Block }) {
  if (b.kind === 'subheading') return <h4 className="font-semibold text-gray-900 mt-4 mb-2"><WithNeeds text={b.text} /></h4>;
  if (b.kind === 'bullets')
    return (
      <ul className="list-disc pl-5 space-y-1 mb-3 text-sm text-gray-700 leading-relaxed">
        {b.items.map((t, i) => <li key={i}><WithNeeds text={t} /></li>)}
      </ul>
    );
  if (b.kind === 'table' && b.rows.length)
    return (
      <div className="overflow-x-auto mb-4">
        <table className="w-full text-xs border border-gray-200">
          <thead className="bg-gray-50">
            <tr>{b.rows[0].map((c, i) => <th key={i} className="text-left font-semibold text-gray-700 px-2 py-1.5 border-b border-gray-200">{c}</th>)}</tr>
          </thead>
          <tbody>
            {b.rows.slice(1).map((r, i) => (
              <tr key={i} className="border-b border-gray-100">{r.map((c, j) => <td key={j} className="px-2 py-1.5 text-gray-700 align-top"><WithNeeds text={c} /></td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  return <p className="text-sm text-gray-700 leading-relaxed mb-3"><WithNeeds text={b.text} /></p>;
}
