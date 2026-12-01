import { STEP_DOING } from '@/lib/api';
import type { RunStatus } from '@/lib/types';
import { Spinner } from './ui';

/** While the pipeline works: what it's doing now, recent activity and cost so far. */
export function Progress({ run }: { run: RunStatus }) {
  const doing = STEP_DOING[run.current_step ?? 'ingest'] ?? 'Working';
  return (
    <div className="space-y-4">
      <div className="p-5 bg-blue-50 border border-blue-100 rounded-xl text-[#1B3A6B] flex items-start gap-3">
        <Spinner className="w-5 h-5 mt-0.5" />
        <div>
          <p className="font-semibold">{doing}…</p>
          <p className="text-sm text-blue-700/80 mt-1">
            This usually takes a few minutes. You can leave this page; the run keeps going, and you&rsquo;ll find it under Recent
            Proposals.
          </p>
        </div>
      </div>
      {run.activity.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-xl p-5">
          <div className="flex items-center justify-between mb-2">
            <p className="text-xs font-bold text-gray-400 uppercase tracking-wide">Activity</p>
            <p className="text-xs text-gray-400">AI cost so far: ${run.cost_usd.toFixed(2)}</p>
          </div>
          <ul className="space-y-1 text-sm text-gray-600 font-mono">
            {run.activity.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
