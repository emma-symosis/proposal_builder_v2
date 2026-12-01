'use client';

import { use, useCallback, useEffect, useRef, useState } from 'react';
import { BidDecision } from '@/components/BidDecision';
import { Header } from '@/components/Header';
import { PlanApproval } from '@/components/PlanApproval';
import { OutlineView } from '@/components/OutlineView';
import { Progress } from '@/components/Progress';
import { ProposalReady } from '@/components/ProposalReady';
import { RequirementsApproval } from '@/components/RequirementsApproval';
import { RfpReview } from '@/components/RfpReview';
import { StepBar } from '@/components/StepBar';
import { errorText, useToast } from '@/components/Toast';
import { Pill, Spinner, TestDataBanner, primaryBtn } from '@/components/ui';
import { api, fileUrl, postJson } from '@/lib/api';
import { runPill } from '@/lib/status';
import type { Library, MapResult, Plan, PlanReview, QualifyMemo, RunStatus, VerifyResult } from '@/lib/types';

const POLL_MS = 3000;

export default function RunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [run, setRun] = useState<RunStatus | null>(null);
  const [map, setMap] = useState<MapResult | null>(null);
  const [memo, setMemo] = useState<QualifyMemo | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [planReview, setPlanReview] = useState<PlanReview | null>(null);
  const [verify, setVerify] = useState<VerifyResult | null>(null);
  const [library, setLibrary] = useState<Library | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const toast = useToast();
  const [resuming, setResuming] = useState(false);

  // Replies can arrive out of order (a slow poll after a newer one); keep only the newest request's answer.
  const latest = useRef(0);
  const refresh = useCallback(async () => {
    const n = ++latest.current;
    try {
      const status = await api<RunStatus>(`/runs/${id}`);
      if (n === latest.current) setRun(status);
      setLoadFailed(false);
      toast.forget(`run-load-${id}`); // a later outage is shown again
    } catch (e) {
      setLoadFailed(true);
      // Shown once while it keeps failing (the page asks every few seconds).
      toast.error(errorText(e, 'Could not load this run'), { id: `run-load-${id}`, title: 'Could not load this run' });
    }
  }, [id, toast]);

  // Every failure or warning during the run, once each, as a toast.
  const problemKey = run ? run.problems.map((p) => p.id).join('|') : '';
  useEffect(() => {
    if (!run) return;
    for (const p of run.problems) {
      if (p.level === 'failed') toast.error(p.text, { id: `${id}:${p.id}`, title: 'Problem during this run' });
      else if (p.level === 'warning') toast.warning(p.text, { id: `${id}:${p.id}`, title: 'Warning' });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [problemKey, id, toast]);

  // A run that stopped on an error: what went wrong, in plain words.
  const errorKey = run?.state === 'failed' ? `${run.error}|${run.updated_at}` : '';
  useEffect(() => {
    if (run?.state === 'failed' && run.error) {
      toast.error(run.error, { id: `run-error-${id}-${run.updated_at}`, title: 'This run stopped' });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [errorKey, id, toast]);

  // Poll while the pipeline is working.
  useEffect(() => {
    refresh();
  }, [refresh]);
  useEffect(() => {
    if (run?.state !== 'running') return;
    const t = setInterval(refresh, POLL_MS);
    return () => clearInterval(t);
  }, [run?.state, refresh]);

  // Fetch each step's output once it has finished (and again if a step is redone).
  const completedKey = run ? `${run.state}:${run.completed.join(',')}` : '';
  useEffect(() => {
    if (!run) return;
    const done = new Set(run.completed);
    if (done.has('solicitation_map')) api<MapResult>(`/runs/${id}/steps/solicitation_map`).then(setMap).catch(() => {});
    if (done.has('qualify')) api<QualifyMemo>(`/runs/${id}/steps/qualify`).then(setMemo).catch(() => {});
    if (done.has('plan')) api<Plan>(`/runs/${id}/steps/plan`).then(setPlan).catch(() => {});
    if (done.has('plan_review')) api<PlanReview>(`/runs/${id}/steps/plan_review`).then(setPlanReview).catch(() => {});
    if (done.has('verify')) api<VerifyResult>(`/runs/${id}/steps/verify`).then(setVerify).catch(() => {});
    if (run.waiting_for === 'plan' && !library) api<Library>('/library').then(setLibrary).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [completedKey, id]);

  async function approveRequirements(notes: string) {
    latest.current++;
    setRun(await postJson<RunStatus>(`/runs/${id}/requirements-approval`, { notes }));
  }
  async function decideBid(decision: 'go' | 'hold' | 'no_go', notes: string) {
    latest.current++;
    setRun(await postJson<RunStatus>(`/runs/${id}/bid-decision`, { decision, notes }));
  }
  async function approvePlan(changes: { projects: string[]; staff_hours: Record<string, number> }) {
    latest.current++;
    setRun(await postJson<RunStatus>(`/runs/${id}/plan-approval`, changes));
  }
  async function resume() {
    setResuming(true);
    try {
      setRun(await postJson<RunStatus>(`/runs/${id}/resume`, {}));
    } catch (e) {
      toast.error(errorText(e, 'Could not resume'), { title: 'Could not resume' });
    } finally {
      setResuming(false);
    }
  }

  if (!run) {
    return (
      <div className="min-h-screen bg-[#f8f9fb]">
        <Header showNew />
        <main className="mx-auto px-4 py-10 max-w-4xl">
          {loadFailed ? <p className="text-sm text-gray-500">This run couldn&rsquo;t be loaded — reload the page to try again.</p> : <p className="text-sm text-gray-400 flex items-center gap-2"><Spinner /> Loading…</p>}
        </main>
      </div>
    );
  }

  const pill = runPill(run);
  const wide = run.state === 'done' && verify;
  const title = run.client_name || run.label || run.files[0] || run.run_id;

  return (
    <div className="min-h-screen bg-[#f8f9fb]">
      <Header deadline={run.deadline} showNew />
      <main className={`mx-auto px-4 py-10 ${wide ? 'max-w-7xl' : 'max-w-4xl'}`}>
        <div className="mb-6 flex items-start justify-between gap-3 flex-wrap">
          <div>
            <p className="text-xs font-bold text-gray-400 uppercase tracking-wide">{run.solicitation || 'Proposal'}</p>
            <h1 className="text-lg font-bold text-[#1A1A2E]">{title}</h1>
            <p className="text-xs text-gray-400 mt-0.5">
              Started by {run.started_by} · {new Date(run.created_at).toLocaleString()} · {run.files.length} file(s)
            </p>
          </div>
          <Pill color={pill.color}>{pill.text}</Pill>
        </div>

        {run.test_library && <TestDataBanner />}
        {run.state !== 'done' && <StepBar run={run} />}

        <div className="space-y-6">
          {run.state === 'running' && <Progress run={run} />}

          {(run.state === 'failed' || run.state === 'interrupted') && (
            <div className="p-5 bg-red-50 border border-red-200 rounded-xl space-y-3">
              <p className="font-semibold text-red-700">{run.state === 'failed' ? 'This run stopped with an error' : 'This run was interrupted'}</p>
              {run.state === 'failed' && run.error && (
                <button
                  onClick={() => toast.error(run.error, { id: `run-error-${id}-${run.updated_at}`, title: 'This run stopped', force: true })}
                  className="text-sm text-red-700 underline underline-offset-2"
                >
                  Show what went wrong
                </button>
              )}
              {run.state === 'interrupted' && run.message && <p className="text-sm text-red-700/90">{run.message}</p>}
              {run.error_detail && (
                <details className="text-xs text-gray-500">
                  <summary className="cursor-pointer">Technical detail</summary>
                  <p className="mt-1 font-mono break-words">{run.error_detail}</p>
                </details>
              )}
              <p className="text-sm text-gray-600">Resuming carries on from the last finished step. Finished steps aren&rsquo;t redone or paid for again.</p>
              <div className="flex gap-3">
                <button onClick={resume} disabled={resuming} className={primaryBtn}>{resuming ? <><Spinner /> Resuming…</> : '↻ Resume'}</button>
                <a href={fileUrl(run.run_id, 'REPORT.md')} className="px-5 py-2.5 rounded-lg border border-gray-300 text-gray-600 text-sm hover:bg-white">
                  🔎 Technical report
                </a>
              </div>
            </div>
          )}

          {run.state === 'stopped' && (
            <div className="p-5 bg-gray-100 border border-gray-200 rounded-xl text-sm text-gray-700">
              <p className="font-semibold">{run.message || 'This run has stopped.'}</p>
              <p className="mt-1 text-gray-500">Nothing more will be written for this RFP. Start a new proposal from the home page.</p>
            </div>
          )}

          {run.state === 'waiting' && run.waiting_for === 'requirements' && map && <RequirementsApproval result={map} onApprove={approveRequirements} />}
          {run.state === 'waiting' && run.waiting_for === 'bid_decision' && memo && <BidDecision memo={memo} onDecide={decideBid} />}
          {run.state === 'waiting' && run.waiting_for === 'plan' && plan && <PlanApproval plan={plan} library={library} review={planReview} requirements={map?.map.requirements ?? []} onApprove={approvePlan} />}
          {run.state === 'done' && verify && <ProposalReady run={run} result={verify} />}

          {plan && !(run.state === 'waiting' && run.waiting_for === 'plan') && (
            <OutlineView plan={plan} review={planReview} requirements={map?.map.requirements ?? []} collapsible />
          )}
          {map && <RfpReview result={map} defaultOpen={run.state === 'waiting' && (run.waiting_for === 'requirements' || run.waiting_for === 'bid_decision')} />}
        </div>
      </main>
    </div>
  );
}
