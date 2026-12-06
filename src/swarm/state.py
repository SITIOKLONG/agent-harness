from __future__ import annotations

from typing import TypedDict


class SwarmState(TypedDict, total=False):
    run_id: str
    project: str
    goal: str
    steering: str
    base_ref: str | None
    failure_stage: str
    search_feedback: str
    repair_memory: list[dict]
    backtracked_from: str
    lead_assignment: dict
    plans: list[dict]
    task_spec: dict
    attempt: int
    worktree: str
    diff: str
    changed: list[str]
    candidates: list[dict]
    work_items: list[dict]
    winner: dict
    red_verdicts: list[dict]
    m_smoke: dict
    parent_medium: dict
    benchmark_medium: dict
    benchmark_full: dict
    m_medium: dict
    m_full: dict
    red: dict
    report: dict
    status: str
    error: str
