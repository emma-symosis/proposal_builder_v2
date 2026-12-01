import type { PillColor } from '@/components/ui';
import type { RunStatus } from './types';

/** The short status shown for a run in lists and headers. */
export function runPill(r: RunStatus): { color: PillColor; text: string } {
  if (r.state === 'running') return { color: 'blue', text: 'Working…' };
  if (r.state === 'waiting' && r.waiting_for === 'requirements') return { color: 'amber', text: 'Needs requirements check' };
  if (r.state === 'waiting' && r.waiting_for === 'bid_decision') return { color: 'amber', text: 'Needs bid decision' };
  if (r.state === 'waiting' && r.waiting_for === 'plan') return { color: 'amber', text: 'Needs plan approval' };
  if (r.state === 'done') return { color: 'green', text: 'Proposal ready' };
  if (r.state === 'stopped') return { color: 'gray', text: r.message.includes('no_go') ? 'No-Go' : r.message.includes('hold') ? 'On hold' : 'Stopped' };
  if (r.state === 'interrupted') return { color: 'red', text: 'Interrupted' };
  return { color: 'red', text: 'Failed' };
}
