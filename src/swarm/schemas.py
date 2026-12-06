from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


class Tier(BaseModel):
    timeout_s: int = 120


class PairedBenchmark(BaseModel):
    benchmark_id: str = Field(min_length=1, max_length=120)
    seeds: list[int] = Field(min_length=3, max_length=24)
    min_improvement: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_seeds(self):
        if len(set(self.seeds)) != len(self.seeds):
            raise ValueError("Benchmark seeds must be distinct")
        return self


class Manifest(BaseModel):
    """The per-project contract. Everything project-specific lives here."""

    name: str
    enabled: bool = True
    description: str = ""
    repo: str | None = None
    workflow: Literal["classic", "software", "paired-research"] = "classic"
    worktree: Literal["copy", "git"] = "copy"
    backend: Literal["local", "worker"] = "local"
    worker_url: str = ""
    verify: dict[str, str] = Field(default_factory=dict)
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    protected: list[str] = Field(default_factory=list)
    tiers: dict[str, Tier] = Field(default_factory=dict)
    roles: dict[str, bool] = Field(default_factory=dict)
    score: Literal["min", "max"] = "min"
    paired_benchmark: PairedBenchmark | None = None
    invariants: str = ""
    backtrack_limit: int = Field(default=0, ge=0, le=10)
    second_strategist: bool = False
    builder_mode: Literal["competitive", "cooperative"] = "competitive"
    external_workers: bool = False

    @model_validator(mode="after")
    def check_paired_mode(self):
        if self.paired_benchmark and (self.worktree != "git" or not {"medium", "full"} <= set(self.verify)):
            raise ValueError("Paired benchmarking requires pinned Git worktrees and medium/full verifiers")
        return self

    def tier_timeout(self, tier: str) -> int:
        t = self.tiers.get(tier)
        if t:
            return t.timeout_s
        return {"smoke": 60, "medium": 180, "full": 600}.get(tier, 180)

    def role_enabled(self, role: str) -> bool:
        return self.roles.get(role, True)


class HardConstraint(BaseModel):
    name: str
    limit: float
    observed: float
    ok: bool


class Metrics(BaseModel):
    run_id: str = ""
    tier: str = "smoke"
    passed: bool = False
    score: float | None = None
    benchmark_id: str | None = None
    seed_scores: dict[int, float] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    hard_constraints: list[HardConstraint] = Field(default_factory=list)
    cost: dict[str, float] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    verified_checks: list[str] = Field(default_factory=list)
    error: str | None = None

    def worse_than(self, other: Metrics | None, score_dir: str = "min") -> bool:
        if other is None or other.score is None or self.score is None:
            return False
        if score_dir == "max":
            return self.score < other.score
        return self.score > other.score


class TaskSpec(BaseModel):
    goal: str = ""
    summary: str = ""
    hints: list[str] = Field(default_factory=list)
    focus_files: list[str] = Field(default_factory=list)


class WorkItem(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")
    summary: str = Field(min_length=1, max_length=1000)
    scope: list[str] = Field(min_length=1, max_length=24)
    depends_on: list[str] = Field(max_length=7)
    acceptance: str = Field(min_length=1, max_length=500)


class CooperativePlan(TaskSpec):
    items: list[WorkItem] = Field(min_length=1, max_length=8)


class ProjectFinding(BaseModel):
    kind: Literal["verification-gap", "project-isolation", "coordination-integrity"]
    location: str = Field(min_length=1, max_length=120)
    evidence: str = Field(min_length=1, max_length=1000)
    acceptance: str = Field(min_length=1, max_length=1500)


class RedVerdict(BaseModel):
    decision: Literal["approve", "block"] = "block"
    reasons: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    project_findings: list[ProjectFinding] = Field(default_factory=list, max_length=3)


class Event(BaseModel):
    id: int | None = None
    run_id: str
    ts: datetime = Field(default_factory=utcnow)
    node: str = ""
    role: str = ""
    kind: str = "message"  # message | status | metric | verdict | error | diff
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class RunInfo(BaseModel):
    id: str
    project: str
    goal: str
    status: str
    parent_id: str | None = None
    steering: str = ""
    created_at: datetime
    updated_at: datetime
    cost: dict[str, Any] = Field(default_factory=dict)


class Stats(BaseModel):
    projects: int = 0
    runs: int = 0
    running: int = 0
    merged: int = 0
    blocked: int = 0
    pruned: int = 0
    events_today: int = 0
    workers_online: int = 0
