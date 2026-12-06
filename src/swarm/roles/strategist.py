from __future__ import annotations

from .. import codex_llm
from ..config import settings
from ..llm import llm_available, structured
from ..schemas import Manifest, TaskSpec

SYSTEM = """You are the STRATEGIST of an automated research harness.

You receive a goal, a short history of previous runs, and optional human
steering. Produce ONE compact task for the builder.

Rules:
- Prefer a single, falsifiable change over a broad rewrite.
- Never propose touching the verifier, evaluation code, protected files, or data.
- If recent runs are stuck, propose a different hypothesis, not a bigger change.
- Keep the summary under 120 words.
"""


def _heuristic(goal: str, manifest: Manifest) -> TaskSpec:
    return TaskSpec(
        goal=goal,
        summary="Make one minimal change that could improve the measured score.",
        hints=[
            "Keep the change small and explainable.",
            "Do not touch protected files or evaluation code.",
        ],
    )


async def strategize(
    goal: str,
    history: list[dict],
    steering: str,
    manifest: Manifest,
    search_feedback: str = "",
    alternative: bool = False,
) -> TaskSpec:
    lines = [f"PROJECT: {manifest.name}", f"GOAL: {goal}"]
    if steering:
        lines.append(f"HUMAN STEERING: {steering}")
    if search_feedback:
        lines.append(f"STRUCTURED SEARCH FEEDBACK: {search_feedback[:1000]}")
    if manifest.invariants:
        lines.append(f"INVARIANTS:\n{manifest.invariants}")
    lines.append("RECENT RUNS:")
    for r in history[:8]:
        lines.append(
            f"- {r.get('id')} status={r.get('status')} best_score={r.get('best_score')}"
        )
    lines.append("ALLOWED PATHS: " + (", ".join(manifest.allow) or "(not restricted)"))
    if alternative:
        lines.append("Independent challenger: propose an alternative small approach and a concrete acceptance check.")
        return await codex_llm.structured(
            TaskSpec, SYSTEM, "\n".join(lines), model="gpt-6.2-sol", effort="high",
        )
    user = "\n".join(lines)

    if settings.strategist_backend == "codex":
        try:
            return await codex_llm.structured(
                TaskSpec,
                SYSTEM,
                user,
                model=settings.strategist_model,
                effort=settings.strategist_effort,
            )
        except Exception:
            pass

    if llm_available():
        try:
            return await structured(TaskSpec, SYSTEM, user)
        except Exception:
            pass

    return _heuristic(goal, manifest)
