'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { Header } from '@/components/Header';
import { errorText, useToast } from '@/components/Toast';
import { DeadlineBadge, Pill, Spinner, primaryBtn } from '@/components/ui';
import { runPill } from '@/lib/status';
import { api } from '@/lib/api';
import type { RunStatus } from '@/lib/types';

const UNSUPPORTED = /\.(doc|xlsx|xls)$/i;

export default function Home() {
  const router = useRouter();
  const [files, setFiles] = useState<File[]>([]);
  const [label, setLabel] = useState('');
  const [dragging, setDragging] = useState(false);
  const [starting, setStarting] = useState(false);
  const toast = useToast();
  const [loadFailed, setLoadFailed] = useState(false);
  const [runs, setRuns] = useState<RunStatus[] | null>(null);
  const [showAll, setShowAll] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api<RunStatus[]>('/runs')
      .then(setRuns)
      .catch((e) => {
        setLoadFailed(true);
        toast.error(errorText(e, 'Could not load the proposals'), { id: 'runs-load', title: 'Could not load the proposals', force: true });
      });
  }, [toast]);

  function addFiles(list: FileList | File[]) {
    const accepted = Array.from(list).filter((f) => /\.(pdf|docx|doc|txt|md|xlsx|xls)$/i.test(f.name));
    if (accepted.length < Array.from(list).length) toast.error('Only PDF, Word, text or Excel files are accepted.', { title: 'Some files were left out' });
    setFiles((prev) => [...prev, ...accepted.filter((f) => !prev.some((p) => p.name === f.name))]);
  }

  async function start() {
    setStarting(true);
    try {
      const form = new FormData();
      files.forEach((f) => form.append('files', f));
      form.append('label', label);
      const run = await api<RunStatus>('/runs', { method: 'POST', body: form });
      router.push(`/runs/${run.run_id}`);
    } catch (e) {
      toast.error(errorText(e, 'Upload failed'), { title: 'Upload failed' });
      setStarting(false);
    }
  }

  const shown = runs ? (showAll ? runs : runs.slice(0, 6)) : [];

  return (
    <div className="min-h-screen bg-[#f8f9fb]">
      <Header />
      <main className="mx-auto px-4 py-10 max-w-4xl">
        <h2 className="text-2xl font-bold text-[#1A1A2E] mb-1">Upload RFP documents</h2>
        <p className="text-gray-500 mb-8 text-sm">
          Upload the RFP with every addendum, Q&amp;A log, price form and attachment. When documents disagree, the newest one wins.
          The run stops twice for your decisions: whether to bid, and the plan.
        </p>

        <div
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files); }}
          onClick={() => inputRef.current?.click()}
          className={`border-2 border-dashed rounded-xl p-10 text-center cursor-pointer transition ${
            dragging ? 'border-[#1B3A6B] bg-blue-50' : 'border-gray-300 bg-white hover:border-[#1B3A6B] hover:bg-blue-50'
          }`}
        >
          <div className="text-4xl mb-3">📄</div>
          <p className="font-medium text-gray-700">Drag &amp; drop files here, or click to browse</p>
          <p className="text-xs text-gray-400 mt-1">PDF, DOCX, TXT — multiple files supported.</p>
          <p className="text-xs text-gray-400">
            Excel and old .doc files are accepted but can&rsquo;t be read yet. They&rsquo;re flagged in the report, so check them by hand.
          </p>
          <input ref={inputRef} type="file" multiple accept=".pdf,.doc,.docx,.txt,.md,.xlsx,.xls" className="hidden"
            onChange={(e) => e.target.files && addFiles(e.target.files)} />
        </div>

        {files.length > 0 && (
          <div className="mt-4 space-y-2">
            {files.map((f, i) => (
              <div key={f.name} className="flex items-center justify-between bg-white border border-gray-200 rounded-lg px-4 py-2 text-sm">
                <div className="flex items-center gap-2">
                  <span className="text-[#1B3A6B]">📎</span>
                  <span className="font-medium text-gray-700">{f.name}</span>
                  <span className="text-gray-400">({(f.size / 1024).toFixed(0)} KB)</span>
                  {UNSUPPORTED.test(f.name) && <Pill color="amber">not readable yet</Pill>}
                </div>
                <button onClick={() => setFiles((prev) => prev.filter((_, j) => j !== i))} className="text-gray-400 hover:text-red-500 transition text-lg leading-none">×</button>
              </div>
            ))}
            <div className="pt-2">
              <label className="block text-sm font-medium text-gray-700 mb-1">Name (optional)</label>
              <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. LES pen test 125-26"
                className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-[#1B3A6B] focus:border-transparent" />
            </div>
          </div>
        )}

        <div className="flex gap-3 mt-6">
          <button onClick={start} disabled={starting || files.length === 0} className={primaryBtn}>
            {starting ? <><Spinner /> Uploading…</> : '🔍 Analyze RFP'}
          </button>
        </div>

        <div className="mt-12">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-sm font-bold text-gray-700 uppercase tracking-wide">Recent Proposals</h3>
            {runs && runs.length > 6 && (
              <button onClick={() => setShowAll(!showAll)} className="text-xs text-gray-400 hover:text-gray-600">{showAll ? 'Show fewer' : 'Show all'}</button>
            )}
          </div>
          {runs === null && !loadFailed && <p className="text-sm text-gray-400 flex items-center gap-2"><Spinner /> Loading…</p>}
          {runs === null && loadFailed && <p className="text-sm text-gray-500">The list couldn&rsquo;t be loaded — reload the page to try again.</p>}
          {runs?.length === 0 && <p className="text-sm text-gray-400">No proposals yet. Upload an RFP to start.</p>}
          <div className="space-y-2">
            {shown.map((r) => {
              const pill = runPill(r);
              return (
                <Link key={r.run_id} href={`/runs/${r.run_id}`}
                  className="block bg-white border border-gray-200 rounded-xl px-4 py-3 hover:border-[#1B3A6B] transition">
                  <div className="flex items-center gap-3 flex-wrap">
                    <span className="font-semibold text-sm text-gray-900">{r.client_name || r.label || r.files[0] || r.run_id}</span>
                    {r.solicitation && <span className="text-xs text-gray-500">{r.solicitation}</span>}
                    <Pill color={pill.color}>{pill.text}</Pill>
                    {r.test_library && <Pill color="amber">test data</Pill>}
                    {r.deadline && r.state !== 'done' && <DeadlineBadge deadline={r.deadline} />}
                    <span className="ml-auto text-xs text-gray-400">
                      {new Date(r.created_at).toLocaleDateString()} · {r.started_by} · ${r.cost_usd.toFixed(2)}
                    </span>
                  </div>
                </Link>
              );
            })}
          </div>
        </div>
      </main>
    </div>
  );
}
