'use client';

import { useState } from 'react';
import type { MapResult } from '@/lib/types';
import { Pill, type PillColor } from './ui';

const KIND: Record<string, { label: string; color: PillColor }> = {
  narrative: { label: 'written answer', color: 'blue' },
  form: { label: 'form', color: 'purple' },
  attachment: { label: 'attachment', color: 'purple' },
  pricing: { label: 'pricing', color: 'green' },
  portal_field: { label: 'portal', color: 'gray' },
  admin: { label: 'admin', color: 'gray' },
  contract_term: { label: 'contract term', color: 'gray' },
};

/** What the AI found in the RFP (Step 2), checked by code: one collapsible part per kind of finding. */
export function RfpReview({ result, defaultOpen = false }: { result: MapResult; defaultOpen?: boolean }) {
  const { map: m, checks } = result;
  const [mustOnly, setMustOnly] = useState(false);
  const [kind, setKind] = useState('all');

  // Each item is copied word for word from the RFP, and code checks the words are really there.
  const quoteStatus = new Map(checks.quotes.map((q) => [q.item, q.status]));
  const notFound = checks.quotes.filter((q) => q.status === 'not_found' || q.status === 'unknown_piece');
  const wordsLeftOut = checks.quotes.filter((q) => q.status === 'words_left_out');
  const reqById = new Map(m.requirements.map((r) => [r.id, r]));
  const describe = (item: string) => {
    const r = reqById.get(item);
    if (r) return { label: `${r.id}${r.rfp_ref ? ` (${r.rfp_ref})` : ''} — ${r.summary}`, quote: r.quote };
    const entry = item.match(/^Entry(\d+)$/);
    if (entry) {
      const e = m.entry_requirements[+entry[1] - 1];
      return { label: `Must-have — ${e?.summary ?? ''}`, quote: e?.quote ?? '' };
    }
    const scope = item.match(/^Scope(\d+)$/);
    if (scope) {
      const f = m.scope_facts[+scope[1] - 1];
      return { label: `Scope figure — ${f?.number} ${f?.what}`, quote: f?.quote ?? '' };
    }
    return { label: item, quote: '' };
  };

  const reqs = m.requirements.filter((r) => (!mustOnly || r.mandatory) && (kind === 'all' || r.kind === kind));
  const unresolved = m.later_changes.filter((c) => !c.resolved).length;

  return (
    <details open={defaultOpen} className="bg-white border border-gray-200 rounded-xl overflow-hidden">
      <summary className="px-5 py-3 bg-gray-50 border-b border-gray-100 cursor-pointer flex items-center justify-between">
        <span className="text-xs font-bold text-gray-500 uppercase tracking-wide">What the RFP asks for</span>
        <span className="text-xs text-gray-400">
          {m.requirements.length} requirements · {m.entry_requirements.length} must-haves · {m.evaluation.length} scoring criteria
        </span>
      </summary>
      <div className="p-5 space-y-4">
        <div className="grid grid-cols-2 md:grid-cols-3 gap-4 text-sm">
          <Fact label="Client" value={[m.client_name, ...m.client_short_names].filter(Boolean).join(' · ')} />
          <Fact label="Solicitation" value={[m.solicitation_number, m.solicitation_title].filter(Boolean).join(' — ')} />
          <Fact label="Deadline" value={m.rules.deadline} />
          <Fact label="Page limit" value={m.rules.page_limit_pages ? `${m.rules.page_limit_pages} pages` : 'None stated'} />
          <Fact label="Delivery" value={m.rules.delivery_method} />
          <Fact label="Separate files" value={m.rules.volumes.join('; ')} />
        </div>
        {checks.deadline_warning && (
          <div className="p-3 rounded-lg text-sm bg-amber-50 border border-amber-200 text-amber-800">⚠ {checks.deadline_warning}</div>
        )}

        <div className="border border-gray-200 rounded-lg divide-y divide-gray-200 overflow-hidden">
          <Part
            title="Requirements"
            count={m.requirements.length}
            open={defaultOpen}
            help="Everything the proposal must answer, provide or follow, each copied from the RFP. The work itself (tasks and deliverables) is listed as written answers."
          >
            <div className="flex items-center gap-3 text-xs mb-2 flex-wrap">
              <label className="flex items-center gap-1 text-gray-600">
                <input type="checkbox" checked={mustOnly} onChange={(e) => setMustOnly(e.target.checked)} /> must-haves only
              </label>
              <select value={kind} onChange={(e) => setKind(e.target.value)} className="border border-gray-300 rounded px-2 py-1">
                <option value="all">all kinds</option>
                {Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
              </select>
              <span className="text-gray-400">{reqs.length} shown</span>
            </div>
            <div className="divide-y divide-gray-100 border border-gray-100 rounded-lg max-h-[28rem] overflow-y-auto">
              {reqs.map((r) => {
                const st = quoteStatus.get(r.id);
                return (
                  <div key={r.id} className="px-4 py-2.5 text-sm">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-mono text-xs text-gray-400">{r.id}</span>
                      {r.rfp_ref && <span className="text-xs text-gray-500">{r.rfp_ref}</span>}
                      <Pill color={KIND[r.kind]?.color ?? 'gray'}>{KIND[r.kind]?.label ?? r.kind}</Pill>
                      {!r.mandatory && <Pill>optional</Pill>}
                      {(st === 'not_found' || st === 'unknown_piece') && <Pill color="red">not found in the RFP</Pill>}
                      {st === 'words_left_out' && <Pill color="amber">words left out</Pill>}
                    </div>
                    <p className="text-gray-800 mt-1">{r.summary}</p>
                    <p className="text-xs text-gray-500 italic mt-0.5">&ldquo;{r.quote}&rdquo;</p>
                  </div>
                );
              })}
            </div>
          </Part>

          {(notFound.length > 0 || wordsLeftOut.length > 0) && (
            <Part
              title="Quotes to check"
              count={notFound.length + wordsLeftOut.length}
              tone="amber"
              open={defaultOpen}
              help="Every item is copied word for word from the RFP, and code checks that the words are really there. These didn't match exactly, so compare them with the RFP before continuing."
            >
              {notFound.length > 0 && (
                <QuoteList
                  title="Not found in the RFP: the AI may have reworded or invented these."
                  tone="red"
                  items={notFound.map((q) => describe(q.item))}
                />
              )}
              {wordsLeftOut.length > 0 && (
                <QuoteList
                  title="Words left out: all the words are in the RFP, but some in between were skipped. Check the meaning didn't change (for example a missing “not”)."
                  tone="amber"
                  items={wordsLeftOut.map((q) => describe(q.item))}
                />
              )}
            </Part>
          )}

          <Part
            title="Structure the RFP requires"
            count={m.outline.length}
            help={
              m.response_outline_prescribed
                ? 'Only the sections the RFP itself prescribes, with its headings and order. The full proposal outline (these sections inside our standard outline) is built in Step 4 and shown at the plan approval.'
                : 'The RFP doesn’t prescribe a structure. The full proposal outline is built in Step 4 from our standard outline and shown at the plan approval.'
            }
          >
            <ol className="text-sm space-y-1">
              {m.outline.map((s, i) => (
                <li key={i} className={`flex gap-2 ${s.parent_rfp_ref ? 'pl-6' : ''}`}>
                  <span className="text-gray-400 w-14 shrink-0">{s.rfp_ref}</span>
                  <span className="text-gray-800">
                    {s.heading}
                    {s.required_content.length > 0 && (
                      <span className="block text-xs text-gray-400">must contain: {s.required_content.join('; ')}</span>
                    )}
                  </span>
                </li>
              ))}
            </ol>
          </Part>

          <Part
            title="Pass/fail must-haves"
            count={m.entry_requirements.length}
            help="Qualifications that disqualify a bid if not met (years in business, certifications, registrations). Checked against our records in the next step."
          >
            <Items items={m.entry_requirements.map((e) => `${e.rfp_ref ? e.rfp_ref + ' — ' : ''}${e.summary}`)} />
          </Part>

          <Part title="How it will be scored" count={m.evaluation.length} help="The RFP's evaluation criteria and weights, as stated.">
            <Items items={m.evaluation.map((e) => `${e.name}${e.points ? ` — ${e.points}` : ''}${e.weight_text ? ` (${e.weight_text})` : ''}`)} />
          </Part>

          <Part
            title="Client’s scope figures"
            count={m.scope_facts.length}
            help="Numbers that size the work (sites, systems, users, months), quoted from the RFP. The proposal repeats them back to the client."
          >
            <div className="flex flex-wrap gap-2">
              {m.scope_facts.map((f, i) => <Pill key={i} color="blue">{f.number} {f.what}</Pill>)}
            </div>
          </Part>

          <Part
            title="Changed by later documents"
            count={m.later_changes.length}
            tone={unresolved ? 'amber' : undefined}
            help="What addenda and Q&A answers changed in the original RFP. Unresolved ones contradict each other and need a person."
          >
            <Items items={m.later_changes.map((c) => `${c.resolved ? '' : '⚠ UNRESOLVED — '}${c.topic}: ${c.summary}`)} />
          </Part>

          <Part
            title="Questions for a person"
            count={m.open_questions.length}
            tone={m.open_questions.length ? 'amber' : undefined}
            help="Ambiguities or missing information someone should resolve before bidding or writing."
          >
            <Items items={m.open_questions} />
          </Part>
        </div>
      </div>
    </details>
  );
}

/** One collapsible part, with its count and what it means. */
function Part({ title, count, help, tone, open = false, children }: {
  title: string;
  count: number;
  help: string;
  tone?: 'amber';
  open?: boolean;
  children: React.ReactNode;
}) {
  return (
    <details open={open} className="group">
      <summary className="px-4 py-3 cursor-pointer flex items-center justify-between gap-3 hover:bg-gray-50 list-none">
        <span className="flex items-center gap-2">
          <span className="text-gray-400 text-xs transition group-open:rotate-90">▶</span>
          <span className="text-sm font-semibold text-[#1A1A2E]">{title}</span>
        </span>
        <span className={`text-xs font-semibold px-2 py-0.5 rounded-full ${tone === 'amber' ? 'bg-amber-100 text-amber-800' : 'bg-gray-100 text-gray-600'}`}>
          {count}
        </span>
      </summary>
      <div className="px-4 pb-4 space-y-3">
        <p className="text-xs text-gray-500">{help}</p>
        {count === 0 ? <p className="text-sm text-gray-400">None.</p> : children}
      </div>
    </details>
  );
}

function QuoteList({ title, tone, items }: { title: string; tone: 'red' | 'amber'; items: { label: string; quote: string }[] }) {
  return (
    <div className={`p-3 rounded-lg border ${tone === 'red' ? 'bg-red-50 border-red-200' : 'bg-amber-50 border-amber-200'}`}>
      <p className={`text-xs font-semibold mb-2 ${tone === 'red' ? 'text-red-800' : 'text-amber-800'}`}>{title}</p>
      <ul className="space-y-2 text-sm">
        {items.map((it, i) => (
          <li key={i}>
            <span className="text-gray-800">{it.label}</span>
            {it.quote && <span className="block text-xs text-gray-500 italic">&ldquo;{it.quote}&rdquo;</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-xs font-bold text-gray-400 uppercase tracking-wide">{label}</p>
      <p className="text-gray-800 mt-0.5">{value || '—'}</p>
    </div>
  );
}

function Items({ items }: { items: string[] }) {
  return (
    <ul className="space-y-1.5 text-sm text-gray-700">
      {items.map((t, i) => (
        <li key={i} className="flex gap-2"><span className="text-[#1B3A6B] font-bold shrink-0">→</span>{t}</li>
      ))}
    </ul>
  );
}
