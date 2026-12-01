// Talking to the Python API, always through this app's own server (/api/backend/…), which
// adds the signed-in user and the shared key. See app/api/backend/[...path]/route.ts.

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/backend${path}`, { cache: 'no-store', ...init });
  if (!res.ok) {
    let message = res.statusText;
    try {
      const body = await res.json();
      message = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new ApiError(message || `Request failed (${res.status})`, res.status);
  }
  return res.json() as Promise<T>;
}

export const postJson = <T>(path: string, body: unknown) =>
  api<T>(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });

export const fileUrl = (runId: string, name: string) => `/api/backend/runs/${runId}/files/${name}`;

// Plain words for the pipeline's step names and owner roles.
export const STEP_LABELS: { name: string; label: string }[] = [
  { name: 'ingest', label: 'Read RFP' },
  { name: 'solicitation_map', label: 'Requirements' },
  { name: 'qualify', label: 'Bid decision' },
  { name: 'plan', label: 'Plan' },
  { name: 'draft', label: 'Write' },
  { name: 'fill_facts', label: 'Facts' },
  { name: 'verify', label: 'Check' },
  { name: 'export', label: 'Proposal' },
];

export const STEP_DOING: Record<string, string> = {
  ingest: 'Reading the RFP files',
  solicitation_map: 'Reading the whole RFP, listing every requirement, then checking the list with a second reader',
  qualify: 'Checking each must-have against the company library',
  plan: 'Planning the outline, word budgets, team and references',
  draft: 'Writing each section',
  fill_facts: 'Filling in company facts',
  verify: 'Checking the draft and reviewing every requirement',
  export: 'Producing the Word file and the to-do list',
};

export const OWNER_LABELS: Record<string, string> = {
  bid_decision: 'Bid decision',
  pricing: 'Pricing',
  signatory: 'Signatures and forms',
  finance: 'Finance',
  references: 'References',
  staffing: 'Staffing',
  legal: 'Legal',
  content: 'Proposal content',
  other: 'Other',
};

export function daysUntil(dateText: string): number | null {
  const t = Date.parse(dateText.replace(/\s+at\s+/i, ' ').replace(/\b(\d{1,2}:\d{2})\s*(AM|PM)\s*[A-Z]{2,4}\b/i, '$1 $2'));
  if (Number.isNaN(t)) return null;
  return Math.ceil((t - Date.now()) / 86_400_000);
}
