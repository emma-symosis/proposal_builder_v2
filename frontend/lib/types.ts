// The shapes the Python API returns — a hand-kept mirror of the Pydantic models in
// backend/src/proposal_builder/models/ and api/jobs.py (only the fields the screens use).

export type RunState = 'running' | 'waiting' | 'stopped' | 'done' | 'failed' | 'interrupted';

export interface RunStatus {
  run_id: string;
  label: string;
  state: RunState;
  waiting_for: 'requirements' | 'bid_decision' | 'plan' | null;
  message: string;
  completed: string[];
  current_step: string | null;
  started_by: string;
  created_at: string;
  updated_at: string;
  files: string[];
  error: string; // plain words, shown as a toast
  error_detail: string; // the technical error
  client_name: string;
  solicitation: string;
  deadline: string;
  recommendation: '' | 'go' | 'hold' | 'no_go';
  test_library: boolean;
  cost_usd: number;
  activity: string[];
  problems: Problem[];
}

// Failures and warnings during a run, in plain words (backend observability/problems.py).
export interface Problem {
  id: string;
  ts: string;
  level: 'failed' | 'warning' | 'retried';
  text: string;
}

// ── Step 2 ──
export interface Requirement {
  id: string;
  source_piece: string;
  rfp_ref: string;
  quote: string;
  summary: string;
  kind: string;
  mandatory: boolean;
  scored_under: string;
}
export interface OutlineSection {
  rfp_ref: string;
  heading: string;
  parent_rfp_ref: string;
  required_by_rfp: boolean;
  section_kind: string;
  requirement_ids: string[];
  required_content: string[];
}
export interface SolicitationMap {
  client_name: string;
  client_short_names: string[];
  solicitation_number: string;
  solicitation_title: string;
  proposal_type: string;
  response_outline_prescribed: boolean;
  outline: OutlineSection[];
  requirements: Requirement[];
  rules: {
    page_limit_pages: number;
    page_limit_text: string;
    font_and_format: string;
    volumes: string[];
    delivery_method: string;
    deadline: string;
    questions_deadline: string;
  };
  evaluation: { name: string; points: number; weight_text: string }[];
  entry_requirements: { rfp_ref: string; quote: string; summary: string }[];
  later_changes: { topic: string; summary: string; resolved: boolean }[];
  scope_facts: { number: string; what: string; quote: string }[];
  open_questions: string[];
}
export interface MapReview {
  work: { kind: string; source_piece: string; rfp_ref: string; what: string; requirement_id: string }[];
  issues: { kind: string; requirement_id: string; source_piece: string; quote: string; problem: string; fix: string }[];
  verdict: string;
}
export interface MapReviewChanges {
  requirements: [number, number];
  added: string[];
  removed: string[];
  relabelled: string[];
  deadline: [string, string];
}
export interface MapResult {
  map: SolicitationMap;
  review?: MapReview | null;
  rewritten?: boolean;
  review_changes?: MapReviewChanges;
  checks: {
    quotes: { item: string; status: string }[];
    narrative_unassigned: string[];
    unknown_rfp_refs: { item: string; ref: string }[];
    deadline_warning: string | null;
    scope_numbers_not_in_quote?: string[];
  };
}

// ── Step 3 ──
export interface HumanInput {
  item: string;
  why: string;
  owner_role: string;
  due: string;
}
export interface QualifyMemo {
  recommendation: 'go' | 'hold' | 'no_go';
  reasons: string[];
  checks: { entry_id: string; requirement: string; quote: string; status: 'met' | 'not_met' | 'no_proof'; ai_status: string; evidence: string[]; explanation: string }[];
  risks: string[];
  human_inputs: HumanInput[];
  library_source: string;
  library_is_test_data: boolean;
}

// ── Step 4 ──
export interface PlannedSection {
  key: string;
  number: string;
  heading: string;
  level: number;
  rfp_ref: string;
  section_kind: string;
  required_by_rfp: boolean;
  origin: 'rfp' | 'house' | 'added' | 'expanded';
  purpose: string;
  mode: 'write' | 'toc' | 'matrix' | 'pointer';
  points_to: string;
  write_last: boolean;
  budget_words: number;
  requirement_ids: string[];
}
export interface PlanReview {
  changes: string[];
  refused: string[];
  notes: string[];
  team: { person_id: string; role: string; reason: string }[];
  projects: { project_id: string; reason: string }[];
}
export interface Plan {
  sections: PlannedSection[];
  total_budget_words: number;
  budget_basis: string;
  work_types: Record<string, number>;
  industries: string[];
  staff: { person_id: string; name: string; role: string; hours: number; reasons: string[] }[];
  projects: { project_id: string; client: string; reasons: string[] }[];
  package: { requirement_id: string; kind: string; what: string; sample_report_id: string }[];
  human_inputs: HumanInput[];
  warnings: string[];
}

// ── Steps 6–7 ──
export interface Block {
  kind: 'subheading' | 'paragraph' | 'bullets' | 'table' | 'placeholder_block';
  text: string;
  items: string[];
  rows: string[][];
}
export interface OpenItem {
  needs: string;
  where: string;
  requirement_id: string;
  source: string;
  owner_role: string;
  due: string;
}
export interface Check {
  id: string;
  group: string;
  label: string;
  value: unknown;
  target: string;
  status: 'pass' | 'warn' | 'fail' | 'info' | 'n/a';
  details: string[];
}
export interface Grade {
  requirement_id: string;
  requirement: string;
  grade: 'met' | 'partly_met' | 'not_met' | 'cannot_tell' | 'not_graded';
  where: string;
  reason: string;
}
export interface VerifyResult {
  checks: Check[];
  grades: Grade[];
  rewritten_sections: string[];
  section_lengths: { section: string; words: number; budget: number; over: boolean }[];
  matrix: { requirement_id: string; rfp_ref: string; requirement: string; location: string; status: string }[];
  open_items: OpenItem[];
  proposal: { sections: { key: string; number: string; heading: string; level: number; blocks: Block[] }[]; total_hours: number };
}

// ── Library ──
export interface LibraryPerson {
  id: string;
  name: string;
  title: string;
  employment: string;
  location: string;
  years_experience: number;
  certifications: string[];
  work_types: string[];
  default_hours: number;
  available: boolean;
  approved: boolean;
}
export interface LibraryProject {
  id: string;
  client: string;
  industry: string;
  work_types: string[];
  start: string;
  end: string | null;
  hours: number | null;
  fee_usd: number | null;
  summary: string;
  reference: { name: string; consent_date: string | null } | null;
  may_not_claim: string[];
  approved: boolean;
}
export interface Library {
  source: string;
  is_test_data: boolean;
  work_types: Record<string, string>;
  problems: string[];
  people: LibraryPerson[];
  projects: LibraryProject[];
  methods: { id: string; title: string; work_type: string }[];
  sample_reports: { id: string; title: string; work_types: string[]; approved_for_release: boolean }[];
}
