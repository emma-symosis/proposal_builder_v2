import { STEP_LABELS } from '@/lib/api';
import type { RunStatus } from '@/lib/types';

/** v1's numbered step indicator, driven by the run's real progress. ⏸ marks a step waiting for people. */
export function StepBar({ run }: { run: RunStatus }) {
  const waitingStep =
    run.waiting_for === 'requirements' ? 'solicitation_map'
    : run.waiting_for === 'bid_decision' ? 'qualify'
    : run.waiting_for === 'plan' ? 'plan'
    : null;
  return (
    <div className="flex items-center gap-1 mb-10 justify-center flex-wrap">
      {STEP_LABELS.map(({ name, label }, idx) => {
        const done = run.completed.includes(name) && name !== waitingStep;
        const waiting = name === waitingStep;
        const active = waiting || (run.state === 'running' && run.current_step === name && !done);
        const failed = (run.state === 'failed' || run.state === 'interrupted') && !done && run.completed.length === idx;
        return (
          <div key={name} className="flex items-center gap-1">
            <div
              className={`w-7 h-7 rounded-full flex items-center justify-center text-sm font-bold transition ${
                failed ? 'bg-red-600 text-white'
                : waiting ? 'bg-amber-500 text-white ring-2 ring-amber-200'
                : done ? 'bg-[#1B3A6B] text-white'
                : active ? 'bg-[#1B3A6B] text-white ring-2 ring-blue-300'
                : 'bg-gray-200 text-gray-500'
              }`}
            >
              {failed ? '!' : waiting ? '⏸' : done ? '✓' : idx + 1}
            </div>
            <span className={`text-xs mr-0.5 ${active || done || waiting ? 'text-[#1B3A6B] font-medium' : 'text-gray-400'}`}>{label}</span>
            {idx < STEP_LABELS.length - 1 && <div className={`w-3 h-0.5 ${done ? 'bg-[#1B3A6B]' : 'bg-gray-200'}`} />}
          </div>
        );
      })}
    </div>
  );
}
