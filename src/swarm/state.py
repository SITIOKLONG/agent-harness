from __future__ import annotations

from typing import TypedDict


class SwarmState(TypedDict, total=False):
    run_id: str
    project: str
    goal: str
    steering: str
    task_spec: dict
    attempt: int
    worktree: str
    diff: str
    changed: list[str]
    candidates: list[dict]
    winner: dict
    red_verdicts: list[dict]
    m_smoke: dict
    m_medium: dict
    m_full: dict
    red: dict
    report: dict
    status: str
    error: str
