from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project: Mapped[str] = mapped_column(String(120), index=True)
    goal: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), index=True, default="queued")
    parent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    steering: Mapped[str] = mapped_column(Text, default="")
    cost: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class NodeRun(Base):
    __tablename__ = "nodes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(32), default="running")
    worktree: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    diff: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    node: Mapped[str] = mapped_column(String(64), default="")
    role: Mapped[str] = mapped_column(String(64), default="")
    kind: Mapped[str] = mapped_column(String(32), default="message")
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class VerdictRow(Base):
    __tablename__ = "verdicts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    decision: Mapped[str] = mapped_column(String(16), default="block")
    lens: Mapped[str] = mapped_column(String(32), default="")
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    risks: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentRow(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), index=True, default="")
    role: Mapped[str] = mapped_column(String(32), index=True, default="")
    name: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(32), default="working")
    node: Mapped[str] = mapped_column(String(96), default="")
    model: Mapped[str] = mapped_column(String(96), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)


class RsiCampaign(Base):
    __tablename__ = "rsi_campaigns"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="running")
    goal: Mapped[str] = mapped_column(Text, default="")
    iteration: Mapped[int] = mapped_column(Integer, default=0)
    current_run: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_published: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProjectQueue(Base):
    __tablename__ = "project_queues"

    project: Mapped[str] = mapped_column(String(120), primary_key=True)


class QueueTask(Base):
    __tablename__ = "queue_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project: Mapped[str] = mapped_column(ForeignKey("project_queues.project"), index=True)
    goal: Mapped[str] = mapped_column(Text)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"), unique=True)
    skipped: Mapped[bool] = mapped_column(default=False)


class DeskRun(Base):
    __tablename__ = "desk_runs"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    base: Mapped[str] = mapped_column(String(64))
    head: Mapped[str] = mapped_column(String(64))


class DeskItem(Base):
    __tablename__ = "desk_items"

    run_id: Mapped[str] = mapped_column(ForeignKey("desk_runs.run_id"), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    spec: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    owner: Mapped[str | None] = mapped_column(String(64))
    generation: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[float | None] = mapped_column(Float)
    verified_commit: Mapped[str | None] = mapped_column(String(64))
    commit: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[str] = mapped_column(String(1000), default="")


class ExternalOrder(Base):
    __tablename__ = "external_orders"

    run_id: Mapped[str] = mapped_column(ForeignKey("desk_runs.run_id"), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    generation: Mapped[int] = mapped_column(Integer)
    base: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    candidate: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class SelfReviewSchedule(Base):
    __tablename__ = "self_review_schedules"

    project: Mapped[str] = mapped_column(String(120), primary_key=True)
    paused: Mapped[bool] = mapped_column(default=False)
    next_due: Mapped[float] = mapped_column(Float)
    active_key: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[float | None] = mapped_column(Float)


class SelfReviewRun(Base):
    __tablename__ = "self_review_runs"

    project: Mapped[str] = mapped_column(String(120), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    trigger: Mapped[str] = mapped_column(String(16))
    source_run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"))
    generation: Mapped[int] = mapped_column(Integer, default=1)
    approved_revision: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[float] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    outcome: Mapped[str] = mapped_column(String(20), default="running")
    findings_seen: Mapped[int] = mapped_column(default=0)
    findings_added: Mapped[int] = mapped_column(default=0)


class SelfReviewFinding(Base):
    __tablename__ = "self_review_findings"

    project: Mapped[str] = mapped_column(String(120), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    review_key: Mapped[str] = mapped_column(String(128))
    severity: Mapped[str] = mapped_column(String(16))
    evidence: Mapped[str] = mapped_column(Text)
    follow_up: Mapped[str] = mapped_column(Text)
    task_id: Mapped[int] = mapped_column(ForeignKey("queue_tasks.id"), unique=True)
    released: Mapped[bool] = mapped_column(default=False)


class RsiRoadmap(Base):
    __tablename__ = "rsi_roadmaps"

    campaign_id: Mapped[str] = mapped_column(ForeignKey("rsi_campaigns.id"), primary_key=True)
    base_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    accepted_run: Mapped[str | None] = mapped_column(String(32), nullable=True)


class RsiWork(Base):
    __tablename__ = "rsi_work"

    campaign_id: Mapped[str] = mapped_column(ForeignKey("rsi_roadmaps.campaign_id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    acceptance: Mapped[str] = mapped_column(Text)
    priority: Mapped[int] = mapped_column(Integer)
    depends_on: Mapped[list] = mapped_column(JSON)
    gate_accept: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    blocker: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RsiDecision(Base):
    __tablename__ = "rsi_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("rsi_roadmaps.campaign_id"), index=True)
    work_key: Mapped[str | None] = mapped_column(String(40), nullable=True)
    action: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeploymentRequest(Base):
    """A frozen request for a host operator, never an activation authorization."""

    __tablename__ = "deployment_requests"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    project: Mapped[str] = mapped_column(String(120), index=True)
    revision: Mapped[str] = mapped_column(String(40))
    request: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class EvolutionSample(Base):
    __tablename__ = "evolution_samples"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    project: Mapped[str] = mapped_column(String(120), index=True)
    scope: Mapped[str] = mapped_column(String(32), index=True)
    facts: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvolutionPolicy(Base):
    __tablename__ = "evolution_policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project: Mapped[str] = mapped_column(String(120), index=True)
    scope: Mapped[str] = mapped_column(String(32), index=True)
    role: Mapped[str] = mapped_column(String(24))
    rule: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvolutionAudit(Base):
    __tablename__ = "evolution_audits"

    project: Mapped[str] = mapped_column(String(120), primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    checked_items: Mapped[int] = mapped_column(Integer, default=0)
    findings: Mapped[list] = mapped_column(JSON, default=list)
