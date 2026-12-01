'use client';

import { useMemo, useState } from 'react';
import { OWNER_LABELS } from '@/lib/api';
import type { Library, Plan, PlanReview, Requirement } from '@/lib/types';
import { OutlineView } from './OutlineView';
import { AccordionCard, Card, Pill, Spinner, primaryBtn } from './ui';
import { errorText, useToast } from './Toast';

const WORDS_PER_PAGE = 275;

/** Step 4 gate: the plan, with the team, hours and references editable before approval. */
export function PlanApproval({ plan, library, review, requirements, onApprove }: {
  plan: Plan;
  library: Library | null;
  review: PlanReview | null;
  requirements: Requirement[];
  onApprove: (changes: { projects: string[]; staff_hours: Record<string, number> }) => Promise<void>;
}) {
  const initialHours = useMemo(() => Object.fromEntries(plan.staff.map((s) => [s.person_id, s.hours])), [plan]);
  const [hours, setHours] = useState<Record<string, number>>(initialHours);
  const [projects, setProjects] = useState<string[]>(plan.projects.map((p) => p.project_id));
  const [busy, setBusy] = useState(false);
  const toast = useToast();

  const people = library?.people ?? [];
  // Reasons come from the API with work-type ids ("internal_network_pt"); show their plain labels.
  const plain = (text: string) =>
    Object.entries(library?.work_types ?? {}).reduce((t, [id, label]) => t.split(id).join(label.toLowerCase()), text);
  const nameOf = (id: string) => people.find((p) => p.id === id)?.name ?? plan.staff.find((s) => s.person_id === id)?.name ?? id;
  const roleOf = (id: string) => people.find((p) => p.id === id)?.title ?? plan.staff.find((s) => s.person_id === id)?.role ?? '';
  const addable = people.filter((p) => p.approved && p.available && !(p.id in hours));
  // The suggested projects first, so the picks are visible without scrolling; the order is fixed
  // when the plan loads, so ticking a box doesn't make the list jump.
  const suggested = useMemo(() => new Set(plan.projects.map((p) => p.project_id)), [plan]);
  const usableProjects = (library?.projects ?? [])
    .filter((j) => j.approved)
    .sort((a, b) => Number(suggested.has(b.id)) - Number(suggested.has(a.id)));
  const totalHours = Object.values(hours).reduce((a, b) => a + (b || 0), 0);
  const plannedWords = plan.sections.reduce((a, s) => a + s.budget_words, 0);

  const staffChanged = JSON.stringify(hours) !== JSON.stringify(initialHours);
  const projectsChanged = JSON.stringify(projects) !== JSON.stringify(plan.projects.map((p) => p.project_id));

  async function approve() {
    setBusy(true);
    try {
      await onApprove({ projects: projectsChanged ? projects : [], staff_hours: staffChanged ? hours : {} });
    } catch (e) {
      toast.error(errorText(e, 'Something went wrong'));
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-2xl font-bold text-[#1A1A2E] mb-1">Approve the plan</h2>
        <p className="text-gray-500 text-sm">
          When the RFP sets the structure, the outline is the RFP&rsquo;s own sections only; when it doesn&rsquo;t, it is
          our standard outline. A second AI reviewed it and picked the team and projects. Word budgets are set by code. Check the outline, team and references;
          changing them now takes minutes, changing them after writing takes hours.
        </p>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <Stat label="Word budget" value={plan.total_budget_words.toLocaleString()} sub={`≈ ${Math.round(plan.total_budget_words / WORDS_PER_PAGE)} pages`} />
        <Stat label="Sections add up to" value={plannedWords.toLocaleString()} sub="words of paragraphs" />
        <Stat label="Team hours" value={totalHours.toLocaleString()} sub={`${Object.keys(hours).length} people`} />
        <Stat label="References" value={String(projects.length)} sub="past projects" />
      </div>
      <p className="text-xs text-gray-500">
        Budget basis: {plan.budget_basis}. Types of work found in the RFP:{' '}
        {Object.keys(plan.work_types).map((w) => library?.work_types[w] ?? w).join(', ') || 'none'}.
      </p>

      {plan.warnings.length > 0 && (
        <div className="p-4 bg-amber-50 border border-amber-200 rounded-xl text-sm text-amber-800 space-y-1">
          {plan.warnings.map((w) => <p key={w}>⚠ {w}</p>)}
        </div>
      )}

      <Card title="Outline">
        <OutlineView plan={plan} review={review} requirements={requirements} />
      </Card>

      <Card title="Team and hours" right={<span className="text-xs text-gray-400">Total {totalHours.toLocaleString()} hours</span>}>
        <div className="space-y-2">
          {Object.entries(hours).map(([id, h]) => {
            const reasons = plan.staff.find((s) => s.person_id === id)?.reasons ?? ['added by you'];
            return (
              <div key={id} className="flex items-center gap-3 text-sm">
                <div className="flex-1 min-w-0">
                  <p className="font-medium text-gray-800">{nameOf(id)} <span className="text-gray-500 font-normal">— {roleOf(id)}</span></p>
                  <p className="text-xs text-gray-400">{plain(reasons.join(' · '))}</p>
                </div>
                <input type="number" min={0} max={5000} value={h}
                  onChange={(e) => setHours({ ...hours, [id]: Math.max(0, Number(e.target.value) || 0) })}
                  className="w-24 px-2 py-1.5 border border-gray-300 rounded-lg text-sm text-right focus:outline-none focus:ring-2 focus:ring-[#1B3A6B]" />
                <span className="text-xs text-gray-400 w-8">hrs</span>
                <button onClick={() => { const next = { ...hours }; delete next[id]; setHours(next); }}
                  className="text-gray-400 hover:text-red-500 text-lg leading-none" title="Remove from team">×</button>
              </div>
            );
          })}
          {addable.length > 0 && (
            <select value="" onChange={(e) => { const p = people.find((x) => x.id === e.target.value); if (p) setHours({ ...hours, [p.id]: p.default_hours }); }}
              className="mt-2 px-3 py-1.5 border border-gray-300 rounded-lg text-sm text-gray-600">
              <option value="">+ Add a person…</option>
              {addable.map((p) => <option key={p.id} value={p.id}>{p.name} — {p.title}</option>)}
            </select>
          )}
        </div>
      </Card>

      <Card title="References (past projects)" right={<span className="text-xs text-gray-400">{projects.length} selected · {usableProjects.length} in the library</span>}>
        <div className="space-y-2 max-h-[32rem] overflow-y-auto pr-1">
          {usableProjects.map((j) => {
            const picked = plan.projects.find((p) => p.project_id === j.id);
            const checked = projects.includes(j.id);
            const noConsent = !j.reference?.consent_date;
            return (
              <label key={j.id} className={`flex gap-3 p-3 rounded-lg border cursor-pointer ${checked ? 'border-[#1B3A6B] bg-blue-50/40' : 'border-gray-200'}`}>
                <input type="checkbox" checked={checked} className="mt-1"
                  onChange={() => setProjects(checked ? projects.filter((x) => x !== j.id) : [...projects, j.id])} />
                <div className="min-w-0 text-sm">
                  <p className="font-medium text-gray-800">
                    {j.client} <span className="text-gray-500 font-normal">· {j.industry}</span>{' '}
                    {picked && <Pill color="blue">suggested</Pill>} {noConsent && <Pill color="red">reference not agreed</Pill>}{' '}
                    {j.fee_usd === null && <Pill color="amber">fee unknown</Pill>}
                  </p>
                  <p className="text-xs text-gray-500 mt-0.5">{j.summary}</p>
                  {picked && <p className="text-xs text-[#1B3A6B] mt-0.5">Why: {plain(picked.reasons.join(' · '))}</p>}
                  {j.may_not_claim.length > 0 && <p className="text-xs text-red-600 mt-0.5">Must not claim: {j.may_not_claim.join('; ')}</p>}
                </div>
              </label>
            );
          })}
          {!library && <p className="text-sm text-gray-400">Loading the library…</p>}
        </div>
      </Card>

      {plan.package.length > 0 && (
        <Card title="Documents to submit with the proposal">
          <ul className="space-y-1 text-sm text-gray-700">
            {plan.package.map((p) => <li key={p.requirement_id}>📎 {p.what} <span className="text-xs text-gray-400">({p.kind}{p.sample_report_id ? ` · suggested: ${p.sample_report_id}` : ''})</span></li>)}
          </ul>
        </Card>
      )}

      <AccordionCard title="Details required from the team" count={plan.human_inputs.length}>
        <p className="text-xs text-gray-500 mb-3">Information the AI can&rsquo;t supply, each with who provides it and by when.</p>
        <ul className="space-y-1.5 text-sm">
          {plan.human_inputs.map((h, i) => (
            <li key={i} className="flex gap-3">
              <span className="text-gray-800 flex-1">{h.item} <span className="text-xs text-gray-400">{h.why}</span></span>
              <span className="text-xs text-gray-500 w-36">{OWNER_LABELS[h.owner_role] ?? h.owner_role}</span>
              <span className="text-xs text-gray-500 w-24">{h.due || '—'}</span>
            </li>
          ))}
        </ul>
      </AccordionCard>
      <div className="flex items-center gap-3">
        <button onClick={approve} disabled={busy || projects.length === 0 || Object.keys(hours).length === 0} className={primaryBtn}>
          {busy ? <><Spinner /> Starting…</> : '✓ Approve plan & write proposal →'}
        </button>
        {(staffChanged || projectsChanged) && <span className="text-xs text-amber-700">Your changes will be applied and the plan rebuilt.</span>}
      </div>
    </div>
  );
}

function Stat({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div className="bg-white border border-gray-200 rounded-xl p-4">
      <p className="text-xs font-bold text-gray-400 uppercase tracking-wide">{label}</p>
      <p className="text-2xl font-bold text-[#1B3A6B] mt-1 tabular-nums">{value}</p>
      <p className="text-xs text-gray-400">{sub}</p>
    </div>
  );
}
