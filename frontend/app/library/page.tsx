'use client';

import { useEffect, useState } from 'react';
import { Header } from '@/components/Header';
import { errorText, useToast } from '@/components/Toast';
import { Card, Pill, Spinner } from '@/components/ui';
import { api } from '@/lib/api';
import type { Library } from '@/lib/types';

/** Read-only view of the company library the pipeline uses, and what needs fixing in it. */
export default function LibraryPage() {
  const [lib, setLib] = useState<Library | null>(null);
  const [failed, setFailed] = useState(false);
  const toast = useToast();
  useEffect(() => {
    api<Library>('/library')
      .then(setLib)
      .catch((e) => {
        setFailed(true);
        toast.error(errorText(e, 'Could not load the library'), { id: 'library-load', title: 'Could not load the library', force: true });
      });
  }, [toast]);

  return (
    <div className="min-h-screen bg-[#f8f9fb]">
      <Header showNew />
      <main className="mx-auto px-4 py-10 max-w-5xl">
        <h2 className="text-2xl font-bold text-[#1A1A2E] mb-1">Content Library</h2>
        <p className="text-gray-500 mb-6 text-sm">
          The people, past projects and method notes the pipeline picks from. Hard facts (names, dates, fees, contacts) come from
          these cards and are filled in by code, never typed by the AI. To change the library, edit its file (see
          backend/library/README.md).
        </p>
        {!lib && failed && <p className="text-sm text-gray-500">The library couldn&rsquo;t be loaded — reload the page to try again.</p>}
        {!lib && !failed && <p className="text-sm text-gray-400 flex items-center gap-2"><Spinner /> Loading…</p>}
        {lib && (
          <div className="space-y-5">
            {lib.is_test_data && (
              <div className="p-3 bg-amber-50 border border-amber-300 rounded-lg text-amber-800 text-sm">
                <span className="font-bold">This is the fictional TEST library.</span> Every person, client and figure is made up. Proposals
                built from it are marked as test output.
              </div>
            )}
            <Card title={`Needs attention (${lib.problems.length})`}>
              <ul className="space-y-1 text-sm text-gray-700">{lib.problems.map((p) => <li key={p}>⚠ {p}</li>)}</ul>
            </Card>

            <Card title={`People (${lib.people.length})`}>
              <div className="grid md:grid-cols-2 gap-3">
                {lib.people.map((p) => (
                  <div key={p.id} className="border border-gray-200 rounded-lg p-3 text-sm">
                    <p className="font-semibold text-gray-900">{p.name} <span className="text-xs font-mono text-gray-400">{p.id}</span></p>
                    <p className="text-gray-600">{p.title} · {p.years_experience} yrs · {p.location}</p>
                    <div className="flex flex-wrap gap-1 mt-2">
                      <Pill color={p.employment === 'employee' ? 'blue' : 'purple'}>{p.employment}</Pill>
                      {!p.available && <Pill color="red">unavailable</Pill>}
                      {!p.approved && <Pill color="amber">not approved</Pill>}
                      {p.certifications.map((c) => <Pill key={c}>{c}</Pill>)}
                    </div>
                    <p className="text-xs text-gray-400 mt-2">{p.work_types.map((w) => lib.work_types[w] ?? w).join(' · ')}</p>
                  </div>
                ))}
              </div>
            </Card>

            <Card title={`Past projects (${lib.projects.length})`}>
              <div className="divide-y divide-gray-100">
                {lib.projects.map((j) => (
                  <div key={j.id} className="py-3 text-sm">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-semibold text-gray-900">{j.client}</span>
                      <span className="text-xs font-mono text-gray-400">{j.id}</span>
                      <Pill>{j.industry}</Pill>
                      {!j.approved && <Pill color="amber">not approved</Pill>}
                      {j.fee_usd === null ? <Pill color="amber">fee unknown</Pill> : <Pill color="green">${j.fee_usd.toLocaleString()}</Pill>}
                      {!j.reference ? <Pill color="red">no reference</Pill> : !j.reference.consent_date ? <Pill color="red">reference not agreed</Pill> : <Pill color="green">reference agreed {j.reference.consent_date}</Pill>}
                    </div>
                    <p className="text-gray-600 mt-1">{j.summary}</p>
                    {j.may_not_claim.length > 0 && <p className="text-xs text-red-600 mt-1">Must not claim: {j.may_not_claim.join('; ')}</p>}
                  </div>
                ))}
              </div>
            </Card>

            <Card title={`Method notes (${lib.methods.length}) and sample reports (${lib.sample_reports.length})`}>
              <div className="flex flex-wrap gap-2">
                {lib.methods.map((m) => <Pill key={m.id} color="blue">{m.title}</Pill>)}
                {lib.sample_reports.map((r) => <Pill key={r.id} color={r.approved_for_release ? 'green' : 'gray'}>📎 {r.title}</Pill>)}
              </div>
            </Card>
            <p className="text-xs text-gray-400">Source: {lib.source}</p>
          </div>
        )}
      </main>
    </div>
  );
}
