export type Stats = {
  projects: number;
  runs: number;
  running: number;
  merged: number;
  blocked: number;
  pruned: number;
  events_today: number;
  workers_online: number;
};

export type Manifest = {
  name: string;
  enabled: boolean;
  description: string;
  backend: string;
  worktree: string;
  roles: Record<string, boolean>;
  tiers: string[];
  backtrack_limit: number;
  rsi_enabled?: boolean;
  workflow?: "classic" | "software" | "paired-research";
  research_ready?: boolean;
};

export type Run = {
  id: string;
  project: string;
  goal: string;
  status: string;
  parent_id: string | null;
  steering?: string;
  created_at: string;
  updated_at: string;
  cost: Record<string, unknown>;
};

export type NodeRun = {
  id: string;
  name: string;
  role: string;
  status: string;
  metrics: Metrics | Record<string, never>;
  diff: string;
  detail: string;
  score: number | null;
  started_at: string;
  ended_at: string | null;
};

export type Metrics = {
  run_id?: string;
  tier?: string;
  passed?: boolean;
  score?: number | null;
  metrics?: Record<string, number>;
  hard_constraints?: { name: string; limit: number; observed: number; ok: boolean }[];
  error?: string | null;
};

export type Verdict = {
  decision: string;
  lens?: string;
  reasons: string[];
  risks: string[];
  confidence: number;
};

export type AgentSlot = {
  project?: string;
  seat_id?: string;
  role: string;
  name: string;
  status: string;
  run_id: string | null;
  node: string;
  since: string | null;
};

export type AgentsData = {
  slots: AgentSlot[];
  capacities: Record<string, number>;
  recent: {
    id: string;
    run_id: string;
    role: string;
    name: string;
    status: string;
    node: string;
    model: string;
    started_at: string;
    ended_at: string | null;
  }[];
};

export type ReportInfo = {
  tex?: string;
  pdf?: string | null;
  engine?: string | null;
  ok?: boolean;
  error?: string | null;
  skipped?: boolean;
};

export type Ev = {
  project?: string;
  id: number | null;
  run_id: string;
  ts: string;
  node: string;
  role: string;
  kind: string;
  message: string;
  data: Record<string, unknown>;
};

export type FleetInstance = {
  instance_id: string;
  dashboard_url: string;
  status: "offline" | "online";
  activity?: Ev[];
  handoffs?: Ev[];
  active_runs?: Pick<Run, "id" | "goal" | "status">[];
  work_orders?: { run_id: string; id: string; summary?: string | null; owner: string | null; status: string }[];
  slots?: AgentSlot[];
  capacities?: Record<string, number>;
};

export type FleetSnapshot = { configured: boolean; instances: FleetInstance[] };

export type RunDetail = {
  run: Run;
  nodes: NodeRun[];
  verdict: Verdict | null;
  verdicts?: Verdict[];
  report?: ReportInfo;
};


export type RsiCampaign = {
  id: string;
  status: "running" | "stopping" | "stopped" | "paused" | "completed";
  goal: string;
  iteration: number;
  current_run: string | null;
  last_published: string | null;
  note: string;
  auto_evidence?: boolean;
};

export type CampaignRoadmap = {
  accepted_run: string | null;
  base_ref: string | null;
  items: {
    key: string;
    title: string;
    acceptance: string;
    status: "pending" | "running" | "review" | "blocked" | "accepted";
    priority: number;
    depends_on: string[];
    blocker: boolean;
    run_id: string | null;
    evidence: { report?: string; reported_run?: string; full_gate_passed?: boolean };
  }[];
  decisions: {
    id: number;
    action: string;
    reason: string;
    work_key: string | null;
    created_at?: string;
    data?: { run_id?: string; checks?: string[]; next_check?: string };
  }[];
};

export type QueueTask = {
  id: number;
  goal: string;
  priority: number;
  triage_required?: boolean;
  status: "pending" | "running" | "completed" | "blocked" | "skipped";
  run_id: string | null;
};


export type SelfReviewRun = {
  trigger: "publish" | "interval";
  approved_revision: string | null;
  started_at: string;
  finished_at: string | null;
  outcome: string;
  findings_seen: number;
  findings_added: number;
};

export type SelfReviewStatus = {
  paused: boolean;
  active: SelfReviewRun | null;
  last: SelfReviewRun | null;
  next_due: string | null;
  publish_pending: boolean;
  interval_s: number;
  timeout_s: number;
  model_call_budget: number;
};

export interface LibraryPage {
  entries: {
    run_id: string;
    goal: string;
    status: string;
    reason: string | null;
    revision: string | null;
    parent_revision: string | null;
    publication: string;
    review: string | null;
    validation: { stage: string | null; passed: boolean | null; score: number | null };
    links: { run: string; parent: string | null; evidence: string; work_items: string | null; report: string | null };
  }[];
  next_offset: number | null;
}

export type EvolutionPolicy = {
  id: number;
  role: string;
  scope: string;
  rule: string;
  status: string;
  evidence: {
    discovered_on?: string;
    held_out?: string[];
    baseline_misses?: number;
    candidate_misses?: number;
    false_blocks?: number;
    comparison?: "missed_review_alerts";
    false_alerts?: number;
    replay_improved?: boolean;
    declaration?: { locator: string; fingerprint: string };
    incumbent_failures?: string[];
    criterion?: string;
    positive_canary?: string;
    canary_run?: string;
    canary_accepted?: boolean;
    checks?: string[];
    failed_gates?: string[];
    rollback?: { from: string; at: string };
    experiment?: {
      source: string;
      method: string;
      hypothesis: string;
      expected_observation: string;
      registered_on: string;
    };
    observations?: { run_id: string; reason: string }[];
  };
};

export type EvolutionSample = {
  run_id: string;
  scope: string;
  outcome: string;
  reason: string;
  focused: boolean;
  baseline_approved?: boolean;
  lead_trial?: number | null;
  patch_digest?: string;
};

export type PolicyEvolution = {
  enabled: boolean;
  dashboard_audit?: { state: string; revision?: string; checked_at?: string;
    checks: { key: string; description: string; passed: boolean }[] } | null;
  audit: { checked_at: string; checked_items: number; findings: { key: string; reason: string }[] } | null;
  policies: EvolutionPolicy[];
  samples: EvolutionSample[];
};

export type DeploymentCandidate = {
  run_id: string;
  revision: string;
  base_ref?: string | null;
  accepted_checks: string[];
  accepted_evidence?: {
    campaign_id?: string;
    milestone_key?: string;
    decision_id?: number;
  } | null;
};

export type DeploymentActivation = {
  version: 1;
  project: string;
  run_id: string;
  revision: string;
  base_ref: string;
  evidence_sha256: string;
  state: "approved" | "staged" | "activating" | "active" | "rolled_back" | "failed";
  updated_at: string;
};

export type DeploymentFollowUp = {
  campaign_id?: string | null;
  run_id?: string | null;
  status: string;
  revision?: string | null;
  result_revision?: string | null;
  work_status?: string | null;
  checks?: string[];
};

export type DeploymentRequest = DeploymentCandidate & {
  version: 1;
  project: string;
  eligible: boolean;
  state: "awaiting_host_approval";
  requested_at: string;
  follow_up_goal?: string | null;
  activation?: DeploymentActivation | null;
  followup?: DeploymentFollowUp | null;
};

export type Deployments = {
  version: 1;
  requests: DeploymentRequest[];
  eligible_runs?: DeploymentCandidate[];
  live_revision?: string | null;
};
